/**
 * Authenticated axios client.
 *
 * - Request interceptor attaches the current Cognito ACCESS token, refreshing
 *   via `getSession()` when the cached token is near expiry.
 * - Response interceptor redirects to /login on 401.
 */

import axios, { AxiosError, type InternalAxiosRequestConfig } from 'axios';

import { getSession, type SessionTokens } from '../auth/cognito';
import { isTokenNearExpiry } from '../auth/tokenUtils';
import { config } from '../config';
import type {
  ConnectionConfig,
  ConnectionInfo,
  DatabaseEntry,
  ExecuteQueryRequest,
  ExecuteQueryResponse,
  GenerateQueryRequest,
  GenerateQueryResponse,
  OptimizeRequest,
  OptimizeResponse,
  Schema,
  TestConnectionResponse,
  ValidateRequest,
  ValidationResult,
} from './types';

export const api = axios.create({
  baseURL: config.apiBaseUrl || '',
  headers: { 'Content-Type': 'application/json' },
});

let cachedTokens: SessionTokens | null = null;

async function currentAccessToken(): Promise<string | null> {
  if (cachedTokens && !isTokenNearExpiry(cachedTokens.accessTokenExpiry)) {
    return cachedTokens.accessToken;
  }
  try {
    cachedTokens = await getSession();
    return cachedTokens.accessToken;
  } catch {
    cachedTokens = null;
    return null;
  }
}

/** Clear the in-memory token cache (used on logout). */
export function clearTokenCache(): void {
  cachedTokens = null;
}

/** Extract a human-readable error message from an Axios/FastAPI error. */
export function apiErrorMessage(err: unknown, fallback = 'Request failed'): string {
  if (axios.isAxiosError(err)) {
    const data = err.response?.data as { detail?: unknown } | undefined;
    if (data && typeof data.detail === 'string' && data.detail.length > 0) {
      return data.detail;
    }
    if (typeof err.message === 'string' && err.message.length > 0) {
      return err.message;
    }
  }
  if (err && typeof err === 'object' && 'message' in err) {
    const msg = (err as { message?: unknown }).message;
    if (typeof msg === 'string' && msg.length > 0) {
      return msg;
    }
  }
  return fallback;
}

api.interceptors.request.use(async (request: InternalAxiosRequestConfig) => {
  const token = await currentAccessToken();
  if (token) {
    request.headers.set('Authorization', `Bearer ${token}`);
  }
  return request;
});

api.interceptors.response.use(
  (response) => response,
  (error: AxiosError) => {
    if (error.response?.status === 401) {
      cachedTokens = null;
      if (typeof window !== 'undefined' && window.location.pathname !== '/login') {
        window.location.assign('/login');
      }
    }
    return Promise.reject(error);
  },
);

// --- Typed API functions matching the backend contract ---------------------

export async function listDatabases(refresh = false): Promise<DatabaseEntry[]> {
  const { data } = await api.get<DatabaseEntry[]>('/api/databases', {
    params: refresh ? { refresh: true } : undefined,
  });
  return data;
}

export async function getDatabaseSchema(dbId: string, refresh = false): Promise<Schema> {
  const { data } = await api.get<Schema>(`/api/databases/${encodeURIComponent(dbId)}/schema`, {
    params: refresh ? { refresh: true } : undefined,
  });
  return data;
}

export async function testConnection(cfg: ConnectionConfig): Promise<TestConnectionResponse> {
  const { data } = await api.post<TestConnectionResponse>('/api/connections/test', cfg);
  return data;
}

export async function listConnections(): Promise<ConnectionInfo[]> {
  const { data } = await api.get<ConnectionInfo[]>('/api/connections');
  return data;
}

export async function getConnectionSchema(connectionId: string): Promise<Schema> {
  const { data } = await api.get<Schema>(
    `/api/connections/${encodeURIComponent(connectionId)}/schema`,
  );
  return data;
}

export async function validateSql(req: ValidateRequest): Promise<ValidationResult> {
  const { data } = await api.post<ValidationResult>('/api/validate', req);
  return data;
}

export async function optimizeSql(req: OptimizeRequest): Promise<OptimizeResponse> {
  const { data } = await api.post<OptimizeResponse>('/api/optimize', req);
  return data;
}

export async function generateSql(req: GenerateQueryRequest): Promise<GenerateQueryResponse> {
  const { data } = await api.post<GenerateQueryResponse>('/api/generate', req);
  return data;
}

export async function executeReadOnlyQuery(
  req: ExecuteQueryRequest,
): Promise<ExecuteQueryResponse> {
  const { data } = await api.post<ExecuteQueryResponse>('/api/query', req);
  return data;
}
