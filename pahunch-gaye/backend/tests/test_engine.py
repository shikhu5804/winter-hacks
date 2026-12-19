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
    botocore_cfg_mod = types.ModuleType("botocore.config")
    botocore_cfg_mod.Config = lambda **kw: kw

    monkeypatch.setitem(sys.modules, "boto3", boto3_mod)
    monkeypatch.setitem(sys.modules, "boto3.dynamodb", dynamodb_mod)
    monkeypatch.setitem(sys.modules, "boto3.dynamodb.conditions", conditions_mod)
    monkeypatch.setitem(sys.modules, "boto3.dynamodb.types", types_mod)
    monkeypatch.setitem(sys.modules, "botocore", botocore_mod)
    monkeypatch.setitem(sys.modules, "botocore.exceptions", botocore_exc_mod)
    monkeypatch.setitem(sys.modules, "botocore.config", botocore_cfg_mod)
    monkeypatch.setenv("SQUADS_TABLE", "SquadsTable")
    monkeypatch.setenv("TRIPS_TABLE", "TripsTable")

    for mod_name in (
        "common",
        "common.store",
        "common.ai",
        "common.alerts",
        "api.handler",
        "tick.handler",
    ):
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


def test_ai_explain_fallback_and_level_0_guard(monkeypatch):
    _load_store_and_handler(monkeypatch)
    ai_mod = importlib.import_module("common.ai")

    facts = {
        "memberName": "Aman",
        "mode": "cab",
        "overdue_min": 14.2,
        "plannedMinutes": 20,
        "hour_ist": 23,
        "nudgeSent": False,
        "squadAlertSent": False,
    }

    # Level 0 must never call Bedrock
    called = []
    monkeypatch.setattr(
        ai_mod.boto3,
        "client",
        lambda *a, **kw: called.append(True),
        raising=False,
    )
    assert ai_mod.explain(0, facts) == ""
    assert called == []

    # Empty BEDROCK_MODEL_ID uses deterministic fallback
    monkeypatch.setenv("BEDROCK_MODEL_ID", "")
    msg = ai_mod.explain(1, facts)
    assert "Aman" in msg
    assert "14 minutes" in msg

    # Bedrock exception falls back cleanly without crashing
    monkeypatch.setenv("BEDROCK_MODEL_ID", "some-configured-model")

    class FailingBedrock:
        def converse(self, **kwargs):
            raise RuntimeError("Bedrock unavailable")

    monkeypatch.setattr(ai_mod.boto3, "client", lambda *a, **kw: FailingBedrock(), raising=False)
    fallback_msg = ai_mod.explain(2, facts)
    assert "Aman" in fallback_msg
    assert "nudge" in fallback_msg


def test_alerts_duplicate_protection_demo_suppression_and_consent(monkeypatch):
    store_mod, _, _ = _load_store_and_handler(monkeypatch)
    alerts_mod = importlib.import_module("common.alerts")

    sns_calls = []
    delivered_calls = []

    class FakeSNS:
        def publish(self, **kwargs):
            sns_calls.append(kwargs)

    monkeypatch.setattr(alerts_mod, "_get_sns_client", lambda: FakeSNS())
    monkeypatch.setattr(store_mod, "claim_notification_lease", lambda trip_id, lvl, now: True)
    monkeypatch.setattr(
        store_mod,
        "mark_notification_delivered",
        lambda trip_id, lvl, now, **kw: delivered_calls.append((trip_id, lvl)) or True,
    )

    # 1. Duplicate invocation protection: atomic_escalate_trip returns False -> no SNS
    monkeypatch.setenv("SNS_TOPIC_ARN", "arn:aws:sns:ap-southeast-2:123456789012:alerts")
    monkeypatch.setattr(store_mod, "atomic_escalate_trip", lambda **kw: False)
    trip = _base_trip(alertLevel=0, emergencyConsent=True, emergencyContact="+919999999999")
    assert alerts_mod.fire(trip, 1, "Nudge reason", now=1700000000) is False
    assert sns_calls == []
    assert delivered_calls == []

    # 2. Demo mode suppresses real SNS and records SUPPRESSED_DEMO outbox state
    monkeypatch.setattr(store_mod, "atomic_escalate_trip", lambda **kw: True)
    demo_trip = _base_trip(demo=True, alertLevel=0, emergencyConsent=True)
    assert alerts_mod.fire(demo_trip, 1, "Demo nudge", now=1700000000) is True
    assert demo_trip["snsOutbox1"]["status"] == "SUPPRESSED_DEMO"
    assert sns_calls == []

    # 3. Level 3 with emergencyConsent=False or missing suppresses SNS
    for consent_trip in (
        _base_trip(demo=False, alertLevel=2, emergencyConsent=False),
        _base_trip(demo=False, alertLevel=2),
    ):
        assert alerts_mod.fire(consent_trip, 3, "Emergency reason", now=1700000000) is True
        assert consent_trip["snsOutbox3"]["status"] == "SUPPRESSED_NO_CONSENT"
        assert sns_calls == []

    # 4. Level 3 with explicit emergencyConsent publishes SNS without exposing phone/email
    consent_trip = _base_trip(
        demo=False,
        alertLevel=2,
        emergencyConsent=True,
        emergencyContact="+919999999999",
    )
    assert alerts_mod.fire(consent_trip, 3, "Emergency reason", now=1700000000) is True
    assert len(sns_calls) == 1
    assert "+919999999999" not in sns_calls[0]["Message"]
    assert consent_trip["snsOutbox3"]["status"] == "DELIVERED"
    assert delivered_calls == [("trip-1", 3)]

    # 5. Missing SNS_TOPIC_ARN leaves status PENDING (never silently marked DELIVERED)
    sns_calls.clear()
    delivered_calls.clear()
    monkeypatch.setenv("SNS_TOPIC_ARN", "")
    no_topic_trip = _base_trip(demo=False, alertLevel=1, emergencyConsent=True)
    assert alerts_mod.fire(no_topic_trip, 2, "Squad alert", now=1700000000) is True
    assert no_topic_trip["snsOutbox2"]["status"] == "PENDING"
    assert sns_calls == []
    assert delivered_calls == []


def test_sns_failure_retries_on_next_tick_and_prevents_duplicate_delivery(monkeypatch):
    store_mod, _, _ = _load_store_and_handler(monkeypatch)
    alerts_mod = importlib.import_module("common.alerts")
    tick_mod = importlib.import_module("tick.handler")

    monkeypatch.setenv("BEDROCK_MODEL_ID", "")
    monkeypatch.setenv("SNS_TOPIC_ARN", "arn:aws:sns:ap-southeast-2:123456789012:alerts")

    now = _ts(14, 30)
    trip = _base_trip(
        tripId="retry-trip",
        etaAt=now - 25 * 60,
        plannedMinutes=20,
        alertLevel=1,
        nudgeAt=now - 15 * 60,
        squadAlertAt=None,
    )

    # Simulate DynamoDB state for atomic_escalate_trip, lease, and delivered transitions
    def fake_escalate(**kwargs):
        trip["alertLevel"] = kwargs["new_level"]
        trip["squadAlertAt"] = kwargs["now"]
        trip[f"snsOutbox{kwargs['new_level']}"] = dict(kwargs["outbox_entry"])
        return True

    def fake_claim(trip_id, level, ts, lease_seconds=60):
        entry = trip.get(f"snsOutbox{level}")
        if not entry or entry["status"] != "PENDING" or entry["leaseUntil"] > ts:
            return False
        entry["leaseUntil"] = ts + lease_seconds
        return True

    def fake_delivered(trip_id, level, ts, **kw):
        entry = trip.get(f"snsOutbox{level}")
        if not entry or entry["status"] != "PENDING":
            return False
        entry["status"] = "DELIVERED"
        entry["deliveredAt"] = ts
        return True

    monkeypatch.setattr(store_mod, "scan_on_the_way_trips", lambda: [trip])
    monkeypatch.setattr(store_mod, "atomic_escalate_trip", fake_escalate)
    monkeypatch.setattr(store_mod, "claim_notification_lease", fake_claim)
    monkeypatch.setattr(store_mod, "mark_notification_delivered", fake_delivered)

    # Tick 1: SNS fails -> level 2 recorded, outbox remains PENDING (not DELIVERED)
    publish_attempts = []

    class FailingSNS:
        def publish(self, **kwargs):
            publish_attempts.append("fail")
            raise RuntimeError("SNS transient error")

    monkeypatch.setattr(alerts_mod, "_get_sns_client", lambda: FailingSNS())
    monkeypatch.setattr(tick_mod.time, "time", lambda: now)

    res1 = tick_mod.lambda_handler({}, None)
    assert res1 == {"checked": 1, "escalated": 1, "retried": 0, "errors": 0}
    assert trip["alertLevel"] == 2
    assert trip["snsOutbox2"]["status"] == "PENDING"

    # Concurrent tick within 60s lease -> lease blocks duplicate attempt
    res_concurrent = tick_mod.lambda_handler({}, None)
    assert res_concurrent == {"checked": 1, "escalated": 0, "retried": 0, "errors": 0}
    assert len(publish_attempts) == 1

    # Tick 2 (65s later, lease expired): SNS succeeds -> outbox transitions to DELIVERED
    class WorkingSNS:
        def publish(self, **kwargs):
            publish_attempts.append("ok")

    monkeypatch.setattr(alerts_mod, "_get_sns_client", lambda: WorkingSNS())
    monkeypatch.setattr(tick_mod.time, "time", lambda: now + 65)

    res2 = tick_mod.lambda_handler({}, None)
    assert res2 == {"checked": 1, "escalated": 0, "retried": 1, "errors": 0}
    assert trip["snsOutbox2"]["status"] == "DELIVERED"
    assert len(publish_attempts) == 2

    # Tick 3: already DELIVERED -> never duplicates SNS
    res3 = tick_mod.lambda_handler({}, None)
    assert res3 == {"checked": 1, "escalated": 0, "retried": 0, "errors": 0}
    assert len(publish_attempts) == 2


def test_tick_handler_partial_failure_isolation(monkeypatch):
    store_mod, _, _ = _load_store_and_handler(monkeypatch)
    tick_mod = importlib.import_module("tick.handler")

    now = _ts(14, 30)
    bad_trip = {"tripId": "bad-trip"}  # missing etaAt/plannedMinutes -> raises KeyError
    good_trip = _base_trip(
        tripId="good-trip",
        etaAt=now - 15 * 60,
        plannedMinutes=20,
        alertLevel=0,
        nudgeAt=None,
    )

    monkeypatch.setattr(store_mod, "scan_on_the_way_trips", lambda: [bad_trip, good_trip])
    monkeypatch.setenv("BEDROCK_MODEL_ID", "")
    monkeypatch.setenv("SNS_TOPIC_ARN", "")
    monkeypatch.setattr(store_mod, "atomic_escalate_trip", lambda **kw: True)
    monkeypatch.setattr(tick_mod.time, "time", lambda: now)

    summary = tick_mod.lambda_handler({}, None)
    assert summary == {"checked": 2, "escalated": 1, "retried": 0, "errors": 1}


def test_retry_coverage_across_all_alert_levels_and_suppressed_states(monkeypatch):
    store_mod, _, _ = _load_store_and_handler(monkeypatch)
    alerts_mod = importlib.import_module("common.alerts")
    tick_mod = importlib.import_module("tick.handler")

    monkeypatch.setenv("BEDROCK_MODEL_ID", "")
    monkeypatch.setenv("SNS_TOPIC_ARN", "arn:aws:sns:ap-southeast-2:123456789012:alerts")
    now = _ts(14, 30)

    sent = []

    class FakeSNS:
        def publish(self, **kwargs):
            sent.append(kwargs["Message"])

    monkeypatch.setattr(alerts_mod, "_get_sns_client", lambda: FakeSNS())
    monkeypatch.setattr(store_mod, "claim_notification_lease", lambda trip_id, lvl, ts: True)
    monkeypatch.setattr(store_mod, "mark_notification_delivered", lambda trip_id, lvl, ts, **kw: True)
    monkeypatch.setattr(tick_mod.time, "time", lambda: now)

    # Trips at alertLevel 0, 1, 2, 3 (not due for new escalation) with PENDING outbox items
    t0 = _base_trip(tripId="t0", etaAt=now + 600, alertLevel=0)
    t0["snsOutbox1"] = {"level": 1, "kind": "NUDGE", "message": "m0", "status": "PENDING", "leaseUntil": 0}

    t1 = _base_trip(tripId="t1", etaAt=now - 600, alertLevel=1, nudgeAt=now - 60)
    t1["snsOutbox1"] = {"level": 1, "kind": "NUDGE", "message": "m1", "status": "PENDING", "leaseUntil": 0}

    t2 = _base_trip(tripId="t2", etaAt=now - 1200, alertLevel=2, nudgeAt=now - 900, squadAlertAt=now - 60)
    t2["snsOutbox2"] = {"level": 2, "kind": "SQUAD_ALERT", "message": "m2", "status": "PENDING", "leaseUntil": 0}

    t3 = _base_trip(
        tripId="t3",
        etaAt=now - 3000,
        alertLevel=3,
        nudgeAt=now - 2400,
        squadAlertAt=now - 1800,
        emergencyAt=now - 60,
        emergencyConsent=True,
        emergencyContact="+919876543210",
    )
    t3["snsOutbox3"] = {"level": 3, "kind": "EMERGENCY", "message": "m3", "status": "PENDING", "leaseUntil": 0}

    # Suppressed states must never be delivered
    t_sup = _base_trip(tripId="t_sup", etaAt=now + 600, alertLevel=3, emergencyConsent=False)
    t_sup["snsOutbox1"] = {"level": 1, "kind": "NUDGE", "message": "s1", "status": "SUPPRESSED_DEMO", "leaseUntil": 0}
    t_sup["snsOutbox3"] = {"level": 3, "kind": "EMERGENCY", "message": "s3", "status": "SUPPRESSED_NO_CONSENT", "leaseUntil": 0}

    monkeypatch.setattr(store_mod, "scan_on_the_way_trips", lambda: [t0, t1, t2, t3, t_sup])
    summary = tick_mod.lambda_handler({}, None)

    assert summary == {"checked": 5, "escalated": 0, "retried": 4, "errors": 0}
    assert len(sent) == 4


def test_level_3_never_delivered_before_pending_level_2(monkeypatch):
    store_mod, _, _ = _load_store_and_handler(monkeypatch)
    alerts_mod = importlib.import_module("common.alerts")

    monkeypatch.setenv("SNS_TOPIC_ARN", "arn:aws:sns:ap-southeast-2:123456789012:alerts")
    now = _ts(14, 30)

    trip = _base_trip(tripId="order-trip", alertLevel=3, emergencyConsent=True)
    trip["snsOutbox2"] = {"level": 2, "kind": "SQUAD_ALERT", "message": "l2", "status": "PENDING", "leaseUntil": 0}
    trip["snsOutbox3"] = {"level": 3, "kind": "EMERGENCY", "message": "l3", "status": "PENDING", "leaseUntil": 0}

    published_levels = []

    class FailingLevel2SNS:
        def publish(self, **kwargs):
            published_levels.append(kwargs["Message"])
            if "[SQUAD_ALERT]" in kwargs["Message"]:
                raise RuntimeError("Transient SNS failure on level 2")

    monkeypatch.setattr(alerts_mod, "_get_sns_client", lambda: FailingLevel2SNS())
    monkeypatch.setattr(store_mod, "claim_notification_lease", lambda trip_id, lvl, ts: True)
    monkeypatch.setattr(store_mod, "mark_notification_delivered", lambda trip_id, lvl, ts, **kw: True)

    delivered = alerts_mod.deliver_pending(trip, now=now)
    assert delivered == 0
    # Level 3 must NOT be attempted while level 2 failed/remains PENDING
    assert len(published_levels) == 1
    assert "[SQUAD_ALERT]" in published_levels[0]
    assert trip["snsOutbox2"]["status"] == "PENDING"
    assert trip["snsOutbox3"]["status"] == "PENDING"


def test_crash_after_sns_publish_retries_at_least_once_after_lease_expiry(monkeypatch):
    store_mod, _, _ = _load_store_and_handler(monkeypatch)
    alerts_mod = importlib.import_module("common.alerts")

    monkeypatch.setenv("SNS_TOPIC_ARN", "arn:aws:sns:ap-southeast-2:123456789012:alerts")
    now = _ts(14, 30)

    trip = _base_trip(tripId="crash-trip", alertLevel=2)
    trip["snsOutbox2"] = {"level": 2, "kind": "SQUAD_ALERT", "message": "l2", "status": "PENDING", "leaseUntil": 0}

    def fake_claim(trip_id, level, ts, lease_seconds=60):
        entry = trip[f"snsOutbox{level}"]
        if entry["status"] != "PENDING" or entry["leaseUntil"] > ts:
            return False
        entry["leaseUntil"] = ts + lease_seconds
        return True

    def fake_delivered(trip_id, level, ts, **kw):
        trip[f"snsOutbox{level}"]["status"] = "DELIVERED"
        return True

    sns_accepts = []

    class CrashBeforeMarkSNS:
        def publish(self, **kwargs):
            sns_accepts.append("accepted")
            # Simulate Lambda crash right after SNS accepts message, before mark_notification_delivered

    monkeypatch.setattr(alerts_mod, "_get_sns_client", lambda: CrashBeforeMarkSNS())
    monkeypatch.setattr(store_mod, "claim_notification_lease", fake_claim)
    monkeypatch.setattr(
        store_mod,
        "mark_notification_delivered",
        lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("Simulated crash before mark_delivered")),
    )

    # First attempt: SNS accepts, then crash prevents marking DELIVERED
    try:
        alerts_mod.deliver_pending(trip, now=now)
    except RuntimeError:
        pass
    assert len(sns_accepts) == 1
    assert trip["snsOutbox2"]["status"] == "PENDING"

    # After 60s lease expires, next tick retries (at-least-once delivery) and marks DELIVERED
    monkeypatch.setattr(store_mod, "mark_notification_delivered", fake_delivered)
    assert alerts_mod.deliver_pending(trip, now=now + 61) == 1
    assert len(sns_accepts) == 2
    assert trip["snsOutbox2"]["status"] == "DELIVERED"


def test_emergency_phone_validation_and_privacy(monkeypatch):
    store_mod, handler_mod, _ = _load_store_and_handler(monkeypatch)

    saved_squads = {}

    def fake_create_squad(squad_name, name, contact, consent):
        saved_squads["ABC234"] = {
            "squadCode": "ABC234",
            "squadName": squad_name,
            "createdAt": 1700000000,
            "members": [
                {
                    "memberId": "m1",
                    "name": name,
                    "emergencyContact": contact,
                    "emergencyConsent": consent,
                    "notTravelling": False,
                }
            ],
        }
        return {"squadCode": "ABC234", "memberId": "m1"}

    monkeypatch.setattr(store_mod, "create_squad", fake_create_squad)
    monkeypatch.setattr(store_mod, "get_squad", lambda code: saved_squads.get(code))
    monkeypatch.setattr(store_mod, "get_trips_by_squad", lambda code, limit=100: [])

    # Invalid phone numbers are rejected with 400
    for bad_contact in ("9876543210", "parent@example.com", "+91123", "+0123456789"):
        resp = handler_mod.lambda_handler(
            {
                "routeKey": "POST /squads",
                "body": json.dumps(
                    {
                        "squadName": "NYE Crew",
                        "name": "Aman",
                        "emergencyContact": bad_contact,
                        "emergencyConsent": True,
                    }
                ),
            },
            None,
        )
        assert resp["statusCode"] == 400

    # Valid formatted phone number is normalized and never leaked by GET /squads/{code}
    ok_resp = handler_mod.lambda_handler(
        {
            "routeKey": "POST /squads",
            "body": json.dumps(
                {
                    "squadName": "NYE Crew",
                    "name": "Aman",
                    "emergencyContact": "+91 98765-43210",
                    "emergencyConsent": True,
                }
            ),
        },
        None,
    )
    assert ok_resp["statusCode"] == 200
    assert saved_squads["ABC234"]["members"][0]["emergencyContact"] == "+919876543210"

    get_resp = handler_mod.lambda_handler(
        {"routeKey": "GET /squads/{code}", "pathParameters": {"code": "ABC234"}},
        None,
    )
    assert get_resp["statusCode"] == 200
    assert "+919876543210" not in get_resp["body"]
    assert "9876543210" not in get_resp["body"]
    assert "m1" not in get_resp["body"]


def test_emergency_simulated_sms_sink_consent_missing_phone_and_duplicate_suppression(
    monkeypatch, caplog
):
    store_mod, _, _ = _load_store_and_handler(monkeypatch)
    alerts_mod = importlib.import_module("common.alerts")

    monkeypatch.setenv("SNS_TOPIC_ARN", "")
    monkeypatch.setattr(store_mod, "atomic_escalate_trip", lambda **kw: True)
    monkeypatch.setattr(store_mod, "claim_notification_lease", lambda trip_id, lvl, ts: True)
    monkeypatch.setattr(store_mod, "mark_notification_delivered", lambda trip_id, lvl, ts, **kw: True)

    sim_calls = []
    orig_sim = alerts_mod.simulate_emergency_sms

    def spy_sim(trip, message, ts):
        res = orig_sim(trip, message, ts)
        sim_calls.append((message, res))
        return res

    monkeypatch.setattr(alerts_mod, "simulate_emergency_sms", spy_sim)

    # 1. Missing phone number even with consent -> SUPPRESSED_NO_CONTACT, no simulated SMS
    no_phone = _base_trip(
        tripId="t-no-phone",
        squadName="Winter Crew",
        alertLevel=2,
        emergencyConsent=True,
        emergencyContact="",
    )
    assert alerts_mod.fire(no_phone, 3, "Past ETA", now=1700000000) is True
    assert no_phone["snsOutbox3"]["status"] == "SUPPRESSED_NO_CONTACT"
    assert no_phone["emergencyNotificationStatus"] == "SUPPRESSED_NO_CONTACT"
    assert sim_calls == []

    # 2. Missing consent with phone number -> SUPPRESSED_NO_CONSENT, no simulated SMS
    no_consent = _base_trip(
        tripId="t-no-consent",
        squadName="Winter Crew",
        alertLevel=2,
        emergencyConsent=False,
        emergencyContact="+919876543210",
    )
    assert alerts_mod.fire(no_consent, 3, "Past ETA", now=1700000000) is True
    assert no_consent["snsOutbox3"]["status"] == "SUPPRESSED_NO_CONSENT"
    assert sim_calls == []

    # 3. Valid consent + phone number -> simulated SMS sink fires ONCE with squadName & traveller name
    caplog.clear()
    with caplog.at_level("INFO"):
        valid = _base_trip(
            tripId="t-valid",
            squadName="Winter Crew",
            memberName="Aman",
            alertLevel=2,
            emergencyConsent=True,
            emergencyContact="+919876543210",
        )
        assert alerts_mod.fire(valid, 3, "Aman is 45 minutes past ETA.", now=1700000000) is True
        assert valid["snsOutbox3"]["status"] == "DELIVERED"
        assert valid["snsOutbox3"]["deliveryChannel"] == "SIMULATED_SMS"
        assert valid["snsOutbox3"]["simulated"] is True
        assert valid["emergencyNotificationStatus"] == "SIMULATED_DELIVERED"
        assert len(sim_calls) == 1
        msg = sim_calls[0][0]
        assert "Aman" in msg
        assert "Winter Crew" in msg
        assert "Please check on Aman" in msg
        # Full phone number must never appear in logs
        assert "+919876543210" not in caplog.text
        assert "****3210" in caplog.text

        # Duplicate deliver_pending or fire must not send a second simulated SMS
        assert alerts_mod.deliver_pending(valid, now=1700000100) == 0
        assert alerts_mod.fire(valid, 3, "Duplicate", now=1700000100) is False
        assert len(sim_calls) == 1




