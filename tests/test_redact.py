"""Tests for redaction of sensitive values.

Fake secrets are assembled from parts so that secret scanners do not flag this file.
"""

import importlib
import re
from typing import Any

import pytest

from kube_triage_agent.redact import (
    DEFAULT_REDACTOR,
    DEFAULT_RULES,
    REDACTED,
    RedactionRule,
    Redactor,
    redact,
)


def fake(*parts: str) -> str:
    return "".join(parts)


AWS_KEY = fake("AKIA", "IOSFODNN7", "EXAMPLE")
JWT = fake(
    "eyJhbGciOiJSUzI1NiIsImtpZCI6InRlc3QifQ",
    ".",
    "eyJpc3MiOiJrdWJlcm5ldGVzL3NlcnZpY2VhY2NvdW50In0",
    ".",
    "c2lnbmF0dXJlLXZhbHVlLWZvci10ZXN0cw",
)
GITHUB_TOKEN = fake("ghp_", "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8")
SLACK_TOKEN = fake("xoxb-", "123456789012-123456789012-", "AbCdEfGhIjKlMnOpQrStUvWx")
SLACK_WEBHOOK = fake("https://hooks.slack.com/services/", "T0000000/B0000000/", "XXXXXXXXXXXXXXXX")
LLM_KEY = fake("sk-", "ant-api03-", "abcdefghijklmnopqrstuvwxyz0123456789")
PRIVATE_KEY = fake(
    "-----BEGIN ",
    "RSA PRIVATE KEY-----\n",
    "MIIEowIBAAKCAQEAexampleexampleexample\n",
    "c2VjcmV0LWtleS1tYXRlcmlhbC1mb3ItdGVzdHM=\n",
    "-----END ",
    "RSA PRIVATE KEY-----",
)


# Each case is an input and the exact expected output.
EXACT_CASES = [
    ("Authorization: Bearer abc.def.ghi123", "Authorization: Bearer [REDACTED]"),
    ("authorization=Basic dXNlcjpwYXNz", "authorization=Basic [REDACTED]"),
    ('{"Authorization": "Bearer abcdefgh12345"}', '{"Authorization": "Bearer [REDACTED]"}'),
    ("curl -H 'Authorization: Token abc123def'", "curl -H 'Authorization: Token [REDACTED]'"),
    ("retrying with bearer abcdefgh12345678", "retrying with bearer [REDACTED]"),
    (f"key={AWS_KEY} region=us-east-1", f"key={REDACTED} region=us-east-1"),
    (f"using {AWS_KEY}", f"using {REDACTED}"),
    (f"token {JWT} rejected", f"token {REDACTED} rejected"),
    ("DB_PASSWORD=hunter2 DB_USER=app", "DB_PASSWORD=[REDACTED] DB_USER=app"),
    ("password: hunter2", "password: [REDACTED]"),
    ("--client-secret=abc123 --verbose", "--client-secret=[REDACTED] --verbose"),
    ("api_key='abc 123' next", "api_key=[REDACTED] next"),
    ('secret_token="value with spaces"', "secret_token=[REDACTED]"),
    ("aws_secret_access_key = wJalrXUtnFEMI/K7MDENG", "aws_secret_access_key = [REDACTED]"),
    ("GET /callback?token=abc123&state=xyz", "GET /callback?token=[REDACTED]&state=xyz"),
    ('{"password": "hunter2", "user": "bob"}', '{"password": "[REDACTED]", "user": "bob"}'),
    ('{"apiKey":"abc","n":1}', '{"apiKey":"[REDACTED]","n":1}'),
    ('{"client_secret": 12345}', '{"client_secret": [REDACTED]}'),
    (
        '{"auth": {"refresh_token": "r-123"}}',
        '{"auth": {"refresh_token": "[REDACTED]"}}',
    ),
    (
        'msg={\\"password\\":\\"hunter2\\",\\"ok\\":true}',
        'msg={\\"password\\":\\"[REDACTED]\\",\\"ok\\":true}',
    ),
    (
        "postgres://app:s3cr3t@db.demo.svc:5432/orders",
        "postgres://app:[REDACTED]@db.demo.svc:5432/orders",
    ),
    (
        "mongodb+srv://admin:p%40ss@cluster0.example.net/db",
        "mongodb+srv://admin:[REDACTED]@cluster0.example.net/db",
    ),
    ("redis://:p@ssw0rd@redis:6379/0", "redis://:[REDACTED]@redis:6379/0"),
    ("amqp://guest:guest@rabbitmq:5672/", "amqp://guest:[REDACTED]@rabbitmq:5672/"),
    (
        "Server=db;User Id=sa;Password=Secr3t!;Database=orders",
        "Server=db;User Id=sa;Password=[REDACTED];Database=orders",
    ),
    (f"pushing with {GITHUB_TOKEN}", f"pushing with {REDACTED}"),
    (f"slack token {SLACK_TOKEN}", f"slack token {REDACTED}"),
    (f"posting to {SLACK_WEBHOOK} failed", f"posting to {REDACTED} failed"),
    (f"ANTHROPIC_KEY {LLM_KEY}", f"ANTHROPIC_KEY {REDACTED}"),
    (f"key:\n{PRIVATE_KEY}\nend", "key:\n[REDACTED PRIVATE KEY]\nend"),
]


@pytest.mark.parametrize(("text", "expected"), EXACT_CASES)
def test_redacts_sensitive_values(text: str, expected: str) -> None:
    assert redact(text) == expected


# Text that resembles a secret but is ordinary diagnostic output and must stay intact.
UNCHANGED_CASES = [
    "using bearer token authentication",
    'MountVolume.SetUp failed for volume "creds": secret "db-credentials" not found',
    "Readiness probe failed: Get http://10.244.1.5:80/healthz: dial tcp 10.244.1.5:80: "
    "connect: connection refused",
    'fatal: invalid value for WORKER_CONCURRENCY: "ten" is not a positive integer',
    "fatal: required environment variable DATABASE_URL is not set",
    "https://example.com:8443/path?page=2",
    "ssh://git@github.com:22/org/repo.git",
    "Back-off restarting failed container payments-api in pod payments-api-7fd767d755-fxhq5",
    "Successfully pulled image busybox:1.38.0 in 1.2s",
    "OOMKilled: container exceeded memory limit of 24Mi",
    "secretKeyRef:\n  name: db-credentials",
    "the token bucket is empty",
    "sk-short",
    "",
]


@pytest.mark.parametrize("text", UNCHANGED_CASES)
def test_leaves_ordinary_text_unchanged(text: str) -> None:
    assert redact(text) == text


def test_redacts_private_key_block_cut_off_before_end_line() -> None:
    truncated = fake("-----BEGIN ", "OPENSSH PRIVATE KEY-----\n", "b3BlbnNzaC1rZXktdjEAAAAA")

    assert redact(f"loaded key\n{truncated}") == "loaded key\n[REDACTED PRIVATE KEY]"


def test_redacts_pgp_private_key_block() -> None:
    block = fake(
        "-----BEGIN ",
        "PGP PRIVATE KEY BLOCK-----\nlQOYBGexample\n-----END ",
        "PGP PRIVATE KEY BLOCK-----",
    )

    assert redact(block) == "[REDACTED PRIVATE KEY]"


def test_redacts_several_secrets_in_a_multiline_log() -> None:
    log = "\n".join(
        [
            "2026-11-30T12:00:00Z INFO starting payments-api",
            f"2026-11-30T12:00:01Z DEBUG aws key {AWS_KEY}",
            "2026-11-30T12:00:02Z DEBUG dsn=postgres://app:s3cr3t@db:5432/app",
            f"2026-11-30T12:00:03Z DEBUG Authorization: Bearer {JWT}",
            '2026-11-30T12:00:04Z ERROR {"event": "login", "password": "hunter2"}',
            "2026-11-30T12:00:05Z ERROR connection refused",
        ]
    )

    result = redact(log)

    for secret in (AWS_KEY, "s3cr3t", JWT, "hunter2"):
        assert secret not in result
    assert result.count(REDACTED) == 4
    assert "starting payments-api" in result
    assert result.endswith("ERROR connection refused")
    assert len(result.splitlines()) == 6


@pytest.mark.parametrize(("text", "_expected"), EXACT_CASES)
def test_redaction_is_idempotent(text: str, _expected: str) -> None:
    once = redact(text)
    assert redact(once) == once


def test_every_default_rule_has_a_matching_sample() -> None:
    samples = {
        "private_key_block": PRIVATE_KEY,
        "jwt": JWT,
        "authorization_header": "Authorization: Bearer abcdefgh",
        "bearer_token": "bearer abcdefgh12345678",
        "url_credentials": "postgres://u:p@h/db",
        "aws_access_key_id": AWS_KEY,
        "github_token": GITHUB_TOKEN,
        "slack_token": SLACK_TOKEN,
        "slack_webhook_url": SLACK_WEBHOOK,
        "llm_api_key": LLM_KEY,
        "json_secret": '{"password": "x"}',
        "key_value_secret": "password=x",
    }
    assert {rule.name for rule in DEFAULT_RULES} == set(samples)
    for rule in DEFAULT_RULES:
        assert rule.pattern.search(samples[rule.name]), rule.name


def test_extend_adds_rules_without_changing_the_default_redactor() -> None:
    internal = RedactionRule("internal_token", re.compile(r"\bitk_[a-z0-9]{12}\b"))
    redactor = DEFAULT_REDACTOR.extend(internal)

    text = "token itk_abcdef123456 and password=x"

    assert redactor.redact(text) == "token [REDACTED] and password=[REDACTED]"
    assert DEFAULT_REDACTOR.redact(text) == "token itk_abcdef123456 and password=[REDACTED]"
    assert redactor.rules[-1] is internal


def test_custom_rule_can_use_a_replacement_function() -> None:
    rule = RedactionRule(
        "email",
        re.compile(r"\b([\w.]+)@([\w.]+)\b"),
        lambda match: f"[REDACTED]@{match.group(2)}",
    )

    assert Redactor([rule]).redact("contact ops@example.com") == "contact [REDACTED]@example.com"


def test_redact_data_redacts_nested_strings_and_sensitive_keys() -> None:
    data = {
        "pod": "payments-api",
        "env": {"DB_PASSWORD": "hunter2", "LOG_LEVEL": "info", "retries": 3},
        "token": 12345,
        "token_required": True,
        "logs": [f"key {AWS_KEY}", {"message": "dsn=postgres://u:pw@db/app"}],
        "settings": {"api_key": {"nested": "kept as structure"}},
        "count": 2,
        "missing": None,
    }

    result = DEFAULT_REDACTOR.redact_data(data)

    assert result == {
        "pod": "payments-api",
        "env": {"DB_PASSWORD": REDACTED, "LOG_LEVEL": "info", "retries": 3},
        "token": REDACTED,
        "token_required": True,
        "logs": [f"key {REDACTED}", {"message": "dsn=postgres://u:[REDACTED]@db/app"}],
        "settings": {"api_key": {"nested": "kept as structure"}},
        "count": 2,
        "missing": None,
    }


def nested_unbounded_repeats(pattern: re.Pattern[str]) -> list[str]:
    """Return every unbounded repeat that sits inside another unbounded repeat.

    Such nesting, as in (a+)+, lets the regex engine split the same text in exponentially
    many ways, so a long input without a match takes practically forever. The check reads
    the parsed pattern, so it does not depend on the speed of the machine.
    """
    parser: Any = importlib.import_module("re._parser")
    constants: Any = importlib.import_module("re._constants")
    found: list[str] = []

    def walk(items: Any, inside_unbounded: bool) -> None:
        for op, value in items:
            if op in (constants.MAX_REPEAT, constants.MIN_REPEAT):
                _, high, body = value
                unbounded = high == constants.MAXREPEAT
                if unbounded and inside_unbounded:
                    found.append(str(body))
                walk(body, inside_unbounded or unbounded)
            elif op == constants.SUBPATTERN:
                walk(value[3], inside_unbounded)
            elif op == constants.BRANCH:
                for branch in value[1]:
                    walk(branch, inside_unbounded)
            elif op in (constants.ASSERT, constants.ASSERT_NOT):
                walk(value[1], inside_unbounded)

    walk(parser.parse(pattern.pattern, pattern.flags), False)
    return found


@pytest.mark.parametrize(
    ("pattern", "dangerous"),
    [
        (r"(a+)+b", True),
        (r"(?:x|y*)*z", True),
        (r"(?:ab+)*?c", True),
        (r"a+b*c?", False),
        (r"(?:ab){2,5}c+", False),
        (r"(?=a*)b{0,40}", False),
    ],
)
def test_the_nesting_check_finds_nested_unbounded_repeats(pattern: str, dangerous: bool) -> None:
    assert bool(nested_unbounded_repeats(re.compile(pattern))) is dangerous


@pytest.mark.parametrize("rule", DEFAULT_RULES, ids=lambda rule: rule.name)
def test_no_rule_nests_unbounded_repeats(rule: RedactionRule) -> None:
    assert nested_unbounded_repeats(rule.pattern) == []


@pytest.mark.parametrize(
    "text",
    [
        "a." * 20_000,
        '"' + "x" * 20_000,
        "password" * 5_000,
        "-" * 20_000,
        "eyJ" + "a" * 20_000,
    ],
    ids=["dots", "open quote", "repeated key word", "dashes", "unfinished token"],
)
def test_long_inputs_without_a_secret_stay_unchanged(text: str) -> None:
    assert redact(text) == text
