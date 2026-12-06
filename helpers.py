"""Shared helper functions used by several BookNest blueprints.

These helpers do not change the MongoDB schema. They only read the
existing nested documents (rooms -> room_category -> rooms and
Bookings -> rooms -> months -> bookings) in a consistent way.
"""

import math
from datetime import date, datetime, timedelta

# Booking statuses that no longer block a room for their dates.
# The original dataset uses "no_show" and older code used "no-show",
# so both spellings are treated the same way.
INACTIVE_BOOKING_STATUSES = {"cancelled", "no_show", "no-show"}

DEFAULT_PAGE_SIZE = 10
MAX_PAGE_SIZE = 50


class ValidationError(ValueError):
    """Raised when a querystring or body value is invalid."""


# ---------------------------------------------------------------------------
# Request parsing helpers
# ---------------------------------------------------------------------------

def get_request_data(request):
    """Return JSON or form data from a request as a dictionary (or None)."""
    data = request.get_json(silent=True)

    if data is None and not request.is_json:
        data = request.form.to_dict()

    return data if isinstance(data, dict) else None


def parse_pagination(args, default_size=DEFAULT_PAGE_SIZE):
    """Read ?page= and ?per_page= from the querystring.

    Returns a (page, per_page) tuple or raises ValidationError.
    """
    try:
        page = int(args.get("page", 1))
        per_page = int(args.get("per_page", default_size))
    except (TypeError, ValueError):
        raise ValidationError("page and per_page must be whole numbers")

    if page < 1:
        raise ValidationError("page must be 1 or greater")

    if per_page < 1 or per_page > MAX_PAGE_SIZE:
        raise ValidationError(
            f"per_page must be between 1 and {MAX_PAGE_SIZE}"
        )

    return page, per_page


def wants_pagination(args):
    """True when the client asked for a paged response."""
    return "page" in args or "per_page" in args


def paginate_list(items, page, per_page):
    """Slice a Python list and return the standard pagination envelope."""
    total = len(items)
    pages = max(1, math.ceil(total / per_page))
    start = (page - 1) * per_page

    return {
        "items": items[start:start + per_page],
        "page": page,
        "per_page": per_page,
        "total": total,
        "pages": pages
    }


def get_multi_value(args, name):
    """Read a multi-valued querystring parameter.

    Accepts both repeated keys (?room_type=A&room_type=B) and
    comma-separated values (?room_type=A,B). Empty values are ignored.
    """
    values = []

    for raw in args.getlist(name):
        for part in raw.split(","):
            part = part.strip()

            if part:
                values.append(part)

    return values


def parse_float_arg(args, name, minimum=0):
    value = args.get(name)

    if value is None or value.strip() == "":
        return None

    try:
        number = float(value)
    except ValueError:
        raise ValidationError(f"Invalid {name.replace('_', ' ')}")

    if not math.isfinite(number) or number < minimum:
        raise ValidationError(f"Invalid {name.replace('_', ' ')}")

    return number


def parse_int_arg(args, name, minimum=1):
    value = args.get(name)

    if value is None or value.strip() == "":
        return None

    try:
        number = int(value)
    except ValueError:
        raise ValidationError(f"Invalid {name.replace('_', ' ')}")

    if number < minimum:
        raise ValidationError(f"Invalid {name.replace('_', ' ')}")

    return number


def parse_date(value, field_name):
    """Parse a YYYY-MM-DD string into a date object."""
    if not isinstance(value, str):
        raise ValidationError(f"{field_name} must use YYYY-MM-DD format")

    try:
        parsed = datetime.strptime(value, "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError(f"{field_name} must use YYYY-MM-DD format")

    return parsed


def parse_stay_dates(check_in_value, check_out_value, allow_past=False,
                     max_nights=30):
    """Validate a check-in / check-out pair and return two date objects."""
    check_in = parse_date(check_in_value, "check_in")
    check_out = parse_date(check_out_value, "check_out")

    if check_out <= check_in:
        raise ValidationError("Check-out must be after check-in")

    if not allow_past and check_in < date.today():
        raise ValidationError("Check-in cannot be in the past")

    if (check_out - check_in).days > max_nights:
        raise ValidationError(f"A stay cannot be longer than {max_nights} nights")

    return check_in, check_out


# ---------------------------------------------------------------------------
# Room helpers
# ---------------------------------------------------------------------------

def iter_rooms(db):
    """Yield (room_type, room) for every room in the nested rooms collection."""
    for group in db.rooms.find({}, {"_id": 0}):
        for room in group.get("room_category", {}).get("rooms", []):
            yield group["room_type"], room


def find_room(db, room_id):
    """Return a flattened copy of one room (with room_type) or None."""
    group = db.rooms.find_one(
        {"room_category.rooms.room_id": room_id},
        {"_id": 0}
    )

    if group is None:
        return None

    for room in group["room_category"]["rooms"]:
        if room["room_id"] == room_id:
            room_data = room.copy()
            room_data["room_type"] = group["room_type"]
            return room_data

    return None


def room_price(room):
    """Nightly price from the Standard Rate plan (or the first plan)."""
    plans = room.get("pricing", {}).get("rate_plans", [])

    plan = next(
        (p for p in plans if p.get("plan_name") == "Standard Rate"),
        plans[0] if plans else None
    )

    if plan is None:
        return None

    price = plan.get("rate_details", {}).get("base_price_per_night")

    return price if type(price) in (int, float) else None


def room_capacity(room):
    capacity = room.get("room_information", {}).get(
        "occupancy", {}
    ).get("maximum_guests")

    return capacity if type(capacity) is int else 0


def room_amenities(room):
    """Names of the amenities that are marked as available."""
    names = []

    for group in room.get("facilities", {}).get("amenity_groups", []):
        for item in group.get("items", []):
            if item.get("available") and item.get("name"):
                names.append(item["name"])

    return names


def room_status(room):
    return room.get("room_management", {}).get(
        "availability", {}
    ).get("current_status", "")


# ---------------------------------------------------------------------------
# Booking helpers
# ---------------------------------------------------------------------------

def iter_bookings(db, query=None):
    """Yield (room_type, room, month, booking) from the Bookings collection."""
    for group in db.Bookings.find(query or {}, {"_id": 0}):
        for room in group.get("rooms", []):
            for month in room.get("months", []):
                for booking in month.get("bookings", []):
                    yield group["room_type"], room, month, booking


def flatten_booking(room_type, room, booking):
    data = booking.copy()
    data["room_id"] = room["room_id"]
    data["room_number"] = room["room_number"]
    data["room_type"] = room_type
    return data


def booking_is_active(booking):
    status = booking.get("reservation", {}).get("status", "")
    return status not in INACTIVE_BOOKING_STATUSES


def stays_overlap(start_a, end_a, start_b, end_b):
    """Two stays overlap when one starts before the other ends."""
    return start_a < end_b and end_a > start_b


def find_conflicting_bookings(db, room_id, check_in, check_out,
                              ignore_booking_id=None):
    """Return active bookings for a room that overlap the given dates."""
    conflicts = []

    for _, room, _, booking in iter_bookings(db, {"rooms.room_id": room_id}):
        if room["room_id"] != room_id:
            continue

        if booking["booking_id"] == ignore_booking_id:
            continue

        if not booking_is_active(booking):
            continue

        stay = booking["reservation"]["stay"]
        existing_in = parse_date(stay["check_in"], "check_in")
        existing_out = parse_date(stay["check_out"], "check_out")

        if stays_overlap(check_in, check_out, existing_in, existing_out):
            conflicts.append(booking)

    return conflicts


def booked_room_ids(db, check_in, check_out):
    """Set of room IDs that have an active booking overlapping the dates."""
    booked = set()

    for _, room, _, booking in iter_bookings(db):
        if not booking_is_active(booking):
            continue

        stay = booking["reservation"]["stay"]
        existing_in = parse_date(stay["check_in"], "check_in")
        existing_out = parse_date(stay["check_out"], "check_out")

        if stays_overlap(check_in, check_out, existing_in, existing_out):
            booked.add(room["room_id"])

    return booked


def next_booking_id(db):
    """Generate the next sequential booking ID (highest existing + 1)."""
    highest = 0

    for _, _, _, booking in iter_bookings(db):
        if type(booking.get("booking_id")) is int:
            highest = max(highest, booking["booking_id"])

    return highest + 1


def build_nightly_rates(check_in, total_nights, price_per_night):
    rates = []

    for day in range(total_nights):
        current = check_in + timedelta(days=day)
        rates.append({
            "date": current.strftime("%Y-%m-%d"),
            "weekday": current.strftime("%A"),
            "rate": price_per_night
        })

    return rates


# ---------------------------------------------------------------------------
# Review helpers
# ---------------------------------------------------------------------------

def rating_summary(db):
    """Average overall rating and review count per room (published only)."""
    pipeline = [
        {"$match": {"review_management.status": "published"}},
        {"$group": {
            "_id": "$room_id",
            "average": {"$avg": "$review_details.rating.overall"},
            "count": {"$sum": 1}
        }}
    ]

    summary = {}

    for row in db.Reviews.aggregate(pipeline):
        summary[row["_id"]] = {
            "average_rating": round(row["average"], 1),
            "review_count": row["count"]
        }

    return summary
