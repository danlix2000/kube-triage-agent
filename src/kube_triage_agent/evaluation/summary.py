"""Summaries of the evaluation runs per model and per scenario, as text and as Markdown."""

import math
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from kube_triage_agent.evaluation.records import RunRecord

NOT_AVAILABLE = "n/a"
COLUMN_GAP = "  "


@dataclass(frozen=True)
class RunCounts:
    """How many runs of a group were scored, correct, fallbacks, or errors."""

    runs: int
    scored: int
    errors: int
    category_correct: int
    root_cause_correct: int
    fallbacks: int

    @classmethod
    def of(cls, records: Sequence[RunRecord]) -> "RunCounts":
        scored = [record for record in records if record.status == "scored"]
        return cls(
            runs=len(records),
            scored=len(scored),
            errors=len(records) - len(scored),
            category_correct=sum(record.category_correct for record in scored),
            root_cause_correct=sum(record.root_cause_correct for record in scored),
            fallbacks=sum(record.fallback for record in scored),
        )


@dataclass(frozen=True)
class ModelSummary:
    """The accuracy, duration, tokens, and cost of one model over all its runs.

    Durations, tokens, and costs come from the scored runs. The total cost also counts
    nothing for runs without token counts.
    """

    model: str
    counts: RunCounts
    median_duration: float | None
    p90_duration: float | None
    median_tokens: float | None
    median_cost: float | None
    total_cost: float | None


@dataclass(frozen=True)
class ScenarioSummary:
    """The accuracy of one model on one scenario."""

    scenario: str
    model: str
    counts: RunCounts


@dataclass(frozen=True)
class Table:
    headers: list[str]
    rows: list[list[str]]


def median(values: Sequence[float]) -> float | None:
    return statistics.median(values) if values else None


def percentile(values: Sequence[float], percent: float) -> float | None:
    """Return the percentile by the nearest-rank method, or None without values."""
    if not values:
        return None
    ordered = sorted(values)
    rank = max(1, math.ceil(percent / 100 * len(ordered)))
    return ordered[rank - 1]


def _ordered[T](items: Sequence[RunRecord], key: Callable[[RunRecord], T]) -> list[T]:
    """Return the distinct keys of the records in the order they first appear."""
    return list(dict.fromkeys(key(record) for record in items))


def summarize_models(records: Sequence[RunRecord]) -> list[ModelSummary]:
    """Summarize the runs of each model, in the order the models first appear."""
    summaries = []
    for model in _ordered(records, lambda record: record.model):
        runs = [record for record in records if record.model == model]
        scored = [record for record in runs if record.status == "scored"]
        durations = [r.duration_seconds for r in scored if r.duration_seconds is not None]
        tokens = [float(r.total_tokens) for r in scored if r.total_tokens is not None]
        costs = [r.cost for r in scored if r.cost is not None]
        summaries.append(
            ModelSummary(
                model=model,
                counts=RunCounts.of(runs),
                median_duration=median(durations),
                p90_duration=percentile(durations, 90),
                median_tokens=median(tokens),
                median_cost=median(costs),
                total_cost=sum(costs) if costs else None,
            )
        )
    return summaries


def summarize_scenarios(records: Sequence[RunRecord]) -> list[ScenarioSummary]:
    """Summarize the runs of each model on each scenario."""
    return [
        ScenarioSummary(
            scenario=scenario,
            model=model,
            counts=RunCounts.of(
                [r for r in records if r.scenario == scenario and r.model == model]
            ),
        )
        for scenario in _ordered(records, lambda record: record.scenario)
        for model in _ordered(records, lambda record: record.model)
    ]


def _rate(count: int, total: int) -> str:
    return f"{count / total:.0%} ({count}/{total})" if total else NOT_AVAILABLE


def _number(value: float | None, pattern: str) -> str:
    return NOT_AVAILABLE if value is None else pattern.format(value)


def model_table(summaries: Sequence[ModelSummary], currency: str | None = None) -> Table:
    """One row per model. The cost columns appear only with a currency from a prices file."""
    headers = [
        "Model",
        "Runs",
        "Category",
        "Root cause",
        "Fallback",
        "Errors",
        "Median time",
        "p90 time",
        "Median tokens",
    ]
    if currency:
        headers += [f"Median cost ({currency})", f"Total cost ({currency})"]
    rows = []
    for summary in summaries:
        counts = summary.counts
        row = [
            summary.model,
            str(counts.runs),
            _rate(counts.category_correct, counts.scored),
            _rate(counts.root_cause_correct, counts.scored),
            _rate(counts.fallbacks, counts.scored),
            str(counts.errors),
            _number(summary.median_duration, "{:.1f} s"),
            _number(summary.p90_duration, "{:.1f} s"),
            _number(summary.median_tokens, "{:,.0f}"),
        ]
        if currency:
            row += [_number(summary.median_cost, "{:.4f}"), _number(summary.total_cost, "{:.4f}")]
        rows.append(row)
    return Table(headers, rows)


def scenario_table(summaries: Sequence[ScenarioSummary]) -> Table:
    """One row per scenario and model, with the correct reports among the scored runs."""
    headers = ["Scenario", "Model", "Category", "Root cause", "Fallback", "Errors"]
    rows = [
        [
            summary.scenario,
            summary.model,
            f"{summary.counts.category_correct}/{summary.counts.scored}",
            f"{summary.counts.root_cause_correct}/{summary.counts.scored}",
            f"{summary.counts.fallbacks}/{summary.counts.scored}",
            str(summary.counts.errors),
        ]
        for summary in summaries
    ]
    return Table(headers, rows)


def render_text(table: Table) -> str:
    """Render a table with aligned columns for a terminal."""
    widths = [
        max(len(cell) for cell in column) for column in zip(table.headers, *table.rows, strict=True)
    ]
    lines = [table.headers, ["-" * width for width in widths], *table.rows]
    return "\n".join(
        COLUMN_GAP.join(
            cell.ljust(width) for cell, width in zip(line, widths, strict=True)
        ).rstrip()
        for line in lines
    )


def render_markdown(table: Table) -> str:
    """Render a table as a Markdown table."""
    lines = [table.headers, ["---"] * len(table.headers), *table.rows]
    return "\n".join("| " + " | ".join(line) + " |" for line in lines)


def format_text(records: Sequence[RunRecord], currency: str | None = None) -> str:
    """The summary per model and per scenario, for the terminal."""
    return (
        "By model\n\n"
        + render_text(model_table(summarize_models(records), currency))
        + "\n\nBy scenario\n\n"
        + render_text(scenario_table(summarize_scenarios(records)))
        + "\n"
    )


def format_markdown(
    records: Sequence[RunRecord],
    *,
    started_at: datetime,
    runs: int,
    currency: str | None = None,
) -> str:
    """The summary per model and per scenario as Markdown, to copy into documentation."""
    scenarios = ", ".join(_ordered(records, lambda record: record.scenario))
    prompts = ", ".join(
        version
        for version in _ordered(records, lambda record: record.prompt_version)
        if version is not None
    )
    settings = Table(
        ["Setting", "Value"],
        [
            ["Started", started_at.strftime("%Y-%m-%d %H:%M UTC")],
            ["Scenarios", scenarios],
            ["Runs per scenario and model", str(runs)],
            ["Prompt version", prompts or NOT_AVAILABLE],
        ],
    )
    return (
        "\n\n".join(
            [
                "## Evaluation results",
                render_markdown(settings),
                "### By model",
                render_markdown(model_table(summarize_models(records), currency)),
                "### By scenario",
                render_markdown(scenario_table(summarize_scenarios(records))),
                "Category, root cause, and fallback count the scored runs. Errors are runs that "
                "could not be scored, and the other columns leave them out. Times, tokens, and "
                "costs are per investigation.",
            ]
        )
        + "\n"
    )
