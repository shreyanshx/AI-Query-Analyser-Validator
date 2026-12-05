"""Query execution router: strictly read-only SELECT execution via IAM DB role.

Safety is enforced across three independent layers:
1. Static AST verification (:meth:`SqlValidator.ensure_readonly_select`) blocks
   any statement that is not a single read-only ``SELECT`` / set-operation query
   (including data-modifying CTEs and ``SELECT INTO``).
2. Session-level transaction enforcement (``conn.read_only = True``,
   ``SET LOCAL statement_timeout``, and ``fetchmany`` row cap).
3. Database-level AWS IAM Read-Only authentication (``aiqav_readonly`` role with
   ``SELECT``-only privileges and ``default_transaction_read_only = on``).
"""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.connections import get_schema_service, resolve_connection_config
from app.auth.deps import CurrentUser, get_current_user
from app.logging_utils import get_logger
from app.models.api_models import ExecuteQueryRequest, ExecuteQueryResponse
from app.services.validator import ReadOnlyViolationError, SqlValidator

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["query"])

_validator = SqlValidator()


@router.post("/query", response_model=ExecuteQueryResponse)
def execute_readonly_sql(
    payload: ExecuteQueryRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> ExecuteQueryResponse:
    """Validate and execute a strictly read-only SELECT query on ``connection_id``."""
    service = get_schema_service(request)
    if not service.settings.READ_ONLY_EXECUTION_ENABLED:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Read-only query execution is disabled on this server",
        )

    config = resolve_connection_config(request, user.sub, payload.connection_id)
    if config is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Unknown database or connection_id",
        )

    try:
        _validator.ensure_readonly_select(payload.sql, dialect=config.dialect)
    except ReadOnlyViolationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    started = time.perf_counter()
    try:
        columns, rows, truncated = service.execute_readonly_query(
            config=config,
            sql=payload.sql,
            limit=payload.limit,
        )
    except NotImplementedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        logger.warning("Read-only query failed for user %s", user.sub)
        # Surface clean database syntax/runtime feedback without exposing credentials.
        msg = str(exc).splitlines()[0] if str(exc) else "Query execution failed"
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Database rejected query: {msg}",
        ) from exc

    elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
    return ExecuteQueryResponse(
        sql=payload.sql,
        columns=columns,
        rows=rows,
        row_count=len(rows),
        truncated=truncated,
        execution_time_ms=elapsed_ms,
        read_only_verified=True,
    )
