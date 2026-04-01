"""
integrations/integration_item.py — Canonical data model for all integration items.

IntegrationItem is the unified schema that every integration adapter must
produce. By normalizing Airtable bases, Notion pages, HubSpot contacts, etc.
into a single shape, downstream pipeline nodes can operate on any data source
without source-specific logic.

Design pattern: Adapter / Canonical Data Model — each integration service
acts as an Adapter that translates provider-specific responses into this
common contract.

Why Pydantic BaseModel over a plain dataclass?
  - FastAPI natively serializes Pydantic models to JSON in responses — no
    manual __dict__ or jsonable_encoder calls needed.
  - Field-level validation catches data issues at the boundary.
  - .model_dump() / .model_dump_json() give us free serialization for Redis
    storage and inter-service communication.
"""

from typing import List, Optional

from pydantic import BaseModel, ConfigDict, Field


class IntegrationItem(BaseModel):
    """
    Provider-agnostic representation of a resource exposed by an integration.

    Fields are intentionally broad to accommodate the varying shapes of
    different API objects (files, records, contacts, pages, etc.). Fields
    that don't apply to a given provider are left as None.
    """

    model_config = ConfigDict(populate_by_name=True)

    id: Optional[str] = Field(
        None,
        description="Unique identifier within the integration (e.g., Airtable base ID).",
    )
    type: Optional[str] = Field(
        None,
        description="Object type label set by the integration adapter (e.g., 'Base', 'Contact').",
    )
    directory: bool = Field(
        False,
        description="True if this item acts as a container for child items.",
    )
    parent_path_or_name: Optional[str] = Field(
        None,
        description="Human-readable name or path of the parent item, if any.",
    )
    parent_id: Optional[str] = Field(
        None,
        description="Unique ID of the parent item for hierarchical representations.",
    )
    name: Optional[str] = Field(
        None,
        description="Display name for the item as it appears in the source system.",
    )
    creation_time: Optional[str] = Field(
        None,
        description="ISO-8601 creation timestamp from the source system.",
    )
    last_modified_time: Optional[str] = Field(
        None,
        description="ISO-8601 last-modified timestamp from the source system.",
    )
    url: Optional[str] = Field(
        None,
        description="Direct URL to the item in the source system's web UI.",
    )
    children: Optional[List[str]] = Field(
        None,
        description="List of child item IDs for hierarchical drill-down.",
    )
    mime_type: Optional[str] = Field(
        None,
        description="MIME type, relevant for file-based integrations.",
    )
    delta: Optional[str] = Field(
        None,
        description="Change token used for incremental sync (integration-specific).",
    )
    drive_id: Optional[str] = Field(
        None,
        description="Drive/workspace identifier for integrations that support it.",
    )
    visibility: Optional[bool] = Field(
        True,
        description="False if the item is archived, private, or otherwise hidden.",
    )
