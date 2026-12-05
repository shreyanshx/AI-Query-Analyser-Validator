"""AWS IAM database authentication and RDS catalog auto-discovery.

On EC2, the attached IAM instance profile grants:
* ``rds:DescribeDBInstances`` so the application automatically populates the
  Database List webpage with available RDS databases in the region, and
* ``rds-db:connect`` scoped strictly to the ``aiqav_readonly`` PostgreSQL role
  so temporary 15-minute SigV4 tokens can be minted without any static DB
  password and without any write/DDL capability on the database.
"""

from __future__ import annotations

import json
from typing import Any

from cachetools import TTLCache

from app.config import Settings, get_settings
from app.logging_utils import get_logger
from app.models.api_models import ConnectionConfig, DatabaseEntry

logger = get_logger(__name__)


def generate_rds_iam_token(host: str, port: int, username: str, region: str) -> str:
    """Mint a short-lived AWS RDS IAM database authentication token."""
    import boto3

    rds_client = boto3.client("rds", region_name=region)
    return str(
        rds_client.generate_db_auth_token(
            DBHostname=host,
            Port=int(port),
            DBUsername=username,
            Region=region,
        )
    )


class DatabaseCatalogService:
    """Discovers and resolves IAM-managed and configured databases."""

    def __init__(
        self,
        settings: Settings | None = None,
        rds_client_factory: Any = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._rds_client_factory = rds_client_factory or self._default_rds_client
        self._cache: TTLCache[str, list[tuple[DatabaseEntry, ConnectionConfig]]] = TTLCache(
            maxsize=4,
            ttl=max(1, self._settings.RDS_DISCOVERY_CACHE_TTL_SECONDS),
        )

    @property
    def settings(self) -> Settings:
        return self._settings

    def _default_rds_client(self) -> Any:
        import boto3

        return boto3.client("rds", region_name=self._settings.AWS_REGION)

    def _configured_entries(self) -> list[tuple[DatabaseEntry, ConnectionConfig]]:
        raw = self._settings.MANAGED_DATABASES_JSON.strip()
        if not raw:
            return []
        try:
            items = json.loads(raw)
        except json.JSONDecodeError:
            logger.warning("MANAGED_DATABASES_JSON is not valid JSON; ignoring.")
            return []
        if not isinstance(items, list):
            return []

        results: list[tuple[DatabaseEntry, ConnectionConfig]] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict) or not item.get("host"):
                continue
            raw_id = str(item.get("id") or f"db-{idx + 1}")
            db_id = raw_id if raw_id.startswith("cfg:") else f"cfg:{raw_id}"
            dialect = str(item.get("dialect") or "postgres")
            host = str(item["host"])
            port = int(item.get("port") or 5432)
            database = str(item.get("database") or self._settings.DEFAULT_DB_NAME)
            auth_mode = str(item.get("auth_mode") or "iam").lower()
            username = str(item.get("username") or self._settings.IAM_DB_USERNAME)
            region = str(item.get("aws_region") or self._settings.AWS_REGION)
            password = item.get("password")

            cfg = ConnectionConfig(
                dialect=dialect,
                host=host,
                port=port,
                database=database,
                username=username,
                password=password,
                auth_mode=auth_mode,
                aws_region=region,
                ssl=bool(item.get("ssl", auth_mode == "iam")),
            )
            entry = DatabaseEntry(
                db_id=db_id,
                name=str(item.get("name") or f"{database} ({host})"),
                dialect=dialect,
                host=host,
                port=port,
                database=database,
                username=username,
                auth_mode=auth_mode,
                read_only=True,
                source="configured",
                status="available",
                description=str(
                    item.get("description") or "Preconfigured read-only database target"
                ),
            )
            results.append((entry, cfg))
        return results

    def _discover_rds_entries(self) -> list[tuple[DatabaseEntry, ConnectionConfig]]:
        if not self._settings.RDS_AUTO_DISCOVERY:
            return []
        try:
            client = self._rds_client_factory()
            resp = client.describe_db_instances()
        except Exception:  # noqa: BLE001 - best-effort outside AWS
            logger.info("RDS auto-discovery unavailable in current environment.")
            return []

        entries: list[tuple[DatabaseEntry, ConnectionConfig]] = []
        for inst in resp.get("DBInstances", []) or []:
            engine = str(inst.get("Engine") or "").lower()
            if engine not in ("postgres", "aurora-postgresql"):
                continue
            endpoint = inst.get("Endpoint") or {}
            host = endpoint.get("Address")
            port = int(endpoint.get("Port") or 5432)
            if not host:
                continue

            identifier = str(inst.get("DBInstanceIdentifier") or host)
            db_name = str(inst.get("DBName") or self._settings.DEFAULT_DB_NAME)
            status_val = str(inst.get("DBInstanceStatus") or "available")
            iam_enabled = bool(inst.get("IAMDatabaseAuthenticationEnabled", False))
            db_id = f"rds:{identifier}"
            username = self._settings.IAM_DB_USERNAME

            cfg = ConnectionConfig(
                dialect="postgres",
                host=host,
                port=port,
                database=db_name,
                username=username,
                auth_mode="iam",
                aws_region=self._settings.AWS_REGION,
                ssl=True,
            )
            desc = (
                "AWS RDS PostgreSQL · IAM Role Read-Only"
                if iam_enabled
                else "AWS RDS PostgreSQL (enable IAM DB auth to connect via role)"
            )
            entry = DatabaseEntry(
                db_id=db_id,
                name=f"{identifier} ({db_name})",
                dialect="postgres",
                host=host,
                port=port,
                database=db_name,
                username=username,
                auth_mode="iam",
                read_only=True,
                source="rds-discovery",
                status=status_val,
                description=desc,
            )
            entries.append((entry, cfg))
        return entries

    def list_catalog(self, force_refresh: bool = False) -> list[tuple[DatabaseEntry, ConnectionConfig]]:
        """Return configured + RDS-discovered ``(DatabaseEntry, ConnectionConfig)`` pairs."""
        if not force_refresh:
            cached = self._cache.get("catalog")
            if cached is not None:
                return list(cached)

        combined: dict[str, tuple[DatabaseEntry, ConnectionConfig]] = {}
        for entry, cfg in self._configured_entries():
            combined[entry.db_id] = (entry, cfg)
        for entry, cfg in self._discover_rds_entries():
            combined.setdefault(entry.db_id, (entry, cfg))

        items = list(combined.values())
        self._cache["catalog"] = items
        return items

    def get_config(self, db_id: str) -> ConnectionConfig | None:
        """Resolve a catalog ``db_id`` to its ``ConnectionConfig``."""
        for entry, cfg in self.list_catalog():
            if entry.db_id == db_id:
                return cfg
        for entry, cfg in self.list_catalog(force_refresh=True):
            if entry.db_id == db_id:
                return cfg
        return None
