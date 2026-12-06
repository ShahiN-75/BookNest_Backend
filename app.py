from flask import Flask, jsonify
from pymongo.errors import PyMongoError
from flask_cors import CORS

from config import Config
from extensions import init_db

from rooms.rooms import rooms_bp
from bookings.bookings import bookings_bp
from admin.admin import admin_bp
from users.users import users_bp
from auth.auth import auth_bp
from reviews.reviews import reviews_bp
from auth.password_reset import password_reset_bp
from auth.google_auth import google_auth_bp



# Create the Flask application
app = Flask(__name__)

# Load application configuration
app.config.from_object(Config)

# Allow the Angular frontend to access the API.
# FRONTEND_URL may hold several comma-separated origins.
CORS(app, resources={
    r"/api/.*": {"origins": app.config["CORS_ORIGINS"]}
})

# Register application Blueprints
app.register_blueprint(rooms_bp)
app.register_blueprint(bookings_bp)
app.register_blueprint(admin_bp)
app.register_blueprint(users_bp)
app.register_blueprint(auth_bp)
app.register_blueprint(password_reset_bp)
app.register_blueprint(google_auth_bp)
app.register_blueprint(reviews_bp)


# Initialise the shared MongoDB connection
db = init_db(app)


# Welcome endpoint
@app.route("/", methods=["GET"])
def home():
    return jsonify({
        "message": "Welcome to BookNest API",
        "status": "running"
    }), 200


# Database health-check endpoint
@app.route("/api/v1.0/health", methods=["GET"])
def health_check():
    try:
        db.command("ping")

        return jsonify({
            "status": "ok",
            "database": "connected",
            "collections": db.list_collection_names()
        }), 200

    except PyMongoError:
        return jsonify({
            "status": "error",
            "database": "unavailable"
        }), 503


# Return JSON (not HTML) for common errors so the Angular app can
# always read error.error.message
@app.errorhandler(404)
def not_found(error):
    return jsonify({"message": "Resource not found"}), 404


@app.errorhandler(405)
def method_not_allowed(error):
    return jsonify({"message": "Method not allowed"}), 405


@app.errorhandler(500)
def server_error(error):
    return jsonify({"message": "Unexpected server error"}), 500


# Start Flask server
if __name__ == "__main__":
    app.run(debug=app.config["DEBUG"])