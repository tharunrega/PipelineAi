"""
schemas/requests.py — Pydantic v2 input validation models for all API endpoints.

Validating at the boundary (before any business logic executes) ensures:
  - Malformed inputs are rejected with clear 422 errors before touching Redis
    or any external API.
  - Business logic (services) can assume clean, well-typed inputs.
  - Validation rules are documented in one place and automatically surfaced
    in FastAPI's auto-generated OpenAPI spec.

Design pattern: Data Transfer Object (DTO) — these models represent the
contract between HTTP clients and our service layer.
"""

import json

from pydantic import BaseModel, Field, field_validator


class OAuthInitiateRequest(BaseModel):
    """
    Request body for initiating an OAuth2 authorization flow.

    Both fields are required — user_id/org_id form a composite cache key in
    Redis so concurrent OAuth flows from different users don't collide.
    """

    user_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Unique identifier for the user initiating the OAuth flow.",
        examples=["user_abc123"],
    )
    org_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Identifier for the user's organization.",
        examples=["org_xyz789"],
    )

    @field_validator("user_id", "org_id", mode="before")
    @classmethod
    def strip_whitespace_and_validate(cls, value: str) -> str:
        """Trim accidental whitespace and reject blank strings after trimming."""
        if not isinstance(value, str):
            raise ValueError("Must be a string.")
        stripped = value.strip()
        if not stripped:
            raise ValueError("Must not be blank or whitespace-only.")
        return stripped


class CredentialsRetrieveRequest(BaseModel):
    """
    Request body for retrieving short-lived credentials from Redis after the
    OAuth2 callback has completed and the pop-up window has closed.
    """

    user_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="The user whose credentials to retrieve.",
    )
    org_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="The organization the user belongs to.",
    )

    @field_validator("user_id", "org_id", mode="before")
    @classmethod
    def strip_whitespace_and_validate(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Must be a string.")
        stripped = value.strip()
        if not stripped:
            raise ValueError("Must not be blank or whitespace-only.")
        return stripped


class LoadIntegrationDataRequest(BaseModel):
    """
    Request body for loading data from an authenticated integration.

    The `credentials` field carries the JSON-serialized OAuth2 token
    response. We accept it as a raw string because the frontend stores and
    transmits it as a FormData field — the service layer is responsible for
    parsing and using the token payload.
    """

    credentials: str = Field(
        ...,
        min_length=2,
        description=(
            "JSON-serialized OAuth2 credentials returned by the /credentials "
            "endpoint. Must contain at minimum an 'access_token' key."
        ),
        examples=['{"access_token": "pat_xxx", "token_type": "Bearer"}'],
    )

    @field_validator("credentials", mode="before")
    @classmethod
    def must_be_valid_json_object_with_access_token(cls, value: str) -> str:
        """Ensure the credentials field is parseable JSON with an access_token."""
        if not isinstance(value, str):
            raise ValueError("Must be a string.")
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"Must be valid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise ValueError("Must be a JSON object, not an array or scalar.")
        if "access_token" not in parsed:
            raise ValueError("JSON object must contain an 'access_token' field.")
        return value
