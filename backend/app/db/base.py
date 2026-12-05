"""Abstract database adapter interface.

Adapters support connection verification, read-only schema/header
introspection, opt-in column sampling, and strictly read-only ``SELECT`` query
execution (enforced at both the SQLGlot AST layer and the database IAM role /
read-only transaction layer). DML/DDL statements are never executed.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any

from app.models.api_models import ConnectionConfig
from app.models.schema_models import NormalizedSchema


class DBAdapter(ABC):
    """Interface every database adapter must implement."""

    def __init__(self, config: ConnectionConfig) -> None:
        self.config = config

    @abstractmethod
    def test_connection(self) -> bool:
        """Return True if a connection can be established, else raise/return False."""

    @abstractmethod
    def introspect_schema(self) -> NormalizedSchema:
        """Introspect catalog metadata and return a NormalizedSchema."""

    @abstractmethod
    def sample_column(self, table: str, column: str, limit: int = 20) -> list[Any]:
        """Return up to ``limit`` sample values for opt-in data sampling."""

    def execute_readonly_query(
        self,
        sql: str,
        limit: int = 100,
        timeout_seconds: int = 10,
    ) -> tuple[list[str], list[list[Any]], bool]:
        """Execute a pre-validated read-only SELECT query inside a read-only session.

        Returns ``(columns, rows, truncated)``. Subclasses that support live
        connections override this method.
        """
        raise NotImplementedError("Read-only query execution is not implemented for this adapter")
