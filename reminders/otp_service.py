import logging
import os
import secrets

from django.conf import settings
from django.core.mail import send_mail
from django.utils.html import escape
import requests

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
    """Return True when real email delivery or non-console test/dev backend is active."""
    if os.getenv("RESEND_API_KEY", "").strip():
        return True
    backend = getattr(settings, "EMAIL_BACKEND", "")
    if backend != "django.core.mail.backends.console.EmailBackend":
        return True
    return bool(settings.DEBUG)


def send_registration_otp_email(email, username, otp_code):
    """Send the 6-digit registration verification OTP to the given email address."""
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

    resend_key = os.getenv("RESEND_API_KEY", "").strip()
    if resend_key:
        from_email = os.getenv("DEFAULT_FROM_EMAIL", "").strip() or "RemindAI <onboarding@resend.dev>"
        try:
            resp = requests.post(
                "https://api.resend.com/emails",
                headers={
                    "Authorization": f"Bearer {resend_key}",
                    "Content-Type": "application/json",
                },
                json={
                    "from": from_email,
                    "to": [email],
                    "subject": subject,
                    "text": text_body,
                    "html": html_body,
                },
                timeout=10,
            )
            resp.raise_for_status()
            return True, ""
        except requests.RequestException as exc:
            logger.warning("Resend OTP email failed: %s", exc)
            return False, "Could not send verification email right now. Please try again."

    if not is_email_delivery_configured():
        return (
            False,
            "Email OTP delivery is not configured yet on the server. "
            "Set EMAIL_HOST_USER and EMAIL_HOST_PASSWORD (or RESEND_API_KEY).",
        )

    try:
        send_mail(
            subject=subject,
            message=text_body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[email],
            html_message=html_body,
            fail_silently=False,
        )
        return True, ""
    except Exception as exc:
        logger.warning("SMTP OTP email failed: %s", exc)
        return False, "Could not send verification email. Please verify email settings and try again."
