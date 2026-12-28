"""_smtp_error_hint(exc) - maps caught SMTP exceptions to an actionable
admin hint. Pure function; first-match-wins ordering matters.

It answers the KEY of the hint's phrase; `smtp_error_payload` words it for the
admin who reads it. The sentences were English literals here, so a German
admin read an English hint under a German heading."""

from __future__ import annotations

from aiosmtplib.errors import SMTPResponseException

from app.services.email import _smtp_error_hint, smtp_error_payload


def test_auth_failure_535_gives_credentials_hint():
    hint = _smtp_error_hint(SMTPResponseException(535, "5.7.8 Authentication failed"))
    assert hint == "hint.smtp.auth"


def test_client_rejected_554_gives_relay_hint():
    # The exact shape of the incident that prompted this feature.
    hint = _smtp_error_hint(SMTPResponseException(554, "5.7.1 Client host rejected: Access denied"))
    assert hint == "hint.smtp.refused"


def test_auth_checked_before_relay_when_text_contains_access_denied():
    # A 535 whose body also says "access denied" must still be classified as
    # an auth problem, not relay - rule order guards this.
    hint = _smtp_error_hint(SMTPResponseException(535, "5.7.8 access denied: authentication required"))
    assert hint == "hint.smtp.auth"


def test_starttls_text_gives_tls_hint():
    hint = _smtp_error_hint(Exception("STARTTLS extension not supported by server"))
    assert hint == "hint.smtp.tls"


def test_oserror_gives_connection_hint():
    hint = _smtp_error_hint(OSError("Connection refused"))
    assert hint == "hint.smtp.unreachable"


def test_unmapped_error_returns_none():
    assert _smtp_error_hint(Exception("totally unrelated boom")) is None


def test_coded_5xx_relay_not_misclassified_as_tls():
    # A coded 5xx mentioning neither tls keyword should land in the relay
    # bucket, not the TLS one (TLS rule requires code is None for ssl/tls text).
    hint = _smtp_error_hint(SMTPResponseException(554, "5.7.1 relay access denied"))
    assert hint == "hint.smtp.refused"


def test_the_hint_is_worded_for_the_admin_who_reads_it():
    exc = SMTPResponseException(535, "5.7.8 Authentication failed")
    assert smtp_error_payload(exc)["hint"].startswith("SMTP authentication failed")
    assert smtp_error_payload(exc, code="de")["hint"].startswith("Die SMTP-Anmeldung ist fehlgeschlagen")
    assert "Geben Sie" in smtp_error_payload(exc, code="de")["hint"]
    assert "Gib SMTP-Benutzer" in smtp_error_payload(exc, code="de-du")["hint"]
    assert smtp_error_payload(Exception("totally unrelated boom"), code="de")["hint"] is None
