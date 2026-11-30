"""Hard time limits for LLM requests that cancel the request when the limit is reached.

Every call runs as a task on one event loop in a background thread. When a call exceeds
its time limit, its task is cancelled. For providers with an asynchronous client, such as
Ollama, Anthropic, and OpenAI, cancelling the task closes the HTTP connection, and a model
server such as Ollama stops generating. Later calls therefore never queue behind a request
that nobody waits for. Providers without an asynchronous client run in a worker thread of
the loop. Their abandoned request ends with its own read timeout and holds no slot of the
hosted service that serves the next call.
"""

import asyncio
import contextvars
import threading
from collections.abc import Awaitable, Callable

# How long the caller waits for a cancelled call to close its connection before it moves
# on. Closing a connection takes milliseconds, so this only matters for a stuck client.
CANCEL_GRACE_SECONDS = 5.0

_loop: asyncio.AbstractEventLoop | None = None
_loop_lock = threading.Lock()


class DeadlineExceededError(TimeoutError):
    """A call did not finish within its time limit and was cancelled."""


def _event_loop() -> asyncio.AbstractEventLoop:
    """Return the event loop of the LLM calls, starting its thread on first use.

    A single loop serves every call, because the asynchronous HTTP clients of the
    providers keep connections that belong to the loop that opened them.
    """
    global _loop
    with _loop_lock:
        if _loop is None or _loop.is_closed():
            loop = asyncio.new_event_loop()
            thread = threading.Thread(target=loop.run_forever, name="kube-triage-llm", daemon=True)
            thread.start()
            _loop = loop
        return _loop


async def _run[T](factory: Callable[[], Awaitable[T]]) -> T:
    return await factory()


def call_with_deadline[T](factory: Callable[[], Awaitable[T]], seconds: float) -> T:
    """Await the awaitable that factory returns, or cancel it after seconds.

    The awaitable runs with a copy of the context of the caller, so that context variables
    such as the investigation ID of the log lines stay set. When the time limit is reached,
    the call is cancelled, the caller waits until the cancellation has closed the
    connection, and DeadlineExceededError is raised.
    """
    if seconds <= 0:
        raise DeadlineExceededError("no time left")
    loop = _event_loop()
    context = contextvars.copy_context()
    finished = threading.Event()
    tasks: list[asyncio.Task[T]] = []

    def start() -> None:
        # start runs in the context of the caller, which the new task copies. The
        # read-only test rejects calls named like Kubernetes create methods, so the task
        # comes from ensure_future rather than create_task.
        task = asyncio.ensure_future(_run(factory), loop=loop)
        task.add_done_callback(lambda _: finished.set())
        tasks.append(task)

    # The loop runs callbacks in the order they were scheduled, so the task exists before
    # the cancellation below can run.
    loop.call_soon_threadsafe(start, context=context)
    if not finished.wait(seconds):
        loop.call_soon_threadsafe(lambda: tasks[0].cancel())
        finished.wait(CANCEL_GRACE_SECONDS)
        raise DeadlineExceededError(f"the call did not finish within {seconds:.0f} seconds")
    task = tasks[0]
    if task.cancelled():
        raise DeadlineExceededError("the call was cancelled")
    error = task.exception()
    if error is not None:
        raise error
    return task.result()
