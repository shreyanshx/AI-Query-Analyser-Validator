"""Tests for RDS IAM database catalog, Prompt-to-SQL (/api/generate), and read-only /api/query."""

from __future__ import annotations

import pytest

from app.ai.base import AISuggestion
from app.ai.orchestrator import AIOrchestrator
from tests.test_ai_orchestrator import FakeProvider


def _auth(signer):
    return {"Authorization": f"Bearer {signer.sign(sub='user-db')}"}


def _install_fake_orchestrator(app, providers):
    orch = AIOrchestrator.__new__(AIOrchestrator)
    orch.settings = None  # type: ignore[assignment]
    orch._providers = providers
    app.state.ai_orchestrator = orch


def test_list_databases_discovers_iam_rds_instance(client, signer):
    resp = client.get("/api/databases", headers=_auth(signer))
    assert resp.status_code == 200
    dbs = resp.json()
    assert len(dbs) >= 1
    rds_db = next(d for d in dbs if d["db_id"] == "rds:aiqav-postgres")
    assert rds_db["auth_mode"] == "iam"
    assert rds_db["read_only"] is True
    assert rds_db["database"] == "aiqavdb"
    assert "password" not in resp.text.lower()


def test_database_schema_via_iam_db_id(client, signer):
    resp = client.get("/api/databases/rds:aiqav-postgres/schema", headers=_auth(signer))
    assert resp.status_code == 200
    body = resp.json()
    table_names = {t["name"] for t in body["tables"]}
    assert table_names == {"users", "orders"}


def test_generate_sql_from_prompt_with_ai(client, app, signer):
    suggestion = AISuggestion(
        suggested_sql="SELECT u.id, u.email FROM users u ORDER BY u.id DESC LIMIT 10",
        explanation="Fetches the 10 most recent users with explicit columns.",
        optimizations=["Explicit columns", "Bounded LIMIT 10"],
        provider="bedrock",
    )
    _install_fake_orchestrator(app, [FakeProvider("bedrock", suggestion=suggestion)])

    resp = client.post(
        "/api/generate",
        json={
            "prompt": "Show top 10 users",
            "dialect": "postgres",
            "connection_id": "rds:aiqav-postgres",
        },
        headers=_auth(signer),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ai_available"] is True
    assert body["provider"] == "bedrock"
    assert body["is_valid"] is True
    assert "SELECT u.id, u.email FROM users" in body["generated_sql"]


def test_generate_sql_fallback_when_ai_unavailable(client, app, signer):
    _install_fake_orchestrator(app, [FakeProvider("bedrock", configured=False)])

    resp = client.post(
        "/api/generate",
        json={
            "prompt": "Show top 5 orders",
            "dialect": "postgres",
            "connection_id": "rds:aiqav-postgres",
        },
        headers=_auth(signer),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["ai_available"] is False
    assert body["provider"] == "schema-synthesizer"
    assert body["is_valid"] is True
    assert "orders" in body["generated_sql"].lower()
    assert "LIMIT 5" in body["generated_sql"]


def test_execute_readonly_select_succeeds(client, signer):
    resp = client.post(
        "/api/query",
        json={
            "sql": "SELECT id, email FROM users LIMIT 10",
            "connection_id": "rds:aiqav-postgres",
            "limit": 10,
        },
        headers=_auth(signer),
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["read_only_verified"] is True
    assert body["columns"] == ["id", "email"]
    assert body["row_count"] == 2


@pytest.mark.parametrize(
    "unsafe_sql",
    [
        "DELETE FROM users WHERE id = 1",
        "UPDATE orders SET status = 'cancelled'",
        "INSERT INTO users (id, email, created_at) VALUES (9, 'x@y.z', NOW())",
        "DROP TABLE orders",
        "SELECT 1; DELETE FROM users",
        "WITH deleted AS (DELETE FROM users RETURNING *) SELECT * FROM deleted",
        "SELECT * INTO users_backup FROM users",
    ],
)
def test_execute_readonly_blocks_all_mutations(client, signer, unsafe_sql):
    resp = client.post(
        "/api/query",
        json={
            "sql": unsafe_sql,
            "connection_id": "rds:aiqav-postgres",
        },
        headers=_auth(signer),
    )
    assert resp.status_code == 400
