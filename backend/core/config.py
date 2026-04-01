"""
core/config.py — Centralized application configuration.

All runtime settings are loaded from environment variables (or a .env file)
via pydantic-settings BaseSettings. This is the single source of truth for
every configurable value in the application — no scattered os.environ.get()
calls throughout the codebase.

Design pattern: Singleton — the module-level `settings` instance is created
once at import time and shared across all modules.
"""

from typing import List

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Application-wide settings, validated and type-coerced by Pydantic.

    Sensitive values (client IDs, client secrets) MUST be provided via
    environment variables or a .env file. The defaults here are safe for
    local development only — real OAuth credentials are required for any
    integration to function.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ── Redis ──────────────────────────────────────────────────────────────
    redis_host: str = Field("localhost", alias="REDIS_HOST")
    redis_port: int = Field(6379, alias="REDIS_PORT")
    redis_db: int = Field(0, alias="REDIS_DB")

    # Short-lived token TTL for OAuth CSRF state and transient credentials.
    # 600 s (10 min) balances UX against security — long enough for the user
    # to complete the browser OAuth flow, short enough to limit exposure.
    oauth_state_ttl_seconds: int = Field(600, alias="OAUTH_STATE_TTL_SECONDS")

    # ── Airtable OAuth2 ────────────────────────────────────────────────────
    airtable_client_id: str = Field("", alias="AIRTABLE_CLIENT_ID")
    airtable_client_secret: str = Field("", alias="AIRTABLE_CLIENT_SECRET")
    airtable_redirect_uri: str = Field(
        "http://localhost:8000/integrations/airtable/oauth2callback",
        alias="AIRTABLE_REDIRECT_URI",
    )

    # ── Notion OAuth2 ──────────────────────────────────────────────────────
    notion_client_id: str = Field("", alias="NOTION_CLIENT_ID")
    notion_client_secret: str = Field("", alias="NOTION_CLIENT_SECRET")
    notion_redirect_uri: str = Field(
        "http://localhost:8000/integrations/notion/oauth2callback",
        alias="NOTION_REDIRECT_URI",
    )

    # ── HubSpot OAuth2 ─────────────────────────────────────────────────────
    hubspot_client_id: str = Field("", alias="HUBSPOT_CLIENT_ID")
    hubspot_client_secret: str = Field("", alias="HUBSPOT_CLIENT_SECRET")
    hubspot_redirect_uri: str = Field(
        "http://localhost:8000/integrations/hubspot/oauth2callback",
        alias="HUBSPOT_REDIRECT_URI",
    )

    # ── CORS ───────────────────────────────────────────────────────────────
    # Comma-separated list of allowed origins, e.g.:
    # ALLOWED_ORIGINS="http://localhost:3000,https://app.pipeline.ai"
    allowed_origins: str = Field("http://localhost:3000", alias="ALLOWED_ORIGINS")

    @property
    def allowed_origins_list(self) -> List[str]:
        """Parse the comma-separated ALLOWED_ORIGINS string into a list."""
        return [origin.strip() for origin in self.allowed_origins.split(",")]


# Module-level singleton — imported by all modules that need configuration.
settings = Settings()
