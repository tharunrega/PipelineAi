"""
core/exceptions.py — Custom exception hierarchy for Pipeline.

Defining a structured exception tree gives us two key benefits:
  1. The global error handler can map specific exceptions to specific HTTP
     status codes without any try/except logic in route handlers.
  2. Callers (services, routers) can raise semantically meaningful errors
     instead of raw HTTPException, keeping business logic decoupled from
     the HTTP transport layer.

Design pattern: Exception hierarchy — every application error extends
PipelineBaseError, so a single except clause in the middleware handles all
application-level failures without leaking implementation details.
"""


class PipelineBaseError(Exception):
    """
    Root exception for all Pipeline application-level errors.

    Attributes:
        message:     Human-readable description safe to surface to clients.
        status_code: HTTP status code the error handler should return.
    """

    def __init__(self, message: str, status_code: int = 500) -> None:
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class IntegrationAuthError(PipelineBaseError):
    """
    Raised when an OAuth2 flow validation step fails.

    Covers state token mismatch (potential CSRF), denied authorization,
    missing required query parameters, and failed token exchange.
    """

    def __init__(self, message: str) -> None:
        super().__init__(message, status_code=400)


class CredentialNotFoundError(PipelineBaseError):
    """
    Raised when the Redis lookup for short-lived credentials returns empty.

    This usually means the user hasn't completed the OAuth flow yet, the
    10-minute TTL has elapsed, or the credentials were already consumed by
    a prior request (single-read-then-delete pattern).
    """

    def __init__(self, integration_name: str) -> None:
        super().__init__(
            f"No {integration_name} credentials found. "
            "Please complete the OAuth flow first.",
            status_code=400,
        )


class ExternalAPIError(PipelineBaseError):
    """
    Raised when a third-party API call returns an unexpected failure.

    We return 502 (Bad Gateway) because the error originates upstream —
    our server is functioning correctly but the dependency is not.
    """

    def __init__(self, service_name: str, detail: str) -> None:
        super().__init__(
            f"{service_name} API returned an error: {detail}",
            status_code=502,
        )


class InvalidCredentialsError(PipelineBaseError):
    """
    Raised when the credential payload provided by the client is malformed
    or cannot be parsed (e.g., invalid JSON, missing access_token field).
    """

    def __init__(self, integration_name: str) -> None:
        super().__init__(
            f"Invalid or malformed {integration_name} credentials provided.",
            status_code=422,
        )
