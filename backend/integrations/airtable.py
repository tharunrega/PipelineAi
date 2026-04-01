"""
integrations/airtable.py — Airtable OAuth2 integration service.

Implements the full OAuth2 Authorization Code flow with PKCE (Proof Key for
Code Exchange). PKCE is required by Airtable and adds a layer of security
beyond the standard state token: even if the authorization code is intercepted
in transit, an attacker cannot exchange it without the code_verifier that only
our server knows.

Flow overview:
  authorize_airtable()     → generate auth URL + store CSRF state + PKCE verifier
  oauth2callback_airtable()→ validate state, exchange code for token, store creds
  get_airtable_credentials()→ retrieve + delete creds (single-read pattern)
  get_items_airtable()     → fetch Bases and Tables using stored access token

Design decisions:
  - asyncio.gather() is used throughout to run independent Redis operations and
    HTTP calls concurrently, reducing total latency.
  - The sync `requests` library has been replaced with async `httpx` to avoid
    blocking the event loop inside async route handlers.
  - State is base64url-encoded (consistent with HubSpot) so the full JSON
    payload survives URL-encoding round-trips without manual escaping.
"""

import asyncio
import base64
import hashlib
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

AIRTABLE_AUTH_BASE_URL = "https://airtable.com/oauth2/v1/authorize"
AIRTABLE_TOKEN_URL = "https://airtable.com/oauth2/v1/token"
AIRTABLE_BASES_URL = "https://api.airtable.com/v0/meta/bases"
AIRTABLE_TABLES_URL_TEMPLATE = "https://api.airtable.com/v0/meta/bases/{base_id}/tables"

# Scopes required for reading/writing records and schema metadata.
AIRTABLE_SCOPES = " ".join([
    "data.records:read",
    "data.records:write",
    "data.recordComments:read",
    "data.recordComments:write",
    "schema.bases:read",
    "schema.bases:write",
])


def _build_encoded_client_credentials() -> str:
    """
    Base64-encode the client_id:client_secret pair for HTTP Basic auth.

    Computed lazily (at call time rather than import time) so that config
    is fully loaded before access.
    """
    raw = f"{settings.airtable_client_id}:{settings.airtable_client_secret}"
    return base64.b64encode(raw.encode()).decode()


# ── OAuth2 Authorization Flow ──────────────────────────────────────────────────

async def authorize_airtable(user_id: str, org_id: str) -> str:
    """
    Generate the Airtable OAuth2 authorization URL with PKCE and store the
    CSRF state token and PKCE code_verifier in Redis.

    Args:
        user_id: Identifier for the authenticating user.
        org_id:  Identifier for the user's organization.

    Returns:
        The fully-constructed Airtable authorization URL to open in a pop-up.
    """
    # CSRF state: a random token embedded in the state payload so the callback
    # can confirm the request originated from our server.
    state_payload = {
        "state": secrets.token_urlsafe(32),
        "user_id": user_id,
        "org_id": org_id,
    }
    encoded_state = base64.urlsafe_b64encode(
        json.dumps(state_payload).encode("utf-8")
    ).decode("utf-8")

    # PKCE: generate a random code_verifier, then derive the code_challenge
    # as SHA-256(code_verifier) base64url-encoded (per RFC 7636).
    code_verifier = secrets.token_urlsafe(32)
    code_challenge = (
        base64.urlsafe_b64encode(
            hashlib.sha256(code_verifier.encode("utf-8")).digest()
        )
        .decode("utf-8")
        .rstrip("=")  # Airtable requires unpadded base64url
    )

    # Store state and verifier concurrently — both have the same TTL.
    ttl = settings.oauth_state_ttl_seconds
    await asyncio.gather(
        add_key_value_redis(
            f"airtable_state:{org_id}:{user_id}",
            json.dumps(state_payload),
            expire=ttl,
        ),
        add_key_value_redis(
            f"airtable_verifier:{org_id}:{user_id}",
            code_verifier,
            expire=ttl,
        ),
    )

    query_params = urlencode({
        "client_id": settings.airtable_client_id,
        "response_type": "code",
        "owner": "user",
        "redirect_uri": settings.airtable_redirect_uri,
        "state": encoded_state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
        "scope": AIRTABLE_SCOPES,
    })

    auth_url = f"{AIRTABLE_AUTH_BASE_URL}?{query_params}"
    logger.info("Generated Airtable auth URL | user={} org={}", user_id, org_id)
    return auth_url


async def oauth2callback_airtable(request: Request) -> HTMLResponse:
    """
    Handle the OAuth2 redirect from Airtable after the user grants permission.

    Validates the CSRF state token, exchanges the authorization code for an
    access token using the PKCE code_verifier, stores the token in Redis,
    then returns an auto-closing HTML page so the frontend polling loop
    can detect closure and retrieve the stored credentials.

    Args:
        request: Incoming FastAPI request carrying Airtable's query params.

    Returns:
        HTMLResponse: A minimal page with a window.close() script.

    Raises:
        IntegrationAuthError: On OAuth error, state mismatch, or token failure.
    """
    if request.query_params.get("error"):
        error_description = request.query_params.get(
            "error_description", "Airtable authorization was denied."
        )
        logger.warning("Airtable OAuth error: {}", error_description)
        raise IntegrationAuthError(error_description)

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

    # Retrieve and delete state + verifier concurrently.
    saved_state_raw, code_verifier_raw = await asyncio.gather(
        get_value_redis(f"airtable_state:{org_id}:{user_id}"),
        get_value_redis(f"airtable_verifier:{org_id}:{user_id}"),
    )

    if not saved_state_raw or original_state_token != json.loads(saved_state_raw).get("state"):
        logger.warning(
            "Airtable state mismatch | user={} org={} — possible CSRF attempt",
            user_id, org_id,
        )
        raise IntegrationAuthError("State token mismatch. Possible CSRF attack.")

    encoded_client_credentials = _build_encoded_client_credentials()

    async with httpx.AsyncClient() as http_client:
        token_response, _, _ = await asyncio.gather(
            http_client.post(
                AIRTABLE_TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "code": authorization_code,
                    "redirect_uri": settings.airtable_redirect_uri,
                    "client_id": settings.airtable_client_id,
                    "code_verifier": code_verifier_raw.decode("utf-8"),
                },
                headers={
                    "Authorization": f"Basic {encoded_client_credentials}",
                    "Content-Type": "application/x-www-form-urlencoded",
                },
            ),
            delete_key_redis(f"airtable_state:{org_id}:{user_id}"),
            delete_key_redis(f"airtable_verifier:{org_id}:{user_id}"),
        )

    token_data = token_response.json()

    if "access_token" not in token_data:
        logger.error(
            "Airtable token exchange failed | user={} org={} response={}",
            user_id, org_id, token_data,
        )
        raise IntegrationAuthError("Failed to obtain access token from Airtable.")

    await add_key_value_redis(
        f"airtable_credentials:{org_id}:{user_id}",
        json.dumps(token_data),
        expire=settings.oauth_state_ttl_seconds,
    )
    logger.info("Airtable credentials stored | user={} org={}", user_id, org_id)

    return HTMLResponse(content="<html><script>window.close();</script></html>")


async def get_airtable_credentials(user_id: str, org_id: str) -> dict:
    """
    Retrieve and immediately delete the Airtable credentials from Redis.

    The single-read-then-delete pattern prevents credential replay: once
    retrieved by the frontend, the token is removed from Redis regardless of
    whether the user completes any subsequent actions.

    Args:
        user_id: The authenticating user's identifier.
        org_id:  The organization identifier.

    Returns:
        The Airtable OAuth2 token response dict.

    Raises:
        CredentialNotFoundError: If no credentials exist in Redis.
    """
    raw_credentials = await get_value_redis(f"airtable_credentials:{org_id}:{user_id}")

    if not raw_credentials:
        raise CredentialNotFoundError("Airtable")

    credentials = json.loads(raw_credentials)
    await delete_key_redis(f"airtable_credentials:{org_id}:{user_id}")
    return credentials


# ── Data Loading ───────────────────────────────────────────────────────────────

def _build_airtable_integration_item(
    api_response_object: dict,
    item_type: str,
    parent_id: str = None,
    parent_name: str = None,
) -> IntegrationItem:
    """
    Map a single Airtable API object (base or table) to an IntegrationItem.

    The ID is suffixed with the type label (e.g., 'recXXX_Base') to prevent
    ID collisions between bases and tables that might share numeric IDs.

    Args:
        api_response_object: Raw dict from the Airtable REST API.
        item_type:           'Base' or 'Table'.
        parent_id:           The base ID for table items (None for bases).
        parent_name:         The base name for table items (None for bases).

    Returns:
        A populated IntegrationItem.
    """
    # Suffix parent_id with '_Base' to match the ID format used for bases.
    resolved_parent_id = f"{parent_id}_Base" if parent_id is not None else None

    return IntegrationItem(
        id=f"{api_response_object.get('id')}_{item_type}",
        name=api_response_object.get("name"),
        type=item_type,
        parent_id=resolved_parent_id,
        parent_path_or_name=parent_name,
    )


async def _fetch_all_airtable_bases(access_token: str) -> List[dict]:
    """
    Retrieve every Airtable base accessible to the authenticated user,
    following cursor-based pagination until all pages are consumed.

    Args:
        access_token: Valid Airtable OAuth2 access token.

    Returns:
        Flat list of raw base objects from the Airtable API.

    Raises:
        ExternalAPIError: If the Airtable API returns a non-200 status.
    """
    all_bases: List[dict] = []
    request_params: dict = {}
    auth_headers = {"Authorization": f"Bearer {access_token}"}

    async with httpx.AsyncClient(timeout=30.0) as http_client:
        while True:
            response = await http_client.get(
                AIRTABLE_BASES_URL,
                headers=auth_headers,
                params=request_params,
            )

            if response.status_code != 200:
                raise ExternalAPIError(
                    "Airtable",
                    f"Bases endpoint returned {response.status_code}: {response.text}",
                )

            response_body = response.json()
            all_bases.extend(response_body.get("bases", []))

            offset = response_body.get("offset")
            if not offset:
                break
            request_params["offset"] = offset

    return all_bases


async def _fetch_tables_for_base(
    http_client: httpx.AsyncClient,
    access_token: str,
    base_id: str,
) -> List[dict]:
    """
    Fetch all tables within a single Airtable base.

    Args:
        http_client:  Shared async HTTP client for connection reuse.
        access_token: Valid Airtable OAuth2 access token.
        base_id:      The Airtable base ID to introspect.

    Returns:
        List of raw table objects, or empty list on API failure.
    """
    tables_url = AIRTABLE_TABLES_URL_TEMPLATE.format(base_id=base_id)
    response = await http_client.get(
        tables_url,
        headers={"Authorization": f"Bearer {access_token}"},
    )

    if response.status_code != 200:
        logger.warning(
            "Failed to fetch tables for base={} status={}",
            base_id,
            response.status_code,
        )
        return []

    return response.json().get("tables", [])


async def get_items_airtable(credentials: str) -> List[IntegrationItem]:
    """
    Fetch all Airtable Bases and their nested Tables for the authenticated user,
    returning them as a flat list of IntegrationItem objects.

    The two-level hierarchy (Base → Table) is preserved via parent_id so that
    downstream pipeline nodes can reconstruct the tree if needed.

    Args:
        credentials: JSON string containing the Airtable OAuth2 token response.

    Returns:
        List of IntegrationItem objects (bases first, then their tables).

    Raises:
        InvalidCredentialsError: If the credentials JSON is malformed.
        ExternalAPIError:        If the Airtable API returns an error.
    """
    try:
        parsed_credentials = json.loads(credentials)
        access_token = parsed_credentials["access_token"]
    except (json.JSONDecodeError, KeyError):
        raise InvalidCredentialsError("Airtable")

    all_bases = await _fetch_all_airtable_bases(access_token)
    integration_items: List[IntegrationItem] = []

    async with httpx.AsyncClient() as http_client:
        for base in all_bases:
            # Add the base itself as a directory-level item.
            integration_items.append(
                _build_airtable_integration_item(base, "Base")
            )

            # Fetch and add all tables within this base.
            tables = await _fetch_tables_for_base(http_client, access_token, base.get("id"))
            for table in tables:
                integration_items.append(
                    _build_airtable_integration_item(
                        table,
                        "Table",
                        parent_id=base.get("id"),
                        parent_name=base.get("name"),
                    )
                )

    logger.info(
        "Airtable data loaded | bases={} total_items={}",
        len(all_bases),
        len(integration_items),
    )
    return integration_items
