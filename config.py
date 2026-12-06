
import os
from dotenv import load_dotenv

load_dotenv()


class Config:
    MONGO_URI = os.getenv("MONGO_URI", "mongodb://localhost:27017")
    MONGO_DB_NAME = os.getenv("MONGO_DB_NAME", "BookNest")
    SECRET_KEY = os.getenv("SECRET_KEY")

    # Origins allowed to call the API (comma-separated)
    CORS_ORIGINS = [
        origin.strip()
        for origin in os.getenv(
            "FRONTEND_URL", "http://localhost:4200"
        ).split(",")
        if origin.strip()
    ]

    DEBUG = os.getenv("FLASK_DEBUG", "false").lower() == "true"
