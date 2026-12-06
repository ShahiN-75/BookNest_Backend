from datetime import datetime, timedelta
from datetime import date
from calendar import monthrange

from flask import Blueprint, jsonify, request, g

import extensions
import helpers
from decorators import token_required, admin_required, can_manage_booking
from helpers import ValidationError


bookings_bp = Blueprint("bookings", __name__)

# Meal plan codes used in the dataset: self catering, bed & breakfast, half board
MEAL_CODES = {"SC", "BB", "HB"}

# Statuses an administrator may set on a booking
BOOKING_STATUSES = {"confirmed", "checked_in", "completed", "no_show", "cancelled"}


def reviewed_booking_ids():
    """Map booking_id -> review_id for every booking that has a review."""
    return {
        review["booking_id"]: review["review_id"]
        for review in extensions.db.Reviews.find(
            {}, {"_id": 0, "booking_id": 1, "review_id": 1}
        )
        if "booking_id" in review
    }


def parse_guest_details(data, capacity, existing=None):
    """Validate adults, children, meal plan and parking from a request.

    Values that are not supplied keep their existing value (for updates)
    or fall back to sensible defaults (for new bookings).
    """
    existing = existing or {}

    party = {
        item.get("type"): item.get("count", 0)
        for item in existing.get("guest_information", {}).get("party", [])
    }
    preferences = existing.get("booking_preferences", {})

    try:
        adults = int(data.get("adults", party.get("adult", 2 if capacity >= 2 else 1)))
        children = int(data.get("children", party.get("child", 0)))
    except (TypeError, ValueError):
        raise ValidationError("Adults and children must be whole numbers")

    if adults < 1:
        raise ValidationError("At least one adult is required")

    if children < 0:
        raise ValidationError("Children cannot be negative")

    if capacity and adults + children > capacity:
        raise ValidationError(f"This room sleeps a maximum of {capacity} guests")

    meal_code = str(data.get(
        "meal_code", preferences.get("meal", {}).get("code", "BB")
    )).upper()

    if meal_code not in MEAL_CODES:
        raise ValidationError("Meal plan must be SC, BB or HB")

    parking = data.get(
        "parking",
        preferences.get("additional_services", {}).get("parking", {}).get("required", False)
    )

    if isinstance(parking, str):
        parking = parking.strip().lower() in {"true", "1", "yes"}

    if not isinstance(parking, bool):
        raise ValidationError("Parking must be true or false")

    special_requests = preferences.get("additional_services", {}).get(
        "special_requests", {}
    ).get("count", 0)

    return {
        "guest_information": {
            "party": [
                {"type": "adult", "count": adults},
                {"type": "child", "count": children},
                {"type": "baby", "count": party.get("baby", 0)}
            ]
        },
        "booking_preferences": {
            "meal": {"code": meal_code},
            "additional_services": {
                "parking": {"required": parking},
                "special_requests": {"count": special_requests}
            }
        }
    }


def push_booking_into_month(room_id, booking, booking_month):
    """Add a booking to the correct month bucket, creating it if needed."""
    result = extensions.db.Bookings.update_one(
        {"rooms.room_id": room_id},
        {"$push": {"rooms.$[room].months.$[month].bookings": booking}},
        array_filters=[
            {"room.room_id": room_id},
            {"month.month": booking_month}
        ]
    )

    if result.modified_count == 0:
        result = extensions.db.Bookings.update_one(
            {"rooms.room_id": room_id},
            {"$push": {"rooms.$.months": {
                "month": booking_month,
                "bookings": [booking]
            }}}
        )

    return result.modified_count == 1


# Get bookings belonging to the logged-in customer
# Optional ?status=upcoming|past|cancelled and ?page=&per_page=
@bookings_bp.route(
    "/api/v1.0/bookings/my",
    methods=["GET"]
)
@token_required
def get_my_bookings():

    current_user_id = g.current_user["user_id"]
    status_filter = request.args.get("status")

    if status_filter not in (None, "", "upcoming", "past", "cancelled"):
        return jsonify({
            "message": "status must be upcoming, past or cancelled"
        }), 400

    reviews = reviewed_booking_ids()
    today = date.today().isoformat()
    my_bookings = []

    for room_type, room, _, booking in helpers.iter_bookings(
        extensions.db, {"rooms.months.bookings.user_id": current_user_id}
    ):
        # Only return the current customer's bookings
        if booking.get("user_id") != current_user_id:
            continue

        booking_data = helpers.flatten_booking(room_type, room, booking)
        booking_data["review_id"] = reviews.get(booking["booking_id"])

        status = booking["reservation"]["status"]
        check_out = booking["reservation"]["stay"]["check_out"]

        if status_filter == "cancelled" and status != "cancelled":
            continue

        if status_filter == "upcoming" and (
            status in helpers.INACTIVE_BOOKING_STATUSES
            or status == "completed" or check_out < today
        ):
            continue

        if status_filter == "past" and (
            status == "cancelled"
            or (status != "completed" and check_out >= today)
        ):
            continue

        my_bookings.append(booking_data)

    # Show the most recent check-in dates first
    my_bookings.sort(
        key=lambda booking: booking["reservation"]["stay"]["check_in"],
        reverse=True
    )

    if helpers.wants_pagination(request.args):
        try:
            page, per_page = helpers.parse_pagination(request.args)
        except ValidationError as error:
            return jsonify({"message": str(error)}), 400

        return jsonify(helpers.paginate_list(my_bookings, page, per_page)), 200

    return jsonify(my_bookings), 200


# Get all bookings (administrator)
#
# Querystring parameters (all optional):
#   status      one or more statuses (repeat or comma-separate)
#   room_type   one or more room types
#   from / to   only stays checking in within this date range
#   q           booking ID, user ID or room number
#   sort        check_in_desc (default) | check_in_asc | total_desc
#   page / per_page   pagination (default 1 / 10)
#
# Always returns {"items": [...], "page", "per_page", "total", "pages"}.
@bookings_bp.route("/api/v1.0/bookings", methods=["GET"])
@admin_required
def get_all_bookings():

    args = request.args

    try:
        statuses = {s.lower() for s in helpers.get_multi_value(args, "status")}
        room_types = {t.lower() for t in helpers.get_multi_value(args, "room_type")}
        page, per_page = helpers.parse_pagination(args)

        date_from = helpers.parse_date(args["from"], "from") if args.get("from") else None
        date_to = helpers.parse_date(args["to"], "to") if args.get("to") else None

        if date_from and date_to and date_from > date_to:
            raise ValidationError("'from' must be on or before 'to'")

        sort = args.get("sort", "check_in_desc")

        if sort not in {"check_in_desc", "check_in_asc", "total_desc"}:
            raise ValidationError("Invalid sort option")

    except ValidationError as error:
        return jsonify({"message": str(error)}), 400

    keyword = (args.get("q") or "").strip().lower()
    bookings_list = []

    for room_type, room, _, booking in helpers.iter_bookings(extensions.db):

        status = booking["reservation"]["status"].lower()
        check_in = booking["reservation"]["stay"]["check_in"]

        if statuses and status not in statuses:
            continue

        if room_types and room_type.lower() not in room_types:
            continue

        if date_from and check_in < date_from.isoformat():
            continue

        if date_to and check_in > date_to.isoformat():
            continue

        if keyword:
            searchable = " ".join([
                str(booking["booking_id"]),
                str(booking["user_id"]),
                str(room["room_number"]),
                room_type
            ]).lower()

            if keyword not in searchable:
                continue

        bookings_list.append(helpers.flatten_booking(room_type, room, booking))

    if sort == "total_desc":
        bookings_list.sort(
            key=lambda b: b["payment_summary"]["pricing"]["total_price"],
            reverse=True
        )
    else:
        bookings_list.sort(
            key=lambda b: b["reservation"]["stay"]["check_in"],
            reverse=(sort == "check_in_desc")
        )

    # Compatibility: the original Angular admin page expects a plain list
    # from GET /bookings without query parameters. The upgraded Angular
    # page asks for ?page=&per_page= to receive a pagination envelope.
    if not args:
        return jsonify(bookings_list), 200

    return jsonify(helpers.paginate_list(bookings_list, page, per_page)), 200


# Get booking by ID
@bookings_bp.route("/api/v1.0/bookings/<int:booking_id>", methods=["GET"])
@token_required
def get_booking_by_id(booking_id):

    for room_type, room, _, booking in helpers.iter_bookings(
        extensions.db, {"rooms.months.bookings.booking_id": booking_id}
    ):
        if booking["booking_id"] != booking_id:
            continue

        # Check booking ownership
        if not can_manage_booking(booking):
            return jsonify({
                "message": "You are not allowed to access this booking"
            }), 403

        booking_data = helpers.flatten_booking(room_type, room, booking)
        booking_data["review_id"] = reviewed_booking_ids().get(booking_id)

        return jsonify(booking_data), 200

    return jsonify({"message": "Booking not found"}), 404


# Create a new booking
#
# Body: room_id, check_in, check_out and optionally adults, children,
# meal_code (SC/BB/HB) and parking (true/false).
# The server generates the booking ID, takes the customer from the
# access token and reads the nightly price from the room record, so the
# browser cannot choose its own price.
@bookings_bp.route("/api/v1.0/bookings", methods=["POST"])
@token_required
def add_booking():

    data = helpers.get_request_data(request)

    if data is None:
        return jsonify({
            "message": "Valid JSON or form data is required"
        }), 400

    for field in ["room_id", "check_in", "check_out"]:
        if field not in data:
            return jsonify({"message": f"{field} is required"}), 400

    current_user = g.current_user
    is_admin = current_user["account"]["role"] == "admin"

    try:
        room_id = int(data["room_id"])

        # Administrators may book on behalf of a customer
        user_id = int(data.get("user_id", current_user["user_id"])) if is_admin \
            else current_user["user_id"]

        check_in, check_out = helpers.parse_stay_dates(
            data["check_in"], data["check_out"]
        )

    except ValidationError as error:
        return jsonify({"message": str(error)}), 400
    except (ValueError, TypeError, OverflowError):
        return jsonify({"message": "Invalid booking data"}), 400

    if room_id <= 0 or user_id <= 0:
        return jsonify({"message": "IDs must be positive integers"}), 400

    # Customers can only create bookings for themselves
    if not is_admin and "user_id" in data:
        try:
            if int(data["user_id"]) != current_user["user_id"]:
                return jsonify({
                    "message": "You cannot create a booking for another user"
                }), 403
        except (TypeError, ValueError):
            return jsonify({"message": "Invalid booking data"}), 400

    room = helpers.find_room(extensions.db, room_id)

    if room is None:
        return jsonify({"message": "Room not found"}), 404

    if helpers.room_status(room) != "available":
        return jsonify({
            "message": "This room is closed for maintenance"
        }), 409

    price_per_night = helpers.room_price(room)

    if price_per_night is None or price_per_night <= 0:
        return jsonify({"message": "Room price is unavailable"}), 409

    try:
        guest_details = parse_guest_details(data, helpers.room_capacity(room))
    except ValidationError as error:
        return jsonify({"message": str(error)}), 400

    if extensions.db.Bookings.find_one({"rooms.room_id": room_id}) is None:
        return jsonify({
            "message": "Room not found in bookings collection"
        }), 404

    if helpers.find_conflicting_bookings(extensions.db, room_id, check_in, check_out):
        return jsonify({
            "message": "Room is already booked for these dates"
        }), 409

    total_nights = (check_out - check_in).days
    total_price = round(total_nights * price_per_night, 2)

    # Create the booking using our existing dataset structure
    new_booking = {
        "booking_id": helpers.next_booking_id(extensions.db),
        "user_id": user_id,

        "reservation": {
            "status": "confirmed",
            "stay": {
                "check_in": check_in.isoformat(),
                "check_out": check_out.isoformat(),
                "total_nights": total_nights
            }
        },

        **guest_details,

        "payment_summary": {
            "pricing": {
                "price_per_night": price_per_night,
                "total_nights": total_nights,
                "total_price": total_price
            },
            "nightly_rates": helpers.build_nightly_rates(
                check_in, total_nights, price_per_night
            )
        }
    }

    # Month is based on the check-in date
    if not push_booking_into_month(room_id, new_booking, check_in.strftime("%Y-%m")):
        return jsonify({
            "message": "Booking could not be saved"
        }), 500

    response_booking = helpers.flatten_booking(
        room["room_type"],
        {"room_id": room_id, "room_number": room["room_number"]},
        new_booking
    )

    return jsonify({
        "message": "Booking created successfully",
        "booking": response_booking
    }), 201


# Update booking by ID
#
# Body: check_in, check_out and optionally adults, children, meal_code,
# parking. The booking keeps the nightly rate it was originally sold at.
@bookings_bp.route("/api/v1.0/bookings/<int:booking_id>", methods=["PUT"])
@token_required
def update_booking(booking_id):

    data = helpers.get_request_data(request)

    if data is None:
        return jsonify({
            "message": "Valid JSON or form data is required"
        }), 400

    for field in ["check_in", "check_out"]:
        if field not in data:
            return jsonify({"message": f"{field} is required"}), 400

    try:
        check_in, check_out = helpers.parse_stay_dates(
            data["check_in"], data["check_out"]
        )
    except ValidationError as error:
        return jsonify({"message": str(error)}), 400

    booking_group = extensions.db.Bookings.find_one({
        "rooms.months.bookings.booking_id": booking_id
    })

    if not booking_group:
        return jsonify({"message": "Booking not found"}), 404

    for room in booking_group["rooms"]:
        for month in room["months"]:
            for booking in month["bookings"]:

                if booking["booking_id"] != booking_id:
                    continue

                # Check booking ownership
                if not can_manage_booking(booking):
                    return jsonify({
                        "message": "You are not allowed to update this booking"
                    }), 403

                # Only confirmed bookings can be updated
                if booking["reservation"].get("status") != "confirmed":
                    return jsonify({
                        "message": "Only confirmed bookings can be updated"
                    }), 409

                room_record = helpers.find_room(extensions.db, room["room_id"]) or {}

                try:
                    guest_details = parse_guest_details(
                        data, helpers.room_capacity(room_record), existing=booking
                    )
                except ValidationError as error:
                    return jsonify({"message": str(error)}), 400

                if helpers.find_conflicting_bookings(
                    extensions.db, room["room_id"], check_in, check_out,
                    ignore_booking_id=booking_id
                ):
                    return jsonify({
                        "message": "Room is already booked for these dates"
                    }), 409

                # Keep the rate the booking was originally sold at
                price_per_night = booking["payment_summary"]["pricing"]["price_per_night"]
                total_nights = (check_out - check_in).days

                updated_booking = {
                    **booking,
                    **guest_details,
                    "reservation": {
                        **booking["reservation"],
                        "stay": {
                            "check_in": check_in.isoformat(),
                            "check_out": check_out.isoformat(),
                            "total_nights": total_nights
                        }
                    },
                    "payment_summary": {
                        **booking["payment_summary"],
                        "pricing": {
                            "price_per_night": price_per_night,
                            "total_nights": total_nights,
                            "total_price": round(total_nights * price_per_night, 2)
                        },
                        "nightly_rates": helpers.build_nightly_rates(
                            check_in, total_nights, price_per_night
                        )
                    }
                }

                new_month = check_in.strftime("%Y-%m")

                if new_month == month["month"]:
                    result = extensions.db.Bookings.update_one(
                        {"_id": booking_group["_id"]},
                        {"$set": {
                            "rooms.$[r].months.$[m].bookings.$[b]": updated_booking
                        }},
                        array_filters=[
                            {"r.room_id": room["room_id"]},
                            {"m.month": month["month"]},
                            {"b.booking_id": booking_id}
                        ]
                    )
                    if result.matched_count != 1:
                        return jsonify({"message": "Booking update failed"}), 500
                else:
                    # First save the updated booking in its new month.
                    # Only remove the original after the new copy is saved:
                    # this avoids losing a booking if the new month cannot
                    # be updated. The existing nested schema is preserved.
                    if not push_booking_into_month(room["room_id"], updated_booking, new_month):
                        return jsonify({"message": "Booking could not be saved"}), 500

                    result = extensions.db.Bookings.update_one(
                        {"_id": booking_group["_id"]},
                        {"$pull": {
                            "rooms.$[r].months.$[m].bookings": {"booking_id": booking_id}
                        }},
                        array_filters=[
                            {"r.room_id": room["room_id"]},
                            {"m.month": month["month"]}
                        ]
                    )
                    if result.modified_count != 1:
                        # Best-effort rollback of the copy we just added.
                        extensions.db.Bookings.update_one(
                            {"_id": booking_group["_id"]},
                            {"$pull": {
                                "rooms.$[r].months.$[m].bookings": {"booking_id": booking_id}
                            }},
                            array_filters=[
                                {"r.room_id": room["room_id"]},
                                {"m.month": new_month}
                            ]
                        )
                        return jsonify({"message": "Booking update failed"}), 500

                return jsonify({
                    "message": "Booking updated successfully",
                    "booking": helpers.flatten_booking(
                        booking_group["room_type"], room, updated_booking
                    )
                }), 200

    return jsonify({"message": "Booking not found"}), 404


# Change a booking's status (administrator), e.g. check a guest in,
# mark a stay as completed or record a no-show.
@bookings_bp.route("/api/v1.0/bookings/<int:booking_id>/status", methods=["PATCH"])
@admin_required
def update_booking_status(booking_id):

    data = helpers.get_request_data(request) or {}
    new_status = data.get("status")

    if new_status not in BOOKING_STATUSES:
        return jsonify({
            "message": "Status must be one of: " + ", ".join(sorted(BOOKING_STATUSES))
        }), 400

    booking_group = extensions.db.Bookings.find_one({
        "rooms.months.bookings.booking_id": booking_id
    })

    if not booking_group:
        return jsonify({"message": "Booking not found"}), 404

    for room in booking_group["rooms"]:
        for month in room["months"]:
            for booking in month["bookings"]:

                if booking["booking_id"] != booking_id:
                    continue

                # Re-activating a booking must not double-book the room
                if new_status in {"confirmed", "checked_in"} and not helpers.booking_is_active(booking):
                    stay = booking["reservation"]["stay"]

                    if helpers.find_conflicting_bookings(
                        extensions.db, room["room_id"],
                        helpers.parse_date(stay["check_in"], "check_in"),
                        helpers.parse_date(stay["check_out"], "check_out"),
                        ignore_booking_id=booking_id
                    ):
                        return jsonify({
                            "message": "The room has since been booked for these dates"
                        }), 409

                extensions.db.Bookings.update_one(
                    {"_id": booking_group["_id"]},
                    {"$set": {
                        "rooms.$[r].months.$[m].bookings.$[b].reservation.status": new_status
                    }},
                    array_filters=[
                        {"r.room_id": room["room_id"]},
                        {"m.month": month["month"]},
                        {"b.booking_id": booking_id}
                    ]
                )

                return jsonify({
                    "message": "Booking status updated",
                    "booking_id": booking_id,
                    "status": new_status
                }), 200

    return jsonify({"message": "Booking not found"}), 404


# Cancel booking by ID
@bookings_bp.route("/api/v1.0/bookings/<int:booking_id>/cancel", methods=["PATCH"])
@token_required
def cancel_booking(booking_id):

    # Find the booking in MongoDB
    booking_group = extensions.db.Bookings.find_one({
        "rooms.months.bookings.booking_id": booking_id
    })

    if not booking_group:
        return jsonify({"message": "Booking not found"}), 404

    # Find the specific booking inside the nested arrays
    for room in booking_group["rooms"]:
        for month in room["months"]:
            for booking in month["bookings"]:

                if booking["booking_id"] == booking_id:
                    # Only the booking owner or admin can cancel it
                    if not can_manage_booking(booking):
                        return jsonify({
                            "message": "You are not allowed to cancel this booking"
                        }), 403

                    # Check if already cancelled
                    if booking["reservation"]["status"] == "cancelled":
                        return jsonify({
                            "message": "Booking is already cancelled"
                        }), 409

                    # Completed stays and no-shows are part of the history
                    if booking["reservation"]["status"] != "confirmed":
                        return jsonify({
                            "message": "Only upcoming confirmed bookings can be cancelled"
                        }), 409

                    # Update only the booking status
                    result = extensions.db.Bookings.update_one(
                        {"_id": booking_group["_id"]},
                        {
                            "$set": {
                                "rooms.$[r].months.$[m].bookings.$[b].reservation.status": "cancelled"
                            }
                        },
                        array_filters=[
                            {"r.room_id": room["room_id"]},
                            {"m.month": month["month"]},
                            {"b.booking_id": booking_id}
                        ]
                    )

                    if result.modified_count == 0:
                        return jsonify({
                            "message": "Booking cancellation failed"
                        }), 500

                    return jsonify({
                        "message": "Booking cancelled successfully",
                        "booking_id": booking_id,
                        "status": "cancelled"
                    }), 200

    return jsonify({"message": "Booking not found"}), 404



# Delete booking by ID
@bookings_bp.route("/api/v1.0/bookings/<int:booking_id>", methods=["DELETE"])
@token_required
def delete_booking(booking_id):

    # Find the booking in the collection
    booking_group = extensions.db.Bookings.find_one({
        "rooms.months.bookings.booking_id": booking_id
    })

    if not booking_group:
        return jsonify({"message": "Booking not found"}), 404

    # Locate the correct room and month
    for room in booking_group["rooms"]:
        for month in room["months"]:
            for booking in month["bookings"]:

                if booking["booking_id"] == booking_id:

                    # Only the booking owner or admin can delete it
                    if not can_manage_booking(booking):
                        return jsonify({
                            "message": "You are not allowed to delete this booking"
                        }), 403

                    # Keep stay history intact: only cancelled bookings
                    # can be removed from the records
                    if booking["reservation"]["status"] != "cancelled":
                        return jsonify({
                            "message": "Only cancelled bookings can be deleted. Cancel it first."
                        }), 409

                    # Remove only the matching booking
                    result = extensions.db.Bookings.update_one(
                        {"_id": booking_group["_id"]},
                        {
                            "$pull": {
                                "rooms.$[r].months.$[m].bookings": {
                                    "booking_id": booking_id
                                }
                            }
                        },
                        array_filters=[
                            {"r.room_id": room["room_id"]},
                            {"m.month": month["month"]}
                        ]
                    )

                    if result.modified_count == 0:
                        return jsonify({
                            "message": "Booking could not be deleted"
                        }), 409

                    return jsonify({
                        "message": "Booking deleted successfully",
                        "booking_id": booking_id
                    }), 200

    return jsonify({"message": "Booking not found"}), 404



# Calculate booking statistics
@bookings_bp.route("/api/v1.0/bookings/statistics", methods=["GET"])
@admin_required
def get_booking_statistics():

    total_bookings = 0
    confirmed_bookings = 0
    cancelled_bookings = 0
    total_booking_value = 0

    # Retrieve all booking groups from MongoDB
    booking_groups = extensions.db.Bookings.find({}, {"_id": 0})

    # Navigate the nested booking structure
    for group in booking_groups:
        for room in group.get("rooms", []):
            for month in room.get("months", []):
                for booking in month.get("bookings", []):

                    total_bookings += 1

                    status = booking["reservation"]["status"]

                    if status == "confirmed":
                        confirmed_bookings += 1

                    if status == "cancelled":
                        cancelled_bookings += 1

                    # Calculate value of active bookings
                    if status not in helpers.INACTIVE_BOOKING_STATUSES:
                        total_price = booking["payment_summary"]["pricing"]["total_price"]
                        total_booking_value += float(total_price)

    # Calculate cancellation percentage
    if total_bookings > 0:
        cancellation_rate = round(
            (cancelled_bookings / total_bookings) * 100, 2
        )
    else:
        cancellation_rate = 0

    return jsonify({
        "total_bookings": total_bookings,
        "confirmed_bookings": confirmed_bookings,
        "cancelled_bookings": cancelled_bookings,
        "cancellation_rate": cancellation_rate,
        "total_booking_value": round(total_booking_value, 2)
    }), 200


# Calculate monthly room occupancy
@bookings_bp.route("/api/v1.0/bookings/occupancy", methods=["GET"])
@admin_required
def get_room_occupancy():

    month = request.args.get("month")

    if not month:
        return jsonify({
            "message": "Month is required. Use YYYY-MM format"
        }), 400

    try:
        selected_month = datetime.strptime(month, "%Y-%m")

        year = selected_month.year
        month_number = selected_month.month

        days_in_month = monthrange(year, month_number)[1]

        month_start = date(year, month_number, 1)
        month_end = month_start + timedelta(days=days_in_month)

    except (ValueError, OverflowError):
        return jsonify({
            "message": "Invalid month format. Use YYYY-MM"
        }), 400

    # Count rooms from the rooms collection
    room_ids = set()

    for group in extensions.db.rooms.find({}, {"_id": 0}):
        room_category = group.get("room_category", {})

        for room in room_category.get("rooms", []):
            if "room_id" in room:
                room_ids.add(room["room_id"])

    total_rooms = len(room_ids)

    if total_rooms == 0:
        return jsonify({
            "message": "No rooms found"
        }), 404

    available_room_nights = total_rooms * days_in_month

    # Store unique occupied dates for each room
    occupied_nights = set()

    booking_groups = extensions.db.Bookings.find({}, {"_id": 0})

    for group in booking_groups:
        for room in group.get("rooms", []):

            room_id = room.get("room_id")

            if room_id not in room_ids:
                continue

            for booking_month in room.get("months", []):
                for booking in booking_month.get("bookings", []):

                    status = booking["reservation"]["status"]

                    if status in helpers.INACTIVE_BOOKING_STATUSES:
                        continue

                    stay = booking["reservation"]["stay"]

                    check_in = datetime.strptime(
                        stay["check_in"], "%Y-%m-%d"
                    ).date()

                    check_out = datetime.strptime(
                        stay["check_out"], "%Y-%m-%d"
                    ).date()

                    # Count only nights inside the selected month
                    start = max(check_in, month_start)
                    end = min(check_out, month_end)

                    current_date = start

                    while current_date < end:
                        occupied_nights.add((room_id, current_date))
                        current_date += timedelta(days=1)

    total_occupied_nights = len(occupied_nights)

    occupancy_rate = round(
        (total_occupied_nights / available_room_nights) * 100,
        2
    )

    return jsonify({
        "month": month,
        "total_rooms": total_rooms,
        "days_in_month": days_in_month,
        "available_room_nights": available_room_nights,
        "occupied_room_nights": total_occupied_nights,
        "occupancy_rate": occupancy_rate
    }), 200


# Calculate average length of stay
@bookings_bp.route("/api/v1.0/bookings/average-stay", methods=["GET"])
@admin_required
def get_average_length_of_stay():

    total_bookings = 0
    total_nights = 0

    # Retrieve booking documents from MongoDB
    booking_groups = extensions.db.Bookings.find({}, {"_id": 0})

    # Navigate the nested booking structure
    for group in booking_groups:
        for room in group.get("rooms", []):
            for month in room.get("months", []):
                for booking in month.get("bookings", []):

                    status = booking["reservation"]["status"]

                    # Exclude cancelled and no-show bookings
                    if status in helpers.INACTIVE_BOOKING_STATUSES:
                        continue

                    nights = booking["reservation"]["stay"]["total_nights"]

                    total_bookings += 1
                    total_nights += nights

    # Calculate average length of stay
    if total_bookings > 0:
        average_stay = round(total_nights / total_bookings, 2)
    else:
        average_stay = 0

    return jsonify({
        "total_active_bookings": total_bookings,
        "total_booked_nights": total_nights,
        "average_length_of_stay": average_stay
    }), 200


# Calculate monthly booking revenue
@bookings_bp.route("/api/v1.0/bookings/monthly-revenue", methods=["GET"])
@admin_required
def get_monthly_booking_revenue():

    month = request.args.get("month")

    if not month:
        return jsonify({
            "message": "Month is required. Use YYYY-MM format"
        }), 400

    # Validate the selected month
    try:
        selected_month = datetime.strptime(month, "%Y-%m")

        if selected_month.strftime("%Y-%m") != month:
            raise ValueError

        year = selected_month.year
        month_number = selected_month.month

        days_in_month = monthrange(year, month_number)[1]

        month_start = date(year, month_number, 1)
        month_end = month_start + timedelta(days=days_in_month)

    except (ValueError, OverflowError):
        return jsonify({
            "message": "Invalid month format. Use YYYY-MM"
        }), 400

    total_revenue = 0
    total_bookings = 0
    total_booked_nights = 0

    # Retrieve booking documents
    booking_groups = extensions.db.Bookings.find({}, {"_id": 0})

    for group in booking_groups:
        for room in group.get("rooms", []):
            for booking_month in room.get("months", []):
                for booking in booking_month.get("bookings", []):

                    status = booking["reservation"]["status"]

                    # Exclude cancelled and no-show bookings
                    if status in helpers.INACTIVE_BOOKING_STATUSES:
                        continue

                    stay = booking["reservation"]["stay"]

                    check_in = datetime.strptime(
                        stay["check_in"], "%Y-%m-%d"
                    ).date()

                    check_out = datetime.strptime(
                        stay["check_out"], "%Y-%m-%d"
                    ).date()

                    # Find the nights inside the selected month
                    start = max(check_in, month_start)
                    end = min(check_out, month_end)

                    if start >= end:
                        continue

                    total_bookings += 1

                    nightly_rates = booking.get(
                        "payment_summary", {}
                    ).get("nightly_rates", [])

                    rate_by_date = {
                        rate["date"]: float(rate["rate"])
                        for rate in nightly_rates
                    }

                    default_rate = float(
                        booking["payment_summary"]["pricing"]["price_per_night"]
                    )

                    current_date = start

                    while current_date < end:

                        date_string = current_date.strftime("%Y-%m-%d")

                        nightly_price = rate_by_date.get(
                            date_string, default_rate
                        )

                        total_revenue += nightly_price
                        total_booked_nights += 1

                        current_date += timedelta(days=1)

    return jsonify({
        "month": month,
        "total_bookings": total_bookings,
        "total_booked_nights": total_booked_nights,
        "total_booking_revenue": round(total_revenue, 2),
        "currency": "GBP"
    }), 200

