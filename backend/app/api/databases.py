"""Databases catalog router for the Webpage Database List.

``GET /api/databases`` returns all available databases the authenticated user
can select to open the AI Query Editor:
1. Auto-discovered AWS RDS instances authenticated via the EC2 IAM Read-Only role,
2. Administrator-configured databases from ``MANAGED_DATABASES_JSON``, and
3. Custom connections added during the current user's session.

``GET /api/databases/{db_id}/schema`` introspects and returns schemas, tables,
column headers, data types, keys, and indexes for the selected database.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.connections import (
    get_catalog_service,
    get_schema_service,
    list_user_database_entries,
    resolve_connection_config,
)
from app.auth.deps import CurrentUser, get_current_user
from app.logging_utils import get_logger
from app.models.api_models import DatabaseEntry
from app.models.schema_models import Schema

logger = get_logger(__name__)

router = APIRouter(prefix="/api/databases", tags=["databases"])


@router.get("", response_model=list[DatabaseEntry])
def list_databases(
    request: Request,
    refresh: bool = False,
    user: CurrentUser = Depends(get_current_user),
) -> list[DatabaseEntry]:
    """List all selectable databases (IAM RDS auto-discovered + configured + user)."""
    catalog = get_catalog_service(request)
    catalog_entries = [entry for entry, _ in catalog.list_catalog(force_refresh=refresh)]
    user_entries = list_user_database_entries(user.sub)
    return catalog_entries + user_entries


@router.get("/{db_id:path}/schema", response_model=Schema)
def get_database_schema(
    db_id: str,
    request: Request,
    refresh: bool = False,
    user: CurrentUser = Depends(get_current_user),
) -> Schema:
    """Introspect and return schemas, tables, and column headers for ``db_id``."""
    config = resolve_connection_config(request, user.sub, db_id)
    if config is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown database identifier",
        )

    service = get_schema_service(request)
    try:
        return service.get_schema(user.sub, config, force_refresh=refresh)
    except NotImplementedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("Database schema introspection failed for user %s on %s", user.sub, db_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not connect or introspect database schema via IAM read-only role",
        ) from exc
