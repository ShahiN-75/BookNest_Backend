
import hashlib
import os
import re
import secrets
import smtplib
import ssl

from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.parse import quote

import bcrypt
from flask import Blueprint, current_app, jsonify, request
from pymongo.errors import PyMongoError

import extensions

password_reset_bp = Blueprint("password_reset", __name__)

GENERIC_MESSAGE = (
    "If this email is registered, "
    "password reset instructions will be sent."
)


def send_reset_email(to_email, reset_link):
    message = EmailMessage()

    message["Subject"] = "BookNest - Reset your password"
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = to_email

    message.set_content(
        "Someone requested a password reset for your BookNest account.\n\n"
        f"Open this link within 15 minutes:\n{reset_link}\n\n"
        "If you did not request this, ignore this email."
    )

    with smtplib.SMTP(
        os.environ["SMTP_HOST"],
        int(os.getenv("SMTP_PORT", "587")),
        timeout=15
    ) as smtp:

        smtp.starttls(context=ssl.create_default_context())

        smtp.login(
            os.environ["SMTP_USER"],
            os.environ["SMTP_PASSWORD"]
        )

        smtp.send_message(message)


# Request a password reset
@password_reset_bp.route(
    "/api/v1.0/forgot-password",
    methods=["POST"]
)
def forgot_password():

    data = request.get_json(silent=True)

    if not isinstance(data, dict) or not isinstance(
        data.get("email"), str
    ):
        return jsonify({
            "message": "A valid email address is required"
        }), 400

    email = data["email"].strip().lower()

    if len(email) > 254 or not re.fullmatch(
        r"[^@\s]+@[^@\s]+\.[^@\s]+", email
    ):
        return jsonify({
            "message": "Please enter a valid email address"
        }), 400

    # Only permit terminal-based testing on local development
    demo_mode = (
        current_app.debug
        and request.remote_addr in ("127.0.0.1", "::1")
        and os.getenv("RESET_DEMO_MODE", "").lower() == "true"
    )

    smtp_keys = (
        "SMTP_HOST",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "SMTP_FROM"
    )

    if not demo_mode and not all(
        os.getenv(key) for key in smtp_keys
    ):
        return jsonify({
            "message": "Password reset email is not configured"
        }), 503

    try:
        user = extensions.db.User.find_one({
            "profile.contact.email": email,
            "account.authentication.registered": True
        })

        if user:
            now = datetime.now(timezone.utc)

            authentication = user.get(
                "account", {}
            ).get("authentication", {})

            previous_reset = authentication.get(
                "password_reset", {}
            )

            requested_at = previous_reset.get("requested_at")

            # Limit repeated requests for the same account
            if isinstance(requested_at, datetime):

                if requested_at.tzinfo is None:
                    requested_at = requested_at.replace(
                        tzinfo=timezone.utc
                    )

                if now - requested_at < timedelta(seconds=60):
                    return jsonify({
                        "message": GENERIC_MESSAGE
                    }), 200

            # Generate a secure random reset token
            token = secrets.token_urlsafe(32)

            # Store only the token hash in MongoDB
            token_hash = hashlib.sha256(
                token.encode("utf-8")
            ).hexdigest()

            extensions.db.User.update_one(
                {"_id": user["_id"]},
                {
                    "$set": {
                        "account.authentication.password_reset": {
                            "token_hash": token_hash,
                            "requested_at": now,
                            "expires_at": now + timedelta(minutes=15)
                        }
                    }
                }
            )

            # Use the first origin when several are configured
            frontend_url = os.getenv(
                "FRONTEND_URL",
                "http://localhost:4200"
            ).split(",")[0].strip().rstrip("/")

            reset_link = (
                f"{frontend_url}/reset-password"
                f"?token={quote(token, safe='')}"
            )

            if demo_mode:
                current_app.logger.warning(
                    "LOCAL TEST ONLY - password reset link: %s",
                    reset_link
                )
            else:
                try:
                    send_reset_email(email, reset_link)

                except (
                    OSError,
                    smtplib.SMTPException,
                    ValueError
                ):
                    current_app.logger.exception(
                        "Could not send password reset email"
                    )

    except PyMongoError:
        return jsonify({
            "message": "Database unavailable. Please try later."
        }), 503

    return jsonify({
        "message": GENERIC_MESSAGE
    }), 200


# Confirm the reset and save the new password
@password_reset_bp.route(
    "/api/v1.0/reset-password",
    methods=["POST"]
)
def reset_password():

    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({
            "message": "A JSON object is required"
        }), 400

    token = data.get("token")
    password = data.get("password")

    if not isinstance(token, str) or not (
        40 <= len(token) <= 200
    ):
        return jsonify({
            "message": "Invalid or expired reset link"
        }), 400

    if (
        not isinstance(password, str)
        or len(password) < 8
        or len(password.encode("utf-8")) > 72
    ):
        return jsonify({
            "message": "Password must be at least 8 characters "
                       "and no more than 72 bytes"
        }), 400

    token_hash = hashlib.sha256(
        token.encode("utf-8")
    ).hexdigest()

    now = datetime.now(timezone.utc)

    new_password_hash = bcrypt.hashpw(
        password.encode("utf-8"),
        bcrypt.gensalt()
    ).decode("utf-8")

    try:
        result = extensions.db.User.update_one(
            {
                "account.authentication.registered": True,
                "account.authentication.password_reset.token_hash": token_hash,
                "account.authentication.password_reset.expires_at": {
                    "$gt": now
                }
            },
            {
                "$set": {
                    "account.authentication.password_hash": new_password_hash
                },
                "$inc": {
                    "account.authentication.password_version": 1
                },
                "$unset": {
                    "account.authentication.password_reset": ""
                }
            }
        )

    except PyMongoError:
        return jsonify({
            "message": "Database unavailable. Please try later."
        }), 503

    if result.modified_count != 1:
        return jsonify({
            "message": "Invalid or expired reset link"
        }), 400

    return jsonify({
        "message": "Password updated. You can now log in."
    }), 200
