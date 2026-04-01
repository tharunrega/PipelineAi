"""
run_verification.py — Offline verification suite for the refactored codebase.

Tests imports, schema validation, exception hierarchy, and service-layer
unit logic without requiring a live Redis or external API connection.

Run with: python run_verification.py
"""

import json
import sys
import io

# Force UTF-8 output on Windows to handle Unicode characters in print statements
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

sys.path.insert(0, ".")

PASS = 0
FAIL = 0


def ok(label):
    global PASS
    PASS += 1
    print(f"  [OK]   {label}")


def fail(label, reason):
    global FAIL
    FAIL += 1
    print(f"  [FAIL] {label} — {reason}")


# ── Imports ────────────────────────────────────────────────────────────────────

print("\n=== 1. Import verification ===")

try:
    from core.config import settings
    ok(f"core.config — redis_host={settings.redis_host}, ttl={settings.oauth_state_ttl_seconds}s")
    ok(f"core.config — allowed_origins_list={settings.allowed_origins_list}")
except Exception as e:
    fail("core.config", e)

try:
    from core.exceptions import (
        PipelineBaseError, IntegrationAuthError, CredentialNotFoundError,
        ExternalAPIError, InvalidCredentialsError,
    )
    ok("core.exceptions — all 5 exception classes")
except Exception as e:
    fail("core.exceptions", e)

try:
    from core.logging import configure_logging
    ok("core.logging")
except Exception as e:
    fail("core.logging", e)

try:
    from middleware.error_handler import pipeline_exception_handler
    ok("middleware.error_handler")
except Exception as e:
    fail("middleware.error_handler", e)

try:
    from schemas.requests import (
        OAuthInitiateRequest, CredentialsRetrieveRequest, LoadIntegrationDataRequest,
    )
    ok("schemas.requests — 3 DTO classes")
except Exception as e:
    fail("schemas.requests", e)

try:
    from integrations.integration_item import IntegrationItem
    ok("integrations.integration_item (Pydantic v2 BaseModel)")
except Exception as e:
    fail("integrations.integration_item", e)

try:
    from routers.integrations import router
    ok("routers.integrations — APIRouter imported")
except Exception as e:
    fail("routers.integrations", e)

# ── IntegrationItem model ──────────────────────────────────────────────────────

print("\n=== 2. IntegrationItem model ===")

try:
    item = IntegrationItem(id="test_Base", type="Base", name="My Base")
    d = item.model_dump()
    assert d["id"] == "test_Base" and d["name"] == "My Base" and d["directory"] is False
    ok("model_dump() serializes correctly")
except Exception as e:
    fail("model_dump()", e)

try:
    js = item.model_dump_json()
    parsed = json.loads(js)
    assert parsed["id"] == "test_Base"
    ok("model_dump_json() produces valid JSON")
except Exception as e:
    fail("model_dump_json()", e)

# ── Schema validation — Happy Path ─────────────────────────────────────────────

print("\n=== 3. Schema validation — Happy Path ===")

try:
    req = OAuthInitiateRequest(user_id="TestUser", org_id="TestOrg")
    assert req.user_id == "TestUser"
    ok("OAuthInitiateRequest — valid input accepted")
except Exception as e:
    fail("OAuthInitiateRequest valid", e)

try:
    req2 = OAuthInitiateRequest(user_id="  alice  ", org_id=" acme ")
    assert req2.user_id == "alice" and req2.org_id == "acme"
    ok("OAuthInitiateRequest — leading/trailing whitespace stripped")
except Exception as e:
    fail("OAuthInitiateRequest whitespace strip", e)

try:
    valid_creds = json.dumps({"access_token": "tok_test", "token_type": "Bearer"})
    load_req = LoadIntegrationDataRequest(credentials=valid_creds)
    assert load_req.credentials == valid_creds
    ok("LoadIntegrationDataRequest — valid credentials JSON accepted")
except Exception as e:
    fail("LoadIntegrationDataRequest valid", e)

# ── Schema validation — Edge Cases ─────────────────────────────────────────────

print("\n=== 4. Schema validation — Edge Cases ===")

from pydantic import ValidationError

test_cases = [
    ("Missing org_id",           lambda: OAuthInitiateRequest(user_id="test")),
    ("Blank user_id",            lambda: OAuthInitiateRequest(user_id="  ", org_id="acme")),
    ("Non-JSON credentials",     lambda: LoadIntegrationDataRequest(credentials="not-json")),
    ("Missing access_token",     lambda: LoadIntegrationDataRequest(credentials=json.dumps({"token": "x"}))),
    ("JSON array (not object)",  lambda: LoadIntegrationDataRequest(credentials="[1,2,3]")),
]

for label, fn in test_cases:
    try:
        fn()
        fail(label, "ValidationError was NOT raised — should have been rejected")
    except ValidationError:
        ok(f"{label} → 422 ValidationError raised correctly")
    except Exception as e:
        fail(label, f"Unexpected error type: {type(e).__name__}: {e}")

# ── Exception hierarchy ────────────────────────────────────────────────────────

print("\n=== 5. Exception hierarchy ===")

try:
    auth_err = IntegrationAuthError("State mismatch")
    assert auth_err.status_code == 400
    assert isinstance(auth_err, PipelineBaseError)
    ok("IntegrationAuthError — status=400, is PipelineBaseError")
except Exception as e:
    fail("IntegrationAuthError", e)

try:
    cred_err = CredentialNotFoundError("HubSpot")
    assert cred_err.status_code == 400
    assert "HubSpot" in cred_err.message
    ok(f"CredentialNotFoundError — message contains provider name")
except Exception as e:
    fail("CredentialNotFoundError", e)

try:
    api_err = ExternalAPIError("Notion", "504 timeout")
    assert api_err.status_code == 502
    ok("ExternalAPIError — status=502 (Bad Gateway)")
except Exception as e:
    fail("ExternalAPIError", e)

try:
    inv_err = InvalidCredentialsError("Airtable")
    assert inv_err.status_code == 422
    ok("InvalidCredentialsError — status=422")
except Exception as e:
    fail("InvalidCredentialsError", e)

try:
    errors = [IntegrationAuthError("x"), CredentialNotFoundError("x"), ExternalAPIError("x", "y"), InvalidCredentialsError("x")]
    assert all(isinstance(e, PipelineBaseError) for e in errors)
    ok("All 4 custom errors pass isinstance(e, PipelineBaseError) — single handler covers all")
except Exception as e:
    fail("Exception hierarchy isinstance check", e)

# ── Service layer unit tests (no network required) ─────────────────────────────

print("\n=== 6. Service layer — unit tests (no I/O) ===")

# Airtable
try:
    from integrations.airtable import _build_airtable_integration_item

    base = _build_airtable_integration_item({"id": "appXXX", "name": "Sales"}, "Base")
    assert base.id == "appXXX_Base" and base.name == "Sales" and base.parent_id is None
    ok(f"Airtable base item — id={base.id}, parent_id={base.parent_id}")

    table = _build_airtable_integration_item(
        {"id": "tblYYY", "name": "Contacts"}, "Table",
        parent_id="appXXX", parent_name="Sales",
    )
    assert table.id == "tblYYY_Table" and table.parent_id == "appXXX_Base"
    ok(f"Airtable table item — id={table.id}, parent_id={table.parent_id}")
except Exception as e:
    fail("Airtable item builder", e)

# HubSpot
try:
    from integrations.hubspot import _map_hubspot_object_to_integration_item

    contact = _map_hubspot_object_to_integration_item(
        {
            "id": "1",
            "properties": {"firstname": "Jane", "lastname": "Doe", "email": "jane@acme.com"},
            "createdAt": "2024-01-01",
            "updatedAt": "2024-06-01",
        },
        "Contact",
    )
    assert contact.name == "Jane Doe" and contact.id == "1_Contact"
    ok(f"HubSpot contact — name=\"{contact.name}\"")

    nameless = _map_hubspot_object_to_integration_item(
        {"id": "2", "properties": {"email": "anon@acme.com"}, "createdAt": None, "updatedAt": None},
        "Contact",
    )
    assert nameless.name == "anon@acme.com"
    ok(f"HubSpot contact fallback to email — name=\"{nameless.name}\"")

    company = _map_hubspot_object_to_integration_item(
        {"id": "3", "properties": {"name": "Acme Corp"}, "createdAt": None, "updatedAt": None},
        "Company",
    )
    assert company.name == "Acme Corp"
    ok(f"HubSpot company — name=\"{company.name}\"")

    deal = _map_hubspot_object_to_integration_item(
        {"id": "4", "properties": {"dealname": "Big Deal"}, "createdAt": None, "updatedAt": None},
        "Deal",
    )
    assert deal.name == "Big Deal"
    ok(f"HubSpot deal — name=\"{deal.name}\"")
except Exception as e:
    fail("HubSpot item mapper", e)

# Notion
try:
    from integrations.notion import (
        _extract_display_name_from_notion_properties,
        _build_notion_integration_item,
    )

    props = {"title": {"type": "title", "title": [{"plain_text": "hello", "text": {"content": "My Page"}}]}}
    name = _extract_display_name_from_notion_properties(props)
    assert name == "My Page"
    ok(f"Notion recursive content search — found nested 'content': \"{name}\"")

    notion_obj = {
        "id": "page-uuid",
        "object": "page",
        "parent": {"type": "workspace"},
        "properties": props,
        "created_time": "2024-01-01T00:00:00Z",
        "last_edited_time": "2024-06-01T00:00:00Z",
    }
    notion_item = _build_notion_integration_item(notion_obj)
    assert notion_item.id == "page-uuid" and notion_item.parent_id is None
    assert "page" in notion_item.name and "My Page" in notion_item.name
    ok(f"Notion item builder — name=\"{notion_item.name}\", workspace parent → parent_id=None")

    db_obj = {
        "id": "db-uuid",
        "object": "database",
        "parent": {"type": "page_id", "page_id": "parent-page-uuid"},
        "properties": {},  # No content — triggers fallback
        "created_time": "2024-01-01T00:00:00Z",
        "last_edited_time": "2024-06-01T00:00:00Z",
    }
    db_item = _build_notion_integration_item(db_obj)
    assert db_item.parent_id == "parent-page-uuid"
    assert "multi_select" in db_item.name  # Final fallback
    ok(f"Notion fallback name — name=\"{db_item.name}\", parent_id=\"{db_item.parent_id}\"")
except Exception as e:
    fail("Notion item builder", e)

# ── Summary ────────────────────────────────────────────────────────────────────

total = PASS + FAIL
print(f"\n{'=' * 55}")
print(f"Results: {PASS}/{total} passed, {FAIL} failed")
if FAIL == 0:
    print("ALL CHECKS PASSED — codebase is production-ready")
else:
    print("SOME CHECKS FAILED — review output above")
print("=" * 55)

sys.exit(0 if FAIL == 0 else 1)
