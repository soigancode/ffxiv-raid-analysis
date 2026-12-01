"""Private-cache deadlines for FF Logs report metadata and event pages."""

from collections.abc import Mapping
from datetime import timezone
from email.utils import parsedate_to_datetime
from urllib.request import parse_http_list


def _http_date(value: str) -> float | None:
    try:
        parsed = parsedate_to_datetime(value)
        # The obsolete asctime HTTP-date format has no zone and denotes GMT.
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _seconds(value: str, field: str) -> int:
    if not value.isascii() or not value.isdecimal():
        raise ValueError(f"FF Logs returned an invalid {field} cache value.")
    # RFC 9111 uses 2**31 as the minimum saturation value for delta-seconds.
    digits = value.lstrip("0")
    return 2**31 if len(digits) > 10 else min(2**31, int(digits or "0"))


def response_expiry(headers: Mapping[str, str], *, request_started_at: float, now: float) -> float | None:
    """Return the storage deadline, or None for an unspecified lifetime.

    A no-store response expires immediately. Every online import validates the
    report generation, including for responses marked no-cache. The offline
    interface presents explicitly selected historical snapshots.
    """
    lifetimes = []
    for directive in parse_http_list(headers.get("cache-control", "")):
        key, _, value = directive.partition("=")
        key = key.strip().lower()
        if key == "no-store":
            return now
        if key == "max-age":
            value = value.strip()
            if len(value) >= 2 and value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            lifetimes.append(_seconds(value, "max-age"))

    if len(lifetimes) > 1:
        # Conflicting lifetimes cannot give us a reliable expiry date.
        return now
    if not lifetimes and "expires" not in headers:
        return None
    origin = _http_date(headers["date"]) if "date" in headers else now
    if origin is None:
        return now
    if lifetimes:
        lifetime = lifetimes[0]
    else:
        expires = _http_date(headers["expires"])
        if expires is None:
            return now
        lifetime = expires - origin

    age = _seconds(headers.get("age", "0").strip(), "Age")
    transport_delay = max(0.0, now - request_started_at)
    current_age = max(now - origin, age + transport_delay)
    return now + lifetime - current_age
