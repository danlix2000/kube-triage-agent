"""Conversion of Kubernetes API failures into ToolError results."""

import functools
import json
import logging
from collections.abc import Callable

from kubernetes.client.exceptions import ApiException
from urllib3.exceptions import HTTPError, MaxRetryError, NewConnectionError
from urllib3.exceptions import TimeoutError as Urllib3TimeoutError

from kube_triage_agent.results import ErrorKind, ToolError

logger = logging.getLogger(__name__)

_STATUS_KINDS = {
    400: ErrorKind.INVALID_REQUEST,
    401: ErrorKind.UNAUTHORIZED,
    403: ErrorKind.FORBIDDEN,
    404: ErrorKind.NOT_FOUND,
    410: ErrorKind.NOT_FOUND,
}


def _api_message(error: ApiException) -> str:
    """Return the message from a Kubernetes Status body, or the HTTP reason."""
    body = error.body
    if body:
        try:
            status = json.loads(body)
        except ValueError:
            return str(body).strip()
        if isinstance(status, dict) and status.get("message"):
            return str(status["message"])
    return str(error.reason or "unknown error")


def error_from_exception(error: Exception, subject: str) -> ToolError:
    """Describe a failed API call on subject, such as "Pod demo/web", as a ToolError."""
    if isinstance(error, ApiException):
        status = error.status
        kind = _STATUS_KINDS.get(status or 0, ErrorKind.API_ERROR)
        message = _api_message(error)
        if kind is ErrorKind.NOT_FOUND:
            return ToolError(
                error=kind,
                status=status,
                message=f"{subject} was not found. It may have been deleted. ({message})",
            )
        return ToolError(error=kind, status=status, message=f"{subject}: {message}")

    reason = error.reason if isinstance(error, MaxRetryError) else error
    # NewConnectionError subclasses ConnectTimeoutError in urllib3, but a refused
    # connection or a failed DNS lookup means the API is unreachable, not slow.
    if isinstance(reason, Urllib3TimeoutError | TimeoutError) and not isinstance(
        reason, NewConnectionError
    ):
        return ToolError(
            error=ErrorKind.TIMEOUT,
            message=f"{subject}: the Kubernetes API did not respond in time.",
        )
    if isinstance(error, HTTPError | OSError):
        return ToolError(
            error=ErrorKind.UNAVAILABLE,
            message=f"{subject}: the Kubernetes API is unreachable ({reason}).",
        )

    logger.warning("Unexpected error while reading %s", subject, exc_info=error)
    return ToolError(
        error=ErrorKind.API_ERROR,
        message=f"{subject}: unexpected {type(error).__name__}: {error}",
    )


def call_api[T](subject: str, request: Callable[[], T]) -> T | ToolError:
    """Run one API request and return its result, or a ToolError if it fails."""
    try:
        return request()
    except Exception as error:
        return error_from_exception(error, subject)


def guarded[**P, R](tool: Callable[P, R]) -> Callable[P, R | ToolError]:
    """Make a tool return a ToolError instead of raising on any unexpected failure.

    API calls inside the tool use call_api for specific messages. The guard also covers
    the conversion of API objects, for example when a response has an unexpected shape.
    """

    @functools.wraps(tool)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R | ToolError:
        return call_api(tool.__name__, lambda: tool(*args, **kwargs))

    return wrapper
