"""Validate router: deterministic SQL validation."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.api.connections import get_schema_service, resolve_connection_config
from app.auth.deps import CurrentUser, get_current_user
from app.logging_utils import get_logger
from app.models.api_models import ValidateRequest, ValidationResult
from app.models.schema_models import NormalizedSchema
from app.services.validator import SqlValidator

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["validate"])

_validator = SqlValidator()


@router.post("/validate", response_model=ValidationResult)
def validate_sql(
    payload: ValidateRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> ValidationResult:
    """Validate SQL syntax and, if a database/connection is given, schema references."""
    schema: NormalizedSchema | None = None
    if payload.connection_id:
        config = resolve_connection_config(request, user.sub, payload.connection_id)
        if config is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Unknown connection_id",
            )
        service = get_schema_service(request)
        try:
            schema = service.get_schema(user.sub, config)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Schema load failed for user %s", user.sub)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Could not load schema for the connection",
            ) from exc

    return _validator.validate(payload.sql, dialect=payload.dialect, schema=schema)
