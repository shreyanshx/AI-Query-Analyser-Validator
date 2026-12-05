"""PostgreSQL adapter with AWS IAM Read-Only DB authentication support.

Uses psycopg with read-only ``information_schema`` and ``pg_catalog`` queries
for schema/table-header introspection, and executes user-requested ``SELECT``
queries strictly inside a ``READ ONLY`` session with a statement timeout and
row fetch cap. When ``config.auth_mode == "iam"``, a temporary 15-minute RDS
IAM SigV4 token is minted via the EC2 IAM role for the ``aiqav_readonly`` user
(which has ``SELECT``-only grants and ``default_transaction_read_only = on``).
"""

from __future__ import annotations

from datetime import date, datetime, time
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.config import get_settings
from app.db.base import DBAdapter
from app.db.iam_auth import generate_rds_iam_token
from app.logging_utils import get_logger
from app.models.api_models import ConnectionConfig
from app.models.schema_models import (
    Column,
    ForeignKey,
    Index,
    NormalizedSchema,
    Table,
)

logger = get_logger(__name__)

_EXCLUDED_SCHEMAS = ("pg_catalog", "information_schema")


def _json_safe_cell(value: Any) -> Any:
    """Convert PostgreSQL Python values into JSON-serializable primitives."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    if isinstance(value, (list, tuple)):
        return [_json_safe_cell(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _json_safe_cell(v) for k, v in value.items()}
    return str(value)


class PostgresAdapter(DBAdapter):
    """Read-only PostgreSQL schema introspection & SELECT adapter."""

    def __init__(self, config: ConnectionConfig) -> None:
        super().__init__(config)

    def _resolve_password(self) -> str:
        if self.config.auth_mode == "iam":
            region = self.config.aws_region or get_settings().AWS_REGION
            return generate_rds_iam_token(
                host=self.config.host,
                port=self.config.port,
                username=self.config.username,
                region=region,
            )
        if self.config.password is None:
            raise ValueError("Missing database password")
        return self.config.password.get_secret_value()

    def _connect(self) -> Any:
        import psycopg

        sslmode = "require" if (self.config.ssl or self.config.auth_mode == "iam") else "prefer"
        return psycopg.connect(
            host=self.config.host,
            port=self.config.port,
            dbname=self.config.database,
            user=self.config.username,
            password=self._resolve_password(),
            sslmode=sslmode,
            connect_timeout=10,
            autocommit=True,
        )

    def test_connection(self) -> bool:
        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        return True

    def introspect_schema(self) -> NormalizedSchema:
        with self._connect() as conn:
            with conn.cursor() as cur:
                tables = self._load_tables(cur)
                self._load_columns(cur, tables)
                self._load_primary_keys(cur, tables)
                self._load_indexes(cur, tables)
                self._load_foreign_keys(cur, tables)
                self._load_row_estimates(cur, tables)
        return NormalizedSchema(
            dialect="postgres",
            database=self.config.database,
            tables=list(tables.values()),
        )

    def sample_column(self, table: str, column: str, limit: int = 20) -> list[Any]:
        import psycopg
        from psycopg import sql as pgsql

        schema_name = "public"
        tbl_name = table
        if "." in table:
            schema_name, tbl_name = table.split(".", 1)

        with self._connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT 1
                    FROM information_schema.columns
                    WHERE table_schema = %s
                      AND table_name = %s
                      AND column_name = %s
                    """,
                    (schema_name, tbl_name, column),
                )
                if cur.fetchone() is None:
                    raise ValueError("Unknown table or column for sampling")

                query = pgsql.SQL("SELECT {col} FROM {tbl} LIMIT %s").format(
                    col=pgsql.Identifier(column),
                    tbl=pgsql.Identifier(schema_name, tbl_name),
                )
                cur.execute(query, (int(limit),))
                try:
                    return [_json_safe_cell(row[0]) for row in cur.fetchall()]
                except psycopg.ProgrammingError:
                    return []

    def execute_readonly_query(
        self,
        sql: str,
        limit: int = 100,
        timeout_seconds: int = 10,
    ) -> tuple[list[str], list[list[Any]], bool]:
        """Run a pre-validated SELECT inside an explicit READ ONLY transaction."""
        timeout_ms = max(1000, int(timeout_seconds * 1000))
        max_rows = max(1, min(int(limit), 500))

        conn = self._connect()
        try:
            conn.autocommit = False
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(f"SET LOCAL statement_timeout = {timeout_ms}")
                cur.execute(sql)
                if cur.description is None:
                    conn.rollback()
                    return [], [], False
                columns = [col.name for col in cur.description]
                fetched = cur.fetchmany(max_rows + 1)
                truncated = len(fetched) > max_rows
                rows = [
                    [_json_safe_cell(cell) for cell in row]
                    for row in fetched[:max_rows]
                ]
            conn.rollback()
            return columns, rows, truncated
        finally:
            conn.close()

    # --- internal helpers -------------------------------------------------

    @staticmethod
    def _load_tables(cur: Any) -> dict[tuple[str, str], Table]:
        cur.execute(
            """
            SELECT table_schema, table_name
            FROM information_schema.tables
            WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
              AND table_schema NOT LIKE 'pg_toast%%'
              AND table_type IN ('BASE TABLE', 'VIEW')
            ORDER BY
              CASE WHEN table_schema = 'public' THEN 0 ELSE 1 END,
              table_schema,
              table_name
            """
        )
        return {
            (schema_name, table_name): Table(name=table_name, schema_name=schema_name)
            for schema_name, table_name in cur.fetchall()
        }

    @staticmethod
    def _load_columns(cur: Any, tables: dict[tuple[str, str], Table]) -> None:
        cur.execute(
            """
            SELECT table_schema, table_name, column_name, data_type, is_nullable, column_default
            FROM information_schema.columns
            WHERE table_schema NOT IN ('pg_catalog', 'information_schema')
              AND table_schema NOT LIKE 'pg_toast%%'
            ORDER BY table_schema, table_name, ordinal_position
            """
        )
        for schema_name, table_name, column_name, data_type, is_nullable, default in cur.fetchall():
            table = tables.get((schema_name, table_name))
            if table is None:
                continue
            table.columns.append(
                Column(
                    name=column_name,
                    data_type=data_type,
                    nullable=(is_nullable == "YES"),
                    default=default,
                )
            )

    @staticmethod
    def _load_primary_keys(cur: Any, tables: dict[tuple[str, str], Table]) -> None:
        cur.execute(
            """
            SELECT tc.table_schema, tc.table_name, kcu.column_name
            FROM information_schema.table_constraints tc
            JOIN information_schema.key_column_usage kcu
              ON tc.constraint_name = kcu.constraint_name
             AND tc.table_schema = kcu.table_schema
            WHERE tc.constraint_type = 'PRIMARY KEY'
              AND tc.table_schema NOT IN ('pg_catalog', 'information_schema')
            """
        )
        pk_map: dict[tuple[str, str], set[str]] = {}
        for schema_name, table_name, column_name in cur.fetchall():
            pk_map.setdefault((schema_name, table_name), set()).add(column_name)
        for key, pk_columns in pk_map.items():
            table = tables.get(key)
            if table is None:
                continue
            for column in table.columns:
                if column.name in pk_columns:
                    column.is_primary_key = True

    @staticmethod
    def _load_indexes(cur: Any, tables: dict[tuple[str, str], Table]) -> None:
        cur.execute(
            """
            SELECT n.nspname AS schema_name,
                   t.relname AS table_name,
                   i.relname AS index_name,
                   ix.indisunique AS is_unique,
                   a.attname AS column_name
            FROM pg_class t
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_index ix ON t.oid = ix.indrelid
            JOIN pg_class i ON i.oid = ix.indexrelid
            JOIN LATERAL unnest(ix.indkey) WITH ORDINALITY AS k(attnum, ord) ON TRUE
            JOIN pg_attribute a ON a.attrelid = t.oid AND a.attnum = k.attnum
            WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND n.nspname NOT LIKE 'pg_toast%%'
              AND t.relkind = 'r'
            ORDER BY n.nspname, t.relname, i.relname, k.ord
            """
        )
        index_map: dict[tuple[str, str, str], Index] = {}
        for schema_name, table_name, index_name, is_unique, column_name in cur.fetchall():
            key = (schema_name, table_name, index_name)
            if key not in index_map:
                index_map[key] = Index(name=index_name, unique=bool(is_unique))
            index_map[key].columns.append(column_name)
        for (schema_name, table_name, _), index in index_map.items():
            table = tables.get((schema_name, table_name))
            if table is not None:
                table.indexes.append(index)

    @staticmethod
    def _load_foreign_keys(cur: Any, tables: dict[tuple[str, str], Table]) -> None:
        cur.execute(
            """
            SELECT n.nspname AS schema_name,
                   t.relname AS table_name,
                   c.conname AS constraint_name,
                   a_src.attname AS column_name,
                   t_ref.relname AS referenced_table,
                   a_ref.attname AS referenced_column
            FROM pg_constraint c
            JOIN pg_class t ON t.oid = c.conrelid
            JOIN pg_namespace n ON n.oid = t.relnamespace
            JOIN pg_class t_ref ON t_ref.oid = c.confrelid
            JOIN LATERAL unnest(c.conkey, c.confkey) WITH ORDINALITY AS k(src_att, ref_att, ord) ON TRUE
            JOIN pg_attribute a_src ON a_src.attrelid = t.oid AND a_src.attnum = k.src_att
            JOIN pg_attribute a_ref ON a_ref.attrelid = t_ref.oid AND a_ref.attnum = k.ref_att
            WHERE c.contype = 'f'
              AND n.nspname NOT IN ('pg_catalog', 'information_schema')
            ORDER BY n.nspname, t.relname, c.conname, k.ord
            """
        )
        fk_map: dict[tuple[str, str, str], ForeignKey] = {}
        for schema_name, table_name, constraint_name, col, ref_table, ref_col in cur.fetchall():
            key = (schema_name, table_name, constraint_name)
            if key not in fk_map:
                fk_map[key] = ForeignKey(name=constraint_name, referenced_table=ref_table)
            fk_map[key].columns.append(col)
            fk_map[key].referenced_columns.append(ref_col)
        for (schema_name, table_name, _), fk in fk_map.items():
            table = tables.get((schema_name, table_name))
            if table is not None:
                table.foreign_keys.append(fk)

    @staticmethod
    def _load_row_estimates(cur: Any, tables: dict[tuple[str, str], Table]) -> None:
        cur.execute(
            """
            SELECT n.nspname AS schema_name,
                   c.relname AS table_name,
                   GREATEST(c.reltuples::bigint, 0) AS row_estimate
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
              AND c.relkind IN ('r', 'v')
            """
        )
        for schema_name, table_name, estimate in cur.fetchall():
            table = tables.get((schema_name, table_name))
            if table is not None and estimate is not None:
                table.row_estimate = int(estimate)
