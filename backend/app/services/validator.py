"""Deterministic SQL validation and read-only AST enforcement built on SQLGlot.

This module provides static AST analysis:

* :meth:`SqlValidator.validate_syntax` - parses one or more statements across
  supported dialects and reports structured syntax errors.
* :meth:`SqlValidator.validate_against_schema` - walks a parsed AST, resolving
  CTE names, subquery aliases, and table aliases, and flags unknown tables /
  columns against a :class:`NormalizedSchema`.
* :meth:`SqlValidator.ensure_readonly_select` - deterministic AST gate that
  guarantees a query submitted for read-only execution is a single read-only
  ``SELECT`` / set-operation query with zero DML/DDL nodes (even inside CTEs).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError

from app.models.api_models import ValidationResult
from app.models.schema_models import NormalizedSchema

_DIALECT_MAP: dict[str, str] = {
    "postgres": "postgres",
    "postgresql": "postgres",
    "pg": "postgres",
    "mysql": "mysql",
    "mariadb": "mysql",
    "tsql": "tsql",
    "sqlserver": "tsql",
    "mssql": "tsql",
    "sqlite": "sqlite",
    "oracle": "oracle",
}

_FORBIDDEN_WRITE_NODES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
    exp.Create,
    exp.Drop,
    exp.Alter,
    exp.Command,
    exp.Transaction,
    exp.Commit,
    exp.Rollback,
    exp.Merge,
    exp.Copy,
    exp.Into,
)


class ReadOnlyViolationError(ValueError):
    """Raised when a SQL string is not a single read-only SELECT query."""


def normalize_dialect(dialect: str | None) -> str:
    """Map a friendly dialect name to a SQLGlot dialect identifier."""
    if not dialect:
        return "postgres"
    return _DIALECT_MAP.get(dialect.strip().lower(), "postgres")


@dataclass
class ParsedStatement:
    """A single parsed statement and its classification."""

    index: int
    statement_type: str
    expression: exp.Expression


@dataclass
class SyntaxCheckResult:
    """Outcome of parsing a (possibly multi-statement) SQL string."""

    statements: list[ParsedStatement] = field(default_factory=list)
    syntax_errors: list[str] = field(default_factory=list)

    @property
    def is_valid(self) -> bool:
        return not self.syntax_errors


class SqlValidator:
    """Static SQL validator over the SQLGlot AST."""

    def parse(self, sql: str, dialect: str | None = None) -> list[exp.Expression]:
        """Parse ``sql`` into a list of statement expressions."""
        read = normalize_dialect(dialect)
        parsed = sqlglot.parse(sql, read=read)
        return [stmt for stmt in parsed if stmt is not None]

    @staticmethod
    def _classify(expression: exp.Expression) -> str:
        return type(expression).__name__.upper()

    @staticmethod
    def _format_parse_error(error: ParseError) -> list[str]:
        messages: list[str] = []
        details = getattr(error, "errors", None) or []
        for detail in details:
            description = detail.get("description", "Syntax error")
            line = detail.get("line")
            col = detail.get("col")
            if line is not None and col is not None:
                messages.append(f"{description} (line {line}, col {col})")
            else:
                messages.append(str(description))
        if not messages:
            messages.append(str(error).splitlines()[0])
        return messages

    def validate_syntax(self, sql: str, dialect: str | None = None) -> SyntaxCheckResult:
        """Parse ``sql`` and return statements + structured syntax errors."""
        result = SyntaxCheckResult()
        if not sql or not sql.strip():
            result.syntax_errors.append("Empty SQL statement")
            return result

        try:
            expressions = self.parse(sql, dialect)
        except ParseError as exc:
            result.syntax_errors.extend(self._format_parse_error(exc))
            return result

        for idx, expression in enumerate(expressions):
            result.statements.append(
                ParsedStatement(
                    index=idx,
                    statement_type=self._classify(expression),
                    expression=expression,
                )
            )
        return result

    def ensure_readonly_select(self, sql: str, dialect: str | None = None) -> exp.Expression:
        """Verify ``sql`` is a single read-only SELECT / UNION query.

        Raises :class:`ReadOnlyViolationError` if ``sql`` is empty, malformed,
        contains multiple statements, or contains any data-modifying / DDL /
        administrative AST node (including data-modifying CTEs or ``SELECT INTO``).
        """
        syntax = self.validate_syntax(sql, dialect=dialect)
        if not syntax.is_valid:
            raise ReadOnlyViolationError("; ".join(syntax.syntax_errors))
        if len(syntax.statements) != 1:
            raise ReadOnlyViolationError(
                "Only a single read-only SELECT statement can be executed at a time."
            )

        stmt = syntax.statements[0].expression
        allowed_roots = (exp.Select, exp.Union, exp.Intersect, exp.Except)
        if not isinstance(stmt, allowed_roots):
            raise ReadOnlyViolationError(
                f"Statement type '{syntax.statements[0].statement_type}' is blocked: "
                "only read-only SELECT queries are permitted."
            )

        for bad in stmt.find_all(*_FORBIDDEN_WRITE_NODES):
            raise ReadOnlyViolationError(
                f"Read-only policy blocked disallowed SQL construct: {type(bad).__name__.upper()}"
            )

        return stmt

    # -- Schema-aware validation ------------------------------------------------

    @staticmethod
    def _schema_lookup(schema: NormalizedSchema) -> dict[str, set[str]]:
        """Build a case-insensitive {table_name: {column_names}} lookup."""
        lookup: dict[str, set[str]] = {}
        for table in schema.tables:
            cols = {col.name.lower() for col in table.columns}
            lookup[table.name.lower()] = cols
            if table.schema_name:
                lookup[f"{table.schema_name.lower()}.{table.name.lower()}"] = cols
        return lookup

    @staticmethod
    def _collect_scope_names(expression: exp.Expression) -> tuple[set[str], set[str]]:
        """Collect CTE names and derived-subquery aliases."""
        cte_names: set[str] = set()
        for cte in expression.find_all(exp.CTE):
            if cte.alias:
                cte_names.add(cte.alias.lower())

        subquery_aliases: set[str] = set()
        for subquery in expression.find_all(exp.Subquery):
            if subquery.alias:
                subquery_aliases.add(subquery.alias.lower())
        return cte_names, subquery_aliases

    @staticmethod
    def _created_table_name(expression: exp.Expression) -> str | None:
        """Return the lower-cased name of a table/view defined by a CREATE."""
        if not isinstance(expression, exp.Create):
            return None
        if (expression.kind or "").upper() not in ("TABLE", "VIEW"):
            return None
        target = expression.this
        if isinstance(target, exp.Schema):
            target = target.this
        if isinstance(target, exp.Table):
            return target.name.lower()
        return None

    def validate_against_schema(
        self,
        parsed: exp.Expression,
        schema: NormalizedSchema,
    ) -> tuple[list[str], list[str]]:
        """Return ``(schema_errors, warnings)`` for one parsed statement."""
        schema_errors: list[str] = []
        warnings: list[str] = []

        table_columns = self._schema_lookup(schema)
        cte_names, subquery_aliases = self._collect_scope_names(parsed)
        select_aliases: set[str] = {
            a.alias.lower() for a in parsed.find_all(exp.Alias) if a.alias
        }

        created_table = self._created_table_name(parsed)
        local_scope_names: set[str] = set(cte_names)
        if created_table is not None:
            local_scope_names.add(created_table)

        alias_to_table: dict[str, str] = {}
        real_tables_in_query: set[str] = set()
        scope_qualifiers: set[str] = set(local_scope_names) | set(subquery_aliases)

        for table in parsed.find_all(exp.Table):
            name = table.name.lower()
            qualified = f"{table.db.lower()}.{name}" if table.db else name
            resolved_key = (
                qualified
                if qualified in table_columns
                else (name if name in table_columns else None)
            )
            is_scope = name in local_scope_names
            if resolved_key is None and not is_scope:
                schema_errors.append(f"Unknown table: {table.name}")
                continue
            alias = (table.alias or table.name).lower()
            if resolved_key is not None:
                real_tables_in_query.add(resolved_key)
                alias_to_table[alias] = resolved_key
            else:
                scope_qualifiers.add(alias)

        multi_table = len(real_tables_in_query) > 1

        for column in parsed.find_all(exp.Column):
            col_name = column.name.lower()
            qualifier = column.table.lower() if column.table else ""

            if qualifier:
                if qualifier in scope_qualifiers:
                    continue
                real_table = alias_to_table.get(qualifier)
                if real_table is None:
                    schema_errors.append(f"Unknown table alias: {column.table}")
                    continue
                if col_name not in table_columns.get(real_table, set()):
                    schema_errors.append(f"Unknown column: {column.table}.{column.name}")
                continue

            owning_tables = [
                tbl for tbl in real_tables_in_query if col_name in table_columns.get(tbl, set())
            ]
            if not owning_tables:
                if col_name in select_aliases:
                    continue
                has_scope_source = bool(scope_qualifiers)
                if real_tables_in_query and not has_scope_source:
                    schema_errors.append(f"Unknown column: {column.name}")
                continue
            if multi_table and len(owning_tables) > 1:
                warnings.append(
                    f"Ambiguous column '{column.name}' matches multiple tables; "
                    "qualify it with a table name"
                )
            elif multi_table:
                warnings.append(
                    f"Column '{column.name}' referenced without a table qualifier "
                    "in a multi-table query"
                )

        return schema_errors, warnings

    def validate(
        self,
        sql: str,
        dialect: str | None = None,
        schema: NormalizedSchema | None = None,
    ) -> ValidationResult:
        """Validate syntax and, when a schema is given, schema references."""
        syntax = self.validate_syntax(sql, dialect)
        result = ValidationResult(
            syntax_errors=list(syntax.syntax_errors),
            parsed_statements=len(syntax.statements),
        )

        if syntax.syntax_errors:
            result.is_valid = False
            return result

        if schema is not None:
            seen_warnings: set[str] = set()
            for stmt in syntax.statements:
                errors, warnings = self.validate_against_schema(stmt.expression, schema)
                result.schema_errors.extend(errors)
                for warning in warnings:
                    if warning not in seen_warnings:
                        seen_warnings.add(warning)
                        result.warnings.append(warning)

        result.is_valid = not result.syntax_errors and not result.schema_errors
        return result
