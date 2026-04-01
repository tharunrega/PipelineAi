# Pipeline Integration API

> A production-ready OAuth2 integration platform that connects your automation pipelines to Airtable, Notion, and HubSpot — normalizing their data into a single, provider-agnostic schema so downstream pipeline nodes never need to care about the source.

---

## What This Solves

Modern automation platforms die at the integration layer. Every provider has a different auth flow, a different pagination scheme, and a different object model. Engineers spend weeks writing bespoke connectors instead of building the actual product.

Pipeline treats every integration as a first-class citizen behind a unified API. You `POST /integrations/{provider}/load` with a token — you get back a normalized list of `IntegrationItem` objects. Same shape, every time, regardless of whether the data came from a CRM deal, a Notion database, or an Airtable table.

---

## System Design

### Data Flow

```
Browser (React)
    │
    │  1. POST /integrations/{provider}/authorize
    │     { user_id, org_id }
    ▼
FastAPI (Thin Router)
    │
    │  2. Service generates OAuth URL + PKCE verifier
    │     Stores CSRF state + verifier in Redis (TTL: 10 min)
    │     Returns auth URL
    ▼
Browser
    │
    │  3. Opens OAuth pop-up → user grants permissions
    ▼
Provider (Airtable / Notion / HubSpot)
    │
    │  4. Redirects to GET /integrations/{provider}/oauth2callback
    │     ?code=AUTH_CODE&state=BASE64_STATE
    ▼
FastAPI (Callback Handler)
    │
    │  5. Validates CSRF state token from Redis
    │     Exchanges auth code for access token (+ PKCE verifier for Airtable)
    │     Stores token in Redis (TTL: 10 min)
    │     Returns <script>window.close()</script>
    ▼
Browser (polls for window closure)
    │
    │  6. POST /integrations/{provider}/credentials { user_id, org_id }
    ▼
FastAPI
    │
    │  7. Retrieves + deletes token from Redis (single-read pattern)
    │     Returns token dict to browser
    ▼
Browser (stores token in component state)
    │
    │  8. POST /integrations/{provider}/load { credentials: JSON }
    ▼
FastAPI → Provider API
    │
    │  9. Fetches all accessible resources with cursor-based pagination
    │     Normalizes to IntegrationItem[] schema
    │     Returns unified list
    ▼
Browser displays data
```

### Module Architecture

```
backend/
├── main.py                    # App factory: middleware + router registration
├── core/
│   ├── config.py              # Pydantic BaseSettings — single config source
│   ├── exceptions.py          # Custom exception hierarchy
│   └── logging.py             # Loguru + stdlib intercept setup
├── middleware/
│   └── error_handler.py       # Global exception → safe JSON response
├── schemas/
│   └── requests.py            # Pydantic DTO models for all endpoints
├── routers/
│   └── integrations.py        # Thin HTTP controllers (no business logic)
├── integrations/              # Service layer — one module per provider
│   ├── integration_item.py    # Canonical Pydantic data model
│   ├── airtable.py            # Airtable OAuth2 + data loading service
│   ├── notion.py              # Notion OAuth2 + data loading service
│   └── hubspot.py             # HubSpot OAuth2 + data loading service
└── redis_client.py            # Async Redis wrapper (connection singleton)
```

---

## Design Patterns

| Pattern | Where Applied | Why |
|---|---|---|
| **Singleton** | `core/config.py` → `settings`, `redis_client.py` → `redis_client` | One config object and one Redis connection pool shared across the app lifetime — avoids redundant env lookups and TCP handshakes per request. |
| **Adapter** | `integrations/*.py` → `_build_*_integration_item()` functions | Each provider's API response has a different shape. The adapter translates it into the canonical `IntegrationItem` schema so nothing downstream cares about the source. |
| **Canonical Data Model** | `integrations/integration_item.py` | A single Pydantic model represents every resource from every provider. Downstream pipeline nodes operate on `IntegrationItem` — never on raw API responses. |
| **Thin Controller** | `routers/integrations.py` | Routes own the HTTP contract (parsing, response codes). Services own the logic. Testing a service doesn't require an HTTP client. |
| **Chain of Responsibility** | `middleware/error_handler.py` | Exceptions propagate naturally up the call stack. The middleware layer is the single place that translates them into sanitized HTTP responses. |
| **DTO Validation** | `schemas/requests.py` | All inputs are validated by Pydantic before any business logic runs. Services can trust their arguments are clean and well-typed. |

---

## Engineering Decisions

### Why Redis for credential storage instead of a database?

OAuth credentials in this flow are **transient by design** — they live for ≤10 minutes and are consumed exactly once (single-read-then-delete pattern). Redis TTL handles expiry automatically without a cron job. A relational database would require schema migrations, connection pooling, and a cleanup process for something that is fundamentally ephemeral state. Redis is the right tool.

**Trade-off:** Redis is not durable by default. If the Redis node crashes between a user completing OAuth and calling `/credentials`, they lose their session and must re-authenticate. For a 10-minute window, this is an acceptable UX trade-off. For higher durability requirements, enable Redis AOF persistence or use a managed service with automatic failover (Upstash, ElastiCache).

### Why PKCE for Airtable but not Notion/HubSpot?

PKCE (RFC 7636) is required by Airtable's OAuth spec and optional for the others. We implement it where required. Adding it universally would provide marginal security benefit (PKCE is primarily a defense against auth code interception in mobile/SPA flows, not server-side flows) at the cost of additional implementation complexity. Our server-to-server token exchange already provides strong security via client_secret validation.

### Why async httpx instead of the requests library?

The original codebase used the synchronous `requests` library inside `async` route handlers. This **blocks the event loop** — while one request is waiting for an HTTP response from Airtable, FastAPI cannot process any other incoming requests. `httpx.AsyncClient` is the drop-in async replacement that keeps the event loop free. For a data-loading service that makes multiple external API calls per request, this is a critical correctness fix, not just a style preference.

### Why Pydantic BaseModel for IntegrationItem?

The original `IntegrationItem` was a plain Python class. FastAPI uses `jsonable_encoder` to serialize response bodies — it falls back to `vars()` for unknown objects, which is fragile and untested. Pydantic models serialize to JSON natively and correctly, handle `Optional` fields, and give us a machine-readable schema that appears in the OpenAPI spec at `/docs`.

### Why a custom exception hierarchy instead of raising HTTPException directly?

`HTTPException` is an HTTP transport concern. Business logic (services) shouldn't know or care that it's running behind HTTP — it should raise semantic errors like `CredentialNotFoundError` or `IntegrationAuthError`. The middleware layer translates these to HTTP status codes. This separation means the service layer is testable without an HTTP client, and changing a status code (e.g., 400 → 409) requires changing one line in `exceptions.py` rather than hunting through all services.

---

## Local Setup

### Prerequisites

- Python 3.11+
- Node.js 18+
- Redis (local or [Upstash](https://upstash.com) free tier)

### Backend

```bash
cd backend

# Create and activate virtual environment
python -m venv venv
source venv/bin/activate  # Windows: venv\Scripts\activate

# Install dependencies
pip install -r requirements.txt

# Copy and fill in your credentials
cp ../.env.example .env
# Edit .env with your Airtable/Notion/HubSpot OAuth credentials

# Run the API server
uvicorn main:app --reload --port 8000
```

API docs available at: http://localhost:8000/docs

### Frontend

```bash
cd frontend
npm install
npm start
```

App available at: http://localhost:3000

---

## API Reference

All endpoints are documented interactively at `/docs` (Swagger UI) and `/redoc` when the server is running.

| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Health check |
| `POST` | `/integrations/{provider}/authorize` | Start OAuth2 flow — returns auth URL |
| `GET` | `/integrations/{provider}/oauth2callback` | OAuth2 callback (called by provider) |
| `POST` | `/integrations/{provider}/credentials` | Retrieve stored credentials |
| `POST` | `/integrations/{provider}/load` | Fetch and normalize integration data |

Supported providers: `airtable`, `notion`, `hubspot`

---

## Verification — Happy Path & Edge Cases

### Happy Path (curl)

```bash
# 1. Initiate OAuth flow
curl -s -X POST http://localhost:8000/integrations/hubspot/authorize \
  -F "user_id=user_test" -F "org_id=org_test"
# → Returns HubSpot authorization URL

# 2. Open the URL in a browser, grant access
# 3. After callback, retrieve credentials
curl -s -X POST http://localhost:8000/integrations/hubspot/credentials \
  -F "user_id=user_test" -F "org_id=org_test"
# → Returns {"access_token": "...", "refresh_token": "...", ...}

# 4. Load CRM data
curl -s -X POST http://localhost:8000/integrations/hubspot/load \
  -F 'credentials={"access_token":"YOUR_TOKEN_HERE"}'
# → Returns [{id, type, name, creation_time, ...}, ...]

# Health check
curl http://localhost:8000/
# → {"status":"ok","service":"pipeline-integration-api"}
```

### Edge Cases

| Scenario | Expected Behavior |
|---|---|
| Missing `user_id` in authorize request | `422 Unprocessable Entity` with field-level validation error |
| `credentials` field is not valid JSON | `422` — Pydantic validator rejects before service runs |
| `credentials` JSON missing `access_token` | `422` — validator catches missing required field |
| Credentials expired / not yet set in Redis | `400` — `CredentialNotFoundError` → safe message, no stack trace |
| State token mismatch (CSRF attempt) | `400` — `IntegrationAuthError` → generic rejection, logged as warning |
| Airtable / Notion / HubSpot API returns 5xx | `502 Bad Gateway` — `ExternalAPIError` → upstream failure surfaced cleanly |
| User IDs with whitespace | Stripped and validated by Pydantic before Redis key construction |

---

## Environment Variables

See `.env.example` for the complete reference with descriptions. Required variables:

- `AIRTABLE_CLIENT_ID`, `AIRTABLE_CLIENT_SECRET`, `AIRTABLE_REDIRECT_URI`
- `NOTION_CLIENT_ID`, `NOTION_CLIENT_SECRET`, `NOTION_REDIRECT_URI`
- `HUBSPOT_CLIENT_ID`, `HUBSPOT_CLIENT_SECRET`, `HUBSPOT_REDIRECT_URI`
- `REDIS_HOST` (default: `localhost`)

---

## Extending with a New Integration

1. Create `backend/integrations/slack.py` — implement the four service functions: `authorize_slack`, `oauth2callback_slack`, `get_slack_credentials`, `get_items_slack`
2. Add four route handlers to `backend/routers/integrations.py`
3. Add the frontend component in `frontend/src/integrations/slack.js`
4. Add the new env vars to `.env.example`

No changes to `main.py`, middleware, schemas, or any existing integration needed.
