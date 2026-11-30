"""Redaction of sensitive values from text before it can reach an LLM.

Each rule is a named regular expression with a replacement. The default rules cover
private key blocks, JWTs, authorization headers and bearer tokens, cloud and SaaS access
keys, credentials in URLs and connection strings, and secrets in key=value, YAML, and
JSON form.

To add a rule, build a Redactor from the defaults plus the new rule::

    redactor = DEFAULT_REDACTOR.extend(
        RedactionRule("internal_token", re.compile(r"\\bitk_[a-z0-9]{32}\\b")),
    )
"""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

REDACTED = "[REDACTED]"

# Words that mark a key as holding a secret value. The key=value and JSON rules use them,
# and so does key based redaction of structured data.
SENSITIVE_KEY_WORDS = (
    r"password|passwd|passphrase|pwd|secret|token|api[_-]?key|apikey|access[_-]?key"
    r"|private[_-]?key|credentials?|session[_-]?key|signing[_-]?key"
)
_SENSITIVE_KEY = re.compile(SENSITIVE_KEY_WORDS, re.IGNORECASE)

Replacement = str | Callable[[re.Match[str]], str]


@dataclass(frozen=True)
class RedactionRule:
    """A named pattern and the text that replaces each match."""

    name: str
    pattern: re.Pattern[str]
    replacement: Replacement = REDACTED

    def apply(self, text: str) -> str:
        return self.pattern.sub(self.replacement, text)


def _keep_prefix(match: re.Match[str]) -> str:
    """Keep the first group, such as a key and its separator, and redact the rest."""
    return f"{match.group(1)}{REDACTED}"


def _redact_json_value(match: re.Match[str]) -> str:
    """Keep the key and the quotes of a JSON value and redact its content."""
    quote = match.group("quote")
    if quote:
        return f"{match.group('key')}{quote}{REDACTED}{quote}"
    return f"{match.group('key')}{REDACTED}"


DEFAULT_RULES: tuple[RedactionRule, ...] = (
    # PEM and PGP private key blocks, including a block cut off before its END line.
    RedactionRule(
        "private_key_block",
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----"
            r"(?:[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY(?: BLOCK)?-----|[\s\S]*)"
        ),
        "[REDACTED PRIVATE KEY]",
    ),
    # JSON Web Tokens, such as Kubernetes service account tokens.
    RedactionRule(
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.eyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]*"),
    ),
    # Authorization headers with any scheme, in header, key=value, and JSON form.
    RedactionRule(
        "authorization_header",
        re.compile(
            r"(?i)(\bauthorization\\?[\"']?[ \t]*[:=][ \t]*\\?[\"']?"
            r"(?:(?:bearer|basic|token|digest|negotiate)[ \t]+)?)[^\s\"'\\,]+"
        ),
        _keep_prefix,
    ),
    # Bearer tokens outside an Authorization header.
    RedactionRule(
        "bearer_token",
        re.compile(r"(?i)(\bbearer[ \t]+)[A-Za-z0-9\-._~+/]{8,}=*"),
        _keep_prefix,
    ),
    # Passwords in URLs and connection strings, such as postgres://user:password@host.
    # The scheme, user name, and host are kept.
    RedactionRule(
        "url_credentials",
        re.compile(r"(\b[a-zA-Z][a-zA-Z0-9+.-]*://[^\s:/@]*:)[^\s/]+(?=@[^\s/@:]+)"),
        _keep_prefix,
    ),
    # AWS access key IDs.
    RedactionRule(
        "aws_access_key_id",
        re.compile(
            r"\b(?:AKIA|ASIA|ABIA|ACCA|AGPA|AIDA|AIPA|ANPA|ANVA|AROA|APKA|ASCA)[A-Z0-9]{16}\b"
        ),
    ),
    # GitHub personal access, OAuth, and app tokens.
    RedactionRule(
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})"),
    ),
    # Slack tokens and incoming webhook URLs.
    RedactionRule("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}")),
    RedactionRule(
        "slack_webhook_url",
        re.compile(r"https://hooks\.slack\.com/services/[A-Za-z0-9/_-]+"),
    ),
    # API keys of LLM providers, such as sk-ant-... and sk-proj-...
    RedactionRule("llm_api_key", re.compile(r"\bsk-[A-Za-z0-9][A-Za-z0-9_-]{19,}")),
    # Secrets in JSON, including JSON that is escaped inside a log line.
    RedactionRule(
        "json_secret",
        re.compile(
            r"(?P<key>\\?\"[^\"\\\n]{0,60}(?:" + SENSITIVE_KEY_WORDS + r")[^\"\\\n]{0,60}\\?\""
            r"\s*:\s*)"
            # An existing redaction marker counts as a whole value, so redacting twice
            # gives the same result.
            r"(?:\[REDACTED[^\]\n]*\]|(?P<quote>\\?\")(?:\\\\|\\[^\"]|[^\"\\])*?(?P=quote)"
            r"|[^\s,}\]]+)",
            re.IGNORECASE,
        ),
        _redact_json_value,
    ),
    # Secrets in key=value, key: value, and environment variable form, such as
    # DB_PASSWORD=hunter2, --token=abc, client_secret: abc, and Password=abc in
    # connection strings.
    RedactionRule(
        "key_value_secret",
        re.compile(
            r"(\b[A-Za-z0-9_.-]{0,40}(?:" + SENSITIVE_KEY_WORDS + r")[A-Za-z0-9_.-]{0,40}"
            r"[ \t]*[=:][ \t]*)"
            r"(?:\"[^\"\n]*\"|'[^'\n]*'|[^\s,;&\"']+)",
            re.IGNORECASE,
        ),
        _keep_prefix,
    ),
)


class Redactor:
    """Applies redaction rules in order to text and to structured data."""

    def __init__(self, rules: Iterable[RedactionRule] = DEFAULT_RULES) -> None:
        self.rules: tuple[RedactionRule, ...] = tuple(rules)

    def extend(self, *rules: RedactionRule) -> "Redactor":
        """Return a new Redactor that applies additional rules after the existing ones."""
        return Redactor((*self.rules, *rules))

    def redact(self, text: str) -> str:
        """Return the text with every sensitive value replaced."""
        for rule in self.rules:
            text = rule.apply(text)
        return text

    def redact_data(self, data: Any) -> Any:
        """Redact every string in nested dicts and lists.

        A scalar stored under a key that names a secret, such as "password", is replaced
        entirely.
        """
        if isinstance(data, str):
            return self.redact(data)
        if isinstance(data, Mapping):
            redacted: dict[Any, Any] = {}
            for key, value in data.items():
                if isinstance(key, str) and _SENSITIVE_KEY.search(key) and _is_scalar(value):
                    redacted[key] = REDACTED
                else:
                    redacted[key] = self.redact_data(value)
            return redacted
        if isinstance(data, list | tuple):
            return [self.redact_data(item) for item in data]
        return data


def _is_scalar(value: object) -> bool:
    return isinstance(value, str | int | float) and not isinstance(value, bool)


DEFAULT_REDACTOR = Redactor()


def redact(text: str) -> str:
    """Redact text with the default rules."""
    return DEFAULT_REDACTOR.redact(text)
