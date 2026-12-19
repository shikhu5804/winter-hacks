"""API Gateway HTTP API Lambda handler for Pahunch Gaye?."""

import base64
import json
import logging
import re
import time

from common import store
from common.engine import compute_all_safe, sanitize_squad, sanitize_trip

logger = logging.getLogger()
logger.setLevel(logging.INFO)

ALLOWED_MODES = {"cab", "auto", "bike", "walk", "other"}
PHONE_RE = re.compile(r"^\+[1-9]\d{6,14}$")


def _json_response(status_code: int, payload: dict) -> dict:
    return {
        "statusCode": status_code,
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(payload),
    }


def _error(status_code: int, message: str) -> dict:
    return _json_response(status_code, {"error": message})


def _parse_body(event: dict) -> dict | None:
    raw = event.get("body")
    if not raw:
        return {}
    if event.get("isBase64Encoded"):
        raw = base64.b64decode(raw).decode("utf-8")
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (ValueError, TypeError):
        return None


def _clean_name(value, label: str) -> tuple[str | None, str | None]:
    if not isinstance(value, str):
        return None, f"{label} must be a string"
    cleaned = value.strip()
    if not (1 <= len(cleaned) <= 30):
        return None, f"{label} must be 1 to 30 characters"
    return cleaned, None


def _clean_emergency_contact(value) -> tuple[str, str | None]:
    if value is None:
        return "", None
    if not isinstance(value, str):
        return "", "emergencyContact must be a string"
    cleaned = re.sub(r"[\s\-()]+", "", value.strip())
    if not cleaned:
        return "", None
    if not PHONE_RE.match(cleaned):
        return (
            "",
            "emergencyContact must be a valid phone number with country code (e.g. +919876543210)",
        )
    return cleaned, None


def _clean_int(value, label: str, min_val: int, max_val: int) -> tuple[int | None, str | None]:
    if isinstance(value, bool) or not isinstance(value, int):
        return None, f"{label} must be an integer"
    if not (min_val <= value <= max_val):
        return None, f"{label} must be between {min_val} and {max_val}"
    return value, None


def _find_member(squad: dict, member_id: str) -> dict | None:
    for m in squad.get("members", []):
        if m.get("memberId") == member_id:
            return m
    return None


def _handle_create_squad(body: dict) -> dict:
    squad_name, err = _clean_name(body.get("squadName"), "squadName")
    if err:
        return _error(400, err)
    name, err = _clean_name(body.get("name"), "name")
    if err:
        return _error(400, err)
    contact, err = _clean_emergency_contact(body.get("emergencyContact"))
    if err:
        return _error(400, err)
    consent = bool(body.get("emergencyConsent", False))

    result = store.create_squad(squad_name, name, contact, consent)
    return _json_response(200, result)


def _handle_join_squad(code: str, body: dict) -> dict:
    name, err = _clean_name(body.get("name"), "name")
    if err:
        return _error(400, err)
    contact, err = _clean_emergency_contact(body.get("emergencyContact"))
    if err:
        return _error(400, err)
    consent = bool(body.get("emergencyConsent", False))

    result = store.join_squad(code, name, contact, consent)
    if result is None:
        return _error(404, "Squad not found")
    return _json_response(200, result)


def _handle_get_squad(code: str) -> dict:
    squad = store.get_squad(code)
    if not squad:
        return _error(404, "Squad not found")

    all_trips = store.get_trips_by_squad(code, limit=100)
    all_safe = compute_all_safe(squad.get("members", []), all_trips)
    public_trips = [sanitize_trip(t) for t in all_trips[:30]]

    return _json_response(
        200,
        {
            "squad": sanitize_squad(squad),
            "trips": public_trips,
            "allSafe": all_safe,
        },
    )


def _handle_not_travelling(code: str, body: dict) -> dict:
    member_id = body.get("memberId")
    if not isinstance(member_id, str) or not member_id.strip():
        return _error(400, "memberId is required")
    member_id = member_id.strip()

    squad = store.get_squad(code)
    if not squad:
        return _error(404, "Squad not found")
    if not _find_member(squad, member_id):
        return _error(403, "Invalid memberId for this squad")

    if store.get_active_trip_for_member(code, member_id):
        return _error(400, "Cannot mark not travelling while an active trip is in progress")

    store.update_member_not_travelling(code, member_id, True)
    return _json_response(200, {"ok": True})


def _handle_create_trip(code: str, body: dict) -> dict:
    member_id = body.get("memberId")
    if not isinstance(member_id, str) or not member_id.strip():
        return _error(400, "memberId is required")
    member_id = member_id.strip()

    mode = body.get("mode")
    if not isinstance(mode, str) or mode.strip() not in ALLOWED_MODES:
        return _error(400, f"mode must be one of {sorted(ALLOWED_MODES)}")
    mode = mode.strip()

    eta_minutes, err = _clean_int(body.get("etaMinutes"), "etaMinutes", 1, 720)
    if err:
        return _error(400, err)

    demo = bool(body.get("demo", False))

    squad = store.get_squad(code)
    if not squad:
        return _error(404, "Squad not found")

    member = _find_member(squad, member_id)
    if not member:
        return _error(403, "Invalid memberId for this squad")

    if store.get_active_trip_for_member(code, member_id):
        return _error(400, "You already have an active trip")

    try:
        result = store.create_trip(code, member, mode, eta_minutes, demo=demo)
    except store.ActiveTripExistsError:
        return _error(400, "You already have an active trip")
    return _json_response(200, result)


def _handle_trip_safe(trip_id: str, body: dict) -> dict:
    member_id = body.get("memberId")
    if not isinstance(member_id, str) or not member_id.strip():
        return _error(400, "memberId is required")
    member_id = member_id.strip()

    trip = store.get_trip(trip_id)
    if not trip:
        return _error(404, "Trip not found")
    if trip.get("memberId") != member_id:
        return _error(403, "Only the trip owner can mark it safe")

    store.mark_trip_safe(trip_id, int(time.time()))
    return _json_response(200, {"ok": True})


def _handle_trip_extend(trip_id: str, body: dict) -> dict:
    member_id = body.get("memberId")
    if not isinstance(member_id, str) or not member_id.strip():
        return _error(400, "memberId is required")
    member_id = member_id.strip()

    extra_minutes, err = _clean_int(body.get("extraMinutes"), "extraMinutes", 1, 120)
    if err:
        return _error(400, err)

    trip = store.get_trip(trip_id)
    if not trip:
        return _error(404, "Trip not found")
    if trip.get("memberId") != member_id:
        return _error(403, "Only the trip owner can extend it")
    if trip.get("status") != "ON_THE_WAY":
        return _error(400, "Trip is already completed")

    new_eta_at = int(trip["etaAt"]) + extra_minutes * 60
    if not store.extend_trip(trip_id, new_eta_at):
        return _error(400, "Trip is already completed")
    return _json_response(200, {"ok": True, "etaAt": new_eta_at})


def lambda_handler(event, context):
    """Route HTTP API requests to the appropriate handler."""
    try:
        route_key = event.get("routeKey", "")
        path_params = event.get("pathParameters") or {}

        if route_key == "GET /health":
            return _json_response(200, {"ok": True})

        if route_key == "GET /squads/{code}":
            code = (path_params.get("code") or "").strip().upper()
            if not code:
                return _error(400, "Squad code is required")
            return _handle_get_squad(code)

        body = _parse_body(event)
        if body is None:
            return _error(400, "Request body must be valid JSON")

        if route_key == "POST /squads":
            return _handle_create_squad(body)

        if route_key == "POST /squads/{code}/join":
            code = (path_params.get("code") or "").strip().upper()
            return _handle_join_squad(code, body)

        if route_key == "POST /squads/{code}/not-travelling":
            code = (path_params.get("code") or "").strip().upper()
            return _handle_not_travelling(code, body)

        if route_key == "POST /squads/{code}/trips":
            code = (path_params.get("code") or "").strip().upper()
            return _handle_create_trip(code, body)

        if route_key == "POST /trips/{tripId}/safe":
            trip_id = (path_params.get("tripId") or "").strip()
            return _handle_trip_safe(trip_id, body)

        if route_key == "POST /trips/{tripId}/extend":
            trip_id = (path_params.get("tripId") or "").strip()
            return _handle_trip_extend(trip_id, body)

        return _error(404, "Route not found")
    except Exception:
        logger.exception("Unhandled error in API handler")
        return _error(500, "Internal server error")
