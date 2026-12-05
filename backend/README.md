# AI Query Analyser & Validator - Backend

FastAPI backend for the AI Query Analyser & Validator platform.

## Overview

- `app/main.py` - FastAPI app factory (`create_app`) and `app` instance.
- `app/config.py` - `pydantic-settings` configuration + AWS Secrets Manager loader.
- `app/auth/` - Cognito RS256 JWT verification (fail-closed) with injectable JWKS.
- `app/db/` - Abstract `DBAdapter`, PostgreSQL adapter with **AWS IAM DB Auth** (`rds_iam`), and `DatabaseCatalogService` (`rds:DescribeDBInstances`).
- `app/services/` - `SchemaService` (TTL cache + read-only execution), `SqlValidator` (SQLGlot syntax/schema + read-only AST gate), `RuleBasedOptimizer`, and `generator.py` (schema-grounded Prompt-to-SQL synthesizer).
- `app/ai/` - Provider abstraction (`Gemini`, `Bedrock` Converse API via IAM role, `OpenAI`, `Anthropic`) and `AIOrchestrator` fallback chain.
- `app/api/` - Routers: `/health`, `/api/databases`, `/api/connections`, `/api/validate`, `/api/optimize`, `/api/generate`, `/api/query`.
