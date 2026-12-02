"""The record of one evaluation run, written as one JSON line."""

from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

RUNS_FILE = "runs.jsonl"
SUMMARY_FILE = "summary.md"


class RunRecord(BaseModel):
    """One investigation of one scenario with one model, and its score.

    status is error when the run could not be scored: the scenario could not be applied,
    its failure did not become visible in time, or the investigation raised an error.
    """

    started_at: datetime
    scenario: str
    namespace: str
    alert: str
    model: str
    run: int
    status: Literal["scored", "error"]
    error: str | None = None
    target: str | None = None
    acceptable_categories: list[str]
    key_facts: list[str]
    reported_category: str | None = None
    confidence: str | None = None
    category_correct: bool = False
    root_cause_correct: bool = False
    missing_facts: list[str] = []
    fallback: bool = False
    fallback_reason: str | None = None
    duration_seconds: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    iterations: int | None = None
    tool_calls: int | None = None
    stop_reason: str | None = None
    # Set only when a prices file has a price for the model.
    cost: float | None = None
    prompt_version: str | None = None
    summary: str | None = None
    probable_root_cause: str | None = None
    agent_errors: list[str] = []

    @property
    def total_tokens(self) -> int | None:
        if self.input_tokens is None or self.output_tokens is None:
            return None
        return self.input_tokens + self.output_tokens

    def describe(self) -> str:
        """Describe the outcome of the run in one line, for the progress output."""
        prefix = f"{self.scenario} with {self.model}, run {self.run}"
        if self.status == "error":
            return f"{prefix}: error. {self.error}"
        if self.fallback:
            outcome = f"fallback report ({self.fallback_reason})"
        else:
            category = "correct" if self.category_correct else "wrong"
            root_cause = (
                "correct" if self.root_cause_correct else f"misses {', '.join(self.missing_facts)}"
            )
            outcome = f"category {self.reported_category} is {category}, root cause {root_cause}"
        tokens = (
            "tokens not reported" if self.total_tokens is None else f"{self.total_tokens:,} tokens"
        )
        return f"{prefix}: {outcome}, {self.duration_seconds or 0:.1f} s, {tokens}."


class JsonLinesWriter:
    """Appends each record to a file as one JSON line, as soon as the run ends."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def write(self, record: RunRecord) -> None:
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(record.model_dump_json() + "\n")
