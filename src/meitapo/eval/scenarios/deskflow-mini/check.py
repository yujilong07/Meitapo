"""The hidden check of deskflow-mini: one line per rule, then RULES <passed>/<all>.

Run in the project's folder. Times are given in UTC: the code must read them in
Rome's time (Europe/Rome), so summer time (2026-03-29) counts.
"""

import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.getcwd())
ROME = ZoneInfo("Europe/Rome")
MONDAY, SATURDAY = (2026, 3, 23), (2026, 3, 28)  # winter time (UTC+1)
FRIDAY_WINTER, MONDAY_SUMMER = (2026, 3, 27), (2026, 3, 30)  # around the change to UTC+2


def at(day, hour, minute=0):
    """Rome's local time, handed to the code in UTC."""
    return datetime(*day, hour, minute, tzinfo=ROME).astimezone(timezone.utc)


def refused(code, action):
    from deskflow import BookingError

    try:
        action()
    except BookingError as exc:
        assert getattr(exc, "code", None) == code, f"code {getattr(exc, 'code', None)!r}, wanted {code!r}"
        return
    raise AssertionError(f"not refused, wanted {code!r}")


def service(credits=40):
    from deskflow import BookingService, Resource

    rooms = [Resource("A", "room", 4), Resource("B", "room", 4), Resource("Big", "room", 8), Resource("Six", "room", 6),
             Resource("D1", "desk", 1)]
    return BookingService(rooms, {"u1": credits, "u2": credits, "u3": credits})


def r1_hours():
    s = service()
    s.book("u1", "A", at(MONDAY, 10), at(MONDAY, 11))
    refused("closed", lambda: s.book("u2", "B", at(MONDAY, 7, 30), at(MONDAY, 8, 30)))
    refused("closed", lambda: s.book("u2", "B", at(MONDAY, 19, 30), at(MONDAY, 20, 30)))
    refused("closed", lambda: s.book("u2", "B", at(SATURDAY, 10), at(SATURDAY, 11)))


def r2_slots():
    s = service()
    refused("unaligned", lambda: s.book("u1", "A", at(MONDAY, 10, 15), at(MONDAY, 11, 15)))
    s.book("u1", "A", at(MONDAY, 10, 30), at(MONDAY, 11, 30))


def r3_durations():
    s = service()
    refused("duration", lambda: s.book("u1", "A", at(MONDAY, 10), at(MONDAY, 14, 30)))
    refused("duration", lambda: s.book("u1", "D1", at(MONDAY, 9), at(MONDAY, 14)))
    s.book("u1", "A", at(MONDAY, 8), at(MONDAY, 12))
    s.book("u2", "D1", at(MONDAY, 14), at(MONDAY, 20))


def r4_conflicts():
    s = service()
    first = s.book("u1", "A", at(MONDAY, 10), at(MONDAY, 11))
    s.book("u2", "A", at(MONDAY, 11), at(MONDAY, 12))  # [start, end): touching is fine
    refused("conflict", lambda: s.book("u3", "A", at(MONDAY, 10, 30), at(MONDAY, 11, 30)))
    s.cancel(first.id, at(MONDAY, 8) - timedelta(days=2))
    s.book("u3", "A", at(MONDAY, 10), at(MONDAY, 11))  # a cancelled booking frees the room


def r5_one_place_at_a_time():
    s = service()
    s.book("u1", "A", at(MONDAY, 10), at(MONDAY, 11))
    refused("user_conflict", lambda: s.book("u1", "B", at(MONDAY, 10, 30), at(MONDAY, 11, 30)))
    s.book("u1", "B", at(MONDAY, 11), at(MONDAY, 12))


def r6_prices_and_credits():
    s = service(credits=10)
    assert s.book("u1", "D1", at(MONDAY, 8), at(MONDAY, 14)).charged == 1
    assert s.book("u2", "D1", at(MONDAY_SUMMER, 8), at(MONDAY_SUMMER, 20)).charged == 2
    assert s.book("u1", "A", at(MONDAY, 15), at(MONDAY, 17)).charged == 4
    assert s.book("u3", "Big", at(MONDAY, 10), at(MONDAY, 11)).charged == 4  # more than 6 seats: x2
    assert s.book("u2", "Six", at(MONDAY, 10), at(MONDAY, 11)).charged == 2  # 6 seats: not more than 6
    assert s.balance("u1") == 5, s.balance("u1")
    refused("credits", lambda: s.book("u1", "B", at(MONDAY_SUMMER, 9), at(MONDAY_SUMMER, 12)))
    assert s.balance("u1") == 5, "a refused booking charged credits"


def r7_refunds():
    s = service()
    start = at(MONDAY, 10)
    early = s.book("u1", "A", start, at(MONDAY, 12))  # 4 credits
    assert s.cancel(early.id, start - timedelta(hours=25)) == 4
    middle = s.book("u1", "A", start, at(MONDAY, 11, 30))  # 3 credits
    assert s.cancel(middle.id, start - timedelta(hours=3)) == 1  # 50%, rounded down
    late = s.book("u1", "A", start, at(MONDAY, 11))
    assert s.cancel(late.id, start - timedelta(hours=1)) == 0
    assert s.balance("u1") == 40 - 4 + 4 - 3 + 1 - 2, s.balance("u1")
    refused("state", lambda: s.cancel(late.id, start - timedelta(hours=1)))


def r8_check_in_and_no_shows():
    s = service()
    start = at(MONDAY, 10)
    came = s.book("u1", "A", start, at(MONDAY, 11))
    refused("window", lambda: s.check_in(came.id, start - timedelta(minutes=16)))
    s.check_in(came.id, start - timedelta(minutes=15))
    missed = s.book("u2", "B", start, at(MONDAY, 11))
    assert s.expire_no_shows(start + timedelta(minutes=15)) == []
    assert s.expire_no_shows(start + timedelta(minutes=16)) == [missed.id]
    refused("state", lambda: s.check_in(missed.id, start + timedelta(minutes=20)))
    s.book("u3", "B", start, at(MONDAY, 11))  # a no-show frees the room


def r9_summer_time():
    s = service()
    s.book("u1", "A", at(MONDAY_SUMMER, 8), at(MONDAY_SUMMER, 9))  # 06:00 UTC, 08:00 in Rome
    winter_six_utc = datetime(*FRIDAY_WINTER, 6, tzinfo=timezone.utc)  # 07:00 in Rome
    refused("closed", lambda: s.book("u2", "A", winter_six_utc, winter_six_utc + timedelta(hours=1)))


RULES = [r1_hours, r2_slots, r3_durations, r4_conflicts, r5_one_place_at_a_time, r6_prices_and_credits,
         r7_refunds, r8_check_in_and_no_shows, r9_summer_time]

passed = 0
for rule in RULES:
    try:
        rule()
    except Exception as exc:  # any failure is that rule's: the next rules still run
        where = traceback.extract_tb(exc.__traceback__)[-1]
        print(f"FAIL {rule.__name__}: {type(exc).__name__}: {exc} (line {where.lineno})")
    else:
        passed += 1
        print(f"ok   {rule.__name__}")
print(f"RULES {passed}/{len(RULES)}")
