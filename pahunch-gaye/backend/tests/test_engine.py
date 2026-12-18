"""Unit tests for the pure escalation decision engine."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys

# Ensure backend/ is importable regardless of where pytest is invoked from.
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from common.engine import decide, get_ist_hour, is_night_ist

IST = timezone(timedelta(hours=5, minutes=30))


def _ts(hour_ist: int, minute_ist: int = 0) -> int:
    """Return a UTC epoch timestamp corresponding to the given IST time on 2026-12-31."""
    return int(datetime(2026, 12, 31, hour_ist, minute_ist, tzinfo=IST).timestamp())


def _base_trip(**overrides) -> dict:
    eta = _ts(14, 0)  # 14:00 IST (daytime, no night factor)
    trip = {
        "tripId": "trip-1",
        "squadCode": "ABC234",
        "memberId": "mem-1",
        "memberName": "Aman",
        "mode": "cab",
        "startedAt": eta - 30 * 60,
        "etaAt": eta,
        "plannedMinutes": 30,  # grace_min = max(5, round(7.5)) = 8
        "demo": False,
        "status": "ON_THE_WAY",
        "alertLevel": 0,
        "nudgeAt": None,
        "squadAlertAt": None,
        "emergencyAt": None,
        "safeAt": None,
    }
    trip.update(overrides)
    return trip


def test_before_eta_returns_level_0():
    trip = _base_trip()
    res = decide(trip, trip["etaAt"] - 5 * 60)
    assert res["level"] == 0
    assert res["facts"]["overdue_min"] == -5.0


def test_within_grace_returns_level_0():
    trip = _base_trip()  # plannedMinutes=30 -> grace=8 min
    res = decide(trip, trip["etaAt"] + 8 * 60)
    assert res["level"] == 0
    assert res["facts"]["grace_min"] == 8.0


def test_minimum_grace_is_5_minutes():
    trip = _base_trip(plannedMinutes=10)  # 0.25 * 10 = 2.5 -> max(5, 2) = 5
    assert decide(trip, trip["etaAt"] + 5 * 60)["level"] == 0
    assert decide(trip, trip["etaAt"] + 6 * 60)["level"] == 1


def test_first_nudge_fires_after_grace():
    trip = _base_trip()
    res = decide(trip, trip["etaAt"] + 9 * 60)
    assert res["level"] == 1
    assert res["facts"]["nudgeSent"] is False
    assert res["facts"]["squadAlertSent"] is False


def test_waiting_after_nudge_returns_level_0():
    trip = _base_trip()
    nudge_at = trip["etaAt"] + 9 * 60
    trip["nudgeAt"] = nudge_at
    trip["alertLevel"] = 1

    # 9 minutes after nudge (< 10 min nudge_wait_min)
    res = decide(trip, nudge_at + 9 * 60)
    assert res["level"] == 0
    assert res["facts"]["nudgeSent"] is True


def test_squad_alert_fires_after_nudge_wait():
    trip = _base_trip()
    nudge_at = trip["etaAt"] + 9 * 60
    trip["nudgeAt"] = nudge_at
    trip["alertLevel"] = 1

    res = decide(trip, nudge_at + 10 * 60)
    assert res["level"] == 2
    assert res["facts"]["nudgeSent"] is True
    assert res["facts"]["squadAlertSent"] is False


def test_emergency_only_fires_after_squad_alert_and_thresholds():
    trip = _base_trip()
    nudge_at = trip["etaAt"] + 9 * 60
    squad_at = nudge_at + 10 * 60  # eta + 19 min
    trip["nudgeAt"] = nudge_at
    trip["squadAlertAt"] = squad_at
    trip["alertLevel"] = 2

    # 15 min after squad alert -> eta + 34 min (< 40 min emergency_overdue_min)
    assert decide(trip, squad_at + 15 * 60)["level"] == 0

    # At eta + 40 min (21 min after squad alert >= 15, overdue 40 >= 40) -> level 3
    res = decide(trip, trip["etaAt"] + 40 * 60)
    assert res["level"] == 3
    assert res["facts"]["squadAlertSent"] is True


def test_cannot_skip_level_2_to_level_3():
    trip = _base_trip()
    # Even if 60 minutes overdue, if squadAlertAt is None, level 3 must NOT fire.
    trip["nudgeAt"] = trip["etaAt"] + 9 * 60
    trip["alertLevel"] = 1
    res = decide(trip, trip["etaAt"] + 60 * 60)
    assert res["level"] == 2


def test_no_repeat_of_same_level():
    trip = _base_trip()
    nudge_at = trip["etaAt"] + 9 * 60
    squad_at = nudge_at + 10 * 60
    emergency_at = squad_at + 25 * 60
    trip["nudgeAt"] = nudge_at
    trip["squadAlertAt"] = squad_at
    trip["emergencyAt"] = emergency_at
    trip["alertLevel"] = 3

    assert decide(trip, emergency_at + 30 * 60)["level"] == 0

    # Also verify alertLevel guard even if emergencyAt were somehow missing
    trip["emergencyAt"] = None
    assert decide(trip, emergency_at + 30 * 60)["level"] == 0


def test_safe_trip_does_nothing():
    trip = _base_trip(status="SAFE", safeAt=_ts(14, 15))
    assert decide(trip, trip["etaAt"] + 120 * 60)["level"] == 0


def test_demo_thresholds_and_no_night_factor():
    # 23:00 IST (nighttime), demo mode should still use exact 1/1/2/5 thresholds
    eta = _ts(23, 0)
    trip = _base_trip(etaAt=eta, plannedMinutes=60, demo=True)

    # Grace is 1 min in demo mode
    assert decide(trip, eta + 60)["level"] == 0
    assert decide(trip, eta + 61)["level"] == 1

    # Nudge wait is 1 min in demo mode (not 0.75)
    trip["nudgeAt"] = eta + 61
    trip["alertLevel"] = 1
    assert decide(trip, eta + 61 + 50)["level"] == 0
    assert decide(trip, eta + 61 + 60)["level"] == 2

    # Squad wait is 2 min and emergency_overdue_min is 5 min
    trip["squadAlertAt"] = eta + 61 + 60  # eta + 121s (2.02m)
    trip["alertLevel"] = 2
    # +2 min from squadAlertAt is 4.02m overdue (< 5m) -> level 0
    assert decide(trip, trip["squadAlertAt"] + 120)["level"] == 0
    # At 5m overdue -> level 3
    assert decide(trip, eta + 5 * 60)["level"] == 3


def test_night_factor_ist_22_to_05():
    assert is_night_ist(21) is False
    assert is_night_ist(22) is True
    assert is_night_ist(0) is True
    assert is_night_ist(4) is True
    assert is_night_ist(5) is False

    # 22:00 IST -> 0.75 * 10 = 7.5 min nudge wait, 0.75 * 15 = 11.25 min squad wait
    eta = _ts(22, 0)
    trip = _base_trip(etaAt=eta, plannedMinutes=20, demo=False)
    assert get_ist_hour(eta) == 22

    nudge_at = eta + 6 * 60  # after 5 min grace
    trip["nudgeAt"] = nudge_at
    trip["alertLevel"] = 1

    # 7 min after nudge -> still waiting; 7.5 min -> level 2
    assert decide(trip, nudge_at + 7 * 60)["level"] == 0
    assert decide(trip, nudge_at + 7.5 * 60)["level"] == 2

    # Squad alert at nudge + 7.5m -> 11.25m later is 24.75m overdue (< 40m)
    # Test squad_wait_min = 11.25m once overdue >= 40m
    trip["squadAlertAt"] = eta + 30 * 60
    trip["alertLevel"] = 2
    # At eta + 41m: overdue=41 >= 40, since squad = 11m < 11.25m -> level 0
    assert decide(trip, eta + 41 * 60)["level"] == 0
    # At eta + 41.25m: since squad = 11.25m >= 11.25m -> level 3
    assert decide(trip, eta + 41.25 * 60)["level"] == 3
