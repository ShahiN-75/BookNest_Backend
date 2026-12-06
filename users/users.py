import re

import bcrypt
from flask import Blueprint, jsonify, request, g
from pymongo.errors import PyMongoError

import extensions
import helpers
from auth.auth import create_access_token, TOKEN_LIFETIME_MINUTES
from decorators import token_required

users_bp = Blueprint("users", __name__)

PHONE_PATTERN = re.compile(r"^\+?[0-9 ()-]{7,20}$")


def profile_response(user):
    return {
        "user_id": user["user_id"],
        "profile": {
            "personal_details": user["profile"]["personal_details"],
            "contact": user["profile"]["contact"]
        },
        "account": {
            "role": user["account"]["role"],
            "registered": user["account"]["authentication"]["registered"]
        }
    }


# Get the authenticated customer's profile
@users_bp.route("/api/v1.0/users/me", methods=["GET"])
@token_required
def get_my_profile():
    return jsonify(profile_response(g.current_user)), 200


# Update the authenticated user's name and phone number.
# Email is the login identifier, so it is not changed here.
@users_bp.route("/api/v1.0/users/me", methods=["PUT"])
@token_required
def update_my_profile():

    data = helpers.get_request_data(request)

    if data is None:
        return jsonify({"message": "Valid JSON or form data is required"}), 400

    updates = {}

    for field in ["first_name", "last_name"]:
        if field in data:
            value = data.get(field)

            if not isinstance(value, str) or not 1 <= len(value.strip()) <= 100:
                return jsonify({
                    "message": f"{field.replace('_', ' ').capitalize()} must be 1-100 characters"
                }), 400

            updates[f"profile.personal_details.{field}"] = value.strip()

    if "phone" in data:
        phone = data.get("phone")

        if phone in (None, ""):
            updates["profile.contact.phone"] = None
        elif isinstance(phone, str) and PHONE_PATTERN.fullmatch(phone.strip()):
            updates["profile.contact.phone"] = phone.strip()
        else:
            return jsonify({"message": "Please enter a valid phone number"}), 400

    if not updates:
        return jsonify({"message": "Nothing to update"}), 400

    try:
        extensions.db.User.update_one(
            {"user_id": g.current_user["user_id"]},
            {"$set": updates}
        )
        user = extensions.db.User.find_one({"user_id": g.current_user["user_id"]})
    except PyMongoError:
        return jsonify({"message": "Database error while updating profile"}), 503

    return jsonify({
        "message": "Profile updated successfully",
        **profile_response(user)
    }), 200


# Change password while logged in.
# Increments password_version, which signs out every other session,
# and returns a fresh token so the current session continues.
@users_bp.route("/api/v1.0/users/me/password", methods=["PUT"])
@token_required
def change_my_password():

    data = helpers.get_request_data(request)

    if data is None:
        return jsonify({"message": "Valid JSON or form data is required"}), 400

    current_password = data.get("current_password")
    new_password = data.get("new_password")

    if not isinstance(current_password, str) or not isinstance(new_password, str):
        return jsonify({"message": "Current and new password are required"}), 400

    if len(new_password) < 8 or len(new_password.encode("utf-8")) > 72:
        return jsonify({"message": "Password must be between 8 and 72 bytes"}), 400

    # bcrypt 5 rejects inputs longer than 72 bytes; return a normal
    # validation error instead of raising an unhandled exception.
    if len(current_password.encode("utf-8")) > 72:
        return jsonify({"message": "Current password is incorrect"}), 403

    user = g.current_user
    stored_hash = user["account"]["authentication"].get("password_hash")

    if not stored_hash or not bcrypt.checkpw(
        current_password.encode("utf-8"), stored_hash.encode("utf-8")
    ):
        return jsonify({"message": "Current password is incorrect"}), 403

    if current_password == new_password:
        return jsonify({"message": "New password must be different"}), 400

    new_hash = bcrypt.hashpw(new_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")

    try:
        extensions.db.User.update_one(
            {"user_id": user["user_id"]},
            {
                "$set": {"account.authentication.password_hash": new_hash},
                "$inc": {"account.authentication.password_version": 1}
            }
        )
        updated_user = extensions.db.User.find_one({"user_id": user["user_id"]})
    except PyMongoError:
        return jsonify({"message": "Database error while changing password"}), 503

    return jsonify({
        "message": "Password changed. Other devices have been signed out.",
        "token": create_access_token(updated_user),
        "expires_in_minutes": TOKEN_LIFETIME_MINUTES
    }), 200
