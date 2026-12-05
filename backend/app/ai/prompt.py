"""Prompt construction and response parsing for SQL optimization & NL-to-SQL.

:class:`PromptContext` carries only non-sensitive inputs: the user's SQL or
natural-language prompt, the target SQL dialect, and a normalized schema
summary (schemas, table names, column headers + types, primary keys, foreign
keys, and indexes). Database credentials and sampled values are NEVER included.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from app.models.schema_models import NormalizedSchema

_SUGGESTED_SQL_KEYS = ("suggested_sql", "generated_sql", "sql", "optimized_sql", "corrected_sql")
_EXPLANATION_KEYS = ("explanation", "reason", "rationale")
_OPTIMIZATIONS_KEYS = ("optimizations", "changes", "suggestions")

_OPTIMIZE_INSTRUCTIONS = (
    "You are a careful SQL optimization assistant. Given a SQL statement, its "
    "dialect, and a database schema summary, return a corrected and optimized "
    "version of the SQL together with a short explanation and a list of the "
    "specific optimizations you applied. Preserve the original semantics. Do "
    "NOT invent tables or columns that are not in the provided schema. Respond "
    "with STRICT JSON only (no markdown fences, no prose outside the JSON) using "
    'exactly these keys: {"suggested_sql": string, "explanation": string, '
    '"optimizations": array of strings}.'
)

_GENERATE_INSTRUCTIONS = (
    "You are an expert SQL query generator and optimizer. Given a user's natural-"
    "language question/prompt, the target SQL dialect, and the database schema "
    "with table headers, columns, keys, and indexes, write a clean, read-only, "
    "index-friendly SELECT query that answers the prompt accurately. Avoid "
    "SELECT *, qualify columns on joins, include all non-aggregated SELECT "
    "columns in GROUP BY, include an appropriate LIMIT when "
    "returning detail rows, and NEVER generate INSERT/UPDATE/DELETE/DROP/ALTER "
    "statements. Do NOT invent tables or columns outside the provided schema. "
    "Respond with STRICT JSON only (no markdown fences, no prose outside the JSON) "
    'using exactly these keys: {"suggested_sql": string, "explanation": string, '
    '"optimizations": array of strings}.'
)


@dataclass
class PromptContext:
    """Non-sensitive inputs used to build an AI optimization or NL-to-SQL prompt."""

    sql: str = ""
    dialect: str = "postgres"
    schema_summary: str | None = None
    mode: str = "optimize"  # "optimize" | "generate"
    user_prompt: str | None = None

    @classmethod
    def from_schema(
        cls,
        sql: str,
        dialect: str = "postgres",
        schema: NormalizedSchema | None = None,
    ) -> PromptContext:
        """Build an optimization context from structural schema metadata."""
        summary = summarize_schema(schema) if schema is not None else None
        return cls(sql=sql, dialect=dialect, schema_summary=summary, mode="optimize")

    @classmethod
    def for_generation(
        cls,
        user_prompt: str,
        dialect: str = "postgres",
        schema: NormalizedSchema | None = None,
    ) -> PromptContext:
        """Build a Prompt-to-SQL generation context from structural schema metadata."""
        summary = summarize_schema(schema) if schema is not None else None
        return cls(
            sql="",
            dialect=dialect,
            schema_summary=summary,
            mode="generate",
            user_prompt=user_prompt,
        )


def summarize_schema(schema: NormalizedSchema) -> str:
    """Render a compact, non-sensitive schema & table-header summary."""
    lines: list[str] = []
    for table in schema.tables:
        prefix = (
            f"{table.schema_name}."
            if table.schema_name and table.schema_name != "public"
            else ""
        )
        cols = ", ".join(
            f"{col.name} {col.data_type}" + (" PK" if col.is_primary_key else "")
            for col in table.columns
        )
        est = (
            f" [~{table.row_estimate} rows]"
            if table.row_estimate is not None and table.row_estimate > 0
            else ""
        )
        lines.append(f"- {prefix}{table.name}({cols}){est}")
        for fk in table.foreign_keys:
            src_cols = ", ".join(fk.columns)
            ref_cols = ", ".join(fk.referenced_columns)
            lines.append(f"    FK ({src_cols}) -> {fk.referenced_table}({ref_cols})")
        for index in table.indexes:
            kind = "unique index" if index.unique else "index"
            lines.append(f"    {kind} {index.name} on ({', '.join(index.columns)})")
    if not lines:
        return "(no schema metadata available)"
    return "\n".join(lines)


def build_prompt(context: PromptContext) -> str:
    """Render the full prompt string from a :class:`PromptContext`."""
    schema_block = context.schema_summary or "(no schema provided; rely on standard SQL)"
    if context.mode == "generate":
        return (
            f"{_GENERATE_INSTRUCTIONS}\n\n"
            f"Dialect: {context.dialect}\n\n"
            f"Schema & Table Headers:\n{schema_block}\n\n"
            f"User request:\n{context.user_prompt or ''}\n\n"
            "Return STRICT JSON now."
        )
    return (
        f"{_OPTIMIZE_INSTRUCTIONS}\n\n"
        f"Dialect: {context.dialect}\n\n"
        f"Schema:\n{schema_block}\n\n"
        f"SQL to optimize:\n{context.sql}\n\n"
        "Return STRICT JSON now."
    )


def _extract_json_object(text: str) -> dict:
    """Extract the first JSON object from ``text`` (string-literal aware)."""
    stripped = text.strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", stripped, re.DOTALL)
    if fence:
        stripped = fence.group(1).strip()

    try:
        obj = json.loads(stripped)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    start = stripped.find("{")
    while start != -1:
        depth = 0
        in_string = False
        escaped = False
        for end in range(start, len(stripped)):
            char = stripped[end]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    candidate = stripped[start : end + 1]
                    try:
                        obj = json.loads(candidate)
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        break
        start = stripped.find("{", start + 1)

    raise ValueError("No JSON object found in model response")


def _first_key(data: dict, keys: tuple[str, ...]) -> object | None:
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return None


def parse_response(text: str, provider: str) -> tuple[str, str, list[str]]:
    """Parse a raw model text response into ``(suggested_sql, explanation, optimizations)``."""
    data = _extract_json_object(text)

    suggested = _first_key(data, _SUGGESTED_SQL_KEYS)
    if not isinstance(suggested, str) or not suggested.strip():
        raise ValueError(f"{provider} response missing suggested SQL")

    explanation_val = _first_key(data, _EXPLANATION_KEYS)
    explanation = explanation_val if isinstance(explanation_val, str) else ""

    optimizations_val = _first_key(data, _OPTIMIZATIONS_KEYS)
    optimizations: list[str] = []
    if isinstance(optimizations_val, list):
        optimizations = [str(item) for item in optimizations_val]
    elif isinstance(optimizations_val, str) and optimizations_val.strip():
        optimizations = [optimizations_val.strip()]

    return suggested.strip(), explanation, optimizations
