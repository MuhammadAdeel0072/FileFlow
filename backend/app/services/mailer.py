"""Email delivery for auth flows (Stage 3).

Two senders behind one interface:

- ``SmtpMailer`` — stdlib ``smtplib``; STARTTLS when the port is 587,
  login only when a username is configured.
- ``DevLogMailer`` — development fallback when no SMTP host is set: logs
  the full link at WARNING, clearly labelled DEV-ONLY, and sends nothing.

``get_mailer()`` picks: SMTP host set -> ``SmtpMailer``; production
without SMTP -> raises (never silently pretend an email was sent);
anything else -> ``DevLogMailer``. Tokens are never logged — the dev
log line only records that a link was generated, for whom, and a
short hash identifying the token; the URL itself is never logged
(P2-6), so a log leak cannot hand out a live verification/reset link.

``send_*`` returns ``{"sent": bool, "dev_logged": bool}``.
"""

from __future__ import annotations

import hashlib
import logging
import smtplib
from email.message import EmailMessage

from app.core.config import settings

logger = logging.getLogger(__name__)


class Mailer:
    """Interface for auth emails. Subclass and implement ``send_*``."""

    def send_verification_email(self, email: str, link: str) -> dict[str, bool]:
        raise NotImplementedError

    def send_password_reset_email(self, email: str, link: str) -> dict[str, bool]:
        raise NotImplementedError


class SmtpMailer(Mailer):
    """Real delivery via configured SMTP (stdlib smtplib)."""

    def _send(self, to: str, subject: str, body: str) -> dict[str, bool]:
        msg = EmailMessage()
        msg["From"] = settings.mail_from
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)
        if settings.mail_smtp_port == 587:
            server = smtplib.SMTP(settings.mail_smtp_host, settings.mail_smtp_port)
            try:
                server.starttls()
                if settings.mail_smtp_user:
                    server.login(settings.mail_smtp_user, settings.mail_smtp_password)
                server.send_message(msg)
            finally:
                server.quit()
        else:
            server = smtplib.SMTP_SSL(settings.mail_smtp_host, settings.mail_smtp_port)
            try:
                if settings.mail_smtp_user:
                    server.login(settings.mail_smtp_user, settings.mail_smtp_password)
                server.send_message(msg)
            finally:
                server.quit()
        return {"sent": True, "dev_logged": False}

    def send_verification_email(self, email: str, link: str) -> dict[str, bool]:
        return self._send(
            email,
            "Verify your FileFlow email",
            f"Welcome to FileFlow! Verify your email by opening this link:\n\n{link}\n\n"
            "The link expires in 24 hours. If you did not create this account, ignore this email.",
        )

    def send_password_reset_email(self, email: str, link: str) -> dict[str, bool]:
        return self._send(
            email,
            "Reset your FileFlow password",
            f"Reset your FileFlow password by opening this link:\n\n{link}\n\n"
            "The link expires in 60 minutes. If you did not request this, ignore this email.",
        )


class DevLogMailer(Mailer):
    """Development fallback: log that a link was generated, send nothing.

    Only ever constructed when no SMTP host is configured and the
    environment is not production (see ``get_mailer``). The log line
    carries only the kind, the recipient, and a short SHA-256 prefix
    identifying the token — never the link/URL itself (P2-6): a log
    file must not be a source of live verification/reset links.
    """

    def _log(self, kind: str, email: str, link: str) -> dict[str, bool]:
        token_id = hashlib.sha256(link.encode("utf-8")).hexdigest()[:12]
        logger.warning(
            "DEV-ONLY — no email sent (%s to %s): token %s",
            kind,
            email,
            token_id,
        )
        return {"sent": False, "dev_logged": True}

    def send_verification_email(self, email: str, link: str) -> dict[str, bool]:
        return self._log("verification", email, link)

    def send_password_reset_email(self, email: str, link: str) -> dict[str, bool]:
        return self._log("password reset", email, link)


def get_mailer() -> Mailer:
    """Pick the mailer for the current configuration.

    Raises RuntimeError in production when no SMTP host is configured —
    auth must never silently pretend a verification/reset email went out.
    """
    if settings.mail_smtp_host:
        return SmtpMailer()
    if settings.environment == "production":
        raise RuntimeError(
            "Email is not configured (mail_smtp_host is empty) in production; "
            "refusing to pretend a verification/reset email was sent."
        )
    return DevLogMailer()
