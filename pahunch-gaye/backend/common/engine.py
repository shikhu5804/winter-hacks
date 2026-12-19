"""Pure deterministic escalation decision engine for Pahunch Gaye?.

Contains no AWS calls or I/O so it can be unit tested directly.
All timestamps are Unix epoch seconds in UTC.
"""

from datetime import datetime, timedelta, timezone

IST_TZ = timezone(timedelta(hours=5, minutes=30))


def get_ist_hour(epoch_seconds: int | float) -> int:
    """Return the local hour (0-23) in India Standard Time (UTC+5:30)."""
    return datetime.fromtimestamp(epoch_seconds, tz=IST_TZ).hour


def is_night_ist(hour_ist: int) -> bool:
    """Return True if IST hour is in [22:00, 05:00) (22 inclusive, 5 exclusive)."""
    return hour_ist >= 22 or hour_ist < 5


def decide(trip: dict, now: int | float) -> dict:
    """Evaluate a trip at timestamp `now` and return {"level": 0..3, "facts": {...}}.

    Rules are evaluated in order and each level fires at most once per trip.
    Level 3 can never fire unless level 2 has already fired.
    """
    status = trip.get("status", "ON_THE_WAY")
    eta_at = float(trip["etaAt"])
    planned_minutes = int(trip["plannedMinutes"])
    demo = bool(trip.get("demo", False))
    alert_level = int(trip.get("alertLevel", 0))

    nudge_at = trip.get("nudgeAt")
    squad_alert_at = trip.get("squadAlertAt")
    emergency_at = trip.get("emergencyAt")

    overdue_min = (now - eta_at) / 60.0
    hour_ist = get_ist_hour(now)

    if demo:
        grace_min = 1.0
        nudge_wait_min = 1.0
        squad_wait_min = 2.0
        emergency_overdue_min = 5.0
    else:
        grace_min = float(max(5, round(0.25 * planned_minutes)))
        nudge_wait_min = 10.0
        squad_wait_min = 15.0
        emergency_overdue_min = 40.0

        if is_night_ist(hour_ist):
            nudge_wait_min *= 0.75
            squad_wait_min *= 0.75

    facts = {
        "memberName": trip.get("memberName", "The traveller"),
        "mode": trip.get("mode", "other"),
        "plannedMinutes": planned_minutes,
        "overdue_min": round(overdue_min, 1),
        "grace_min": grace_min,
        "hour_ist": hour_ist,
        "demo": demo,
        "nudgeSent": nudge_at is not None,
        "squadAlertSent": squad_alert_at is not None,
        "emergencySent": emergency_at is not None,
    }

    if status == "SAFE" or status != "ON_THE_WAY":
        return {"level": 0, "facts": facts}

    if overdue_min <= grace_min:
        return {"level": 0, "facts": facts}

    if nudge_at is None and alert_level < 1:
        return {"level": 1, "facts": facts}

    if (
        nudge_at is not None
        and squad_alert_at is None
        and alert_level < 2
        and (now - float(nudge_at)) / 60.0 >= nudge_wait_min
    ):
        return {"level": 2, "facts": facts}

    if (
        squad_alert_at is not None
        and emergency_at is None
        and alert_level < 3
        and (now - float(squad_alert_at)) / 60.0 >= squad_wait_min
        and overdue_min >= emergency_overdue_min
    ):
        return {"level": 3, "facts": facts}

    return {"level": 0, "facts": facts}


def compute_all_safe(members: list[dict], trips: list[dict]) -> bool:
    """Return True only when every squad member is SAFE or explicitly NOT_TRAVELLING,
    and no unresolved ON_THE_WAY trip exists.
    """
    if not members:
        return False

    if any(t.get("status") == "ON_THE_WAY" for t in trips):
        return False

    safe_member_ids = {
        t.get("memberId") for t in trips if t.get("status") == "SAFE" and t.get("memberId")
    }

    for member in members:
        mid = member.get("memberId")
        if mid in safe_member_ids:
            continue
        if member.get("notTravelling") is True:
            continue
        return False

    return True


def sanitize_squad(squad: dict) -> dict:
    """Return a public-safe squad dict without memberId or emergencyContact."""
    return {
        "squadCode": squad["squadCode"],
        "squadName": squad["squadName"],
        "createdAt": squad["createdAt"],
        "members": [
            {
                "name": m["name"],
                "notTravelling": bool(m.get("notTravelling", False)),
            }
            for m in squad.get("members", [])
        ],
    }


def sanitize_trip(trip: dict) -> dict:
    """Return a public-safe trip dict without memberId or emergencyContact."""
    hidden = {
        "memberId",
        "emergencyContact",
        "emergencyConsent",
        "emergencyNotificationStatus",
        "snsOutbox1",
        "snsOutbox2",
        "snsOutbox3",
    }
    return {k: v for k, v in trip.items() if k not in hidden}
