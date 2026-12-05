"""Connections router: test a connection, introspect schema, and resolve DB ids.

Supports both per-user session connections AND IAM-authenticated / configured
catalog databases exposed by ``/api/databases``.
"""

from __future__ import annotations

import uuid
from threading import Lock

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.auth.deps import CurrentUser, get_current_user
from app.db.iam_auth import DatabaseCatalogService
from app.logging_utils import get_logger
from app.models.api_models import (
    ConnectionConfig,
    ConnectionInfo,
    DatabaseEntry,
    TestConnectionResponse,
)
from app.models.schema_models import NormalizedSchema, Schema
from app.services.schema import SchemaService

logger = get_logger(__name__)

router = APIRouter(prefix="/api/connections", tags=["connections"])

# In-memory per-user connection store: {sub: {connection_id: ConnectionConfig}}.
_connections: dict[str, dict[str, ConnectionConfig]] = {}
_store_lock = Lock()


def get_schema_service(request: Request) -> SchemaService:
    service = getattr(request.app.state, "schema_service", None)
    if service is None:
        settings = getattr(request.app.state, "settings", None)
        service = SchemaService(settings=settings)
        request.app.state.schema_service = service
    return service


def get_catalog_service(request: Request) -> DatabaseCatalogService:
    catalog = getattr(request.app.state, "db_catalog", None)
    if catalog is None:
        settings = getattr(request.app.state, "settings", None)
        catalog = DatabaseCatalogService(settings=settings)
        request.app.state.db_catalog = catalog
    return catalog


def get_connection_config(cognito_sub: str, connection_id: str) -> ConnectionConfig | None:
    """Return a stored user connection config, or ``None`` if unknown."""
    with _store_lock:
        return _connections.get(cognito_sub, {}).get(connection_id)


def resolve_connection_config(
    request: Request,
    cognito_sub: str,
    connection_id: str,
) -> ConnectionConfig | None:
    """Resolve either a user-stored ``connection_id`` or a catalog ``db_id``."""
    direct = get_connection_config(cognito_sub, connection_id)
    if direct is not None:
        return direct
    catalog = get_catalog_service(request)
    return catalog.get_config(connection_id)


def list_user_database_entries(cognito_sub: str) -> list[DatabaseEntry]:
    """Return user-added connections formatted as ``DatabaseEntry`` items."""
    with _store_lock:
        user_conns = dict(_connections.get(cognito_sub, {}))
    return [
        DatabaseEntry(
            db_id=cid,
            name=f"{cfg.database} ({cfg.host})",
            dialect=cfg.dialect,
            host=cfg.host,
            port=cfg.port,
            database=cfg.database,
            username=cfg.username,
            auth_mode=cfg.auth_mode,
            read_only=True,
            source="user-session",
            status="available",
            description=f"Custom {cfg.dialect} connection ({cfg.auth_mode} auth)",
        )
        for cid, cfg in user_conns.items()
    ]


def _to_info(connection_id: str, config: ConnectionConfig) -> ConnectionInfo:
    return ConnectionInfo(
        connection_id=connection_id,
        dialect=config.dialect,
        host=config.host,
        port=config.port,
        database=config.database,
        username=config.username,
        auth_mode=config.auth_mode,
        read_only=True,
    )


@router.post("/test", response_model=TestConnectionResponse)
def test_connection(
    config: ConnectionConfig,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> TestConnectionResponse:
    """Test the connection, introspect schema, and store metadata for the user."""
    service = get_schema_service(request)
    try:
        schema: NormalizedSchema = service.get_schema(user.sub, config, force_refresh=True)
    except NotImplementedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - surface as a clean 502
        logger.warning("Connection test failed for user %s", user.sub)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not connect to the database",
        ) from exc

    connection_id = uuid.uuid4().hex
    with _store_lock:
        _connections.setdefault(user.sub, {})[connection_id] = config

    return TestConnectionResponse(
        connection=_to_info(connection_id, config),
        ok=True,
        table_count=len(schema.tables),
    )


@router.get("/{connection_id}/schema", response_model=Schema)
def get_connection_schema(
    connection_id: str,
    request: Request,
    refresh: bool = False,
    user: CurrentUser = Depends(get_current_user),
) -> Schema:
    """Return the normalized catalog schema for a user or IAM-catalog connection."""
    config = resolve_connection_config(request, user.sub, connection_id)
    if config is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown connection",
        )

    service = get_schema_service(request)
    try:
        schema: NormalizedSchema = service.get_schema(user.sub, config, force_refresh=refresh)
    except NotImplementedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - surface as a clean 502
        logger.warning("Schema introspection failed for user %s", user.sub)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="Could not introspect the database schema",
        ) from exc

    return schema


@router.get("", response_model=list[ConnectionInfo])
def list_connections(
    user: CurrentUser = Depends(get_current_user),
) -> list[ConnectionInfo]:
    """List the current user's custom connections (without secrets)."""
    with _store_lock:
        user_conns = dict(_connections.get(user.sub, {}))
    return [_to_info(cid, cfg) for cid, cfg in user_conns.items()]
