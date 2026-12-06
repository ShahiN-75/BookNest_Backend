"""Google Identity Services sign-in for BookNest.

Only a VERIFIED Google ID token can create a BookNest session.
Accounts created here use the EXISTING User collection and nested profile
layout. No new collection, data reset or schema migration is performed.
"""

import os
import secrets

from flask import Blueprint, current_app, jsonify, request
from google.auth.transport import requests as google_requests
from google.oauth2 import id_token
from google.auth.exceptions import GoogleAuthError
from pymongo.errors import DuplicateKeyError, PyMongoError

import extensions
from auth.auth import create_access_token, TOKEN_LIFETIME_MINUTES

google_auth_bp = Blueprint("google_auth", __name__)


@google_auth_bp.route("/api/v1.0/auth/google", methods=["POST"])
def google_sign_in():
    client_id = os.getenv("GOOGLE_CLIENT_ID", "").strip()
    if not client_id:
        return jsonify({"message": "Google sign-in is not configured on the server"}), 503

    data = request.get_json(silent=True)
    credential = data.get("credential") if isinstance(data, dict) else None
    if not isinstance(credential, str) or not 50 <= len(credential) <= 10000:
        return jsonify({"message": "A Google ID token is required"}), 400

    try:
        # Validates Google's signature, expiry, audience and issuer.
        claims = id_token.verify_oauth2_token(
            credential, google_requests.Request(), client_id
        )
    except (ValueError, GoogleAuthError, OSError):
        return jsonify({"message": "Google sign-in verification failed"}), 401

    if claims.get("email_verified") is not True:
        return jsonify({"message": "A verified Google email address is required"}), 403

    google_sub = claims.get("sub")
    email = claims.get("email")
    if not isinstance(google_sub, str) or not google_sub or not isinstance(email, str):
        return jsonify({"message": "Google account information is incomplete"}), 403

    email = email.strip().lower()
    if not email or len(email) > 254:
        return jsonify({"message": "Google email address is invalid"}), 403

    try:
        # The Google 'sub' is the stable identity key, not the display email.
        user = extensions.db.User.find_one({
            "account.authentication.google_sub": google_sub,
            "account.authentication.registered": True
        })

        if user is None:
            existing_email_user = extensions.db.User.find_one({
                "profile.contact.email": email
            })
            if existing_email_user is not None:
                # Do not auto-link a Google identity to an existing password
                # account or administrator account. Linking requires its own
                # authenticated, verified workflow.
                return jsonify({
                    "message": "An account already uses this email. Sign in with your password instead."
                }), 409

            first_name = str(claims.get("given_name") or claims.get("name") or "Guest").strip()[:100]
            last_name = str(claims.get("family_name") or "").strip()[:100]
            if not first_name:
                first_name = "Guest"

            # Same nested User format as normal registration.
            for _ in range(5):
                user = {
                    "user_id": secrets.randbelow(900000000) + 100000000,
                    "profile": {
                        "personal_details": {
                            "first_name": first_name,
                            "last_name": last_name
                        },
                        "contact": {"email": email, "phone": None}
                    },
                    "account": {
                        "role": "customer",
                        "authentication": {
                            "registered": True,
                            "google_sub": google_sub
                        }
                    }
                }
                try:
                    extensions.db.User.insert_one(user)
                    break
                except DuplicateKeyError as error:
                    # Retry only collisions on the user_id index.
                    if error.details and error.details.get("keyPattern") == {"user_id": 1}:
                        continue
                    return jsonify({"message": "Account already exists. Try logging in."}), 409
            else:
                return jsonify({"message": "Could not generate a unique user ID"}), 500

        if not current_app.config.get("SECRET_KEY"):
            return jsonify({"message": "Authentication is not configured"}), 503

        return jsonify({
            "message": "Google sign-in successful",
            "token": create_access_token(user),
            "token_type": "JWT",
            "expires_in_minutes": TOKEN_LIFETIME_MINUTES,
            "user": {
                "user_id": user["user_id"],
                "first_name": user["profile"]["personal_details"].get("first_name", "Guest"),
                "last_name": user["profile"]["personal_details"].get("last_name", ""),
                "email": email,
                "role": user["account"]["role"]
            }
        }), 200
    except PyMongoError:
        return jsonify({"message": "Database unavailable during Google sign-in"}), 503
