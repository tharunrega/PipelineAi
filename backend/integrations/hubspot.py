"""
integrations/hubspot.py — HubSpot OAuth2 integration service.

Implements the standard Authorization Code flow (HubSpot does not require PKCE)
to obtain an access token, then queries the CRM v3 API to surface Contacts,
Companies, and Deals as unified IntegrationItem objects.

Design decisions:
  - Scoped to the three core CRM object types most relevant to automation
    pipelines. Additional scopes can be appended to HUBSPOT_SCOPES without
    changing any other code.
  - The synchronous pagination loop in _fetch_all_hubspot_crm_objects runs via
    httpx.AsyncClient to remain non-blocking within the async event loop.
  - State payload is base64url-encoded for safe URL transit (consistent with
    the Airtable and Notion integrations in this codebase).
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

HUBSPOT_AUTH_URL = "https://app.hubspot.com/oauth/authorize"
HUBSPOT_TOKEN_URL = "https://api.hubspot.com/oauth/v1/token"
HUBSPOT_CRM_BASE_URL = "https://api.hubspot.com/crm/v3/objects"

# CRM object types exposed through Pipeline, with the properties we fetch
# for each. Property lists are intentionally minimal — fetch only what the
# IntegrationItem schema can represent.
CRM_OBJECT_CONFIGS = [
    ("contacts", "Contact",  ["firstname", "lastname", "email", "phone"]),
    ("companies", "Company", ["name", "domain", "industry", "city"]),
    ("deals",     "Deal",    ["dealname", "amount", "dealstage", "closedate"]),
]

# Scopes covering the three core CRM object types.
HUBSPOT_SCOPES = " ".join([
    "crm.objects.contacts.read",
    "crm.objects.companies.read",
    "crm.objects.deals.read",
])

# Maximum objects per CRM API page (HubSpot cap is 100).
HUBSPOT_PAGE_SIZE = 100


# ── OAuth2 Authorization Flow ──────────────────────────────────────────────────

async def authorize_hubspot(user_id: str, org_id: str) -> str:
    """
    Generate the HubSpot OAuth2 authorization URL and persist a short-lived
    CSRF state token in Redis so the callback can validate the round-trip.

    Args:
        user_id: Identifier for the user initiating the OAuth flow.
        org_id:  Identifier for the organization the user belongs to.

    Returns:
        The fully-constructed HubSpot authorization URL.
    """
    state_payload = {
        "state": secrets.token_urlsafe(32),
        "user_id": user_id,
        "org_id": org_id,
    }
    encoded_state = base64.urlsafe_b64encode(
        json.dumps(state_payload).encode()
    ).decode()

    await add_key_value_redis(
        f"hubspot_state:{org_id}:{user_id}",
        json.dumps(state_payload),
        expire=settings.oauth_state_ttl_seconds,
    )

    query_params = urlencode({
        "client_id": settings.hubspot_client_id,
        "redirect_uri": settings.hubspot_redirect_uri,
        "scope": HUBSPOT_SCOPES,
        "state": encoded_state,
    })

    auth_url = f"{HUBSPOT_AUTH_URL}?{query_params}"
    logger.info("Generated HubSpot auth URL | user={} org={}", user_id, org_id)
    return auth_url


async def oauth2callback_hubspot(request: Request) -> HTMLResponse:
    """
    Handle the OAuth2 redirect from HubSpot after the user grants permission.

    Validates the CSRF state token, exchanges the authorization code for an
    access token, stores the token in Redis (TTL: oauth_state_ttl_seconds),
    then closes the pop-up so the frontend polling loop can pick up credentials.

    Args:
        request: The incoming FastAPI request containing HubSpot's query params.

    Returns:
        An HTML page that auto-closes the OAuth pop-up window.

    Raises:
        IntegrationAuthError: On OAuth error, missing params, or state mismatch.
    """
    if request.query_params.get("error"):
        error_description = request.query_params.get(
            "error_description", "HubSpot authorization was denied."
        )
        logger.warning("HubSpot OAuth error: {}", error_description)
        raise IntegrationAuthError(error_description)

    authorization_code = request.query_params.get("code")
    encoded_state = request.query_params.get("state")

    if not authorization_code or not encoded_state:
        raise IntegrationAuthError(
            "Missing required OAuth parameters: code and state."
        )

    try:
        state_payload = json.loads(base64.urlsafe_b64decode(encoded_state).decode())
    except Exception:
        raise IntegrationAuthError("Malformed state parameter — could not decode.")

    original_state_token = state_payload.get("state")
    user_id = state_payload.get("user_id")
    org_id = state_payload.get("org_id")

    saved_state_raw = await get_value_redis(f"hubspot_state:{org_id}:{user_id}")

    if not saved_state_raw or original_state_token != json.loads(saved_state_raw).get("state"):
        logger.warning(
            "HubSpot state mismatch | user={} org={} — possible CSRF attempt",
            user_id, org_id,
        )
        raise IntegrationAuthError("State token mismatch. Possible CSRF attack.")

    async with httpx.AsyncClient() as http_client:
        token_response, _ = await asyncio.gather(
            http_client.post(
                HUBSPOT_TOKEN_URL,
                data={
                    "grant_type": "authorization_code",
                    "client_id": settings.hubspot_client_id,
                    "client_secret": settings.hubspot_client_secret,
                    "redirect_uri": settings.hubspot_redirect_uri,
                    "code": authorization_code,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            ),
            delete_key_redis(f"hubspot_state:{org_id}:{user_id}"),
        )

    token_data = token_response.json()

    if "access_token" not in token_data:
        logger.error(
            "HubSpot token exchange failed | user={} org={} response={}",
            user_id, org_id, token_data,
        )
        raise IntegrationAuthError("Failed to obtain access token from HubSpot.")

    await add_key_value_redis(
        f"hubspot_credentials:{org_id}:{user_id}",
        json.dumps(token_data),
        expire=settings.oauth_state_ttl_seconds,
    )
    logger.info("HubSpot credentials stored | user={} org={}", user_id, org_id)

    return HTMLResponse(content="<html><script>window.close();</script></html>")


async def get_hubspot_credentials(user_id: str, org_id: str) -> dict:
    """
    Retrieve and immediately delete the short-lived HubSpot credentials from Redis.

    Args:
        user_id: Identifier for the user whose credentials to retrieve.
        org_id:  Identifier for the organization.

    Returns:
        The HubSpot token response dict (access_token, refresh_token, etc.).

    Raises:
        CredentialNotFoundError: If no credentials are found in Redis.
    """
    raw_credentials = await get_value_redis(f"hubspot_credentials:{org_id}:{user_id}")

    if not raw_credentials:
        raise CredentialNotFoundError("HubSpot")

    credentials = json.loads(raw_credentials)
    await delete_key_redis(f"hubspot_credentials:{org_id}:{user_id}")
    return credentials


# ── CRM Data Loading ───────────────────────────────────────────────────────────

def _map_hubspot_object_to_integration_item(
    raw_crm_object: dict,
    item_type: str,
) -> IntegrationItem:
    """
    Map a raw HubSpot CRM API response object to a Pipeline IntegrationItem.

    Each CRM object type uses different property keys for its display name,
    so we handle the mapping explicitly per type with sensible fallbacks.

    Args:
        raw_crm_object: A single result dict from the HubSpot CRM v3 API.
        item_type:      One of 'Contact', 'Company', or 'Deal'.

    Returns:
        An IntegrationItem populated with the most relevant CRM metadata.
    """
    properties = raw_crm_object.get("properties", {})

    if item_type == "Contact":
        first_name = properties.get("firstname") or ""
        last_name = properties.get("lastname") or ""
        display_name = f"{first_name} {last_name}".strip()
        # Fall back to email when no name fields are populated (common for
        # contacts imported from CSV without name data).
        display_name = display_name or properties.get("email") or "Unknown Contact"
    elif item_type == "Company":
        display_name = properties.get("name") or "Unknown Company"
    elif item_type == "Deal":
        display_name = properties.get("dealname") or "Unknown Deal"
    else:
        display_name = properties.get("name") or f"Unknown {item_type}"

    return IntegrationItem(
        id=f"{raw_crm_object.get('id')}_{item_type}",
        type=item_type,
        name=display_name,
        creation_time=raw_crm_object.get("createdAt"),
        last_modified_time=raw_crm_object.get("updatedAt"),
    )


async def _fetch_all_crm_objects_for_type(
    http_client: httpx.AsyncClient,
    access_token: str,
    crm_object_type: str,
    requested_properties: List[str],
) -> List[dict]:
    """
    Fetch every page of a HubSpot CRM object collection using cursor-based
    pagination until no next-page cursor is returned.

    HubSpot returns up to HUBSPOT_PAGE_SIZE objects per page. Subsequent pages
    are requested by passing the `after` cursor from `paging.next.after`.

    Args:
        http_client:          Shared async HTTP client for connection reuse.
        access_token:         A valid HubSpot OAuth2 access token.
        crm_object_type:      CRM object endpoint slug (e.g., 'contacts').
        requested_properties: HubSpot property names to include per object.

    Returns:
        Flat list of all raw CRM object dicts across all pages.
    """
    all_objects: List[dict] = []
    request_url = f"{HUBSPOT_CRM_BASE_URL}/{crm_object_type}"
    request_headers = {"Authorization": f"Bearer {access_token}"}
    request_params: dict = {
        "limit": HUBSPOT_PAGE_SIZE,
        "properties": ",".join(requested_properties),
    }

    while True:
        api_response = await http_client.get(
            request_url,
            headers=request_headers,
            params=request_params,
        )

        if api_response.status_code != 200:
            logger.error(
                "HubSpot CRM API error | type={} status={} body={}",
                crm_object_type,
                api_response.status_code,
                api_response.text,
            )
            raise ExternalAPIError(
                "HubSpot",
                f"{crm_object_type} endpoint returned {api_response.status_code}: {api_response.text}",
            )

        response_body = api_response.json()
        all_objects.extend(response_body.get("results", []))

        next_page_cursor = (
            response_body.get("paging", {}).get("next", {}).get("after")
        )
        if not next_page_cursor:
            break

        request_params["after"] = next_page_cursor

    return all_objects


async def get_items_hubspot(credentials: str) -> List[IntegrationItem]:
    """
    Orchestrate fetching all relevant CRM objects from HubSpot and normalize
    them into Pipeline's IntegrationItem schema.

    Fetches three object types chosen for their relevance to sales/automation:
      - Contacts  → the people in the CRM
      - Companies → the organizations they belong to
      - Deals     → active revenue opportunities

    All three types are fetched sequentially within a single shared
    httpx.AsyncClient to maximize connection reuse.

    Args:
        credentials: JSON string containing the HubSpot OAuth2 token response.

    Returns:
        Flat list of IntegrationItem objects for all fetched CRM records.

    Raises:
        InvalidCredentialsError: If the credentials JSON is malformed.
    """
    try:
        parsed_credentials = json.loads(credentials)
        access_token = parsed_credentials["access_token"]
    except (json.JSONDecodeError, KeyError):
        raise InvalidCredentialsError("HubSpot")

    integration_items: List[IntegrationItem] = []

    async with httpx.AsyncClient(timeout=30.0) as http_client:
        for object_type_slug, display_type_label, properties_to_fetch in CRM_OBJECT_CONFIGS:
            raw_objects = await _fetch_all_crm_objects_for_type(
                http_client, access_token, object_type_slug, properties_to_fetch
            )
            for raw_object in raw_objects:
                integration_items.append(
                    _map_hubspot_object_to_integration_item(raw_object, display_type_label)
                )
            logger.info(
                "HubSpot {} fetched | count={}",
                display_type_label,
                len(raw_objects),
            )

    logger.info("HubSpot data loaded | total_items={}", len(integration_items))
    return integration_items
