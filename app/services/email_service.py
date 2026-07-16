"""
Email Service using Resend for OTP delivery
"""

import secrets
import string
from datetime import datetime, timedelta, timezone
from typing import Dict, Optional

import resend

from app.config import settings
from app.utils.logger import logger

# Initialize Resend
if settings.RESEND_API_KEY:
    resend.api_key = settings.RESEND_API_KEY

# In-memory OTP storage (for production, use Redis or database)
otp_storage: Dict[str, Dict] = {}


# Reused string literals (SonarQube python:S1192)
_LIT_RESEND_API_KEY_NOT_CONFIGURED = "Resend API key not configured"


def generate_otp(length: int = 6) -> str:
    """Generate a cryptographically secure numeric OTP (SonarQube S2245)."""
    return "".join(secrets.choice(string.digits) for _ in range(length))


def store_otp(email: str, otp: str, purpose: str = "signup") -> None:
    """Store OTP with expiration time"""
    otp_storage[email] = {
        "otp": otp,
        "purpose": purpose,
        "created_at": datetime.now(timezone.utc),
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=settings.OTP_EXPIRE_MINUTES),
    }
    logger.info(f"OTP stored for {email} with purpose {purpose}")


def verify_otp(email: str, otp: str, purpose: str = "signup") -> bool:
    """Verify OTP for given email and purpose"""
    if email not in otp_storage:
        logger.warning(f"No OTP found for {email}")
        return False

    stored = otp_storage[email]

    # Check if OTP has expired
    if datetime.now(timezone.utc) > stored["expires_at"]:
        logger.warning(f"OTP expired for {email}")
        del otp_storage[email]
        return False

    # Check if purpose matches
    if stored["purpose"] != purpose:
        logger.warning(f"OTP purpose mismatch for {email}")
        return False

    # Check if OTP matches
    if stored["otp"] != otp:
        logger.warning(f"OTP mismatch for {email}")
        return False

    # OTP verified, remove it
    del otp_storage[email]
    logger.info(f"OTP verified successfully for {email}")
    return True


def get_pending_signup(email: str) -> Optional[Dict]:
    """Get pending signup data for email"""
    if email in otp_storage:
        return otp_storage[email].get("signup_data")
    return None


def store_pending_signup(email: str, otp: str, signup_data: Dict) -> None:
    """Store pending signup data with OTP"""
    otp_storage[email] = {
        "otp": otp,
        "purpose": "signup",
        "signup_data": signup_data,
        "created_at": datetime.now(timezone.utc),
        "expires_at": datetime.now(timezone.utc) + timedelta(minutes=settings.OTP_EXPIRE_MINUTES),
    }
    logger.info(f"Pending signup stored for {email}")


def clear_otp(email: str) -> None:
    """Clear OTP for given email"""
    if email in otp_storage:
        del otp_storage[email]


async def send_otp_email(email: str, otp: str, purpose: str = "signup") -> bool:
    """Send OTP email using Resend"""
    if not settings.RESEND_API_KEY:
        logger.error(_LIT_RESEND_API_KEY_NOT_CONFIGURED)
        return False

    try:
        subject = ""
        html_content = ""

        if purpose == "signup":
            subject = f"Verify your SmartRFP account - OTP: {otp}"
            html_content = f"""
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px;">
                <h2 style="color: #333;">Welcome to SmartRFP!</h2>
                <p>Thank you for signing up. Please use the following OTP to verify your email address:</p>
                <div style="background-color: #f4f4f4; padding: 20px; text-align: center;
                            margin: 20px 0; border-radius: 8px;">
                    <h1 style="color: #4CAF50; letter-spacing: 8px; margin: 0; font-size: 36px;">{otp}</h1>
                </div>
                <p style="color: #666;">This OTP will expire in {settings.OTP_EXPIRE_MINUTES} minutes.</p>
                <p style="color: #666;">If you didn't request this, please ignore this email.</p>
                <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
                <p style="color: #999; font-size: 12px;">
                    This email was sent by SmartRFP. Please do not reply to this email.
                </p>
            </div>
            """
        elif purpose == "login":
            subject = f"SmartRFP Login OTP: {otp}"
            html_content = f"""
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px;">
                <h2 style="color: #333;">Login to SmartRFP</h2>
                <p>Use the following OTP to login to your account:</p>
                <div style="background-color: #f4f4f4; padding: 20px; text-align: center;
                            margin: 20px 0; border-radius: 8px;">
                    <h1 style="color: #2196F3; letter-spacing: 8px; margin: 0; font-size: 36px;">{otp}</h1>
                </div>
                <p style="color: #666;">This OTP will expire in {settings.OTP_EXPIRE_MINUTES} minutes.</p>
                <p style="color: #666;">If you didn't request this, please secure your account.</p>
                <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
                <p style="color: #999; font-size: 12px;">
                    This email was sent by SmartRFP. Please do not reply to this email.
                </p>
            </div>
            """
        elif purpose == "reset_password":
            subject = f"SmartRFP Password Reset OTP: {otp}"
            html_content = f"""
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px;">
                <h2 style="color: #333;">Reset Your Password</h2>
                <p>Use the following OTP to reset your password:</p>
                <div style="background-color: #f4f4f4; padding: 20px; text-align: center;
                            margin: 20px 0; border-radius: 8px;">
                    <h1 style="color: #FF5722; letter-spacing: 8px; margin: 0; font-size: 36px;">{otp}</h1>
                </div>
                <p style="color: #666;">This OTP will expire in {settings.OTP_EXPIRE_MINUTES} minutes.</p>
                <p style="color: #666;">If you didn't request this, please ignore this email.</p>
                <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
                <p style="color: #999; font-size: 12px;">
                    This email was sent by SmartRFP. Please do not reply to this email.
                </p>
            </div>
            """
        else:
            subject = f"Your SmartRFP OTP: {otp}"
            html_content = f"""
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px;">
                <h2 style="color: #333;">Your Verification Code</h2>
                <p>Use the following OTP for verification:</p>
                <div style="background-color: #f4f4f4; padding: 20px; text-align: center;
                            margin: 20px 0; border-radius: 8px;">
                    <h1 style="color: #333; letter-spacing: 8px; margin: 0; font-size: 36px;">{otp}</h1>
                </div>
                <p style="color: #666;">This OTP will expire in {settings.OTP_EXPIRE_MINUTES} minutes.</p>
                <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
                <p style="color: #999; font-size: 12px;">
                    This email was sent by SmartRFP. Please do not reply to this email.
                </p>
            </div>
            """

        params: resend.Emails.SendParams = {
            "from": f"{settings.RESEND_FROM_NAME} <{settings.RESEND_FROM_EMAIL}>",
            "to": [email],
            "subject": subject,
            "html": html_content,
        }

        response = resend.Emails.send(params)
        logger.info(f"OTP email sent successfully to {email}: {response}")
        return True

    except Exception as e:
        logger.error(f"Failed to send OTP email to {email}: {str(e)}")
        return False


async def send_welcome_email(email: str, full_name: str) -> bool:
    """Send welcome email after successful signup"""
    if not settings.RESEND_API_KEY:
        logger.error(_LIT_RESEND_API_KEY_NOT_CONFIGURED)
        return False

    try:
        params: resend.Emails.SendParams = {
            "from": f"{settings.RESEND_FROM_NAME} <{settings.RESEND_FROM_EMAIL}>",
            "to": [email],
            "subject": "Welcome to SmartRFP!",
            "html": f"""
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px;">
                <h2 style="color: #333;">Welcome to SmartRFP, {full_name}!</h2>
                <p>Your account has been successfully created and verified.</p>
                <p>You can now login and start using SmartRFP to manage your RFP processes efficiently.</p>
                <div style="margin: 30px 0;">
                    <a href=" + os.getenv("SMARTRFP_FRONTEND_URL", "http://localhost:3000") + "
                       style="background-color: #4CAF50; color: white; padding: 12px 24px;
                              text-decoration: none; border-radius: 4px;">
                        Go to SmartRFP
                    </a>
                </div>
                <p style="color: #666;">If you have any questions, feel free to reach out to our support team.</p>
                <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
                <p style="color: #999; font-size: 12px;">
                    This email was sent by SmartRFP. Please do not reply to this email.
                </p>
            </div>
            """,
        }

        response = resend.Emails.send(params)
        logger.info(f"Welcome email sent successfully to {email}: {response}")
        return True

    except Exception as e:
        logger.error(f"Failed to send welcome email to {email}: {str(e)}")
        return False


async def send_invitation_email(email: str, organization_name: str, inviter_name: str) -> bool:
    """Send invitation email when a user is invited to join an organization"""
    if not settings.RESEND_API_KEY:
        logger.error(_LIT_RESEND_API_KEY_NOT_CONFIGURED)
        return False

    try:
        params: resend.Emails.SendParams = {
            "from": f"{settings.RESEND_FROM_NAME} <{settings.RESEND_FROM_EMAIL}>",
            "to": [email],
            "subject": f"You've been invited to join {organization_name} on SmartRFP",
            "html": f"""
            <div style="font-family: Arial, sans-serif; max-width: 600px; margin: 0 auto; padding: 20px;">
                <h2 style="color: #333;">You're Invited!</h2>
                <p>{inviter_name} has invited you to join <strong>{organization_name}</strong> on SmartRFP.</p>
                <p>SmartRFP helps teams manage and respond to RFPs efficiently with AI-powered assistance.</p>
                <div style="margin: 30px 0;">
                    <a href=" + os.getenv("SMARTRFP_FRONTEND_URL", "http://localhost:3000") + "/auth"
                       style="background-color: #4CAF50; color: white; padding: 12px 24px;
                              text-decoration: none; border-radius: 4px; display: inline-block;">
                        Accept Invitation
                    </a>
                </div>
                <p style="color: #666;">
                    If you already have an account, simply login and you'll see
                    {organization_name} in your organizations list.
                </p>
                <hr style="border: none; border-top: 1px solid #eee; margin: 20px 0;">
                <p style="color: #999; font-size: 12px;">
                    This email was sent by SmartRFP. Please do not reply to this email.
                </p>
            </div>
            """,
        }

        response = resend.Emails.send(params)
        logger.info(f"Invitation email sent successfully to {email}: {response}")
        return True

    except Exception as e:
        logger.error(f"Failed to send invitation email to {email}: {str(e)}")
        return False
