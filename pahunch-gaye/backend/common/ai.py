"""Bedrock Converse explanation helper with deterministic fallback."""

import logging
import os

import boto3
from botocore.config import Config

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "You explain safety alerts in one or two plain sentences. "
    "Never invent facts. Use only the facts given. "
    "Do not say the person is in danger; say they have not confirmed arrival."
)


def deterministic_explanation(level: int, facts: dict) -> str:
    """Build a short, deterministic plain-language explanation from facts."""
    name = str(facts.get("memberName") or "The traveller").strip()
    mode = str(facts.get("mode") or "other").strip()
    overdue = max(0, round(float(facts.get("overdue_min", 0))))

    if level == 1:
        msg = f"{name} is {overdue} minutes past the ETA on a {mode} trip and has not confirmed arrival."
    elif level == 2:
        msg = (
            f"{name} is {overdue} minutes past the ETA on a {mode} trip "
            "and has not responded to the check-in nudge."
        )
    elif level == 3:
        msg = (
            f"{name} is {overdue} minutes past the ETA on a {mode} trip "
            "and has not confirmed arrival after squad alerts."
        )
    else:
        return ""

    return _truncate(msg, 200)


def _truncate(text: str, limit: int = 200) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: limit - 3].rstrip() + "..."


def explain(level: int, facts: dict) -> str:
    """Return a short plain-language reason (max 200 chars) for an escalation level.

    Never calls Bedrock for level <= 0. Falls back to deterministic text if
    BEDROCK_MODEL_ID is empty or if Bedrock fails/times out.
    """
    if level < 1:
        return ""

    model_id = os.environ.get("BEDROCK_MODEL_ID", "").strip()
    if not model_id:
        return deterministic_explanation(level, facts)

    region = os.environ.get("APP_REGION") or os.environ.get("AWS_REGION", "ap-southeast-2")
    user_prompt = (
        f"Alert level: {level}. "
        f"Traveller: {facts.get('memberName', 'The traveller')}. "
        f"Mode: {facts.get('mode', 'other')}. "
        f"Planned minutes: {facts.get('plannedMinutes', 0)}. "
        f"Minutes past ETA: {facts.get('overdue_min', 0)}. "
        f"Local IST hour: {facts.get('hour_ist', 0)}. "
        f"Nudge already sent: {facts.get('nudgeSent', False)}. "
        f"Squad alert already sent: {facts.get('squadAlertSent', False)}."
    )

    try:
        client = boto3.client(
            "bedrock-runtime",
            region_name=region,
            config=Config(
                connect_timeout=2,
                read_timeout=4,
                retries={"max_attempts": 1},
            ),
        )
        response = client.converse(
            modelId=model_id,
            system=[{"text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": [{"text": user_prompt}]}],
            inferenceConfig={"maxTokens": 100, "temperature": 0.2},
        )
        blocks = response.get("output", {}).get("message", {}).get("content", [])
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict)).strip()
        if not text:
            logger.warning("Bedrock returned empty text; using deterministic fallback")
            return deterministic_explanation(level, facts)
        return _truncate(text, 200)
    except Exception as exc:
        logger.warning("Bedrock converse failed (%s); using deterministic fallback", exc)
        return deterministic_explanation(level, facts)
