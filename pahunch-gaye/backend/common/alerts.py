"""In-app event recording, simulated emergency SMS sink, and SNS outbox delivery."""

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


def _mask_phone(phone: str) -> str:
    """Mask phone number for internal logs (e.g. +919876543210 -> ****3210)."""
    cleaned = str(phone or "").strip()
    if len(cleaned) <= 4:
        return "****"
    return f"****{cleaned[-4:]}"


def build_emergency_message(trip: dict, reason: str) -> str:
    """Build a clear emergency check-in request with traveller name and squad name."""
    member_name = trip.get("memberName", "A squad member")
    squad_label = trip.get("squadName") or f"Squad {trip.get('squadCode', '')}"
    return (
        f"[EMERGENCY] {member_name} from {squad_label} has not checked in past their ETA. "
        f"{reason} Please check on {member_name}."
    )


def simulate_emergency_sms(trip: dict, message: str, ts: int) -> dict:
    """Simulated SMS notification sink (never sends real SMS or creates paid subscriptions)."""
    masked = _mask_phone(trip.get("emergencyContact", ""))
    logger.info(
        "[SIMULATED_SMS_SINK] trip=%s recipient=%s status=SIMULATED_DELIVERED message=%s",
        trip.get("tripId"),
        masked,
        message,
    )
    return {
        "channel": "SIMULATED_SMS",
        "status": "SIMULATED_DELIVERED",
        "simulated": True,
        "at": ts,
    }


def _initial_outbox_status(trip: dict, level: int) -> str:
    if trip.get("demo"):
        return "SUPPRESSED_DEMO"
    if level == 3:
        if trip.get("emergencyConsent") is not True:
            return "SUPPRESSED_NO_CONSENT"
        if not str(trip.get("emergencyContact") or "").strip():
            return "SUPPRESSED_NO_CONTACT"
    return "PENDING"


def fire(trip: dict, level: int, reason: str, now: int | None = None) -> bool:
    """Atomically record an escalation event + outbox entry, then attempt delivery.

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
    initial_status = _initial_outbox_status(trip, level)
    outbox_entry = {
        "level": level,
        "kind": kind,
        "message": message,
        "status": initial_status,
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

    if level == 3 and initial_status != "PENDING":
        trip["emergencyNotificationStatus"] = initial_status
        logger.info(
            "Emergency notification suppressed: trip=%s status=%s",
            trip.get("tripId"),
            initial_status,
        )

    # Keep local trip copy in sync so deliver_pending can process it immediately.
    trip[f"snsOutbox{level}"] = outbox_entry
    trip["alertLevel"] = level
    deliver_pending(trip, now=ts)
    return True


def deliver_pending(trip: dict, now: int | None = None) -> int:
    """Attempt delivery of any PENDING outbox notifications for a trip.

    Uses atomic lease claiming so concurrent Lambda invocations cannot duplicate
    notifications. Level 3 uses the simulated SMS sink (and optional SNS topic if
    configured) only when explicit consent and a phone number exist.
    """
    ts = int(now if now is not None else time.time())
    if trip.get("demo"):
        return 0

    topic_arn = os.environ.get("SNS_TOPIC_ARN", "").strip()
    delivered_count = 0

    for level in (1, 2, 3):
        entry = trip.get(f"snsOutbox{level}")
        if not isinstance(entry, dict) or entry.get("status") != "PENDING":
            continue

        if level == 3:
            if trip.get("emergencyConsent") is not True:
                continue
            if not str(trip.get("emergencyContact") or "").strip():
                continue
        elif not topic_arn:
            # Levels 1 & 2 only publish when SNS_TOPIC_ARN is configured.
            continue

        if not store.claim_notification_lease(trip["tripId"], level, ts):
            # Another worker holds the lease for this level; do not deliver higher levels out of order.
            break

        kind = entry.get("kind") or LEVEL_META[level][0]
        message = entry.get("message", "")
        member_name = trip.get("memberName", "A squad member")
        squad_code = trip.get("squadCode", "")

        try:
            if level == 3:
                emergency_body = build_emergency_message(trip, message)
                simulate_emergency_sms(trip, emergency_body, ts)
                if topic_arn:
                    _get_sns_client().publish(
                        TopicArn=topic_arn,
                        Subject="Pahunch Gaye? emergency alert",
                        Message=emergency_body,
                    )
                store.mark_notification_delivered(
                    trip["tripId"],
                    level,
                    ts,
                    delivery_channel="SIMULATED_SMS",
                    simulated=True,
                )
                entry["status"] = "DELIVERED"
                entry["deliveryChannel"] = "SIMULATED_SMS"
                entry["simulated"] = True
                trip["emergencyNotificationStatus"] = "SIMULATED_DELIVERED"
                delivered_count += 1
            else:
                body = f"[{kind}] Squad {squad_code} — {member_name}: {message}"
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
                "Notification delivery failed for trip %s level %d (will retry): %s",
                trip.get("tripId"),
                level,
                exc,
            )
            break

    return delivered_count
