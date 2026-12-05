/**
 * TypeScript mirrors of the backend Pydantic API models
 * (backend/app/models/api_models.py and schema_models.py).
 */

export type Dialect = 'postgres' | 'mysql' | 'sqlserver' | 'sqlite' | 'oracle';
export type AuthMode = 'iam' | 'password';

export const DIALECTS: Dialect[] = ['postgres', 'mysql', 'sqlserver', 'sqlite', 'oracle'];

export interface ConnectionConfig {
  dialect: Dialect;
  host: string;
  port: number;
  database: string;
  username: string;
  password?: string | null;
  auth_mode?: AuthMode;
  aws_region?: string | null;
  ssl?: boolean;
}

export interface ConnectionInfo {
  connection_id: string;
  dialect: string;
  host: string;
  port: number;
  database: string;
  username: string;
  auth_mode: string;
  read_only: boolean;
}

export interface DatabaseEntry {
  db_id: string;
  name: string;
  dialect: string;
  host: string;
  port: number;
  database: string;
  username: string;
  auth_mode: string;
  read_only: boolean;
  source: string;
  status: string;
  description: string;
}

export interface TestConnectionResponse {
  connection: ConnectionInfo;
  ok: boolean;
  table_count: number;
}

export interface Column {
  name: string;
  data_type: string;
  nullable: boolean;
  default?: string | null;
  is_primary_key: boolean;
}

export interface Index {
  name: string;
  columns: string[];
  unique: boolean;
}

export interface ForeignKey {
  name?: string | null;
  columns: string[];
  referenced_table: string;
  referenced_columns: string[];
}

export interface Table {
  name: string;
  schema_name?: string | null;
  columns: Column[];
  indexes: Index[];
  foreign_keys: ForeignKey[];
  row_estimate?: number | null;
}

export interface Schema {
  dialect: string;
  database?: string | null;
  tables: Table[];
}

export interface ValidateRequest {
  sql: string;
  dialect: string;
  connection_id?: string | null;
}

export interface ValidationResult {
  syntax_errors: string[];
  schema_errors: string[];
  warnings: string[];
  parsed_statements: number;
  is_valid: boolean;
}

export interface Optimization {
  rule: string;
  severity: string;
  message: string;
  rewritten_sql?: string | null;
}

export interface OptimizeRequest {
  sql: string;
  dialect: string;
  connection_id?: string | null;
  use_ai: boolean;
}

export interface OptimizeResponse {
  original_sql: string;
  rewritten_sql?: string | null;
  optimizations: Optimization[];
  performance_note: string;
  suggested_sql?: string | null;
  explanation?: string | null;
  provider?: string | null;
  is_suggestion_valid?: boolean | null;
  ai_available: boolean;
  ai_message?: string | null;
}

export interface GenerateQueryRequest {
  prompt: string;
  dialect: string;
  connection_id?: string | null;
}

export interface GenerateQueryResponse {
  prompt: string;
  generated_sql: string;
  explanation: string;
  optimizations: Optimization[];
  provider?: string | null;
  is_valid: boolean;
  validation: ValidationResult;
  ai_available: boolean;
  ai_message?: string | null;
}

export interface ExecuteQueryRequest {
  sql: string;
  connection_id: string;
  limit?: number;
}

export interface ExecuteQueryResponse {
  sql: string;
  columns: string[];
  rows: unknown[][];
  row_count: number;
  truncated: boolean;
  execution_time_ms: number;
  read_only_verified: boolean;
}
