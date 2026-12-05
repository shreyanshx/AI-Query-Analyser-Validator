"""API request and response models.

Database passwords use ``SecretStr`` so they are never serialized back to
clients or logged by accident. IAM-authenticated RDS connections require no
static password at all — short-lived SigV4 tokens are minted on demand via the
EC2 IAM instance role for a strictly read-only database user.
"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field, SecretStr, model_validator


class ConnectionConfig(BaseModel):
    """Database connection parameters (IAM role read-only or password)."""

    dialect: str = "postgres"
    host: str
    port: int = 5432
    database: str
    username: str
    password: SecretStr | None = None
    auth_mode: str = "password"  # "iam" or "password"
    aws_region: str | None = None
    ssl: bool = False

    @model_validator(mode="after")
    def _check_auth_fields(self) -> ConnectionConfig:
        mode = self.auth_mode.strip().lower()
        if mode not in ("iam", "password"):
            raise ValueError("auth_mode must be 'iam' or 'password'")
        self.auth_mode = mode
        if mode == "password" and self.password is None:
            raise ValueError("password is required when auth_mode is 'password'")
        if mode == "iam":
            # RDS IAM database authentication requires TLS.
            self.ssl = True
        return self

    def fingerprint(self) -> str:
        """Stable, non-secret identifier for cache keying."""
        return (
            f"{self.dialect}+{self.auth_mode}://"
            f"{self.username}@{self.host}:{self.port}/{self.database}"
        )


class ConnectionInfo(BaseModel):
    """Connection metadata safe to return to clients (no password)."""

    connection_id: str
    dialect: str
    host: str
    port: int
    database: str
    username: str
    auth_mode: str = "password"
    read_only: bool = True


class DatabaseEntry(BaseModel):
    """A selectable database displayed on the Webpage Database List."""

    db_id: str
    name: str
    dialect: str = "postgres"
    host: str
    port: int = 5432
    database: str
    username: str
    auth_mode: str = "iam"
    read_only: bool = True
    source: str = "rds-discovery"  # "rds-discovery" | "configured" | "user-session"
    status: str = "available"
    description: str = ""


class TestConnectionResponse(BaseModel):
    """Result of testing a connection and introspecting its schema."""

    connection: ConnectionInfo
    ok: bool
    table_count: int


class ValidateRequest(BaseModel):
    """Request to validate one or more SQL statements."""

    sql: str
    dialect: str = "postgres"
    connection_id: str | None = None


class ValidationResult(BaseModel):
    """Deterministic validation result for submitted SQL."""

    syntax_errors: list[str] = Field(default_factory=list)
    schema_errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    parsed_statements: int = 0
    is_valid: bool = False


class Optimization(BaseModel):
    """A single rule-based or AI-surfaced optimization finding."""

    rule: str
    severity: str = "info"
    message: str
    rewritten_sql: str | None = None


class OptimizeRequest(BaseModel):
    """Request to produce an optimization suggestion for SQL."""

    sql: str
    dialect: str = "postgres"
    connection_id: str | None = None
    use_ai: bool = False


class OptimizeResponse(BaseModel):
    """Normalized optimization suggestion result."""

    original_sql: str
    rewritten_sql: str | None = None
    optimizations: list[Optimization] = Field(default_factory=list)
    performance_note: str = (
        "Performance impact is an estimate from static analysis; it is not based "
        "on query execution or EXPLAIN plans."
    )
    suggested_sql: str | None = None
    explanation: str | None = None
    provider: str | None = None
    is_suggestion_valid: bool | None = None
    ai_available: bool = False
    ai_message: str | None = None


class GenerateQueryRequest(BaseModel):
    """Request to generate an optimized SQL query from a natural-language prompt."""

    prompt: str
    dialect: str = "postgres"
    connection_id: str | None = None


class GenerateQueryResponse(BaseModel):
    """Result of natural-language Prompt-to-SQL generation."""

    prompt: str
    generated_sql: str
    explanation: str = ""
    optimizations: list[Optimization] = Field(default_factory=list)
    provider: str | None = None
    is_valid: bool = False
    validation: ValidationResult = Field(default_factory=ValidationResult)
    ai_available: bool = False
    ai_message: str | None = None


class ExecuteQueryRequest(BaseModel):
    """Request to execute a read-only SELECT query against a selected database."""

    sql: str
    connection_id: str
    limit: int = Field(default=100, ge=1, le=500)


class ExecuteQueryResponse(BaseModel):
    """Tabular result of a read-only SELECT query."""

    sql: str
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    execution_time_ms: float = 0.0
    read_only_verified: bool = True
