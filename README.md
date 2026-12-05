# AI Query Analyser & Validator (AIQAV)

AIQAV is an AI-assisted SQL query validation, optimization, and read-only exploration platform hosted on AWS (`EC2 t3.micro` + `ALB` + private `RDS PostgreSQL` with **IAM Role Read-Only Authentication**).

After signing in via **Amazon Cognito**, users land on the **Database List** webpage, select a database, and enter the **AI Query Editor Workspace** — where AI automatically reads the database's schemas, tables, and column headers, auto-suggests optimized queries as SQL is typed, translates natural-language prompts into SQL (**Prompt & Query**), and runs strictly read-only `SELECT` queries.

> ### Multi-Layer Database Protection
> 1. **IAM Role Read-Only Authentication (`rds_iam`)**: The EC2 instance connects to RDS PostgreSQL using short-lived 15-minute AWS IAM auth tokens (`rds-db:connect`) scoped exclusively to the `aiqav_readonly` PostgreSQL role — no static database passwords are stored, logged, or sent to the browser/AI.
> 2. **PostgreSQL Engine Enforcement**: `aiqav_readonly` has `SELECT`-only privileges on tables plus `default_transaction_read_only = on` and `statement_timeout = '10s'`.
> 3. **SQLGlot AST Guard**: Before any `/api/query` call reaches the database, `SqlValidator.ensure_readonly_select` parses the AST and rejects any non-`SELECT` statement, multi-statement batch, `SELECT INTO`, or data-modifying CTE.

## Key Capabilities

- **Webpage Database List (`/databases`)**: Automatically discovers RDS PostgreSQL databases in the region via the EC2 IAM role (`rds:DescribeDBInstances`) alongside any preconfigured or session-connected databases.
- **Automatic Schema & Table-Header Introspection**: Selecting a database opens `/workspace/:dbId`, immediately loading schemas, tables, column headers, types, primary keys, foreign keys, and indexes into the sidebar explorer and AI context.
- **Live Validation + Auto-Suggested Query Optimization**: As you type SQL, AIQAV validates syntax & schema references (`POST /api/validate`) and auto-suggests an optimized rewrite (`POST /api/optimize`) using static SQLGlot rules plus the configurable AI fallback chain (**Gemini -> Amazon Bedrock -> OpenAI -> Anthropic**). Every AI suggestion is deterministically re-validated.
- **Natural-Language Prompt & Query (`POST /api/generate`)**: Ask questions in plain English to generate schema-grounded, index-friendly `SELECT` queries — and optionally run them in one click (**Prompt & Run**).
- **Read-Only Query Execution (`POST /api/query`)**: Execute verified `SELECT` queries inside an explicit read-only transaction with row caps and CSV export.

## AWS Cloud Architecture (`ap-south-1`)

```
User Browser
   |-- Cognito SRP Auth ----------> Amazon Cognito User Pool (Public Client)
   |-- HTTP/HTTPS + Bearer JWT ---> Internet-Facing AWS ALB (Public Subnets A/B)
                                          |
                                      HTTP :80 (ALB SG only)
                                          v
                               EC2 t3.micro (Amazon Linux 2023)
                                 ├─ Nginx :80 (/var/www/aiqav SPA + /api proxy)
                                 └─ FastAPI :8000 (Gunicorn + Uvicorn, systemd)
                                          |
                     ┌────────────────────┴────────────────────┐
                     | IAM Token (rds-db:connect, TLS :5432)   | IAM Role
                     v                                         v
          Private RDS PostgreSQL                     Amazon Bedrock / Secrets Mgr
      (Private Subnets A/B, EC2 SG only)              + CloudWatch Logs
        Role: aiqav_readonly (SELECT only)
```

## Repository Structure

```
backend/                 FastAPI app (IAM DB auth, catalog, validator, optimizer, AI, read-only query)
frontend/                React + TypeScript SPA (DatabaseList, AI Query Workspace, Cognito auth)
deployment/
  cloudformation/        aiqav-infra.yaml (VPC, Subnets, SGs, Cognito, RDS IAM, ALB, EC2, Route 53)
  nginx/aiqav.conf       Nginx SPA + /api + /health reverse proxy
  systemd/               aiqav-backend.service (Gunicorn + Uvicorn worker)
  init_rds_readonly.py   Idempotent RDS read-only IAM role + sample schema initializer
  bootstrap.sh           Idempotent Amazon Linux 2023 / Ubuntu provisioner
```

## One-Command AWS Deployment (CloudFormation)

Deploy the entire stack (VPC, Public/Private Subnets, 3-Tier Security Groups, Cognito User Pool, Private RDS PostgreSQL with IAM Auth, ALB, and Amazon Linux 2023 `t3.micro`) using AWS CLI:

```bash
aws cloudformation deploy \
  --template-file deployment/cloudformation/aiqav-infra.yaml \
  --stack-name aiqav-stack \
  --capabilities CAPABILITY_NAMED_IAM \
  --region ap-south-1 \
  --profile shruti
```

Retrieve the live ALB application URL and Cognito IDs:

```bash
aws cloudformation describe-stacks \
  --stack-name aiqav-stack \
  --region ap-south-1 \
  --profile shruti \
  --query "Stacks[0].Outputs"
```

*(Optional)* Pass `--parameter-overrides DomainName=sql.example.com` to also provision a **Route 53 Public Hosted Zone** and alias `A` record pointing to the ALB.

## Local Development & Testing

```bash
# Backend
cd backend
uv venv --python 3.11
uv pip install -e '.[dev]'
uv run pytest -q

# Frontend
cd ../frontend
npm install
npm run build
```
