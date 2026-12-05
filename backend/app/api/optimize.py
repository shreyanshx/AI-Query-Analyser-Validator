"""Optimize router: deterministic rule-based + AI-assisted SQL optimization."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.ai.base import AllProvidersUnavailable, ProviderRefusal
from app.ai.orchestrator import AIOrchestrator
from app.ai.prompt import PromptContext
from app.api.connections import get_schema_service, resolve_connection_config
from app.auth.deps import CurrentUser, get_current_user
from app.logging_utils import get_logger
from app.models.api_models import Optimization, OptimizeRequest, OptimizeResponse
from app.models.schema_models import NormalizedSchema
from app.services.optimizer import RuleBasedOptimizer
from app.services.validator import SqlValidator

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["optimize"])

_optimizer = RuleBasedOptimizer()
_validator = SqlValidator()


def get_orchestrator(request: Request) -> AIOrchestrator:
    orchestrator = getattr(request.app.state, "ai_orchestrator", None)
    if orchestrator is None:
        settings = getattr(request.app.state, "settings", None)
        orchestrator = AIOrchestrator(settings=settings)
        request.app.state.ai_orchestrator = orchestrator
    return orchestrator


def _ai_optimize(
    request: Request,
    user: CurrentUser,
    payload: OptimizeRequest,
    schema: NormalizedSchema | None,
    response: OptimizeResponse,
) -> OptimizeResponse:
    """Enrich ``response`` with a best-effort, re-validated AI suggestion."""
    orchestrator = get_orchestrator(request)
    context = PromptContext.from_schema(payload.sql, dialect=payload.dialect, schema=schema)

    try:
        suggestion = asyncio.run(orchestrator.suggest(context))
    except AllProvidersUnavailable:
        response.ai_available = False
        response.ai_message = (
            "AI suggestions are temporarily unavailable; showing rule-based results."
        )
        return response
    except ProviderRefusal:
        response.ai_available = False
        response.ai_message = "The AI provider declined to answer this request."
        return response
    except Exception:  # noqa: BLE001 - AI is best-effort, never block results
        logger.warning("AI optimization failed for user %s", user.sub)
        response.ai_available = False
        response.ai_message = "AI suggestions could not be produced; showing rule-based results."
        return response

    validation = _validator.validate(
        suggestion.suggested_sql, dialect=payload.dialect, schema=schema
    )

    response.ai_available = True
    response.provider = suggestion.provider
    response.suggested_sql = suggestion.suggested_sql
    response.explanation = suggestion.explanation
    response.is_suggestion_valid = validation.is_valid
    if suggestion.optimizations:
        for item in suggestion.optimizations:
            response.optimizations.append(
                Optimization(
                    rule="ai-suggestion",
                    severity="info",
                    message=item,
                )
            )
    if not validation.is_valid:
        response.ai_message = (
            "The AI suggestion did not pass deterministic validation and is "
            "flagged as not validated."
        )
    return response


@router.post("/optimize", response_model=OptimizeResponse)
def optimize_sql(
    payload: OptimizeRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> OptimizeResponse:
    """Return rule-based optimizations and, when ``use_ai`` is set, a re-validated AI suggestion."""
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

    optimizations = _optimizer.optimize(payload.sql, dialect=payload.dialect, schema=schema)
    response = OptimizeResponse(
        original_sql=payload.sql,
        rewritten_sql=_optimizer.rewritten_sql(optimizations),
        optimizations=optimizations,
    )

    if payload.use_ai:
        return _ai_optimize(request, user, payload, schema, response)

    return response
