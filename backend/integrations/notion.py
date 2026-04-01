"""
integrations/notion.py — Notion OAuth2 integration service.

Implements the standard Authorization Code flow (Notion does not require PKCE).

Key fix vs. original: the state payload is now base64url-encoded before being
appended to the authorization URL, matching the pattern used by Airtable and
HubSpot. The original raw-JSON state was a security concern because:
  1. JSON special characters (braces, quotes, spaces) required additional URL
     encoding — leading to double-encoding bugs in some browser versions.
  2. The state value was human-readable, exposing user_id/org_id in server logs
     of the authorization server.

All synchronous `requests` calls have been replaced with async `httpx` to avoid
blocking the event loop inside async route handlers.
"""

import asyncio
import base64
import json
import secrets
from typing import List
from urllib.parse import urlencode

import httpx
from fastapi import Request
from fastapi.responses import HTMLResponse
from loguru import logger

from core.config import settings
from core.exceptions import (
    CredentialNotFoundError,
    ExternalAPIError,
    IntegrationAuthError,
    InvalidCredentialsError,
)
from integrations.integration_item import IntegrationItem
from redis_client import add_key_value_redis, delete_key_redis, get_value_redis

# ── Constants ──────────────────────────────────────────────────────────────────

NOTION_AUTH_BASE_URL = "https://api.notion.com/v1/oauth/authorize"
NOTION_TOKEN_URL = "https://api.notion.com/v1/oauth/token"
NOTION_SEARCH_URL = "https://api.notion.com/v1/search"
NOTION_API_VERSION = "2022-06-28"


def _build_encoded_client_credentials() -> str:
    """Base64-encode client_id:client_secret for HTTP Basic auth headers."""
    raw = f"{settings.notion_client_id}:{settings.notion_client_secret}"
    return base64.b64encode(raw.encode()).decode()


# ── OAuth2 Authorization Flow ──────────────────────────────────────────────────

async def authorize_notion(user_id: str, org_id: str) -> str:
    """
    Generate the Notion OAuth2 authorization URL and store a CSRF state token.

    Args:
        user_id: Identifier for the authenticating user.
        org_id:  Identifier for the user's organization.

    Returns:
        Fully-constructed Notion authorization URL for the frontend to open.
    """
    state_payload = {
        "state": secrets.token_urlsafe(32),
        "user_id": user_id,
        "org_id": org_id,
    }
    # Base64url-encode the full payload for safe URL transit (consistent with
    # the Airtable and HubSpot integrations — original used raw JSON).
    encoded_state = base64.urlsafe_b64encode(
        json.dumps(state_payload).encode("utf-8")
    ).decode("utf-8")

    await add_key_value_redis(
        f"notion_state:{org_id}:{user_id}",
        json.dumps(state_payload),
        expire=settings.oauth_state_ttl_seconds,
    )

    query_params = urlencode({
        "client_id": settings.notion_client_id,
        "response_type": "code",
        "owner": "user",
        "redirect_uri": settings.notion_redirect_uri,
        "state": encoded_state,
    })

    auth_url = f"{NOTION_AUTH_BASE_URL}?{query_params}"
    logger.info("Generated Notion auth URL | user={} org={}", user_id, org_id)
    return auth_url


async def oauth2callback_notion(request: Request) -> HTMLResponse:
    """
    Handle the OAuth2 redirect from Notion after the user grants permission.

    Validates the CSRF state token, exchanges the authorization code for an
    access token, stores it in Redis, then closes the OAuth pop-up window.

    Args:
        request: Incoming FastAPI request carrying Notion's query parameters.

    Returns:
        HTMLResponse with an auto-closing script for the pop-up window.

    Raises:
        IntegrationAuthError: On denial, missing params, or state mismatch.
    """
    if request.query_params.get("error"):
        error_message = request.query_params.get("error_description", "Notion authorization was denied.")
        logger.warning("Notion OAuth error: {}", error_message)
        raise IntegrationAuthError(error_message)

    authorization_code = request.query_params.get("code")
    encoded_state = request.query_params.get("state")

    if not authorization_code or not encoded_state:
        raise IntegrationAuthError(
            "Missing required OAuth parameters: code and state."
        )

    try:
        state_payload = json.loads(
            base64.urlsafe_b64decode(encoded_state).decode("utf-8")
        )
    except Exception:
        raise IntegrationAuthError("Malformed state parameter — could not decode.")

    original_state_token = state_payload.get("state")
    user_id = state_payload.get("user_id")
    org_id = state_payload.get("org_id")

    saved_state_raw = await get_value_redis(f"notion_state:{org_id}:{user_id}")

    if not saved_state_raw or original_state_token != json.loads(saved_state_raw).get("state"):
        logger.warning(
            "Notion state mismatch | user={} org={} — possible CSRF attempt",
            user_id, org_id,
        )
        raise IntegrationAuthError("State token mismatch. Possible CSRF attack.")

    encoded_client_credentials = _build_encoded_client_credentials()

    async with httpx.AsyncClient() as http_client:
        token_response, _ = await asyncio.gather(
            http_client.post(
                NOTION_TOKEN_URL,
                json={
                    "grant_type": "authorization_code",
                    "code": authorization_code,
                    "redirect_uri": settings.notion_redirect_uri,
                },
                headers={
                    "Authorization": f"Basic {encoded_client_credentials}",
                    "Content-Type": "application/json",
                },
            ),
            delete_key_redis(f"notion_state:{org_id}:{user_id}"),
        )

    token_data = token_response.json()

    if "access_token" not in token_data:
        logger.error(
            "Notion token exchange failed | user={} org={} response={}",
            user_id, org_id, token_data,
        )
        raise IntegrationAuthError("Failed to obtain access token from Notion.")

    await add_key_value_redis(
        f"notion_credentials:{org_id}:{user_id}",
        json.dumps(token_data),
        expire=settings.oauth_state_ttl_seconds,
    )
    logger.info("Notion credentials stored | user={} org={}", user_id, org_id)

    return HTMLResponse(content="<html><script>window.close();</script></html>")


async def get_notion_credentials(user_id: str, org_id: str) -> dict:
    """
    Retrieve and immediately delete Notion credentials from Redis.

    Args:
        user_id: The authenticating user's identifier.
        org_id:  The organization identifier.

    Returns:
        The Notion OAuth2 token response dict.

    Raises:
        CredentialNotFoundError: If no credentials exist in Redis.
    """
    raw_credentials = await get_value_redis(f"notion_credentials:{org_id}:{user_id}")

    if not raw_credentials:
        raise CredentialNotFoundError("Notion")

    credentials = json.loads(raw_credentials)
    await delete_key_redis(f"notion_credentials:{org_id}:{user_id}")
    return credentials


# ── Data Loading ───────────────────────────────────────────────────────────────

def _extract_display_name_from_notion_properties(properties: dict) -> str:
    """
    Recursively search a Notion object's properties dict for a 'content'
    field, which carries the plain-text title in most Notion object types.

    Notion's property schema is deeply nested and varies by object type, so
    we traverse the entire properties tree rather than hardcoding a path.

    Args:
        properties: The 'properties' dict from a Notion search result.

    Returns:
        The first 'content' string found, or None if absent.
    """
    def _recursive_search(data: dict) -> str:
        if "content" in data:
            return data["content"]
        for value in data.values():
            if isinstance(value, dict):
                result = _recursive_search(value)
                if result is not None:
                    return result
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, dict):
                        result = _recursive_search(item)
                        if result is not None:
                            return result
        return None

    return _recursive_search(properties)


def _build_notion_integration_item(notion_object: dict) -> IntegrationItem:
    """
    Map a single Notion search result to a Pipeline IntegrationItem.

    Notion objects have a complex, type-dependent structure for their title.
    We apply a fallback chain:
      1. Search 'properties' recursively for a 'content' field (most pages).
      2. Search the full object recursively (some database schema objects).
      3. Fall back to 'multi_select' (Notion's internal label for untitled items).

    The object type ('page', 'database') is prepended to the content string so
    the display name is unambiguous even when multiple types share a title.

    Args:
        notion_object: A single result dict from the Notion search API.

    Returns:
        A populated IntegrationItem.
    """
    parent_type = notion_object.get("parent", {}).get("type", "")
    if parent_type == "workspace":
        parent_id = None
    else:
        parent_id = notion_object.get("parent", {}).get(parent_type)

    # Apply the three-step fallback chain for the display name.
    content = _extract_display_name_from_notion_properties(
        notion_object.get("properties", {})
    )
    if content is None:
        content = _extract_display_name_from_notion_properties(notion_object)
    if content is None:
        content = "multi_select"

    display_name = f"{notion_object.get('object', 'object')} {content}"

    return IntegrationItem(
        id=notion_object.get("id"),
        type=notion_object.get("object"),
        name=display_name,
        creation_time=notion_object.get("created_time"),
        last_modified_time=notion_object.get("last_edited_time"),
        parent_id=parent_id,
    )


async def get_items_notion(credentials: str) -> List[IntegrationItem]:
    """
    Search the entire Notion workspace accessible to the authenticated user
    and return all objects as Pipeline IntegrationItems.

    The Notion search endpoint returns all pages and databases the integration
    has been granted access to — no pagination handling is needed for most
    workspaces, but the results are naturally bounded by the OAuth scope.

    Args:
        credentials: JSON string containing the Notion OAuth2 token response.

    Returns:
        List of IntegrationItem objects for all accessible Notion objects.

    Raises:
        InvalidCredentialsError: If the credentials JSON is malformed.
        ExternalAPIError:        If the Notion API returns an error.
    """
    try:
        parsed_credentials = json.loads(credentials)
        access_token = parsed_credentials["access_token"]
    except (json.JSONDecodeError, KeyError):
        raise InvalidCredentialsError("Notion")

    notion_results = []
    request_body: dict = {"page_size": 100}

    async with httpx.AsyncClient(timeout=30.0) as http_client:
        while True:
            response = await http_client.post(
                NOTION_SEARCH_URL,
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Notion-Version": NOTION_API_VERSION,
                },
                json=request_body,
            )

            if response.status_code != 200:
                raise ExternalAPIError(
                    "Notion",
                    f"Search endpoint returned {response.status_code}: {response.text}",
                )

            response_body = response.json()
            notion_results.extend(response_body.get("results", []))

            if not response_body.get("has_more"):
                break
            request_body["start_cursor"] = response_body.get("next_cursor")

    integration_items = [
        _build_notion_integration_item(result) for result in notion_results
    ]

    logger.info("Notion data loaded | total_items={}", len(integration_items))
    return integration_items
