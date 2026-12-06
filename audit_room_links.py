
from collections import Counter
from app import db


def check_room_links():

    # Read all room IDs from the Rooms collection
    room_ids = []
    booking_room_ids = []

    room_groups = db.rooms.find({}, {"_id": 0})

    for group in room_groups:
        for room in group.get("room_category", {}).get("rooms", []):
            room_ids.append(room["room_id"])

    # Read all room IDs from the Bookings collection
    booking_groups = db.Bookings.find({}, {"_id": 0})

    for group in booking_groups:
        for room in group.get("rooms", []):
            booking_room_ids.append(room["room_id"])

    # Compare the two collections
    missing_rooms = sorted(
        set(room_ids) - set(booking_room_ids)
    )

    extra_rooms = sorted(
        set(booking_room_ids) - set(room_ids)
    )

    duplicate_rooms = sorted(
        room_id
        for room_id, count in Counter(room_ids).items()
        if count > 1
    )

    duplicate_booking_rooms = sorted(
        room_id
        for room_id, count in Counter(booking_room_ids).items()
        if count > 1
    )

    print("\n========== BOOKNEST DATABASE AUDIT ==========")

    print(f"Rooms collection: {len(room_ids)} rooms")
    print(f"Bookings collection: {len(booking_room_ids)} room containers")

    print("\nMissing booking containers:", missing_rooms)
    print("Booking containers without rooms:", extra_rooms)

    print("\nDuplicate room IDs:", duplicate_rooms)
    print("Duplicate booking room IDs:", duplicate_booking_rooms)

    if not (
        missing_rooms
        or extra_rooms
        or duplicate_rooms
        or duplicate_booking_rooms
    ):
        print("\nPASS: Room IDs are consistent.")
    else:
        print("\nCHECK REQUIRED: Database inconsistencies found.")

    print("=============================================\n")


if __name__ == "__main__":
    check_room_links()
