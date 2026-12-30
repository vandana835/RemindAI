import logging
import secrets
import smtplib

from django.conf import settings
from django.core.mail import EmailMultiAlternatives
from django.utils.html import escape

logger = logging.getLogger(__name__)

OTP_EXPIRY_MINUTES = 10
MAX_OTP_ATTEMPTS = 5
RESEND_COOLDOWN_SECONDS = 30


def generate_otp_code():
    """Return a cryptographically random 6-digit numeric OTP string."""
    return f"{secrets.randbelow(900000) + 100000:06d}"


def mask_email(email):
    """Mask an email address for UI feedback (e.g., al***@gmail.com)."""
    local, _, domain = (email or "").partition("@")
    if not domain:
        return email
    prefix = local[:2] if len(local) > 2 else local[:1]
    return f"{prefix}***@{domain}"


def is_email_delivery_configured():
    """Return True when SMTP (or test/dev backend) is properly configured."""
    backend = getattr(settings, "EMAIL_BACKEND", "")
    if backend == "django.core.mail.backends.smtp.EmailBackend":
        return bool(getattr(settings, "EMAIL_HOST", "").strip())
    if backend != "django.core.mail.backends.console.EmailBackend":
        return True
    return bool(settings.DEBUG)


def send_registration_otp_email(email, username, otp_code):
    """Send the 6-digit registration verification OTP to the user via configured SMTP."""
    if not is_email_delivery_configured():
        return (
            False,
            "SMTP email delivery is not configured yet on the server. "
            "Set EMAIL_HOST_USER and EMAIL_HOST_PASSWORD (and optional EMAIL_HOST).",
        )

    subject = "RemindAI — Your Email Verification OTP"
    text_body = (
        f"Hello {username},\n\n"
        f"Your RemindAI verification OTP is: {otp_code}\n\n"
        f"This code expires in {OTP_EXPIRY_MINUTES} minutes. "
        "Enter it on the verification page to activate your account.\n\n"
        "If you did not request this, you can safely ignore this email."
    )
    safe_username = escape(username)
    html_body = (
        "<div style='font-family:Arial,sans-serif;max-width:480px;margin:0 auto;padding:24px;"
        "background:#0b1124;color:#f8fafc;border-radius:16px;border:1px solid #334155;'>"
        "<h2 style='margin:0 0 12px;color:#22d3ee;'>RemindAI Verification</h2>"
        f"<p style='margin:0 0 16px;color:#cbd5e1;'>Hello <strong>{safe_username}</strong>,</p>"
        "<p style='margin:0 0 14px;color:#cbd5e1;'>Use the OTP below to verify your email "
        "and finish creating your RemindAI account:</p>"
        f"<div style='font-size:28px;font-weight:800;letter-spacing:6px;padding:14px 18px;"
        "background:#131c38;border:1px solid #6366f1;border-radius:12px;text-align:center;"
        f"color:#ffffff;margin-bottom:16px;'>{otp_code}</div>"
        f"<p style='margin:0;font-size:13px;color:#94a3b8;'>Valid for {OTP_EXPIRY_MINUTES} minutes.</p>"
        "</div>"
    )

    try:
        message = EmailMultiAlternatives(
            subject=subject,
            body=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            to=[email],
        )
        message.attach_alternative(html_body, "text/html")
        sent_count = message.send(fail_silently=False)
        if not sent_count:
            return False, "SMTP server did not accept the verification email."
        return True, ""
    except smtplib.SMTPAuthenticationError as exc:
        logger.warning("SMTP authentication failed when sending OTP: %s", exc)
        return False, "SMTP authentication failed. Check EMAIL_HOST_USER and EMAIL_HOST_PASSWORD."
    except (smtplib.SMTPException, OSError) as exc:
        logger.warning("SMTP OTP email failed: %s", exc)
        return False, "Could not send verification email via SMTP. Check SMTP host/port settings."
    except Exception as exc:
        logger.warning("Unexpected OTP email failure: %s", exc)
        return False, "Could not send verification email. Please verify email settings and try again."
