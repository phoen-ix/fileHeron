"""Guard for the SMTP/IMAP "Test connection" routes.

Both routes exist so an admin can test the settings they have ON SCREEN rather
than the ones already saved, and both fill in a blank password from the stored
config so the form never has to round-trip the secret. Those two conveniences
compose into a credential-exfiltration primitive: point the host at a server you
control, leave the password blank, and the installation hands over the org's
mail password. Measured against the real routes: the stored secret arrived at
`mx.attacker.tld:2525` in cleartext.

`utils/net.assert_safe_host` does not help. It is an ADDRESS policy - it rejects
loopback, link-local and metadata addresses - with `allow_private=True`, and it
fails open on a name that does not resolve. Any public host passes. It was never
the control for this.

The gate is the INTERSECTION of two conditions, not either one:

  * we would substitute the STORED secret (the caller left the password blank),
    and
  * the target is not the saved one.

Either alone is harmless. Re-testing the saved server exposes nothing new.
Testing a brand-new server with a password the admin just typed exposes nothing
either - and that second case is exactly why the override exists (try a new
provider before saving it), so gating on host mismatch alone would break the
feature's main purpose while adding no security.

The practical effect is that the prompt appears only when someone asks this
installation to send its saved credential somewhere it has never sent it - a
rare, deliberate act - and never on the everyday "did my config work?" click.

"Somewhere" includes HOW: the saved server reached without TLS, or with its
certificate no longer checked, hands the secret to anyone on the path. The
settings PUTs ask the same question through `needs_password_again`: saving a new
target with the password left blank used to keep the stored secret, and the next
send, poll or test without an override then logged in there with it (audit
2026-12-06). Such a save answers 422 MAIL_PASSWORD_REQUIRED - except an IMAP
save under "use my outgoing email login", whose form cannot carry the SMTP
password: it asks for the admin's own instead (`require_step_up`). A refused
save is recorded like a refused test, committed alone after its writes are
rolled back.
"""

from __future__ import annotations

from fastapi import Request
from sqlalchemy.orm import Session

from ..middleware.errors import AppError
from ..models.audit_log import AuditEventType
from ..models.user import User
from ..utils.emailing import SmtpConfig
from .audit import record_audit_event
from .imap_config import ImapConfig
from .step_up import verify_password_or_403

MailTarget = SmtpConfig | ImapConfig

# MAIL_PASSWORD_REQUIRED's message, for both settings PUTs.
PASSWORD_AGAIN = "Enter the password again to send it to another server or over a less secure connection."


def reaches_new_target(saved: MailTarget, target: MailTarget) -> bool:
    """Whether `target` would take the saved secret somewhere it does not go
    today: another host, port or login, or the saved server over a weaker
    transport. A stronger one (TLS switched on, certificate checks back on)
    exposes nothing new and never prompts."""
    if (target.host, target.port, target.user) != (saved.host, saved.port, saved.user):
        return True
    if target.tls_mode == "none" and saved.tls_mode != "none":
        return True
    return getattr(target, "tls_insecure", False) and not getattr(saved, "tls_insecure", False)


def needs_password_again(saved: MailTarget, target: MailTarget, *, carried: bool) -> bool:
    """For a settings save: the effective config after it (`target`) would send
    a STORED secret to a new target, or a different stored secret to the same
    one (IMAP switching to the SMTP login), and the request did not carry the
    password that is to be used. Resolved configs on both sides, never the raw
    payload, for the reason the module docstring gives."""
    if carried or not target.password:
        return False
    return reaches_new_target(saved, target) or target.password != saved.password


def guard_and_audit(
    db: Session,
    *,
    admin: User,
    request: Request,
    event_type: AuditEventType,
    target_id: str,
    confirm_password: str | None,
    reuses_stored_secret: bool,
    saved: MailTarget,
    target: MailTarget,
) -> None:
    """Gate and record one connection test: `require_step_up` when it would
    take the stored secret somewhere new.

    Every test aimed at a server OTHER than the saved one is recorded, including
    the refusals - a refused attempt to point this installation's stored
    credential at an attacker-controlled host is the single most interesting
    thing that can happen here, and leaving it untraced would repeat the exact
    gap this gate was written to close. Tests against the saved config are not
    recorded; they are routine and would bury the rest.
    """
    if not reaches_new_target(saved, target):
        return
    if reuses_stored_secret:
        require_step_up(
            db,
            admin=admin,
            request=request,
            event_type=event_type,
            target_id=target_id,
            target=target,
            confirm_password=confirm_password,
        )
        outcome = "allowed_after_step_up"
    else:
        # The caller supplied a password, so nothing stored leaves the box.
        outcome = "allowed_own_credentials"
    record(db, admin=admin, request=request, event_type=event_type, target_id=target_id, target=target, outcome=outcome)
    db.commit()


def require_step_up(
    db: Session,
    *,
    admin: User,
    request: Request,
    event_type: AuditEventType,
    target_id: str,
    target: MailTarget,
    confirm_password: str | None,
) -> None:
    """The admin's own password before the STORED secret goes to `target`: a
    connection test, or an IMAP save under "use my outgoing email login", whose
    form cannot carry that password.

    Raises 403 STEP_UP_REQUIRED when it is absent, and whatever
    `verify_password_or_403` raises when it is wrong - its 403 INVALID_PASSWORD,
    or its 429 once the per-user throttle trips. STEP_UP_REQUIRED is a distinct
    code, not a bare INVALID_PASSWORD, so the SPA can ask for the password on
    demand instead of predicting whether the form diverged from the saved
    config; it also reads correctly to a caller that sent no password at all.

    Every refusal is recorded with its target and COMMITTED before the raise -
    an AppError aborts the request and an uncommitted row rolls back, the reason
    services/step_up.py commits its own failures - so the session must hold
    nothing else uncommitted. The caller records an allowed attempt.
    """
    if not confirm_password:
        record(
            db,
            admin=admin,
            request=request,
            event_type=event_type,
            target_id=target_id,
            target=target,
            outcome="refused_step_up_required",
        )
        db.commit()
        raise AppError(
            403,
            "STEP_UP_REQUIRED",
            "Confirm with your password to use the saved mail password with another server or a less secure connection.",
        )
    try:
        verify_password_or_403(db, admin, confirm_password, request=request)
    except AppError as refused:
        record(
            db,
            admin=admin,
            request=request,
            event_type=event_type,
            target_id=target_id,
            target=target,
            outcome=f"refused_{refused.code.lower()}",
        )
        db.commit()
        raise


def describe(target: MailTarget) -> dict:
    """Where a secret would go and how - the forensic value of a row about a
    mail target. Never the secret."""
    out: dict = {"host": target.host, "port": target.port, "tls_mode": target.tls_mode}
    if isinstance(target, ImapConfig):
        out["tls_insecure"] = target.tls_insecure
    return out


def record(
    db: Session,
    *,
    admin: User,
    request: Request,
    event_type: AuditEventType,
    target_id: str,
    target: MailTarget,
    outcome: str,
) -> None:
    """One settings-filed row about `target`. The caller commits."""
    record_audit_event(
        db,
        event_type=event_type,
        actor_user_id=admin.id,
        target_type="settings",
        target_id=target_id,
        metadata={**describe(target), "outcome": outcome},
        request=request,
    )
