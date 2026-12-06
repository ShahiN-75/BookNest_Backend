import math
import json
from datetime import date

from flask import Blueprint, jsonify, request
import extensions
import helpers
from decorators import admin_required
from helpers import ValidationError


# Blueprint for room management endpoints
rooms_bp = Blueprint("rooms", __name__)

# Statuses an administrator can give a room
ROOM_STATUSES = {"available", "maintenance", "out_of_service"}

# Supported ?sort= values for the room search
SORT_OPTIONS = {
    "room_number": (lambda room: int(room["room_number"]) if str(room["room_number"]).isdigit() else 0, False),
    "price_asc": (lambda room: room.get("price_per_night") or 0, False),
    "price_desc": (lambda room: room.get("price_per_night") or 0, True),
    "capacity_desc": (lambda room: helpers.room_capacity(room), True),
    "rating_desc": (lambda room: (room.get("average_rating") or 0, room.get("review_count", 0)), True)
}


def decorate_room(room_type, room, ratings):
    """Flatten a room and add the derived fields the frontend displays."""
    room_data = room.copy()
    room_data["room_type"] = room_type
    room_data["price_per_night"] = helpers.room_price(room)
    room_data["amenities"] = helpers.room_amenities(room)

    rating = ratings.get(room["room_id"], {})
    room_data["average_rating"] = rating.get("average_rating")
    room_data["review_count"] = rating.get("review_count", 0)

    return room_data


# GET all rooms
# Optional ?page=&per_page= returns a paginated envelope instead of a list
@rooms_bp.route("/api/v1.0/rooms", methods=["GET"])
def show_all_rooms():

    ratings = helpers.rating_summary(extensions.db)

    all_rooms = [
        decorate_room(room_type, room, ratings)
        for room_type, room in helpers.iter_rooms(extensions.db)
    ]

    if helpers.wants_pagination(request.args):
        try:
            page, per_page = helpers.parse_pagination(request.args)
        except ValidationError as error:
            return jsonify({"message": str(error)}), 400

        return jsonify(helpers.paginate_list(all_rooms, page, per_page)), 200

    return jsonify(all_rooms), 200


# GET the list of room types with price range, capacity and amenities.
# Used by the frontend to build search filters from real data.
@rooms_bp.route("/api/v1.0/room-types", methods=["GET"])
def show_room_types():

    summary = {}
    all_amenities = set()

    for room_type, room in helpers.iter_rooms(extensions.db):
        price = helpers.room_price(room)
        amenities = helpers.room_amenities(room)
        all_amenities.update(amenities)

        entry = summary.setdefault(room_type, {
            "room_type": room_type,
            "room_count": 0,
            "min_price": None,
            "max_price": None,
            "max_guests": 0,
            "amenities": set()
        })

        entry["room_count"] += 1
        entry["max_guests"] = max(entry["max_guests"], helpers.room_capacity(room))
        entry["amenities"].update(amenities)

        if price is not None:
            entry["min_price"] = price if entry["min_price"] is None else min(entry["min_price"], price)
            entry["max_price"] = price if entry["max_price"] is None else max(entry["max_price"], price)

    room_types = []

    for entry in sorted(summary.values(), key=lambda e: (e["min_price"] or 0)):
        entry["amenities"] = sorted(entry["amenities"])
        room_types.append(entry)

    return jsonify({
        "room_types": room_types,
        "amenities": sorted(all_amenities)
    }), 200


# GET one room by ID
@rooms_bp.route("/api/v1.0/rooms/<int:room_id>", methods=["GET"])
def show_one_room(room_id):

    group = extensions.db.rooms.find_one(
        {"room_category.rooms.room_id": room_id},
        {"_id": 0}
    )

    if group is not None:
        for room in group["room_category"]["rooms"]:
            if room["room_id"] == room_id:
                ratings = helpers.rating_summary(extensions.db)
                return jsonify(decorate_room(group["room_type"], room, ratings)), 200

    return jsonify({
        "message": "Room not found"
    }), 404


# GET availability of one room.
# ?check_in=YYYY-MM-DD&check_out=YYYY-MM-DD checks a specific stay and
# returns the price; without dates it only lists upcoming booked ranges.
@rooms_bp.route("/api/v1.0/rooms/<int:room_id>/availability", methods=["GET"])
def room_availability(room_id):

    room = helpers.find_room(extensions.db, room_id)

    if room is None:
        return jsonify({"message": "Room not found"}), 404

    today = date.today()
    booked_ranges = []

    for _, booked_room, _, booking in helpers.iter_bookings(
        extensions.db, {"rooms.room_id": room_id}
    ):
        if booked_room["room_id"] != room_id or not helpers.booking_is_active(booking):
            continue

        stay = booking["reservation"]["stay"]

        if helpers.parse_date(stay["check_out"], "check_out") > today:
            booked_ranges.append({
                "check_in": stay["check_in"],
                "check_out": stay["check_out"]
            })

    booked_ranges.sort(key=lambda stay: stay["check_in"])

    response = {
        "room_id": room_id,
        "room_status": helpers.room_status(room),
        "price_per_night": helpers.room_price(room),
        "maximum_guests": helpers.room_capacity(room),
        "booked_ranges": booked_ranges
    }

    check_in_value = request.args.get("check_in")
    check_out_value = request.args.get("check_out")

    if check_in_value is None and check_out_value is None:
        return jsonify(response), 200

    ignore_id = request.args.get("ignore_booking_id", type=int)

    try:
        check_in, check_out = helpers.parse_stay_dates(
            check_in_value, check_out_value
        )
    except ValidationError as error:
        return jsonify({"message": str(error)}), 400

    conflicts = helpers.find_conflicting_bookings(
        extensions.db, room_id, check_in, check_out,
        ignore_booking_id=ignore_id
    )

    nights = (check_out - check_in).days
    price = response["price_per_night"] or 0

    if helpers.room_status(room) != "available":
        available, reason = False, "This room is closed for maintenance"
    elif conflicts:
        available, reason = False, "This room is already booked for some of these dates"
    else:
        available, reason = True, None

    response.update({
        "check_in": check_in_value,
        "check_out": check_out_value,
        "available": available,
        "reason": reason,
        "total_nights": nights,
        "total_price": round(nights * price, 2)
    })

    return jsonify(response), 200



# POST - Add a new room
@rooms_bp.route("/api/v1.0/rooms", methods=["POST"])
@admin_required
def add_room():

    data = request.get_json(silent=True)

    if data is None and not request.is_json:
        data = request.form.to_dict()

        if "room" in data:
            try:
                data["room"] = json.loads(data["room"])
            except (json.JSONDecodeError, TypeError):
                return jsonify({
                    "message": "Room details must contain valid JSON"
                }), 400

    if not isinstance(data, dict):
        return jsonify({
            "message": "A valid JSON object or form data is required"
        }), 400

    room_type = data.get("room_type")
    new_room = data.get("room")

    if not isinstance(room_type, str) or not isinstance(new_room, dict):
        return jsonify({
            "message": "Room type and room details are required"
        }), 400

    room_id = new_room.get("room_id")

    if type(room_id) is not int or room_id <= 0:
        return jsonify({
            "message": "Room ID must be a positive integer"
        }), 400

    room_number = new_room.get("room_number")

    if not isinstance(room_number, (str, int)) or not str(room_number).strip():
        return jsonify({
            "message": "Room number is required"
        }), 400

    new_room["room_number"] = str(room_number).strip()

    if not 1 <= helpers.room_capacity(new_room) <= 10:
        return jsonify({
            "message": "Maximum guests must be between 1 and 10"
        }), 400

    price = helpers.room_price(new_room)

    if price is None or not math.isfinite(price) or price <= 0:
        return jsonify({
            "message": "A nightly price greater than zero is required"
        }), 400

    # New rooms start as available unless a valid status was supplied
    new_room.setdefault("room_management", {}).setdefault(
        "availability", {}
    ).setdefault("current_status", "available")

    if helpers.room_status(new_room) not in ROOM_STATUSES:
        return jsonify({
            "message": "Invalid room status"
        }), 400

    # Check if room ID already exists
    existing_room = extensions.db.rooms.find_one({
        "room_category.rooms.room_id": room_id
    })

    if existing_room is not None:
        return jsonify({
            "message": "Room ID already exists"
        }), 409

    # Check the room is not already present in booking data
    existing_booking_room = extensions.db.Bookings.find_one({
        "rooms.room_id": room_id
    })

    if existing_booking_room is not None:
        return jsonify({
            "message": "Room ID already exists in booking records"
        }), 409

    # Keep the original booking-category structure unchanged.
    # A new room may only be added to an existing category in both collections.
    booking_category = extensions.db.Bookings.find_one(
        {"room_type": room_type}, {"_id": 1}
    )
    if booking_category is None:
        return jsonify({
            "message": "Matching booking category is missing. Room was not added."
        }), 409

    # Add room inside the matching room group
    result = extensions.db.rooms.update_one(
        {"room_type": room_type},
        {
            "$push": {
                "room_category.rooms": new_room
            }
        }
    )

    if result.matched_count == 0:
        return jsonify({
            "message": "Room type not found"
        }), 404

    if result.modified_count == 0:
        return jsonify({
            "message": "Room could not be added"
        }), 500

    # Add a matching empty room container inside the existing Bookings category.
    # No new category documents are created.
    booking_result = extensions.db.Bookings.update_one(
        {"room_type": room_type},
        {
            "$push": {
                "rooms": {
                    "room_id": room_id,
                    "room_number": str(new_room["room_number"]),
                    "months": []
                }
            }
        }
    )

    if booking_result.modified_count != 1:
        # Undo the room addition if the matching booking container was not made.
        extensions.db.rooms.update_one(
            {"room_category.rooms.room_id": room_id},
            {"$pull": {"room_category.rooms": {"room_id": room_id}}}
        )
        return jsonify({
            "message": "Could not create the matching booking room container"
        }), 500

    return jsonify({
        "message": "Room added successfully",
        "room_id": room_id
    }), 201




# PUT - Update an existing room
# Accepts any of: base_price, current_status, description
@rooms_bp.route("/api/v1.0/rooms/<int:room_id>", methods=["PUT"])
@admin_required
def update_room(room_id):

    data = helpers.get_request_data(request)

    if data is None:
        return jsonify({
            "message": "Valid JSON or form data is required"
        }), 400

    updates = {}
    prefix = "room_category.rooms.$"

    if "base_price" in data:
        new_price = data.get("base_price")

        if isinstance(new_price, str):
            try:
                new_price = float(new_price)
            except ValueError:
                new_price = None

        if (
            type(new_price) not in (int, float)
            or not math.isfinite(new_price)
            or new_price <= 0
        ):
            return jsonify({
                "message": "A valid base_price is required"
            }), 400

        updates[f"{prefix}.pricing.rate_plans.0.rate_details.base_price_per_night"] = new_price

    if "current_status" in data:
        status = data.get("current_status")

        if status not in ROOM_STATUSES:
            return jsonify({
                "message": "Status must be available, maintenance or out_of_service"
            }), 400

        updates[f"{prefix}.room_management.availability.current_status"] = status

    if "description" in data:
        description = data.get("description")

        if not isinstance(description, str) or not 1 <= len(description.strip()) <= 500:
            return jsonify({
                "message": "Description must be between 1 and 500 characters"
            }), 400

        updates[f"{prefix}.room_information.description"] = description.strip()

    if not updates:
        return jsonify({
            "message": "Provide base_price, current_status or description"
        }), 400

    result = extensions.db.rooms.update_one(
        {"room_category.rooms.room_id": room_id},
        {"$set": updates}
    )

    if result.matched_count == 0:
        return jsonify({
            "message": "Room not found"
        }), 404

    response = {
        "message": "Room updated successfully",
        "room_id": room_id
    }

    if "base_price" in data:
        response["new_price"] = updates[
            f"{prefix}.pricing.rate_plans.0.rate_details.base_price_per_night"
        ]

    return jsonify(response), 200


# DELETE - Remove a room by ID
@rooms_bp.route("/api/v1.0/rooms/<int:room_id>", methods=["DELETE"])
@admin_required
def delete_room(room_id):

    # Check whether the room exists
    existing_room = extensions.db.rooms.find_one({
        "room_category.rooms.room_id": room_id
    })

    if existing_room is None:
        return jsonify({
            "message": "Room not found"
        }), 404

    # Check if this room has any booking history
    booking_group = extensions.db.Bookings.find_one({
        "rooms.room_id": room_id
    })

    if booking_group:

        for room in booking_group.get("rooms", []):

            if room.get("room_id") == room_id:

                # Preserve the room if any bookings exist
                for month in room.get("months", []):

                    if month.get("bookings"):
                        return jsonify({
                            "message": "Cannot delete a room with booking history"
                        }), 409

    # Remove the room from the Rooms collection
    result = extensions.db.rooms.update_one(
        {"room_category.rooms.room_id": room_id},
        {
            "$pull": {
                "room_category.rooms": {
                    "room_id": room_id
                }
            }
        }
    )

    if result.modified_count == 0:
        return jsonify({
            "message": "Room could not be deleted"
        }), 409

    # Remove the empty booking container
    extensions.db.Bookings.update_one(
        {"rooms.room_id": room_id},
        {
            "$pull": {
                "rooms": {
                    "room_id": room_id
                }
            }
        }
    )

    return jsonify({
        "message": "Room deleted successfully",
        "room_id": room_id
    }), 200



# Search rooms with multi-valued filters, sorting and pagination.
#
# Querystring parameters (all optional):
#   room_type   one or more types (repeat the key or comma-separate)
#   amenities   one or more amenity names; a room must have all of them
#   min_price   / max_price   nightly price range
#   guests      minimum capacity
#   check_in    / check_out   YYYY-MM-DD; hides rooms booked on those dates
#   q           keyword matched against number, type and description
#   status      "available" hides rooms closed for maintenance
#   sort        room_number | price_asc | price_desc | capacity_desc | rating_desc
#   page        / per_page    pagination (default 1 / 9)
@rooms_bp.route("/api/v1.0/rooms/search", methods=["GET"])
def search_rooms():

    args = request.args

    try:
        room_types = {value.lower() for value in helpers.get_multi_value(args, "room_type")}
        amenities = {value.lower() for value in helpers.get_multi_value(args, "amenities")}
        min_price = helpers.parse_float_arg(args, "min_price")
        max_price = helpers.parse_float_arg(args, "max_price")
        guests = helpers.parse_int_arg(args, "guests")
        page, per_page = helpers.parse_pagination(args, default_size=9)

        if min_price is not None and max_price is not None and min_price > max_price:
            raise ValidationError("Minimum price cannot be above maximum price")

        check_in_value = args.get("check_in") or None
        check_out_value = args.get("check_out") or None
        check_in = check_out = None

        if check_in_value or check_out_value:
            if not (check_in_value and check_out_value):
                raise ValidationError("Provide both check_in and check_out")

            check_in, check_out = helpers.parse_stay_dates(
                check_in_value, check_out_value
            )

        status = (args.get("status") or "").strip().lower() or None

        if status is not None and status != "available":
            raise ValidationError("Invalid availability status")

        sort = args.get("sort", "room_number")

        if sort not in SORT_OPTIONS:
            raise ValidationError("Invalid sort option")

    except ValidationError as error:
        return jsonify({"message": str(error)}), 400

    keyword = (args.get("q") or "").strip().lower()

    booked = set()

    if check_in is not None:
        booked = helpers.booked_room_ids(extensions.db, check_in, check_out)
        # Rooms under maintenance cannot be booked for a date range either
        status = "available"

    ratings = helpers.rating_summary(extensions.db)
    matching_rooms = []

    for room_type, room in helpers.iter_rooms(extensions.db):

        if room_types and room_type.lower() not in room_types:
            continue

        if guests is not None and helpers.room_capacity(room) < guests:
            continue

        price = helpers.room_price(room)

        if (min_price is not None or max_price is not None) and price is None:
            continue

        if min_price is not None and price < min_price:
            continue

        if max_price is not None and price > max_price:
            continue

        if amenities:
            room_amenities = {name.lower() for name in helpers.room_amenities(room)}

            if not amenities.issubset(room_amenities):
                continue

        if status is not None and helpers.room_status(room).lower() != status:
            continue

        if room["room_id"] in booked:
            continue

        if keyword:
            searchable = " ".join([
                str(room.get("room_number", "")),
                room_type,
                room.get("room_information", {}).get("description", "")
            ]).lower()

            if keyword not in searchable:
                continue

        matching_rooms.append(decorate_room(room_type, room, ratings))

    key, reverse = SORT_OPTIONS[sort]
    matching_rooms.sort(key=key, reverse=reverse)

    # Compatibility for the current Angular Rooms page, which expects Room[].
    # The upgraded Angular frontend explicitly sends page/per_page and receives
    # the paginated response. No other endpoint response shape is changed.
    legacy_filter_names = {"room_type", "max_price", "guests", "status"}
    if args and set(args.keys()).issubset(legacy_filter_names):
        return jsonify(matching_rooms), 200

    response = helpers.paginate_list(matching_rooms, page, per_page)
    response["sort"] = sort

    return jsonify(response), 200
