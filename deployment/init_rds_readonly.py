#!/usr/bin/env python3
"""One-time / idempotent RDS PostgreSQL read-only IAM role & sample schema initializer.

Connects to the private RDS PostgreSQL instance using the AWS-managed master
secret in Secrets Manager, creates the ``aiqav_readonly`` database user granted
``rds_iam`` with strictly read-only privileges (``SELECT`` only +
``default_transaction_read_only = on``), seeds realistic sample tables so the
Database List -> AI Query Editor works immediately out of the box, and verifies
connectivity using a freshly minted IAM DB Auth token.
"""

from __future__ import annotations

import json
import os
import sys
import time

import boto3
import psycopg
from psycopg import sql as pgsql


SEED_SQL = """
CREATE TABLE IF NOT EXISTS departments (
    id SERIAL PRIMARY KEY,
    name VARCHAR(80) NOT NULL UNIQUE,
    location VARCHAR(80) NOT NULL,
    annual_budget NUMERIC(12, 2) NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS employees (
    id SERIAL PRIMARY KEY,
    department_id INTEGER NOT NULL REFERENCES departments(id),
    full_name VARCHAR(120) NOT NULL,
    email VARCHAR(160) NOT NULL UNIQUE,
    role_title VARCHAR(100) NOT NULL,
    salary NUMERIC(10, 2) NOT NULL,
    hired_at DATE NOT NULL DEFAULT CURRENT_DATE
);
CREATE INDEX IF NOT EXISTS idx_employees_dept ON employees(department_id);
CREATE INDEX IF NOT EXISTS idx_employees_role ON employees(role_title);

CREATE TABLE IF NOT EXISTS customers (
    id SERIAL PRIMARY KEY,
    full_name VARCHAR(120) NOT NULL,
    email VARCHAR(160) NOT NULL UNIQUE,
    city VARCHAR(80) NOT NULL,
    tier VARCHAR(30) NOT NULL DEFAULT 'standard',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_customers_city ON customers(city);

CREATE TABLE IF NOT EXISTS products (
    id SERIAL PRIMARY KEY,
    sku VARCHAR(40) NOT NULL UNIQUE,
    name VARCHAR(140) NOT NULL,
    category VARCHAR(60) NOT NULL,
    unit_price NUMERIC(10, 2) NOT NULL,
    in_stock BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE INDEX IF NOT EXISTS idx_products_category ON products(category);

CREATE TABLE IF NOT EXISTS orders (
    id SERIAL PRIMARY KEY,
    customer_id INTEGER NOT NULL REFERENCES customers(id),
    status VARCHAR(30) NOT NULL,
    total_amount NUMERIC(12, 2) NOT NULL,
    ordered_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_orders_customer ON orders(customer_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS order_items (
    id SERIAL PRIMARY KEY,
    order_id INTEGER NOT NULL REFERENCES orders(id),
    product_id INTEGER NOT NULL REFERENCES products(id),
    quantity INTEGER NOT NULL,
    line_total NUMERIC(12, 2) NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_order_items_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_order_items_product ON order_items(product_id);

INSERT INTO departments (name, location, annual_budget) VALUES
    ('Data Engineering', 'Bengaluru', 450000.00),
    ('Cloud Infrastructure', 'Pune', 380000.00),
    ('Applied AI', 'Hyderabad', 520000.00),
    ('Product Analytics', 'Delhi NCR', 290000.00)
ON CONFLICT (name) DO NOTHING;

INSERT INTO employees (department_id, full_name, email, role_title, salary, hired_at) VALUES
    (1, 'Aarav Sharma', 'aarav.sharma@example.com', 'Senior Data Engineer', 28000.00, '2023-02-15'),
    (3, 'Meera Nair', 'meera.nair@example.com', 'ML Platform Engineer', 32000.00, '2023-06-01'),
    (2, 'Rohan Kulkarni', 'rohan.kulkarni@example.com', 'Cloud Architect', 31000.00, '2022-11-10'),
    (4, 'Ananya Verma', 'ananya.verma@example.com', 'Lead BI Analyst', 24000.00, '2024-01-20'),
    (3, 'Kabir Iyer', 'kabir.iyer@example.com', 'AI Research Engineer', 34000.00, '2024-04-05')
ON CONFLICT (email) DO NOTHING;

INSERT INTO customers (full_name, email, city, tier) VALUES
    ('Priya Menon', 'priya.menon@example.org', 'Mumbai', 'enterprise'),
    ('Vikram Rao', 'vikram.rao@example.org', 'Bengaluru', 'growth'),
    ('Neha Gupta', 'neha.gupta@example.org', 'Delhi', 'enterprise'),
    ('Siddharth Joshi', 'siddharth.joshi@example.org', 'Pune', 'standard'),
    ('Divya Krishnan', 'divya.krishnan@example.org', 'Chennai', 'growth')
ON CONFLICT (email) DO NOTHING;

INSERT INTO products (sku, name, category, unit_price, in_stock) VALUES
    ('CLD-101', 'Managed Postgres Cluster', 'Database', 199.00, TRUE),
    ('AI-201', 'SQL Query Optimizer Pro', 'AI Tooling', 149.00, TRUE),
    ('SEC-301', 'IAM Audit Shield', 'Security', 99.00, TRUE),
    ('OBS-401', 'Cloud Metrics Suite', 'Observability', 79.00, TRUE)
ON CONFLICT (sku) DO NOTHING;
"""

SEED_ORDERS_IF_EMPTY = """
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM orders LIMIT 1) THEN
        INSERT INTO orders (customer_id, status, total_amount, ordered_at) VALUES
            (1, 'completed', 547.00, NOW() - INTERVAL '12 days'),
            (1, 'completed', 298.00, NOW() - INTERVAL '4 days'),
            (2, 'completed', 199.00, NOW() - INTERVAL '9 days'),
            (3, 'completed', 695.00, NOW() - INTERVAL '2 days'),
            (4, 'processing', 149.00, NOW() - INTERVAL '1 day'),
            (5, 'completed', 278.00, NOW() - INTERVAL '6 days');

        INSERT INTO order_items (order_id, product_id, quantity, line_total) VALUES
            (1, 1, 2, 398.00),
            (1, 2, 1, 149.00),
            (2, 2, 2, 298.00),
            (3, 1, 1, 199.00),
            (4, 1, 2, 398.00),
            (4, 3, 3, 297.00),
            (5, 2, 1, 149.00),
            (6, 1, 1, 199.00),
            (6, 4, 1, 79.00);
    END IF;
END $$;
"""


def main() -> int:
    region = os.environ.get("AWS_REGION", "ap-south-1")
    rds_host = os.environ.get("RDS_HOST", "").strip()
    rds_port = int(os.environ.get("RDS_PORT", "5432"))
    db_name = os.environ.get("RDS_DB_NAME", "aiqavdb").strip()
    secret_arn = os.environ.get("RDS_MASTER_SECRET_ARN", "").strip()
    iam_user = os.environ.get("IAM_DB_USERNAME", "aiqav_readonly").strip()

    if not rds_host or not secret_arn:
        print("RDS_HOST or RDS_MASTER_SECRET_ARN not set; skipping RDS initialization.")
        return 0

    sm = boto3.client("secretsmanager", region_name=region)
    secret_str = sm.get_secret_value(SecretId=secret_arn)["SecretString"]
    creds = json.loads(secret_str)
    master_user = creds["username"]
    master_password = creds["password"]

    conn = None
    for attempt in range(1, 13):
        try:
            conn = psycopg.connect(
                host=rds_host,
                port=rds_port,
                dbname=db_name,
                user=master_user,
                password=master_password,
                sslmode="require",
                connect_timeout=10,
                autocommit=True,
            )
            break
        except Exception as exc:  # noqa: BLE001
            print(f"Waiting for RDS connection (attempt {attempt}/12): {type(exc).__name__}")
            time.sleep(10)

    if conn is None:
        print("ERROR: Could not connect to RDS PostgreSQL.", file=sys.stderr)
        return 1

    with conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (iam_user,))
            if cur.fetchone() is None:
                cur.execute(
                    pgsql.SQL("CREATE ROLE {} WITH LOGIN").format(pgsql.Identifier(iam_user))
                )
            cur.execute(pgsql.SQL("GRANT rds_iam TO {}").format(pgsql.Identifier(iam_user)))
            cur.execute(
                pgsql.SQL("ALTER ROLE {} SET default_transaction_read_only = on").format(
                    pgsql.Identifier(iam_user)
                )
            )
            cur.execute(
                pgsql.SQL("ALTER ROLE {} SET statement_timeout = '10s'").format(
                    pgsql.Identifier(iam_user)
                )
            )

            cur.execute(SEED_SQL)
            cur.execute(SEED_ORDERS_IF_EMPTY)

            cur.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            cur.execute(
                pgsql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                    pgsql.Identifier(db_name), pgsql.Identifier(iam_user)
                )
            )
            cur.execute(
                pgsql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(pgsql.Identifier(iam_user))
            )
            cur.execute(
                pgsql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(
                    pgsql.Identifier(iam_user)
                )
            )
            cur.execute(
                pgsql.SQL(
                    "ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT SELECT ON TABLES TO {}"
                ).format(pgsql.Identifier(iam_user))
            )
            cur.execute("ANALYZE")

    conn.close()

    # Verify IAM DB Authentication token works end-to-end as the read-only role.
    rds = boto3.client("rds", region_name=region)
    iam_token = rds.generate_db_auth_token(
        DBHostname=rds_host,
        Port=rds_port,
        DBUsername=iam_user,
        Region=region,
    )
    with psycopg.connect(
        host=rds_host,
        port=rds_port,
        dbname=db_name,
        user=iam_user,
        password=iam_token,
        sslmode="require",
        connect_timeout=10,
    ) as iam_conn:
        with iam_conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM customers")
            count = cur.fetchone()[0]
            print(f"Verified IAM Read-Only connection as '{iam_user}' (customers={count}).")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
