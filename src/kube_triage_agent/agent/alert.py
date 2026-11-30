"""Normalization of Alertmanager alerts into incidents."""

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from kube_triage_agent.agent.models import Incident

# Alertmanager uses this timestamp for an unset endsAt.
_ZERO_TIME_PREFIX = "0001-01-01"
_FRACTION = re.compile(r"(\.\d{6})\d+")

# FNV-1a 64 bit parameters, as used by Prometheus to fingerprint label sets.
_FNV_OFFSET = 14695981039346656037
_FNV_PRIME = 1099511628211
_SEPARATOR = 0xFF


class AlertParseError(ValueError):
    """The input is not a usable Alertmanager alert."""


def label_fingerprint(labels: Mapping[str, str]) -> str:
    """Compute the fingerprint that Alertmanager assigns to an alert with these labels."""
    value = _FNV_OFFSET
    for name in sorted(labels):
        for part in (
            name.encode(),
            bytes([_SEPARATOR]),
            labels[name].encode(),
            bytes([_SEPARATOR]),
        ):
            for byte in part:
                value ^= byte
                value = (value * _FNV_PRIME) % 2**64
    return f"{value:016x}"


def _timestamp(value: object) -> datetime | None:
    if not isinstance(value, str) or not value or value.startswith(_ZERO_TIME_PREFIX):
        return None
    try:
        parsed = datetime.fromisoformat(_FRACTION.sub(r"\1", value))
    except ValueError as error:
        raise AlertParseError(f"Invalid timestamp {value!r}.") from error
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _string_map(value: object, field: str) -> dict[str, str]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise AlertParseError(f"Alert {field} must be an object.")
    return {str(key): str(item) for key, item in value.items()}


def select_alert(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the alert itself, or the first firing alert of a webhook payload."""
    alerts = payload.get("alerts")
    if alerts is None:
        return payload
    if not isinstance(alerts, list) or not alerts:
        raise AlertParseError("The webhook payload contains no alerts.")
    for alert in alerts:
        if isinstance(alert, Mapping) and alert.get("status", "firing") == "firing":
            return alert
    first = alerts[0]
    if not isinstance(first, Mapping):
        raise AlertParseError("Alerts must be objects.")
    return first


def parse_alert(payload: Mapping[str, Any]) -> Incident:
    """Normalize an Alertmanager alert, or a webhook payload, into an Incident."""
    alert = select_alert(payload)
    labels = _string_map(alert.get("labels"), "labels")
    annotations = _string_map(alert.get("annotations"), "annotations")
    alert_name = labels.get("alertname", "").strip()
    if not alert_name:
        raise AlertParseError("The alert has no alertname label.")
    fingerprint = str(alert.get("fingerprint") or "") or label_fingerprint(labels)
    return Incident(
        alert_name=alert_name,
        status=str(alert.get("status") or "firing"),
        severity=labels.get("severity", "unknown"),
        namespace=labels.get("namespace") or None,
        pod=labels.get("pod") or None,
        container=labels.get("container") or None,
        labels=labels,
        annotations=annotations,
        starts_at=_timestamp(alert.get("startsAt")),
        fingerprint=fingerprint,
    )


# Severity of an investigation started by hand, which has no alert to take it from.
MANUAL_SEVERITY = "not provided"


def manual_alert(
    namespace: str,
    pod: str,
    *,
    container: str | None = None,
    alert_name: str = "ManualInvestigation",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Build an alert for an investigation started by hand instead of by Alertmanager."""
    labels = {
        "alertname": alert_name,
        "namespace": namespace,
        "pod": pod,
        "severity": MANUAL_SEVERITY,
    }
    if container:
        labels["container"] = container
    return {
        "status": "firing",
        "labels": labels,
        "annotations": {"summary": f"Manual investigation of pod {namespace}/{pod}."},
        "startsAt": (now or datetime.now(UTC)).isoformat(),
    }
