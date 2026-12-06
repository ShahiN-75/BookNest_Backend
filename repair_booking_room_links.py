
from app import db
import sys

# Only repair the six original rooms
MISSING_ROOM_IDS = [112, 113, 114, 115, 116, 117]


def repair_room_links(apply_changes=False):

    print("\n========== BOOKNEST ROOM REPAIR ==========")

    room_lookup = {}

    # Read rooms from the existing Rooms collection
    for group in db.rooms.find({}):

        room_type = group["room_type"]

        for room in group["room_category"]["rooms"]:

            room_lookup[room["room_id"]] = {
                "room_type": room_type,
                "room_number": room["room_number"]
            }

    for room_id in MISSING_ROOM_IDS:

        if room_id not in room_lookup:
            print(f"SKIPPED: Room {room_id} not found")
            continue

        # Avoid creating duplicate booking containers
        if db.Bookings.find_one({"rooms.room_id": room_id}):
            print(f"EXISTS: Room {room_id} already linked")
            continue

        room_info = room_lookup[room_id]
        room_type = room_info["room_type"]

        # Find the existing booking category
        groups = list(
            db.Bookings.find(
                {"room_type": room_type},
                {"_id": 1}
            ).limit(2)
        )

        if len(groups) != 1:
            print(
                f"SKIPPED: Expected one booking group "
                f"for {room_type}, found {len(groups)}"
            )
            continue

        print(f"MISSING: Room {room_id} ({room_type})")

        if not apply_changes:
            continue

        # Add an empty booking container only
        result = db.Bookings.update_one(
            {
                "_id": groups[0]["_id"],
                "rooms.room_id": {"$ne": room_id}
            },
            {
                "$push": {
                    "rooms": {
                        "room_id": room_id,
                        "room_number": room_info["room_number"],
                        "months": []
                    }
                }
            }
        )

        if result.modified_count == 1:
            print(f"ADDED: Booking container for Room {room_id}")
        else:
            print(f"NOT ADDED: Room {room_id}")

    print("\nExisting reservations were not modified.")
    print("=========================================\n")


if __name__ == "__main__":

    apply = "--apply" in sys.argv

    repair_room_links(apply_changes=apply)
