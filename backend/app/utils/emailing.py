"""Email sending with logs-fallback when SMTP is unconfigured.

Pure-functional: takes an `SmtpConfig` and never touches `app.config`
directly. Callers (services/email.py, the ARQ worker, the admin
test-send endpoint) build the config from a DB-overlay-env resolver
and pass it in. This keeps the util layer DB-free and trivially
testable.

In dev (SMTP_HOST empty) we log the rendered email to stdout so
verification links etc. are visible without a real mailserver. In
production with SMTP configured we send via aiosmtplib.

Phase 6a wraps this in an ARQ worker with retry + backoff.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import format_datetime, formataddr, make_msgid

import aiosmtplib

from .timeutil import utc_now_aware

logger = logging.getLogger("fileheron.email")


class Delivery(str, enum.Enum):
    """What `send_email` did with a mail. It used to return None for all three,
    and both callers logged every one as "sent": a fresh production install
    with no mail server showed its first invitation as sent, and nothing had
    left (promotion analysis, F-025)."""

    sent = "sent"  # handed to the SMTP server
    printed = "printed"  # no SMTP host, outside production: printed to the log
    not_configured = "not_configured"  # no SMTP host, in production: nothing left


# The mail log's account of a `Delivery.not_configured` mail.
NOT_CONFIGURED_ERROR_CLASS = "MailNotConfigured"
# Names the page as the admin console names it: there is no "Settings > Email".
NOT_CONFIGURED_MESSAGE = (
    "No mail server is configured, so nothing was sent. Set one under Email & notifications > Outgoing mail (SMTP)."
)


@dataclass(frozen=True)
class SmtpConfig:
    """Resolved SMTP settings used by the send pipeline. Build via
    `services/email.py::resolve_smtp_config(db)` - never read
    `app.config.settings.SMTP_*` directly outside that resolver."""

    host: str
    port: int
    user: str
    password: str
    from_email: str
    from_name: str
    # 'implicit' (TLS from connect, port 465 convention),
    # 'starttls'  (upgrade after greeting, port 587 convention),
    # 'none'      (plain SMTP - only sane on localhost / private MTA)
    tls_mode: str = "starttls"
    # EHLO/HELO name. Empty → the From domain (aiosmtplib's own fallback,
    # socket.getfqdn(), is the container id).
    helo_hostname: str = ""

    @property
    def is_configured(self) -> bool:
        return bool(self.host)

    @property
    def from_header(self) -> str:
        # formataddr, never an f-string: the product's own name is "file:Heron",
        # and an unquoted colon in a display name is RFC 5322 GROUP syntax - the
        # header serialised as `file:Heron <x@y>;`, a group named "file", which
        # Gmail rejects and DMARC cannot take a From domain from. formataddr
        # quotes a name with specials and RFC 2047-encodes a non-ASCII one.
        return formataddr((self.from_name, self.from_email))


def _header_safe(value: str) -> str:
    """Strip control characters from a value destined for a mail header."""
    collapsed = "".join(" " if (ch < " " or ch == "\x7f") else ch for ch in value)
    # The ASCII sweep above misses U+0085, U+2028 and U+2029, which `str.splitlines`
    # still counts as line breaks - and `str.splitlines` is the exact test
    # email.policy.default applies before it rejects a header. Joining its output is
    # what guarantees the result can never be refused.
    return " ".join(collapsed.splitlines()).strip()


# RFC 8058 s3.1 fixes this value and clients match it LITERALLY. It read
# `List=One-Click` for as long as the header existed, which no client honours,
# so one-click silently degraded to the mailto fallback (or to nothing) for
# every opt-outable category. A constant, so a test can assert on the value the
# code actually emits rather than on a copy of it.
ONE_CLICK_POST_VALUE = "List-Unsubscribe=One-Click"


def build_message(
    cfg,
    *,
    to: str,
    subject: str,
    text_body: str,
    html_body: str | None = None,
    list_unsubscribe: str | None = None,
) -> EmailMessage:
    """Assemble the outgoing message. Split out of `send_email` so the headers
    can be asserted on the built object instead of on the source text - the
    send path itself needs SMTP and returns before building anything when SMTP
    is unconfigured, so there was no seam to test through."""
    msg = EmailMessage()
    msg["From"] = cfg.from_header
    msg["To"] = to
    # Both are mandatory (RFC 5322 s3.6) and neither EmailMessage nor aiosmtplib
    # adds them: Gmail rejects mail without a Message-ID, rspamd scores the
    # absence of either, and a DKIM signer can only sign headers that exist.
    msg["Date"] = format_datetime(utc_now_aware())
    domain = cfg.from_email.rpartition("@")[2].strip()
    msg["Message-ID"] = make_msgid(domain=domain or None)
    # Every mail this instance sends is machine-generated, so vacation
    # responders and auto-replies must not answer it (RFC 3834); Exchange and
    # Outlook read their own header for the same thing.
    msg["Auto-Submitted"] = "auto-generated"
    msg["X-Auto-Response-Suppress"] = "All"
    # Defence in depth on top of the display-name validation. EmailMessage
    # raises ValueError on CR/LF in a header value, so an unsanitised value does
    # not inject a header - it kills the send outright, and the sender of a
    # notification is not the person who suffers. Collapse control characters
    # here so no caller, present or future, can wedge outbound mail with one
    # (audit 2026-07-30).
    msg["Subject"] = _header_safe(subject)
    if list_unsubscribe:
        msg["List-Unsubscribe"] = list_unsubscribe
        # Signals RFC 8058 one-click support to Gmail/Outlook.
        msg["List-Unsubscribe-Post"] = ONE_CLICK_POST_VALUE
    msg.set_content(text_body)
    if html_body:
        msg.add_alternative(html_body, subtype="html")
        # add_alternative builds each sub-part as an EmailMessage, which stamps
        # its own MIME-Version; the header belongs on the top level only.
        for part in msg.iter_parts():
            del part["MIME-Version"]
    return msg


async def send_email(
    *,
    cfg: SmtpConfig,
    to: str,
    subject: str,
    text_body: str,
    html_body: str | None = None,
    list_unsubscribe: str | None = None,
) -> Delivery:
    """Send (or log) one email and say which (`Delivery`). Raises aiosmtplib
    exceptions on failure when SMTP is configured; the two paths without an
    SMTP host never raise - a caller's flow (an invitation, a reset) goes on,
    and the mail log records that nothing left.

    ``list_unsubscribe``: when set, adds the RFC 8058 one-click
    unsubscribe headers (``List-Unsubscribe`` + ``List-Unsubscribe-Post``)."""
    if not cfg.is_configured:
        from ..config import settings

        if settings.is_production:
            # An unconfigured SMTP host in production is a misconfiguration, not a
            # dev convenience. Printing the body would dump LIVE one-time tokens
            # (password-reset / verify / invite links) into the container logs,
            # readable by anyone with log access - defeating the mail-log's
            # fail-closed masking (audit M13). Log metadata only; the admin
            # mail-log keeps a masked copy of the body.
            logger.error(
                "EMAIL NOT SENT: SMTP unconfigured in production - body suppressed",
                extra={"to": to, "subject": subject},
            )
            return Delivery.not_configured
        # Dev logs-fallback: print the email body block to stdout for visibility.
        logger.info(
            "EMAIL DEV (no SMTP_HOST configured) - would send",
            extra={
                "to": to,
                "subject": subject,
                "body_preview": text_body[:500],
            },
        )
        # Also print a clearly-marked block to make verify links easy to spot.
        print("\n" + "=" * 72)
        print(f"EMAIL DEV → {to}")
        print(f"Subject:   {subject}")
        print("-" * 72)
        print(text_body)
        print("=" * 72 + "\n", flush=True)
        return Delivery.printed

    domain = cfg.from_email.rpartition("@")[2].strip().lower()
    if "." not in domain or domain.endswith(".local") or domain in ("example.com", "example.org", "example.net"):
        # The shipped default noreply@fileheron.local: no mail server takes it.
        raise ValueError(
            f"From address {cfg.from_email!r} is a placeholder: set a real one "
            "under Email & notifications > Outgoing mail (SMTP) (or SMTP_FROM_EMAIL)"
        )

    msg = build_message(
        cfg,
        to=to,
        subject=subject,
        text_body=text_body,
        html_body=html_body,
        list_unsubscribe=list_unsubscribe,
    )

    use_tls = cfg.tls_mode == "implicit" or cfg.port == 465
    start_tls = cfg.tls_mode == "starttls" and not use_tls

    await aiosmtplib.send(
        msg,
        hostname=cfg.host,
        port=cfg.port,
        username=cfg.user or None,
        password=cfg.password or None,
        use_tls=use_tls,
        start_tls=start_tls,
        local_hostname=cfg.helo_hostname or domain,
        timeout=20,
    )
    return Delivery.sent
