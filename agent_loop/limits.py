"""Conservative quota detection. Only inspect terminal error records, never agent text."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
import json
import re

UTC = timezone.utc


def timestamp(value) -> datetime:
    if isinstance(value, bool):
        raise ValueError('Invalid timestamp')
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, UTC)
    parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if parsed.tzinfo is None:
        raise ValueError('Reset timestamp must include a UTC offset')
    return parsed.astimezone(UTC)


@dataclass(frozen=True)
class Limit:
    reset_at: datetime | None
    source: str
    message: str


def detect(error: dict, *, observed_at: datetime, timezone_name: str | None,
           source: str) -> Limit | None:
    code = error.get('codex_error_info', error.get('code'))
    message = str(error.get('message', ''))
    # An explicit non-quota code takes precedence over message wording.
    if code is not None and code != 'usage_limit_exceeded':
        return None
    if code is None and not re.search(r"(?:you[’']ve hit your usage limit|usage limit (?:has been )?(?:reached|exceeded))", message, re.I):
        return None
    reset = None
    if 'resets_at' in error:
        try:
            reset = timestamp(error['resets_at'])
        except (ValueError, TypeError, OverflowError, OSError, AttributeError):
            pass
    else:
        absolute = re.search(r'try again at\s+(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2}))', message, re.I)
        clock = re.search(r'try again at\s+(\d{1,2}):(\d{2})\s*(AM|PM)\.?\s*$', message, re.I)
        try:
            if absolute:
                reset = timestamp(absolute[1])
            elif clock and timezone_name and not re.search(r'week|tomorrow', message, re.I):
                hour, minute = int(clock[1]), int(clock[2])
                if not 1 <= hour <= 12 or not 0 <= minute <= 59:
                    raise ValueError('Invalid clock')
                local = observed_at.astimezone(ZoneInfo(timezone_name))
                hour = hour % 12 + (12 if clock[3].upper() == 'PM' else 0)
                candidate = local.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if candidate <= local:
                    candidate += timedelta(days=1)
                # Reject ambiguous or nonexistent DST wall times.
                if candidate.replace(fold=0).utcoffset() != candidate.replace(fold=1).utcoffset():
                    raise ValueError('Ambiguous local clock')
                if candidate.astimezone(UTC).astimezone(candidate.tzinfo) != candidate:
                    raise ValueError('Nonexistent local clock')
                reset = candidate.astimezone(UTC)
        except (ValueError, OverflowError):
            reset = None
    return Limit(reset, source, message)


def rollout_error(session_id: str, started_at: datetime, codex_home: Path) -> dict | None:
    """Only the newest terminal event for this exact session and invocation is eligible."""
    from uuid import UUID
    session_id = str(UUID(session_id))
    latest = None
    for path in (codex_home / 'sessions').glob(f'**/*{session_id}*.jsonl'):
        try:
            with path.open(encoding='utf-8') as stream:
                for line in stream:
                    try:
                        event = json.loads(line)
                        payload = event.get('payload', {})
                        if event.get('type') != 'event_msg' or payload.get('type') != 'task_complete':
                            continue
                        when = timestamp(event['timestamp'])
                        if when >= started_at and (latest is None or when >= latest[0]):
                            latest = (when, payload.get('error'))
                    except (ValueError, KeyError, TypeError, AttributeError):
                        continue
        except FileNotFoundError:
            continue
    return latest[1] if latest and isinstance(latest[1], dict) else None
