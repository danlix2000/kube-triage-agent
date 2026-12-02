"""Tests for the summary of the evaluation runs and for the prices file."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from kube_triage_agent.evaluation import (
    Prices,
    PricesError,
    RunRecord,
    format_markdown,
    format_text,
    load_prices,
)
from kube_triage_agent.evaluation.summary import (
    model_table,
    percentile,
    render_text,
    summarize_models,
    summarize_scenarios,
)

STARTED = datetime(2026, 12, 2, 12, 0, tzinfo=UTC)


def record(model: str = "fake:fake", scenario: str = "crashloop", **fields: Any) -> RunRecord:
    values: dict[str, Any] = {
        "started_at": STARTED,
        "scenario": scenario,
        "namespace": f"eval-{scenario}",
        "alert": "ContainerCrashLooping",
        "model": model,
        "run": 1,
        "status": "scored",
        "acceptable_categories": ["missing_config"],
        "key_facts": ["DATABASE_URL"],
        "prompt_version": "v2",
    }
    values.update(fields)
    return RunRecord(**values)


def correct(**fields: Any) -> RunRecord:
    return record(category_correct=True, root_cause_correct=True, **fields)


def error(**fields: Any) -> RunRecord:
    return record(status="error", error="the failure did not become visible", **fields)


@pytest.mark.parametrize(
    ("values", "percent", "expected"),
    [
        ([float(value) for value in range(1, 11)], 90, 9.0),
        ([float(value) for value in range(1, 11)], 50, 5.0),
        ([4.0, 1.0, 3.0], 90, 4.0),
        ([7.0], 90, 7.0),
        ([], 90, None),
    ],
)
def test_percentile_uses_the_nearest_rank(
    values: list[float], percent: float, expected: float | None
) -> None:
    assert percentile(values, percent) == expected


def test_the_model_summary_counts_scored_runs_and_errors_apart() -> None:
    records = [
        correct(duration_seconds=10.0, input_tokens=900, output_tokens=100),
        record(category_correct=True, duration_seconds=20.0, input_tokens=1900, output_tokens=100),
        record(
            fallback=True,
            fallback_reason="the model call failed: ConnectError",
            duration_seconds=30.0,
        ),
        error(),
    ]

    (summary,) = summarize_models(records)

    counts = summary.counts
    assert (counts.runs, counts.scored, counts.errors) == (4, 3, 1)
    assert (counts.category_correct, counts.root_cause_correct, counts.fallbacks) == (2, 1, 1)
    assert summary.median_duration == 20.0
    assert summary.p90_duration == 30.0
    # Only the runs that report tokens count.
    assert summary.median_tokens == 1500.0
    assert summary.median_cost is None
    assert summary.total_cost is None


def test_each_model_and_each_scenario_is_summarized_in_order() -> None:
    records = [
        correct(model="ollama:qwen3:8b"),
        record(model="fake:fake"),
        correct(model="ollama:qwen3:8b", scenario="oomkilled"),
        error(model="fake:fake", scenario="oomkilled"),
    ]

    assert [summary.model for summary in summarize_models(records)] == [
        "ollama:qwen3:8b",
        "fake:fake",
    ]
    rows = [
        (row.scenario, row.model, row.counts.category_correct, row.counts.errors)
        for row in summarize_scenarios(records)
    ]
    assert rows == [
        ("crashloop", "ollama:qwen3:8b", 1, 0),
        ("crashloop", "fake:fake", 0, 0),
        ("oomkilled", "ollama:qwen3:8b", 1, 0),
        ("oomkilled", "fake:fake", 0, 1),
    ]


def test_the_model_table_shows_rates_and_cost_only_with_prices() -> None:
    records = [
        correct(duration_seconds=1.25, input_tokens=12000, output_tokens=345, cost=0.0123),
        record(duration_seconds=2.0, input_tokens=10000, output_tokens=100, cost=0.0101),
    ]

    without = model_table(summarize_models(records))
    with_cost = model_table(summarize_models(records), "USD")

    assert without.rows == [
        ["fake:fake", "2", "50% (1/2)", "50% (1/2)", "0% (0/2)", "0", "1.6 s", "2.0 s", "11,222"]
    ]
    assert with_cost.headers[-2:] == ["Median cost (USD)", "Total cost (USD)"]
    assert with_cost.rows[0][-2:] == ["0.0112", "0.0224"]


def test_a_model_without_scored_runs_shows_not_available() -> None:
    (row,) = model_table(summarize_models([error()]), "USD").rows

    assert row == ["fake:fake", "1", "n/a", "n/a", "n/a", "1", "n/a", "n/a", "n/a", "n/a", "n/a"]


def test_render_text_aligns_the_columns() -> None:
    text = render_text(model_table(summarize_models([correct(model="ollama:qwen3:8b")])))

    header, rule, row = text.splitlines()
    assert header.startswith("Model            Runs  Category    Root cause")
    assert rule.startswith("---------------  ----  ----------  ----------  ")
    assert row.startswith("ollama:qwen3:8b  1     100% (1/1)  100% (1/1)  ")


def test_format_text_shows_both_tables() -> None:
    text = format_text([correct()])

    assert text.startswith("By model\n\nModel")
    assert (
        "\n\nBy scenario\n\nScenario   Model      Category  Root cause  Fallback  Errors\n" in text
    )


def test_format_markdown_writes_tables_to_copy_into_documentation() -> None:
    markdown = format_markdown(
        [correct(duration_seconds=3.0), error(scenario="oomkilled")],
        started_at=STARTED,
        runs=3,
        currency="EUR",
    )

    assert markdown.startswith("## Evaluation results\n\n| Setting | Value |\n| --- | --- |\n")
    assert "| Started | 2026-12-02 12:00 UTC |" in markdown
    assert "| Scenarios | crashloop, oomkilled |" in markdown
    assert "| Runs per scenario and model | 3 |" in markdown
    assert "| Prompt version | v2 |" in markdown
    assert (
        "| Model | Runs | Category | Root cause | Fallback | Errors | Median time | p90 time | "
        "Median tokens | Median cost (EUR) | Total cost (EUR) |"
    ) in markdown
    assert "| fake:fake | 2 | 100% (1/1) | 100% (1/1) | 0% (0/1) | 1 | 3.0 s | 3.0 s |" in markdown
    assert "| oomkilled | fake:fake | 0/0 | 0/0 | 0/0 | 1 |" in markdown
    assert ";" not in markdown
    assert markdown.endswith(".\n")


def test_record_describe_summarizes_the_outcome() -> None:
    scored = record(
        reported_category="unknown",
        missing_facts=["DATABASE_URL"],
        duration_seconds=1.24,
        input_tokens=1000,
        output_tokens=234,
    )
    fallback = record(fallback=True, fallback_reason="the model call failed: ConnectError")

    assert scored.describe() == (
        "crashloop with fake:fake, run 1: category unknown is wrong, root cause misses "
        "DATABASE_URL, 1.2 s, 1,234 tokens."
    )
    assert (
        correct(reported_category="missing_config")
        .describe()
        .endswith(
            "category missing_config is correct, root cause correct, 0.0 s, tokens not reported."
        )
    )
    assert "fallback report (the model call failed: ConnectError)" in fallback.describe()
    assert error().describe() == (
        "crashloop with fake:fake, run 1: error. the failure did not become visible"
    )


# prices


def test_load_prices_reads_the_price_of_each_model(tmp_path: Path) -> None:
    path = tmp_path / "prices.yaml"
    path.write_text(
        "currency: EUR\n"
        "models:\n"
        '  "ollama:qwen3:8b":\n'
        "    input_per_million_tokens: 0\n"
        "    output_per_million_tokens: 0\n"
        '  "anthropic:claude-test":\n'
        "    input_per_million_tokens: 2.5\n"
        "    output_per_million_tokens: 10\n",
        encoding="utf-8",
    )

    prices = load_prices(path)

    assert prices.currency == "EUR"
    assert prices.cost("anthropic:claude-test", 4000, 1000) == pytest.approx(0.02)
    assert prices.cost("ollama:qwen3:8b", 4000, 1000) == 0.0


def test_the_cost_needs_a_price_and_token_counts() -> None:
    prices = Prices.model_validate(
        {"models": {"a:b": {"input_per_million_tokens": 1, "output_per_million_tokens": 2}}}
    )

    assert prices.currency == "USD"
    assert prices.cost("c:d", 10, 10) is None
    assert prices.cost("a:b", None, 10) is None


@pytest.mark.parametrize(
    ("content", "message"),
    [
        ("models: {a: {input_per_million_tokens: -1, output_per_million_tokens: 1}}", "invalid"),
        ("models: {a: {input: 1, output: 1}}", "invalid"),
        ("currency: USD\n", "invalid"),
        ("models: [", "Could not read"),
    ],
)
def test_an_invalid_prices_file_is_rejected(tmp_path: Path, content: str, message: str) -> None:
    path = tmp_path / "prices.yaml"
    path.write_text(content, encoding="utf-8")

    with pytest.raises(PricesError, match=message):
        load_prices(path)


def test_a_missing_prices_file_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PricesError, match="Could not read"):
        load_prices(tmp_path / "missing.yaml")
