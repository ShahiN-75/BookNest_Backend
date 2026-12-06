# BookNest — Flask REST API

BookNest is a hotel room and booking management application developed for the COM661 Full Stack Strategies and Development coursework. This repository contains the backend API. It provides the data and business rules used by the separate Angular frontend, including room searches, reservations, customer accounts, reviews and administration.

The API is built with Flask and uses MongoDB to store hotel and customer information.

## Technology

- **Python and Flask** — API routes and request handling
- **MongoDB and PyMongo** — document storage and database operations
- **JWT (PyJWT)** — authenticated requests and protected endpoints
- **bcrypt** — password hashing
- **Flask-CORS** — communication with the Angular frontend
- **Google Identity Services** — optional Google account sign-in, verified by the backend
- **python-dotenv** — local configuration

## Features

### Rooms and availability

Visitors can browse rooms, view room details and search by room type, price, guest capacity, amenities and other available filters. The API can check whether a room is available for selected dates. Room management endpoints support adding, editing and deleting individual room records, subject to access and validation rules.

### Bookings

Signed-in customers can create bookings, view their own reservations, update eligible bookings and cancel stays. The backend checks booking dates, room capacity and conflicting reservations. Booking prices and account ownership are determined on the server rather than trusted from browser input.

### Accounts and authentication

The API supports registration, login, logout, password reset and profile management. Standard login uses HTTP Basic credentials to issue a JWT. Protected requests use the `x-access-token` header. Google sign-in is also supported when a valid Google OAuth web client is configured.

### Reviews and administration

Customers can manage reviews associated with their stays. Administrators have endpoints for managing rooms, bookings and review visibility, as well as viewing booking statistics, room utilisation and dashboard information.

## Project structure

```text
BookNest_Backend/
├── admin/                     # Admin dashboard and management routes
├── auth/                      # Registration, login, Google sign-in and password reset
├── bookings/                  # Booking operations and reporting
├── reviews/                   # Room reviews and review management
├── rooms/                     # Room listings, search and availability
├── users/                     # Customer profile and password management
├── BookNest_Four_Data_Collections_Json/  # JSON dataset files
├── app.py                     # Flask application and route registration
├── config.py                  # Environment-based application settings
├── decorators.py              # Authentication and authorisation checks
├── extensions.py              # MongoDB connection
├── helpers.py                 # Shared request and data-processing helpers
├── audit_room_links.py        # Local data-checking utility
├── repair_booking_room_links.py  # Local data-maintenance utility
├── requirements.txt           # Python dependencies
└── .gitignore                 # Files excluded from Git
```

Some utility files may vary between local copies of the project. Data-maintenance scripts are separate from normal API startup and should not be run without reviewing their effects and taking a database backup.

## Running the backend locally

These instructions are for Windows PowerShell. Python, MongoDB and Git should already be installed. The Angular frontend runs separately.

**1. Open the backend folder**

```powershell
cd "E:\Backend project\Full Stack CW1\BookNest_Backend"
```

**2. Create and activate a virtual environment** (skip creation if `.venv` already exists)

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
```

**3. Install dependencies**

```powershell
python -m pip install -r requirements.txt
```

The Google sign-in route additionally imports Google's token-verification library. If it is not already recorded in your `requirements.txt`, install it with:

```powershell
python -m pip install "google-auth[requests]"
```

For a reproducible setup, make sure `requirements.txt` includes the packages used by the running application.

**4. Configure `.env`**

Create a local `.env` file in the backend root if one does not exist. Replace the example values with your own settings:

```dotenv
MONGO_URI=mongodb://localhost:27017
MONGO_DB_NAME=BookNest
SECRET_KEY=replace_with_a_long_random_secret
FRONTEND_URL=http://localhost:4200
FLASK_DEBUG=false
GOOGLE_CLIENT_ID=your-web-client-id.apps.googleusercontent.com
```

`GOOGLE_CLIENT_ID` is needed only if Google sign-in is enabled. Use the same Google web client ID in the Angular configuration. Do not put real credentials in this README or commit `.env` to GitHub.

**5. Start the server**

```powershell
python app.py
```

The default local address is `http://127.0.0.1:5000`. Confirm that the API can reach MongoDB by visiting:

`http://127.0.0.1:5000/api/v1.0/health`

A healthy response contains `"status": "ok"` and `"database": "connected"`.

## API endpoints

All paths below are relative to:

`http://127.0.0.1:5000/api/v1.0`

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Check the API and database connection |
| GET | `/rooms` | List rooms |
| GET | `/room-types` | List available room categories |
| GET | `/rooms/search` | Search, filter and sort rooms |
| GET | `/rooms/<room_id>` | Get a single room |
| GET | `/rooms/<room_id>/availability` | Check room availability for selected dates |
| POST / PUT / DELETE | `/rooms`, `/rooms/<room_id>` | Manage individual rooms (admin) |
| POST | `/register` | Create a customer account |
| GET / POST | `/login` | Login endpoint; standard login uses HTTP Basic |
| POST | `/auth/google` | Sign in using a verified Google ID token |
| POST | `/logout` | Revoke the current session token |
| POST | `/forgot-password` | Request a password reset |
| POST | `/reset-password` | Complete a password reset |
| GET / PUT | `/users/me` | View or update the current user profile |
| PUT | `/users/me/password` | Change the current user's password |
| GET | `/bookings/my` | View the current customer's bookings |
| GET / POST | `/bookings` | List bookings (admin) or create a booking |
| GET / PUT / DELETE | `/bookings/<booking_id>` | View, update or delete an eligible booking |
| PATCH | `/bookings/<booking_id>/cancel` | Cancel an eligible booking |
| PATCH | `/bookings/<booking_id>/status` | Update booking status (admin) |
| GET / POST | `/rooms/<room_id>/reviews` | Read or add room reviews |
| GET | `/user/reviews` | View the current customer's reviews |
| PUT / DELETE | `/user/reviews/<review_id>` | Edit or delete one of the user's reviews |
| GET | `/admin/dashboard` | Admin dashboard data |
| GET | `/admin/reviews` | Admin review list and filters |
| PATCH / DELETE | `/admin/reviews/<review_id>/status`, `/admin/reviews/<review_id>` | Moderate or remove reviews |
| GET | `/rooms/utilisation` | Room utilisation information |
| GET | `/bookings/statistics` | Booking statistics |
| GET | `/bookings/occupancy` | Booking occupancy report |
| GET | `/bookings/average-stay` | Average length-of-stay report |
| GET | `/bookings/monthly-revenue` | Monthly booking revenue report |

Many routes accept query parameters or JSON request bodies. The Angular frontend and Postman can be used to exercise these endpoints. Protected operations require a valid session token, and some routes are restricted to administrators.

### Authentication example

After a successful login, include the returned token in protected API requests:

```http
GET /api/v1.0/users/me HTTP/1.1
Host: 127.0.0.1:5000
x-access-token: YOUR_JWT_TOKEN
```

Do not paste live JWTs, passwords or connection strings into documentation or public issue reports.

## MongoDB data

BookNest uses four existing MongoDB collections:

| Collection | Stored information |
|---|---|
| `rooms` | Room details, occupancy, amenities, pricing and availability |
| `Bookings` | Booking details, dates, guest information and prices |
| `User` | Customer profiles and account authentication details |
| `Reviews` | Customer ratings, comments and moderation information |

The backend works with nested JSON-style documents. The current application keeps this database structure and performs normal record-level operations through its API. **Do not reseed, drop or replace the existing database when setting up the frontend or testing a feature.** Take a database backup before running scripts that change data.

## Basic checks

With Flask and MongoDB running:

1. Open `/api/v1.0/health` and confirm that the database is connected.
2. Open `/api/v1.0/rooms` and check that room data is returned.
3. Use Postman or the Angular frontend to test customer login and protected account endpoints.
4. Test bookings, availability and reviews using appropriate test records.
5. Verify that unauthorised users cannot access admin-only functions.

These are manual verification steps; they are not a claim that a complete automated test suite has passed.

## Security and configuration

- Keep `.env`, virtual environments, cache files and local backups out of Git.
- Use hashed passwords and validated JWTs for protected operations.
- Use a strong `SECRET_KEY` and restrict allowed frontend origins through `FRONTEND_URL`.
- Validate permissions and ownership on the server, not just in Angular.
- Disable Flask debug mode outside local development.

## Frontend

The Angular frontend is maintained in a separate repository named `BookNest_Frontend`. By default, it is served at `http://localhost:4200` and communicates with the Flask API at `http://127.0.0.1:5000/api/v1.0`.
