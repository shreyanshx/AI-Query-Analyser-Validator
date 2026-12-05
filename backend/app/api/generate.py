"""Generate router: natural-language Prompt-to-SQL grounded in DB schema headers.

``POST /api/generate`` translates a user's plain-English prompt into an
optimized, read-only SQL query using the AI provider fallback chain
(Gemini -> Bedrock -> OpenAI -> Anthropic), grounded in the selected database's
introspected schemas, tables, column headers, keys, and indexes. Every generated
query is deterministically validated by :class:`SqlValidator`. If external AI
providers are temporarily unavailable, it falls back cleanly to the schema-
grounded deterministic query synthesizer so the user's workflow never blocks.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, status

from app.ai.base import AllProvidersUnavailable, ProviderRefusal
from app.ai.prompt import PromptContext
from app.api.connections import get_schema_service, resolve_connection_config
from app.api.optimize import get_orchestrator
from app.auth.deps import CurrentUser, get_current_user
from app.logging_utils import get_logger
from app.models.api_models import (
    GenerateQueryRequest,
    GenerateQueryResponse,
    Optimization,
)
from app.models.schema_models import NormalizedSchema
from app.services.generator import build_schema_grounded_sql
from app.services.validator import SqlValidator

logger = get_logger(__name__)

router = APIRouter(prefix="/api", tags=["generate"])

_validator = SqlValidator()


@router.post("/generate", response_model=GenerateQueryResponse)
def generate_sql_from_prompt(
    payload: GenerateQueryRequest,
    request: Request,
    user: CurrentUser = Depends(get_current_user),
) -> GenerateQueryResponse:
    """Generate and validate an optimized SQL query from a natural-language prompt."""
    if not payload.prompt or not payload.prompt.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Prompt must not be empty",
        )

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
            logger.warning("Schema load failed during prompt generation for user %s", user.sub)
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Could not load schema for the selected database",
            ) from exc

    orchestrator = get_orchestrator(request)
    context = PromptContext.for_generation(
        payload.prompt, dialect=payload.dialect, schema=schema
    )

    try:
        suggestion = asyncio.run(orchestrator.suggest(context))
        validation = _validator.validate(
            suggestion.suggested_sql, dialect=payload.dialect, schema=schema
        )
        return GenerateQueryResponse(
            prompt=payload.prompt,
            generated_sql=suggestion.suggested_sql,
            explanation=suggestion.explanation,
            optimizations=[
                Optimization(rule="ai-generated", severity="info", message=item)
                for item in suggestion.optimizations
            ],
            provider=suggestion.provider,
            is_valid=validation.is_valid,
            validation=validation,
            ai_available=True,
        )
    except ProviderRefusal:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="The AI provider declined this prompt.",
        ) from None
    except AllProvidersUnavailable:
        fallback_msg = (
            "Live LLM provider unavailable; synthesized query from introspected database schema."
        )
    except Exception:  # noqa: BLE001
        logger.warning("AI prompt generation failed for user %s; using schema synthesizer", user.sub)
        fallback_msg = (
            "AI provider encountered an error; synthesized query from introspected database schema."
        )

    sql, explanation, notes = build_schema_grounded_sql(payload.prompt, schema)
    validation = _validator.validate(sql, dialect=payload.dialect, schema=schema)
    return GenerateQueryResponse(
        prompt=payload.prompt,
        generated_sql=sql,
        explanation=explanation,
        optimizations=[
            Optimization(rule="schema-synthesis", severity="info", message=item)
            for item in notes
        ],
        provider="schema-synthesizer",
        is_valid=validation.is_valid,
        validation=validation,
        ai_available=False,
        ai_message=fallback_msg,
    )
