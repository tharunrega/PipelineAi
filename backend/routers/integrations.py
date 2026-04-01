"""
routers/integrations.py — Thin HTTP route definitions for all integration endpoints.

This module is intentionally devoid of business logic. Each route handler's
only responsibility is to:
  1. Parse and validate the incoming request (delegated to Pydantic schemas).
  2. Call the appropriate service function.
  3. Return the service's result.

Any complexity lives in the service layer (integrations/*.py). This separation
makes routes easy to read, and makes services easy to unit-test without an
HTTP client.

Design pattern: Thin Controller — routes own the HTTP contract, services own
the business logic. No try/except blocks here; exceptions propagate up to the
global error handler in middleware/error_handler.py.
"""

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse
from loguru import logger

from integrations.airtable import (
    authorize_airtable,
    get_airtable_credentials,
    get_items_airtable,
    oauth2callback_airtable,
)
from integrations.hubspot import (
    authorize_hubspot,
    get_hubspot_credentials,
    get_items_hubspot,
    oauth2callback_hubspot,
)
from integrations.notion import (
    authorize_notion,
    get_notion_credentials,
    get_items_notion,
    oauth2callback_notion,
)
from schemas.requests import (
    LoadIntegrationDataRequest,
    OAuthInitiateRequest,
    CredentialsRetrieveRequest,
)

router = APIRouter(prefix="/integrations", tags=["integrations"])


# ── Airtable ───────────────────────────────────────────────────────────────────

@router.post("/airtable/authorize", summary="Initiate Airtable OAuth2 flow")
async def initiate_airtable_oauth(
    user_id: str = Form(...),
    org_id: str = Form(...),
) -> str:
    """Return the Airtable authorization URL to open in a pop-up window."""
    validated = OAuthInitiateRequest(user_id=user_id, org_id=org_id)
    return await authorize_airtable(validated.user_id, validated.org_id)


@router.get(
    "/airtable/oauth2callback",
    response_class=HTMLResponse,
    summary="Airtable OAuth2 callback — closes the pop-up after token exchange",
    include_in_schema=False,  # Not a public API endpoint; called by Airtable directly.
)
async def airtable_oauth_callback(request: Request) -> HTMLResponse:
    return await oauth2callback_airtable(request)


@router.post("/airtable/credentials", summary="Retrieve Airtable credentials from cache")
async def retrieve_airtable_credentials(
    user_id: str = Form(...),
    org_id: str = Form(...),
) -> dict:
    """Fetch and consume the short-lived Airtable credentials stored in Redis."""
    validated = CredentialsRetrieveRequest(user_id=user_id, org_id=org_id)
    return await get_airtable_credentials(validated.user_id, validated.org_id)


@router.post("/airtable/load", summary="Load Airtable bases and tables")
async def load_airtable_data(credentials: str = Form(...)):
    """Return all Airtable Bases and Tables accessible with the provided credentials."""
    validated = LoadIntegrationDataRequest(credentials=credentials)
    items = await get_items_airtable(validated.credentials)
    return [item.model_dump() for item in items]


# ── Notion ─────────────────────────────────────────────────────────────────────

@router.post("/notion/authorize", summary="Initiate Notion OAuth2 flow")
async def initiate_notion_oauth(
    user_id: str = Form(...),
    org_id: str = Form(...),
) -> str:
    """Return the Notion authorization URL to open in a pop-up window."""
    validated = OAuthInitiateRequest(user_id=user_id, org_id=org_id)
    return await authorize_notion(validated.user_id, validated.org_id)


@router.get(
    "/notion/oauth2callback",
    response_class=HTMLResponse,
    summary="Notion OAuth2 callback — closes the pop-up after token exchange",
    include_in_schema=False,
)
async def notion_oauth_callback(request: Request) -> HTMLResponse:
    return await oauth2callback_notion(request)


@router.post("/notion/credentials", summary="Retrieve Notion credentials from cache")
async def retrieve_notion_credentials(
    user_id: str = Form(...),
    org_id: str = Form(...),
) -> dict:
    """Fetch and consume the short-lived Notion credentials stored in Redis."""
    validated = CredentialsRetrieveRequest(user_id=user_id, org_id=org_id)
    return await get_notion_credentials(validated.user_id, validated.org_id)


@router.post("/notion/load", summary="Load Notion workspace items")
async def load_notion_data(credentials: str = Form(...)):
    """Return all Notion pages and databases accessible with the provided credentials."""
    validated = LoadIntegrationDataRequest(credentials=credentials)
    items = await get_items_notion(validated.credentials)
    return [item.model_dump() for item in items]


# ── HubSpot ────────────────────────────────────────────────────────────────────

@router.post("/hubspot/authorize", summary="Initiate HubSpot OAuth2 flow")
async def initiate_hubspot_oauth(
    user_id: str = Form(...),
    org_id: str = Form(...),
) -> str:
    """Return the HubSpot authorization URL to open in a pop-up window."""
    validated = OAuthInitiateRequest(user_id=user_id, org_id=org_id)
    return await authorize_hubspot(validated.user_id, validated.org_id)


@router.get(
    "/hubspot/oauth2callback",
    response_class=HTMLResponse,
    summary="HubSpot OAuth2 callback — closes the pop-up after token exchange",
    include_in_schema=False,
)
async def hubspot_oauth_callback(request: Request) -> HTMLResponse:
    return await oauth2callback_hubspot(request)


@router.post("/hubspot/credentials", summary="Retrieve HubSpot credentials from cache")
async def retrieve_hubspot_credentials(
    user_id: str = Form(...),
    org_id: str = Form(...),
) -> dict:
    """Fetch and consume the short-lived HubSpot credentials stored in Redis."""
    validated = CredentialsRetrieveRequest(user_id=user_id, org_id=org_id)
    return await get_hubspot_credentials(validated.user_id, validated.org_id)


@router.post("/hubspot/load", summary="Load HubSpot CRM objects")
async def load_hubspot_data(credentials: str = Form(...)):
    """Return all HubSpot Contacts, Companies, and Deals for the authenticated portal."""
    validated = LoadIntegrationDataRequest(credentials=credentials)
    items = await get_items_hubspot(validated.credentials)
    return [item.model_dump() for item in items]
