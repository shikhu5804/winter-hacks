"""Unit tests for the pure escalation decision engine."""

from datetime import datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
import sys
import types

# Ensure backend/ is importable regardless of where pytest is invoked from.
BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from common.engine import (
    compute_all_safe,
    decide,
    get_ist_hour,
    is_night_ist,
    sanitize_squad,
    sanitize_trip,
)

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


def test_all_safe_requires_every_member_safe_or_not_travelling():
    members = [
        {"memberId": "m1", "name": "Aman", "notTravelling": False},
        {"memberId": "m2", "name": "Riya", "notTravelling": False},
    ]
    # Only Aman travelled and is SAFE; Riya has neither travelled nor marked NOT_TRAVELLING
    trips = [{"tripId": "t1", "memberId": "m1", "status": "SAFE"}]
    assert compute_all_safe(members, trips) is False

    # Riya marks NOT_TRAVELLING -> now allSafe is True
    members[1]["notTravelling"] = True
    assert compute_all_safe(members, trips) is True

    # If Aman starts a new ON_THE_WAY trip -> allSafe becomes False
    trips.append({"tripId": "t2", "memberId": "m1", "status": "ON_THE_WAY"})
    assert compute_all_safe(members, trips) is False

    # Empty squad -> False
    assert compute_all_safe([], []) is False


def test_privacy_sanitizers_strip_member_id_and_emergency_contact():
    squad = {
        "squadCode": "ABC234",
        "squadName": "NYE Crew",
        "createdAt": 1700000000,
        "members": [
            {
                "memberId": "secret-uuid-1",
                "name": "Aman",
                "emergencyContact": "+919999999999",
                "emergencyConsent": True,
                "notTravelling": False,
            }
        ],
    }
    clean_squad = sanitize_squad(squad)
    assert clean_squad["members"] == [{"name": "Aman", "notTravelling": False}]
    assert "secret-uuid-1" not in str(clean_squad)
    assert "9999999999" not in str(clean_squad)

    trip = _base_trip(
        emergencyContact="+919999999999",
        emergencyConsent=True,
    )
    clean_trip = sanitize_trip(trip)
    assert "memberId" not in clean_trip
    assert "emergencyContact" not in clean_trip
    assert "emergencyConsent" not in clean_trip
    assert clean_trip["memberName"] == "Aman"


def _load_store_and_handler(monkeypatch):
    """Load common.store and api.handler with lightweight boto3/botocore stubs if needed."""
    class FakeClientError(Exception):
        def __init__(self, code: str):
            super().__init__(code)
            self.response = {"Error": {"Code": code}}

    class FakeTypeSerializer:
        def serialize(self, value):
            if value is None:
                return {"NULL": True}
            if isinstance(value, bool):
                return {"BOOL": value}
            if isinstance(value, int):
                return {"N": str(value)}
            if isinstance(value, str):
                return {"S": value}
            if isinstance(value, list):
                return {"L": [self.serialize(v) for v in value]}
            if isinstance(value, dict):
                return {"M": {k: self.serialize(v) for k, v in value.items()}}
            return {"S": str(value)}

    boto3_mod = types.ModuleType("boto3")
    boto3_mod.resource = lambda *a, **kw: None
    dynamodb_mod = types.ModuleType("boto3.dynamodb")
    conditions_mod = types.ModuleType("boto3.dynamodb.conditions")
    conditions_mod.Attr = lambda name: type("Attr", (), {"eq": lambda self, v: (name, v)})()
    conditions_mod.Key = lambda name: type("Key", (), {"eq": lambda self, v: (name, v)})()
    types_mod = types.ModuleType("boto3.dynamodb.types")
    types_mod.TypeSerializer = FakeTypeSerializer

    botocore_mod = types.ModuleType("botocore")
    botocore_exc_mod = types.ModuleType("botocore.exceptions")
    botocore_exc_mod.ClientError = FakeClientError

    monkeypatch.setitem(sys.modules, "boto3", boto3_mod)
    monkeypatch.setitem(sys.modules, "boto3.dynamodb", dynamodb_mod)
    monkeypatch.setitem(sys.modules, "boto3.dynamodb.conditions", conditions_mod)
    monkeypatch.setitem(sys.modules, "boto3.dynamodb.types", types_mod)
    monkeypatch.setitem(sys.modules, "botocore", botocore_mod)
    monkeypatch.setitem(sys.modules, "botocore.exceptions", botocore_exc_mod)
    monkeypatch.setenv("SQUADS_TABLE", "SquadsTable")
    monkeypatch.setenv("TRIPS_TABLE", "TripsTable")

    for mod_name in ("common.store", "api.handler"):
        sys.modules.pop(mod_name, None)

    store_mod = importlib.import_module("common.store")
    handler_mod = importlib.import_module("api.handler")
    return store_mod, handler_mod, FakeClientError


def test_update_member_not_travelling_uses_atomic_element_update_and_preserves_concurrent_join(
    monkeypatch,
):
    store_mod, _, FakeClientError = _load_store_and_handler(monkeypatch)

    squad_state = {
        "squadCode": "ABC234",
        "members": [
            {"memberId": "m1", "name": "Aman", "notTravelling": False},
        ],
    }
    calls = []

    class FakeSquadsTable:
        def get_item(self, Key):
            # Simulate a concurrent join_squad happening after the first read
            return {"Item": json.loads(json.dumps(squad_state))}

        def update_item(self, **kwargs):
            calls.append(kwargs)
            if len(calls) == 1:
                # Simulate concurrent modification before first conditional write
                squad_state["members"].append(
                    {"memberId": "m2", "name": "Riya", "notTravelling": False}
                )
                raise FakeClientError("ConditionalCheckFailedException")
            squad_state["members"][0]["notTravelling"] = kwargs["ExpressionAttributeValues"][":val"]

    monkeypatch.setattr(store_mod, "_squads_table", lambda: FakeSquadsTable())

    assert store_mod.update_member_not_travelling("ABC234", "m1", True) is True
    assert len(calls) == 2
    assert calls[1]["UpdateExpression"] == "SET members[0].notTravelling = :val"
    assert calls[1]["ConditionExpression"] == "members[0].memberId = :mid"
    # Concurrent join (m2) is preserved
    assert [m["memberId"] for m in squad_state["members"]] == ["m1", "m2"]
    assert squad_state["members"][0]["notTravelling"] is True


def test_extend_trip_returns_400_when_trip_becomes_safe_concurrently(monkeypatch):
    store_mod, handler_mod, FakeClientError = _load_store_and_handler(monkeypatch)

    class FakeTripsTable:
        def get_item(self, Key):
            return {
                "Item": {
                    "tripId": "t1",
                    "memberId": "m1",
                    "status": "ON_THE_WAY",
                    "etaAt": 1700000000,
                }
            }

        def update_item(self, **kwargs):
            # Trip became SAFE right before update_item ran
            raise FakeClientError("ConditionalCheckFailedException")

    monkeypatch.setattr(store_mod, "_trips_table", lambda: FakeTripsTable())

    event = {
        "routeKey": "POST /trips/{tripId}/extend",
        "pathParameters": {"tripId": "t1"},
        "body": json.dumps({"memberId": "m1", "extraMinutes": 10}),
    }
    resp = handler_mod.lambda_handler(event, None)
    assert resp["statusCode"] == 400
    assert json.loads(resp["body"]) == {"error": "Trip is already completed"}


def test_concurrent_create_trip_is_blocked_atomically(monkeypatch):
    store_mod, handler_mod, FakeClientError = _load_store_and_handler(monkeypatch)

    member_lock = {"activeTripId": None}
    squad_doc = {
        "squadCode": "ABC234",
        "squadName": "NYE Crew",
        "createdAt": 1700000000,
        "members": [
            {
                "memberId": "m1",
                "name": "Aman",
                "notTravelling": False,
                "activeTripId": None,
            }
        ],
    }

    class FakeClient:
        def transact_write_items(self, TransactItems):
            if member_lock["activeTripId"] is not None:
                raise FakeClientError("TransactionCanceledException")
            member_lock["activeTripId"] = TransactItems[0]["Put"]["Item"]["tripId"]["S"]

    monkeypatch.setattr(store_mod, "get_squad", lambda code: squad_doc)
    monkeypatch.setattr(store_mod, "get_active_trip_for_member", lambda code, mid: None)
    monkeypatch.setattr(store_mod, "_get_dynamodb_client", lambda: FakeClient())

    event = {
        "routeKey": "POST /squads/{code}/trips",
        "pathParameters": {"code": "ABC234"},
        "body": json.dumps({"memberId": "m1", "mode": "cab", "etaMinutes": 20}),
    }

    first = handler_mod.lambda_handler(event, None)
    second = handler_mod.lambda_handler(event, None)

    assert first["statusCode"] == 200
    assert "tripId" in json.loads(first["body"])
    assert second["statusCode"] == 400
    assert json.loads(second["body"]) == {"error": "You already have an active trip"}



