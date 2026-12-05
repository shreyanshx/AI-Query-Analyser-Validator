---
inclusion: always
---

# Project Architecture Decisions

## Hosting & AWS Network Infrastructure

- Host both the React frontend and FastAPI backend directly on one Amazon EC2 `t3.micro` instance running **Amazon Linux 2023** (no Docker, ECS, Fargate, S3, or CloudFront).
- Deploy inside a dedicated VPC (`10.42.0.0/16`) with 2 Public Subnets (ALB + EC2) and 2 Private Subnets (RDS), locked down via 3-tier Security Groups (`ALB -> EC2 :80 -> RDS :5432`).
- Serve the compiled React SPA from `/var/www/aiqav` via Nginx and reverse-proxy `/api/*` and `/health` to FastAPI on `127.0.0.1:8000` (Gunicorn + Uvicorn under `systemd`).
- Place an internet-facing AWS Application Load Balancer in front of EC2 (with optional Amazon Route 53 Public Hosted Zone alias routing).
- Store application secrets in AWS Secrets Manager and stream logs to Amazon CloudWatch with automatic credential/token redaction.

## Portal & Database Authentication

- Authenticate web users with an **Amazon Cognito User Pool** and a public SPA client (no client secret); validate RS256 JWTs on all `/api/*` endpoints.
- Authenticate backend-to-database connections via **AWS IAM Database Authentication (`rds_iam`)** using the EC2 IAM Role (`rds-db:connect` scoped strictly to the `aiqav_readonly` database user) over TLS (`sslmode=require`), so no static database password is required at runtime.

## Webpage UX, SQL Validation, AI & Read-Only Execution

- **Database List Webpage (`/databases`)**: Auto-discover available RDS instances (`rds:DescribeDBInstances`) and present selectable read-only database cards.
- **AI Query Editor Workspace (`/workspace/:dbId`)**: Automatically introspect schemas, tables, column headers, keys, and indexes on selection and cache them per user (`TTLCache`).
- **Auto-Suggested Optimization & Prompt-to-SQL**: Validate all SQL dialects via SQLGlot, auto-suggest optimized queries as the user types, and support natural-language **Prompt & Query** generation through the configurable fallback chain (`Gemini -> Bedrock -> OpenAI -> Anthropic`) with deterministic re-validation.
- **Read-Only Query Execution**: Enforce read-only safety across three independent layers — SQLGlot AST verification (`SELECT` only, blocking DML/DDL/modifying CTEs), read-only DB transactions with statement timeouts and row caps, and PostgreSQL `aiqav_readonly` role privileges (`default_transaction_read_only = on`).
