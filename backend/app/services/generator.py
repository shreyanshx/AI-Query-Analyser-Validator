"""Deterministic schema-grounded Prompt-to-SQL fallback builder.

When live LLM providers are used (Gemini, Bedrock, OpenAI, Anthropic), natural-
language prompts are translated by the LLM and re-validated deterministically.
When no external LLM provider is configured or all providers are temporarily
unavailable (e.g., during AWS Bedrock account verification), this module
synthesizes a clean, read-only, schema-accurate ``SELECT`` query directly from
the introspected ``NormalizedSchema`` (tables, column headers, PKs, and FKs) so
the Prompt & Query workflow continues working without interruption.
"""

from __future__ import annotations

import re

from app.models.schema_models import NormalizedSchema, Table

_NUMERIC_HINTS = ("numeric", "decimal", "int", "integer", "bigint", "smallint", "real", "double", "float", "money")


def _is_numeric(data_type: str) -> bool:
    low = data_type.lower()
    return any(tok in low for tok in _NUMERIC_HINTS)


def _singular(word: str) -> str:
    if word.endswith("ies") and len(word) > 3:
        return word[:-3] + "y"
    if word.endswith("ses") and len(word) > 3:
        return word[:-2]
    if word.endswith("s") and len(word) > 2:
        return word[:-1]
    return word


def _match_tables(prompt_low: str, tables: list[Table]) -> list[Table]:
    matched: list[Table] = []
    tokens = set(re.findall(r"[a-z0-9_]+", prompt_low))
    for tbl in tables:
        tname = tbl.name.lower()
        sing = _singular(tname)
        if tname in prompt_low or sing in tokens or tname in tokens:
            matched.append(tbl)
    return matched


def build_schema_grounded_sql(
    prompt: str,
    schema: NormalizedSchema | None,
) -> tuple[str, str, list[str]]:
    """Synthesize a safe, optimized SELECT query from ``prompt`` and ``schema``.

    Returns ``(generated_sql, explanation, optimization_notes)``.
    """
    prompt_clean = prompt.strip()
    prompt_low = prompt_clean.lower()

    limit_match = re.search(r"\b(?:top|first|limit)\s+(\d+)\b", prompt_low)
    limit_val = min(int(limit_match.group(1)), 200) if limit_match else 50

    if schema is None or not schema.tables:
        return (
            f"SELECT 1 AS sample_result LIMIT {limit_val};",
            "No connected database schema was loaded; generated a placeholder read-only query.",
            ["Connect a database to generate table-specific queries"],
        )

    matched = _match_tables(prompt_low, schema.tables)
    primary = matched[0] if matched else schema.tables[0]
    secondary = matched[1] if len(matched) > 1 else None

    wants_count = bool(re.search(r"\b(count|how many|number of)\b", prompt_low))
    wants_sum = bool(re.search(r"\b(total|sum|revenue|spend|sales|amount)\b", prompt_low))
    wants_avg = bool(re.search(r"\b(avg|average|mean)\b", prompt_low))

    # Check if primary + secondary have a direct foreign key relationship (either direction).
    join_clause = ""
    join_table: Table | None = None
    if secondary is not None:
        for fk in primary.foreign_keys:
            if fk.referenced_table.lower() == secondary.name.lower() and fk.columns and fk.referenced_columns:
                join_table = secondary
                join_clause = (
                    f"JOIN {secondary.name} t2 ON t1.{fk.columns[0]} = t2.{fk.referenced_columns[0]}"
                )
                break
        if not join_clause:
            for fk in secondary.foreign_keys:
                if fk.referenced_table.lower() == primary.name.lower() and fk.columns and fk.referenced_columns:
                    join_table = secondary
                    join_clause = (
                        f"JOIN {secondary.name} t2 ON t1.{fk.referenced_columns[0]} = t2.{fk.columns[0]}"
                    )
                    break

    # Pick display columns (explicit column list, never SELECT *).
    tokens = set(re.findall(r"[a-z0-9_]+", prompt_low))
    mentioned_cols = [c for c in primary.columns if c.name.lower() in tokens]
    default_cols = mentioned_cols or primary.columns[: min(6, len(primary.columns))]
    numeric_cols = [c for c in (join_table.columns if join_table else primary.columns) if _is_numeric(c.data_type) and not c.is_primary_key]

    if join_table and (wants_sum or wants_count or wants_avg):
        label_cols = [
            c.name
            for c in primary.columns
            if c.is_primary_key or any(k in c.name.lower() for k in ("name", "email", "title", "code"))
        ][:2] or [primary.columns[0].name]
        select_parts = [f"t1.{c}" for c in label_cols]
        agg_alias = "metric_value"
        if wants_sum and numeric_cols:
            num_col = numeric_cols[0].name
            select_parts.append(f"SUM(t2.{num_col}) AS total_{num_col}")
            agg_alias = f"total_{num_col}"
        elif wants_avg and numeric_cols:
            num_col = numeric_cols[0].name
            select_parts.append(f"AVG(t2.{num_col}) AS avg_{num_col}")
            agg_alias = f"avg_{num_col}"
        if wants_count or not (wants_sum or wants_avg):
            pk2 = next((c.name for c in join_table.columns if c.is_primary_key), join_table.columns[0].name)
            select_parts.append(f"COUNT(t2.{pk2}) AS { _singular(join_table.name) }_count")
            if agg_alias == "metric_value":
                agg_alias = f"{_singular(join_table.name)}_count"

        group_cols = ", ".join(f"t1.{c}" for c in label_cols)
        sql = (
            f"SELECT {', '.join(select_parts)}\n"
            f"FROM {primary.name} t1\n"
            f"{join_clause}\n"
            f"GROUP BY {group_cols}\n"
            f"ORDER BY {agg_alias} DESC\n"
            f"LIMIT {limit_val};"
        )
        return (
            sql,
            (
                f"Joined '{primary.name}' and '{join_table.name}' using their foreign-key "
                f"relationship, aggregated requested metrics, and capped output to {limit_val} rows."
            ),
            [
                "Explicit column projection instead of SELECT *",
                "Indexed foreign-key JOIN condition",
                f"Bounded result set with LIMIT {limit_val}",
            ],
        )

    if wants_count and not mentioned_cols:
        pk = next((c.name for c in primary.columns if c.is_primary_key), "*")
        col_expr = pk if pk != "*" else "*"
        sql = f"SELECT COUNT({col_expr}) AS total_{primary.name} FROM {primary.name};"
        return (
            sql,
            f"Counts rows in '{primary.name}' using primary key '{col_expr}'.",
            ["Single-row aggregate query avoids scanning unneeded columns"],
        )

    if (wants_sum or wants_avg) and numeric_cols:
        num_col = numeric_cols[0].name
        fn = "SUM" if wants_sum else "AVG"
        sql = f"SELECT {fn}({num_col}) AS {fn.lower()}_{num_col} FROM {primary.name};"
        return (
            sql,
            f"Computes {fn}({num_col}) over '{primary.name}'.",
            [f"Projects only '{num_col}' needed for {fn}"],
        )

    col_names = [c.name for c in default_cols] or ["1"]
    order_col = next(
        (
            c.name
            for c in primary.columns
            if any(k in c.name.lower() for k in ("created_at", "updated_at", "order_date", "id"))
        ),
        col_names[0],
    )
    sql = (
        f"SELECT {', '.join(col_names)}\n"
        f"FROM {primary.name}\n"
        f"ORDER BY {order_col} DESC\n"
        f"LIMIT {limit_val};"
    )
    return (
        sql,
        (
            f"Selected explicit columns ({', '.join(col_names)}) from '{primary.name}', "
            f"ordered by '{order_col}', with LIMIT {limit_val}."
        ),
        [
            "Explicit column list avoids SELECT *",
            f"Bounded exploratory query with LIMIT {limit_val}",
        ],
    )
