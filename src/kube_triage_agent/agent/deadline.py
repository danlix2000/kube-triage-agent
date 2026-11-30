"""Hard time limits for blocking calls such as LLM requests."""

import contextvars
import threading
from collections.abc import Callable


class DeadlineExceededError(TimeoutError):
    """A call did not finish within its time limit."""


def call_with_timeout[T](function: Callable[[], T], seconds: float) -> T:
    """Run function and return its result, or raise DeadlineExceededError after seconds.

    The call runs in a daemon thread with a copy of the context of the caller, so that
    context variables such as the investigation ID of the log lines stay set. If it does
    not finish in time, the caller moves on and the thread ends on its own when the
    underlying request returns or times out.
    """
    if seconds <= 0:
        raise DeadlineExceededError("no time left")
    outcome: dict[str, object] = {}
    context = contextvars.copy_context()

    def run() -> None:
        try:
            outcome["result"] = context.run(function)
        except BaseException as error:
            outcome["error"] = error

    thread = threading.Thread(target=run, name="kube-triage-call", daemon=True)
    thread.start()
    thread.join(seconds)
    if thread.is_alive():
        raise DeadlineExceededError(f"the call did not finish within {seconds:.0f} seconds")
    if "error" in outcome:
        error = outcome["error"]
        assert isinstance(error, BaseException)
        raise error
    return outcome["result"]  # type: ignore[return-value]
