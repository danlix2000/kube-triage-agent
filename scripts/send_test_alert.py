#!/usr/bin/env python3
"""Post the sample Alertmanager payload to the webhook server.

The payload is tests/fixtures/alertmanager-firing.json. With --pod, the alert names that
pod instead and gets the fingerprint that Alertmanager would compute for it, so that the
agent investigates a pod that exists in the cluster. The bearer token is read from
WEBHOOK_TOKEN in the environment or in .env, as the server reads it.
"""

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import httpx

from kube_triage_agent.agent.alert import label_fingerprint
from kube_triage_agent.config import Settings
from kube_triage_agent.server import ServerSettings

REPO_ROOT = Path(__file__).resolve().parent.parent
PAYLOAD_FILE = REPO_ROOT / "tests" / "fixtures" / "alertmanager-firing.json"
POD_NAME = re.compile(r"^[a-z0-9]([-a-z0-9.]*[a-z0-9])?$")


def build_payload(pod: str | None = None) -> dict[str, Any]:
    """Return the sample payload, rewritten for another pod when pod is set."""
    text = PAYLOAD_FILE.read_text(encoding="utf-8")
    if not pod:
        payload: dict[str, Any] = json.loads(text)
        return payload
    if not POD_NAME.match(pod):
        raise ValueError(f"{pod!r} is not a valid pod name.")
    sample_pod = json.loads(text)["alerts"][0]["labels"]["pod"]
    payload = json.loads(text.replace(sample_pod, pod))
    for alert in payload["alerts"]:
        alert["fingerprint"] = label_fingerprint(alert["labels"])
    return payload


def main(argv: list[str] | None = None) -> int:
    settings = Settings()
    parser = argparse.ArgumentParser(description="Post the sample alert to the webhook server.")
    parser.add_argument(
        "--url",
        default=f"http://localhost:{settings.server_port}/webhook/alertmanager",
        help="Webhook URL. Defaults to the local server on KUBE_TRIAGE_SERVER_PORT.",
    )
    parser.add_argument("--pod", default="", help="Name of the pod that the alert names.")
    args = parser.parse_args(argv)

    try:
        payload = build_payload(args.pod or None)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    headers = {}
    token = ServerSettings().webhook_token
    if token is not None:
        headers["Authorization"] = f"Bearer {token.get_secret_value()}"

    try:
        response = httpx.post(args.url, json=payload, headers=headers, timeout=10)
    except httpx.HTTPError as error:
        print(
            f"Could not reach {args.url}: {error}. Start the server with make run.", file=sys.stderr
        )
        return 1
    print(f"{response.status_code} {response.reason_phrase}")
    try:
        print(json.dumps(response.json(), indent=2))
    except ValueError:
        print(response.text)
    return 0 if response.status_code == 202 else 1


if __name__ == "__main__":
    sys.exit(main())
