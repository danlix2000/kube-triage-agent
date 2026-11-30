"""Error results that evidence tools return instead of raising exceptions."""

from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class ErrorKind(StrEnum):
    """Category of a failed tool call."""

    NOT_FOUND = "not_found"
    FORBIDDEN = "forbidden"
    UNAUTHORIZED = "unauthorized"
    INVALID_REQUEST = "invalid_request"
    TIMEOUT = "timeout"
    UNAVAILABLE = "unavailable"
    API_ERROR = "api_error"


class ToolError(BaseModel):
    """A tool call that could not return its result."""

    model_config = ConfigDict(extra="forbid")

    error: ErrorKind
    message: str
    status: int | None = None
