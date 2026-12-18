"""In-app event recording and reliable SNS outbox delivery for Pahunch Gaye?."""

import logging
import os
import time

import boto3

from common import store

logger = logging.getLogger(__name__)

LEVEL_META = {
    1: ("NUDGE", "nudgeAt"),
    2: ("SQUAD_ALERT", "squadAlertAt"),
    3: ("EMERGENCY", "emergencyAt"),
}


def _get_sns_client():
    region = os.environ.get("APP_REGION") or os.environ.get("AWS_REGION", "ap-southeast-2")
    return boto3.client("sns", region_name=region)


def _initial_outbox_status(trip: dict, level: int) -> str:
    if trip.get("demo"):
        return "SUPPRESSED_DEMO"
    if level == 3 and trip.get("emergencyConsent") is not True:
        return "SUPPRESSED_NO_CONSENT"
    return "PENDING"


def fire(trip: dict, level: int, reason: str, now: int | None = None) -> bool:
    """Atomically record an escalation event + outbox entry, then attempt SNS delivery.

    Returns True if the escalation state transition succeeded, False otherwise.
    """
    if level not in LEVEL_META:
        return False

    expected_level = int(trip.get("alertLevel", 0))
    if expected_level >= level:
        return False

    kind, ts_field = LEVEL_META[level]
    ts = int(now if now is not None else time.time())
    message = (reason or "")[:200]
    event = {
        "at": ts,
        "level": level,
        "kind": kind,
        "message": message,
    }
    outbox_entry = {
        "level": level,
        "kind": kind,
        "message": message,
        "status": _initial_outbox_status(trip, level),
        "leaseUntil": 0,
        "createdAt": ts,
    }

    updated = store.atomic_escalate_trip(
        trip_id=trip["tripId"],
        expected_alert_level=expected_level,
        new_level=level,
        ts_field=ts_field,
        now=ts,
        event=event,
        outbox_entry=outbox_entry,
    )
    if not updated:
        return False

    # Keep local trip copy in sync so deliver_pending can process it immediately.
    trip[f"snsOutbox{level}"] = outbox_entry
    trip["alertLevel"] = level
    deliver_pending(trip, now=ts)
    return True


def deliver_pending(trip: dict, now: int | None = None) -> int:
    """Attempt delivery of any PENDING outbox notifications for a trip.

    Uses atomic lease claiming so concurrent Lambda invocations cannot duplicate
    notifications, and only marks DELIVERED after SNS confirms publish success.
    Returns the number of notifications newly marked DELIVERED.
    """
    ts = int(now if now is not None else time.time())
    if trip.get("demo"):
        return 0

    topic_arn = os.environ.get("SNS_TOPIC_ARN", "").strip()
    if not topic_arn:
        return 0

    delivered_count = 0
    for level in (1, 2, 3):
        entry = trip.get(f"snsOutbox{level}")
        if not isinstance(entry, dict) or entry.get("status") != "PENDING":
            continue
        if level == 3 and trip.get("emergencyConsent") is not True:
            continue

        if not store.claim_notification_lease(trip["tripId"], level, ts):
            # Another worker holds the lease for this level; do not deliver higher levels out of order.
            break

        kind = entry.get("kind") or LEVEL_META[level][0]
        message = entry.get("message", "")
        member_name = trip.get("memberName", "A squad member")
        squad_code = trip.get("squadCode", "")
        body = f"[{kind}] Squad {squad_code} — {member_name}: {message}"

        try:
            _get_sns_client().publish(
                TopicArn=topic_arn,
                Subject="Pahunch Gaye? alert",
                Message=body,
            )
            store.mark_notification_delivered(trip["tripId"], level, ts)
            entry["status"] = "DELIVERED"
            delivered_count += 1
        except Exception as exc:
            # Leave status as PENDING (at-least-once delivery); stop here so higher levels
            # are not delivered ahead of an undelivered earlier level.
            logger.warning(
                "SNS publish failed for trip %s level %d (will retry): %s",
                trip.get("tripId"),
                level,
                exc,
            )
            break

    return delivered_count
