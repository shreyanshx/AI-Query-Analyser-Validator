/**
 * Webpage Database List: primary landing page after login.
 *
 * Displays all RDS databases auto-discovered via the EC2 IAM Read-Only role
 * alongside any configured or session-connected databases. Selecting a database
 * opens the AI Query Editor workspace, which automatically introspects its
 * schemas, tables, and column headers.
 */

import { useCallback, useEffect, useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router-dom';

import { apiErrorMessage, listDatabases, testConnection } from '../api/client';
import {
  DIALECTS,
  type AuthMode,
  type ConnectionConfig,
  type DatabaseEntry,
  type Dialect,
} from '../api/types';

const DEFAULT_PORTS: Record<Dialect, number> = {
  postgres: 5432,
  mysql: 3306,
  sqlserver: 1433,
  sqlite: 0,
  oracle: 1521,
};

export function DatabaseList(): JSX.Element {
  const navigate = useNavigate();
  const [databases, setDatabases] = useState<DatabaseEntry[]>([]);
  const [loading, setLoading] = useState(true);
  const [listError, setListError] = useState<string | null>(null);

  const [showCustomForm, setShowCustomForm] = useState(false);
  const [dialect, setDialect] = useState<Dialect>('postgres');
  const [authMode, setAuthMode] = useState<AuthMode>('iam');
  const [host, setHost] = useState('');
  const [port, setPort] = useState<number>(DEFAULT_PORTS.postgres);
  const [database, setDatabase] = useState('aiqavdb');
  const [username, setUsername] = useState('aiqav_readonly');
  const [password, setPassword] = useState('');
  const [ssl, setSsl] = useState(true);
  const [connecting, setConnecting] = useState(false);
  const [connectError, setConnectError] = useState<string | null>(null);

  const fetchDatabases = useCallback(async (refresh = false) => {
    setLoading(true);
    setListError(null);
    try {
      const items = await listDatabases(refresh);
      setDatabases(items);
    } catch (err) {
      setListError(apiErrorMessage(err, 'Could not load databases'));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void fetchDatabases(false);
  }, [fetchDatabases]);

  function openDatabase(dbId: string) {
    navigate(`/workspace/${encodeURIComponent(dbId)}`);
  }

  function onDialectChange(next: Dialect) {
    setDialect(next);
    setPort(DEFAULT_PORTS[next]);
  }

  async function onCustomConnect(event: FormEvent) {
    event.preventDefault();
    setConnectError(null);
    setConnecting(true);

    const cfg: ConnectionConfig = {
      dialect,
      host: host.trim(),
      port: Number(port),
      database: database.trim(),
      username: username.trim(),
      auth_mode: authMode,
      password: authMode === 'password' ? password : null,
      ssl: authMode === 'iam' ? true : ssl,
    };

    try {
      const resp = await testConnection(cfg);
      setPassword('');
      setShowCustomForm(false);
      await fetchDatabases(true);
      openDatabase(resp.connection.connection_id);
    } catch (err) {
      setConnectError(apiErrorMessage(err, 'Database connection check failed'));
    } finally {
      setConnecting(false);
    }
  }

  return (
    <div className="page db-list-page">
      <div className="page-header">
        <div>
          <h1>Select a Database</h1>
          <p className="muted">
            Choose a database below to launch the AI Query Editor. All connections enforce{' '}
            <strong>IAM Role Read-Only</strong> protection so data and schemas can never be
            modified.
          </p>
        </div>
        <div className="header-actions">
          <button
            type="button"
            className="btn-secondary"
            onClick={() => void fetchDatabases(true)}
            disabled={loading}
          >
            {loading ? 'Refreshing…' : 'Refresh List'}
          </button>
          <button
            type="button"
            className="btn-secondary"
            onClick={() => setShowCustomForm((prev) => !prev)}
          >
            {showCustomForm ? 'Close Custom DB Form' : '+ Connect Custom DB'}
          </button>
          <button type="button" onClick={() => navigate('/workspace')}>
            SQL Sandbox (No DB)
          </button>
        </div>
      </div>

      {showCustomForm && (
        <form onSubmit={onCustomConnect} className="custom-db-panel">
          <h3>Connect Additional Read-Only Database</h3>
          <div className="form-grid">
            <label>
              Dialect
              <select value={dialect} onChange={(e) => onDialectChange(e.target.value as Dialect)}>
                {DIALECTS.map((d) => (
                  <option key={d} value={d}>
                    {d}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Authentication Mode
              <select
                value={authMode}
                onChange={(e) => setAuthMode(e.target.value as AuthMode)}
              >
                <option value="iam">AWS IAM Role Token (No Password)</option>
                <option value="password">Database Username &amp; Password</option>
              </select>
            </label>
            <label>
              Host / RDS Endpoint
              <input
                value={host}
                onChange={(e) => setHost(e.target.value)}
                placeholder="aiqav-postgres.xxxx.ap-south-1.rds.amazonaws.com"
                required
              />
            </label>
            <label>
              Port
              <input
                type="number"
                value={port}
                onChange={(e) => setPort(Number(e.target.value))}
                required
              />
            </label>
            <label>
              Database Name
              <input
                value={database}
                onChange={(e) => setDatabase(e.target.value)}
                required
              />
            </label>
            <label>
              Read-Only DB Role / User
              <input
                value={username}
                autoComplete="off"
                onChange={(e) => setUsername(e.target.value)}
                required
              />
            </label>
            {authMode === 'password' && (
              <label>
                Password
                <input
                  type="password"
                  value={password}
                  autoComplete="new-password"
                  onChange={(e) => setPassword(e.target.value)}
                  required
                />
              </label>
            )}
          </div>
          {dialect !== 'postgres' && (
            <p className="field-note" role="note">
              Live database introspection and read-only execution currently support PostgreSQL.
              Other dialects support static syntax analysis in the SQL Sandbox.
            </p>
          )}
          {authMode === 'password' && (
            <label className="checkbox-label">
              <input
                type="checkbox"
                checked={ssl}
                onChange={(e) => setSsl(e.target.checked)}
              />
              Require SSL / TLS connection
            </label>
          )}
          {connectError && <p className="form-error">{connectError}</p>}
          <div className="form-actions">
            <button type="submit" disabled={connecting}>
              {connecting ? 'Connecting & Reading Schema…' : 'Connect & Open Query Editor'}
            </button>
            <span className="muted small">
              IAM tokens are minted server-side via the EC2 role; passwords are never stored in the
              browser.
            </span>
          </div>
        </form>
      )}

      {listError && <p className="form-error">{listError}</p>}

      {loading && databases.length === 0 ? (
        <div className="empty-card">Discovering available databases via AWS IAM…</div>
      ) : databases.length === 0 ? (
        <div className="empty-card">
          <h3>No Databases Discovered Yet</h3>
          <p className="muted">
            Provision an RDS PostgreSQL instance with IAM Database Authentication in this region or
            click <strong>+ Connect Custom DB</strong> above.
          </p>
        </div>
      ) : (
        <div className="db-cards-grid">
          {databases.map((db) => {
            const isReady = db.status === 'available';
            return (
              <div key={db.db_id} className="db-card">
                <div className="db-card-top">
                  <span className="engine-badge">{db.dialect.toUpperCase()}</span>
                  <span className={`status-pill ${isReady ? 'ready' : 'pending'}`}>
                    {db.status}
                  </span>
                </div>
                <h2 className="db-card-title">{db.name}</h2>
                <p className="db-card-desc">{db.description}</p>
                <div className="db-card-details">
                  <div>
                    <span className="detail-label">Endpoint:</span> {db.host}:{db.port}
                  </div>
                  <div>
                    <span className="detail-label">Database:</span> {db.database}
                  </div>
                  <div>
                    <span className="detail-label">Access:</span>{' '}
                    <strong>
                      {db.auth_mode === 'iam' ? 'IAM Role' : 'Session'} ({db.username} · Read-Only)
                    </strong>
                  </div>
                </div>
                <button
                  type="button"
                  className="db-open-btn"
                  onClick={() => openDatabase(db.db_id)}
                >
                  Open AI Query Editor →
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
