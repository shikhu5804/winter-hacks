"""Scheduled 1-minute tick Lambda for evaluating ON_THE_WAY trips."""

import logging
import time

from common import ai, alerts, engine, store

logger = logging.getLogger()
logger.setLevel(logging.INFO)


def lambda_handler(event, context):
    """Scan active trips, evaluate escalation rules, and retry pending notifications."""
    now = int(time.time())
    trips = store.scan_on_the_way_trips()

    checked = 0
    escalated = 0
    retried = 0
    errors = 0

    for trip in trips:
        checked += 1
        try:
            decision = engine.decide(trip, now)
            level = decision["level"]
            if level >= 1:
                reason = ai.explain(level, decision["facts"])
                if alerts.fire(trip, level, reason, now=now):
                    escalated += 1
                else:
                    retried += alerts.deliver_pending(trip, now=now)
            else:
                retried += alerts.deliver_pending(trip, now=now)
        except Exception:
            errors += 1
            logger.exception("Error processing trip %s", trip.get("tripId"))

    logger.info(
        "Tick summary: checked=%d escalated=%d retried=%d errors=%d",
        checked,
        escalated,
        retried,
        errors,
    )
    return {"checked": checked, "escalated": escalated, "retried": retried, "errors": errors}
