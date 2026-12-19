"""DynamoDB persistence helpers for Pahunch Gaye?."""

from decimal import Decimal
import os
import secrets
import time
import uuid

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

SQUAD_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
SEVEN_DAYS_SECONDS = 7 * 24 * 60 * 60

_dynamodb = None
_dynamodb_client = None


def _get_dynamodb():
    global _dynamodb
    if _dynamodb is None:
        region = os.environ.get("APP_REGION") or os.environ.get("AWS_REGION", "ap-southeast-2")
        _dynamodb = boto3.resource("dynamodb", region_name=region)
    return _dynamodb


class ActiveTripExistsError(Exception):
    """Raised when a member already has an active ON_THE_WAY trip."""


def _get_dynamodb_client():
    global _dynamodb_client
    if _dynamodb_client is None:
        region = os.environ.get("APP_REGION") or os.environ.get("AWS_REGION", "ap-southeast-2")
        _dynamodb_client = boto3.client("dynamodb", region_name=region)
    return _dynamodb_client


def _squads_table():
    return _get_dynamodb().Table(os.environ["SQUADS_TABLE"])


def _trips_table():
    return _get_dynamodb().Table(os.environ["TRIPS_TABLE"])


def from_ddb(value):
    """Recursively convert DynamoDB Decimal values into int or float."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, list):
        return [from_ddb(v) for v in value]
    if isinstance(value, dict):
        return {k: from_ddb(v) for k, v in value.items()}
    return value


def _generate_squad_code() -> str:
    return "".join(secrets.choice(SQUAD_CODE_ALPHABET) for _ in range(6))


def create_squad(
    squad_name: str,
    member_name: str,
    emergency_contact: str = "",
    emergency_consent: bool = False,
) -> dict:
    """Create a new squad with a unique 6-char code and its first member."""
    now = int(time.time())
    member_id = str(uuid.uuid4())
    member = {
        "memberId": member_id,
        "name": member_name,
        "emergencyContact": emergency_contact,
        "emergencyConsent": bool(emergency_consent and emergency_contact),
        "notTravelling": False,
    }
    table = _squads_table()

    for _ in range(5):
        squad_code = _generate_squad_code()
        item = {
            "squadCode": squad_code,
            "squadName": squad_name,
            "createdAt": now,
            "members": [member],
        }
        try:
            table.put_item(
                Item=item,
                ConditionExpression="attribute_not_exists(squadCode)",
            )
            return {"squadCode": squad_code, "memberId": member_id}
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                continue
            raise

    raise RuntimeError("Failed to generate a unique squad code")


def get_squad(squad_code: str) -> dict | None:
    """Fetch a squad by code, or None if not found."""
    resp = _squads_table().get_item(Key={"squadCode": squad_code})
    item = resp.get("Item")
    return from_ddb(item) if item else None


def join_squad(
    squad_code: str,
    member_name: str,
    emergency_contact: str = "",
    emergency_consent: bool = False,
) -> dict | None:
    """Add a new member to an existing squad. Returns None if squad does not exist."""
    member_id = str(uuid.uuid4())
    member = {
        "memberId": member_id,
        "name": member_name,
        "emergencyContact": emergency_contact,
        "emergencyConsent": bool(emergency_consent and emergency_contact),
        "notTravelling": False,
    }
    try:
        _squads_table().update_item(
            Key={"squadCode": squad_code},
            UpdateExpression="SET members = list_append(if_not_exists(members, :empty), :new_member)",
            ConditionExpression="attribute_exists(squadCode)",
            ExpressionAttributeValues={
                ":empty": [],
                ":new_member": [member],
            },
        )
        return {"memberId": member_id}
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return None
        raise


def update_member_not_travelling(squad_code: str, member_id: str, not_travelling: bool) -> bool:
    """Atomically update a member's notTravelling flag without overwriting concurrent joins."""
    table = _squads_table()
    for _ in range(3):
        squad = get_squad(squad_code)
        if not squad:
            return False

        idx = next(
            (i for i, m in enumerate(squad.get("members", [])) if m.get("memberId") == member_id),
            None,
        )
        if idx is None:
            return False

        try:
            table.update_item(
                Key={"squadCode": squad_code},
                UpdateExpression=f"SET members[{idx}].notTravelling = :val",
                ConditionExpression=f"members[{idx}].memberId = :mid",
                ExpressionAttributeValues={
                    ":val": bool(not_travelling),
                    ":mid": member_id,
                },
            )
            return True
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                continue
            raise

    return False


def get_trips_by_squad(squad_code: str, limit: int = 30) -> list[dict]:
    """Return trips for a squad ordered newest first, up to `limit`."""
    resp = _trips_table().query(
        IndexName="bySquad",
        KeyConditionExpression=Key("squadCode").eq(squad_code),
        ScanIndexForward=False,
        Limit=limit,
    )
    return [from_ddb(item) for item in resp.get("Items", [])]


def get_active_trip_for_member(squad_code: str, member_id: str) -> dict | None:
    """Return the member's active ON_THE_WAY trip in this squad if one exists."""
    trips = get_trips_by_squad(squad_code, limit=100)
    for trip in trips:
        if trip.get("memberId") == member_id and trip.get("status") == "ON_THE_WAY":
            return trip
    return None


def create_trip(
    squad_code: str,
    member: dict,
    mode: str,
    eta_minutes: int,
    demo: bool = False,
) -> dict:
    """Atomically create a new ON_THE_WAY trip and lock the member's activeTripId."""
    now = int(time.time())
    trip_id = str(uuid.uuid4())
    eta_at = now + eta_minutes * 60
    member_id = member["memberId"]

    squad = get_squad(squad_code)
    if not squad:
        raise ValueError("Squad not found")
    idx = next(
        (i for i, m in enumerate(squad.get("members", [])) if m.get("memberId") == member_id),
        None,
    )
    if idx is None:
        raise ValueError("Member not found in squad")

    item = {
        "tripId": trip_id,
        "squadCode": squad_code,
        "squadName": squad.get("squadName", ""),
        "memberId": member_id,
        "memberName": member["name"],
        "mode": mode,
        "createdAt": now,
        "startedAt": now,
        "etaAt": eta_at,
        "plannedMinutes": eta_minutes,
        "demo": bool(demo),
        "status": "ON_THE_WAY",
        "alertLevel": 0,
        "nudgeAt": None,
        "squadAlertAt": None,
        "emergencyAt": None,
        "safeAt": None,
        "events": [],
        "emergencyContact": member.get("emergencyContact", ""),
        "emergencyConsent": bool(member.get("emergencyConsent", False)),
        "ttl": now + SEVEN_DAYS_SECONDS,
    }

    from boto3.dynamodb.types import TypeSerializer

    serializer = TypeSerializer()
    serialized_item = {k: serializer.serialize(v) for k, v in item.items()}

    try:
        _get_dynamodb_client().transact_write_items(
            TransactItems=[
                {
                    "Put": {
                        "TableName": os.environ["TRIPS_TABLE"],
                        "Item": serialized_item,
                        "ConditionExpression": "attribute_not_exists(tripId)",
                    }
                },
                {
                    "Update": {
                        "TableName": os.environ["SQUADS_TABLE"],
                        "Key": {"squadCode": {"S": squad_code}},
                        "UpdateExpression": (
                            f"SET members[{idx}].activeTripId = :tid, "
                            f"members[{idx}].notTravelling = :false"
                        ),
                        "ConditionExpression": (
                            f"members[{idx}].memberId = :mid AND "
                            f"attribute_not_exists(members[{idx}].activeTripId)"
                        ),
                        "ExpressionAttributeValues": {
                            ":tid": {"S": trip_id},
                            ":false": {"BOOL": False},
                            ":mid": {"S": member_id},
                        },
                    }
                },
            ]
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "TransactionCanceledException":
            reasons = exc.response.get("CancellationReasons") or []
            if any(r.get("Code") == "ConditionalCheckFailed" for r in reasons) or not reasons:
                raise ActiveTripExistsError("Member already has an active trip") from exc
        raise

    return {"tripId": trip_id}


def get_trip(trip_id: str) -> dict | None:
    """Fetch a trip by ID, or None if not found."""
    resp = _trips_table().get_item(Key={"tripId": trip_id})
    item = resp.get("Item")
    return from_ddb(item) if item else None


def _clear_member_active_trip(squad_code: str, member_id: str, trip_id: str) -> None:
    """Clear a member's activeTripId if it still references trip_id."""
    squad = get_squad(squad_code)
    if not squad:
        return
    idx = next(
        (i for i, m in enumerate(squad.get("members", [])) if m.get("memberId") == member_id),
        None,
    )
    if idx is None:
        return
    try:
        _squads_table().update_item(
            Key={"squadCode": squad_code},
            UpdateExpression=f"REMOVE members[{idx}].activeTripId",
            ConditionExpression=(
                f"members[{idx}].memberId = :mid AND members[{idx}].activeTripId = :tid"
            ),
            ExpressionAttributeValues={
                ":mid": member_id,
                ":tid": trip_id,
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise


def mark_trip_safe(trip_id: str, now: int) -> None:
    """Mark a trip SAFE idempotently and clear the member's activeTripId lock."""
    trip = get_trip(trip_id)
    try:
        _trips_table().update_item(
            Key={"tripId": trip_id},
            UpdateExpression="SET #st = :safe, safeAt = :now",
            ConditionExpression="attribute_exists(tripId) AND #st = :on_way",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":safe": "SAFE",
                ":on_way": "ON_THE_WAY",
                ":now": now,
            },
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise

    if trip and trip.get("squadCode") and trip.get("memberId"):
        _clear_member_active_trip(trip["squadCode"], trip["memberId"], trip_id)


def extend_trip(trip_id: str, new_eta_at: int) -> bool:
    """Move etaAt forward and reset all escalation state.

    Returns False if the trip does not exist or is no longer ON_THE_WAY.
    """
    try:
        _trips_table().update_item(
            Key={"tripId": trip_id},
            UpdateExpression=(
                "SET etaAt = :eta, alertLevel = :zero, "
                "nudgeAt = :null, squadAlertAt = :null, emergencyAt = :null"
            ),
            ConditionExpression="attribute_exists(tripId) AND #st = :on_way",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":eta": new_eta_at,
                ":zero": 0,
                ":null": None,
                ":on_way": "ON_THE_WAY",
            },
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def atomic_escalate_trip(
    trip_id: str,
    expected_alert_level: int,
    new_level: int,
    ts_field: str,
    now: int,
    event: dict,
    outbox_entry: dict | None = None,
) -> bool:
    """Atomically advance a trip's alertLevel if still ON_THE_WAY at expected_alert_level.

    Returns True if the transition succeeded, False if another execution already updated it.
    """
    update_expr = (
        f"SET alertLevel = :new_level, {ts_field} = :now, "
        "events = list_append(if_not_exists(events, :empty), :new_event)"
    )
    expr_values = {
        ":new_level": new_level,
        ":now": now,
        ":empty": [],
        ":new_event": [event],
        ":on_way": "ON_THE_WAY",
        ":expected": expected_alert_level,
    }
    if outbox_entry is not None:
        update_expr += f", snsOutbox{new_level} = :outbox"
        expr_values[":outbox"] = outbox_entry

    try:
        _trips_table().update_item(
            Key={"tripId": trip_id},
            UpdateExpression=update_expr,
            ConditionExpression=(
                "attribute_exists(tripId) AND #st = :on_way AND alertLevel = :expected"
            ),
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues=expr_values,
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def claim_notification_lease(trip_id: str, level: int, now: int, lease_seconds: int = 60) -> bool:
    """Atomically claim a short-lived delivery lease for a PENDING outbox notification."""
    field = f"snsOutbox{level}"
    try:
        _trips_table().update_item(
            Key={"tripId": trip_id},
            UpdateExpression=f"SET {field}.leaseUntil = :lease_until",
            ConditionExpression=(
                f"attribute_exists(tripId) AND {field}.#st = :pending AND {field}.leaseUntil <= :now"
            ),
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues={
                ":lease_until": now + lease_seconds,
                ":pending": "PENDING",
                ":now": now,
            },
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def mark_notification_delivered(
    trip_id: str,
    level: int,
    now: int,
    delivery_channel: str = "SNS_TOPIC",
    simulated: bool = False,
) -> bool:
    """Mark a PENDING outbox notification as DELIVERED after delivery succeeds."""
    field = f"snsOutbox{level}"
    update_expr = (
        f"SET {field}.#st = :delivered, {field}.deliveredAt = :now, "
        f"{field}.deliveryChannel = :channel, {field}.simulated = :sim"
    )
    expr_values = {
        ":delivered": "DELIVERED",
        ":pending": "PENDING",
        ":now": now,
        ":channel": delivery_channel,
        ":sim": bool(simulated),
    }
    if level == 3:
        update_expr += ", emergencyNotificationStatus = :em_status"
        expr_values[":em_status"] = "SIMULATED_DELIVERED" if simulated else "DELIVERED"

    try:
        _trips_table().update_item(
            Key={"tripId": trip_id},
            UpdateExpression=update_expr,
            ConditionExpression=f"attribute_exists(tripId) AND {field}.#st = :pending",
            ExpressionAttributeNames={"#st": "status"},
            ExpressionAttributeValues=expr_values,
        )
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def scan_on_the_way_trips() -> list[dict]:
    """Scan TripsTable with pagination for all ON_THE_WAY trips."""
    table = _trips_table()
    items = []
    kwargs = {"FilterExpression": Attr("status").eq("ON_THE_WAY")}

    while True:
        resp = table.scan(**kwargs)
        items.extend(from_ddb(item) for item in resp.get("Items", []))
        last_key = resp.get("LastEvaluatedKey")
        if not last_key:
            break
        kwargs["ExclusiveStartKey"] = last_key

    return items
