"""Tests for the time limit of LLM calls, which cancels a call that runs too long."""

import asyncio
from contextvars import ContextVar

import pytest

from kube_triage_agent.agent.deadline import DeadlineExceededError, call_with_deadline

request_id: ContextVar[str | None] = ContextVar("request_id", default=None)


async def wait_until_cancelled(cancelled: list[bool]) -> str:
    try:
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        cancelled.append(True)
        raise
    return "never"


def test_returns_the_result_of_the_call() -> None:
    async def answer() -> int:
        return 42

    assert call_with_deadline(answer, 5) == 42


def test_raises_the_error_of_the_call() -> None:
    async def broken() -> None:
        raise RuntimeError("connection refused")

    with pytest.raises(RuntimeError, match="connection refused"):
        call_with_deadline(broken, 5)


def test_cancels_a_call_that_exceeds_its_limit() -> None:
    cancelled: list[bool] = []

    with pytest.raises(DeadlineExceededError, match="did not finish"):
        call_with_deadline(lambda: wait_until_cancelled(cancelled), 0.05)

    # The caller waits for the cancellation, so it has happened once the error is raised.
    assert cancelled == [True]


def test_a_timed_out_call_does_not_delay_the_next_call() -> None:
    # A model server that serves one request at a time, like Ollama on a CPU. A request
    # holds the slot until it finishes or its connection closes.
    slot = asyncio.Lock()
    cancelled: list[bool] = []

    async def slow_request() -> str:
        async with slot:
            return await wait_until_cancelled(cancelled)

    async def next_request() -> str:
        async with slot:
            return "OK"

    with pytest.raises(DeadlineExceededError):
        call_with_deadline(slow_request, 0.05)

    # Without the cancellation, the slow request would keep the slot forever, and this
    # call would reach its own limit instead of returning.
    assert call_with_deadline(next_request, 30) == "OK"
    assert cancelled == [True]


def test_rejects_a_call_without_time_left() -> None:
    started: list[bool] = []

    async def record() -> None:
        started.append(True)

    with pytest.raises(DeadlineExceededError, match="no time left"):
        call_with_deadline(record, 0)
    assert started == []


def test_keeps_the_context_variables_of_the_caller() -> None:
    async def current() -> str | None:
        return request_id.get()

    token = request_id.set("inv-7")
    try:
        assert call_with_deadline(current, 5) == "inv-7"
    finally:
        request_id.reset(token)
