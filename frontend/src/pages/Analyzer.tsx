/**
 * AI Query Editor Workspace:
 * - Reads selected DB schemas, tables, and column headers automatically on open
 * - Natural-language "Prompt & Query" bar (Generate SQL or Prompt & Run)
 * - Live syntax/schema validation + Auto-Suggest Optimized Query as you type
 * - Guarded Read-Only SELECT execution via IAM DB role
 */

import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';

import {
  apiErrorMessage,
  executeReadOnlyQuery,
  generateSql,
  getDatabaseSchema,
  listDatabases,
  optimizeSql,
  validateSql,
} from '../api/client';
import {
  DIALECTS,
  type DatabaseEntry,
  type Dialect,
  type ExecuteQueryResponse,
  type OptimizeResponse,
  type Schema,
  type Table,
  type ValidationResult,
} from '../api/types';
import { ComparisonView } from '../components/ComparisonView';
import { QueryResultsTable } from '../components/QueryResultsTable';
import { ResultsPanel } from '../components/ResultsPanel';
import { SqlEditor } from '../components/SqlEditor';

function buildStarterQuery(table: Table | undefined): string {
  if (!table) {
    return 'SELECT 1;';
  }
  const cols = table.columns.slice(0, 5).map((c) => c.name);
  const projection = cols.length > 0 ? cols.join(', ') : '*';
  const qualified =
    table.schema_name && table.schema_name !== 'public'
      ? `${table.schema_name}.${table.name}`
      : table.name;
  return `SELECT ${projection}\nFROM ${qualified}\nLIMIT 25;`;
}

export function Analyzer(): JSX.Element {
  const params = useParams<{ dbId?: string }>();
  const navigate = useNavigate();
  const routeDbId = params.dbId ? decodeURIComponent(params.dbId) : '';

  const [databases, setDatabases] = useState<DatabaseEntry[]>([]);
  const [selectedDbId, setSelectedDbId] = useState<string>(routeDbId);
  const [dialect, setDialect] = useState<Dialect>('postgres');

  const [schema, setSchema] = useState<Schema | null>(null);
  const [schemaLoading, setSchemaLoading] = useState(false);
  const [schemaError, setSchemaError] = useState<string | null>(null);
  const [schemaFilter, setSchemaFilter] = useState('');

  const [sql, setSql] = useState('SELECT 1;');
  const [promptText, setPromptText] = useState('');
  const [generating, setGenerating] = useState(false);
  const [promptInfo, setPromptInfo] = useState<string | null>(null);

  const [validation, setValidation] = useState<ValidationResult | null>(null);
  const [validating, setValidating] = useState(false);

  const [autoOptimize, setAutoOptimize] = useState(true);
  const [useAi, setUseAi] = useState(true);
  const [optimizeResult, setOptimizeResult] = useState<OptimizeResponse | null>(null);
  const [optimizing, setOptimizing] = useState(false);

  const [rowLimit, setRowLimit] = useState<number>(100);
  const [executing, setExecuting] = useState(false);
  const [queryResult, setQueryResult] = useState<ExecuteQueryResponse | null>(null);
  const [error, setError] = useState<string | null>(null);

  const validateSeq = useRef(0);
  const optimizeSeq = useRef(0);
  const autoOptTimer = useRef<ReturnType<typeof setTimeout> | null>(null);

  useEffect(() => {
    setSelectedDbId(routeDbId);
  }, [routeDbId]);

  useEffect(() => {
    void listDatabases(false)
      .then(setDatabases)
      .catch(() => undefined);
  }, []);

  const loadDbSchema = useCallback(
    async (targetDbId: string, forceRefresh = false) => {
      if (!targetDbId) {
        setSchema(null);
        setSchemaError(null);
        return;
      }
      setSchemaLoading(true);
      setSchemaError(null);
      try {
        const loaded = await getDatabaseSchema(targetDbId, forceRefresh);
        setSchema(loaded);
        if (loaded.dialect && DIALECTS.includes(loaded.dialect as Dialect)) {
          setDialect(loaded.dialect as Dialect);
        }
        setSql((prev) =>
          prev.trim() === 'SELECT 1;' ? buildStarterQuery(loaded.tables[0]) : prev,
        );
      } catch (err) {
        setSchema(null);
        setSchemaError(apiErrorMessage(err, 'Could not introspect database schema'));
      } finally {
        setSchemaLoading(false);
      }
    },
    [],
  );

  useEffect(() => {
    void loadDbSchema(selectedDbId, false);
  }, [selectedDbId, loadDbSchema]);

  const runValidate = useCallback(
    async (text: string) => {
      if (!text.trim()) {
        setValidation(null);
        return;
      }
      const seq = ++validateSeq.current;
      setValidating(true);
      try {
        const result = await validateSql({
          sql: text,
          dialect,
          connection_id: selectedDbId || null,
        });
        if (seq === validateSeq.current) {
          setValidation(result);
        }
      } catch {
        // Keep last validation state on transient network errors.
      } finally {
        if (seq === validateSeq.current) {
          setValidating(false);
        }
      }
    },
    [dialect, selectedDbId],
  );

  const runOptimize = useCallback(
    async (text: string, silent = false) => {
      if (!text.trim()) {
        return;
      }
      const seq = ++optimizeSeq.current;
      if (!silent) {
        setError(null);
      }
      setOptimizing(true);
      try {
        const result = await optimizeSql({
          sql: text,
          dialect,
          connection_id: selectedDbId || null,
          use_ai: useAi,
        });
        if (seq === optimizeSeq.current) {
          setOptimizeResult(result);
        }
      } catch (err) {
        if (!silent && seq === optimizeSeq.current) {
          setError(apiErrorMessage(err, 'Optimization failed'));
        }
      } finally {
        if (seq === optimizeSeq.current) {
          setOptimizing(false);
        }
      }
    },
    [dialect, selectedDbId, useAi],
  );

  // Re-validate and auto-optimize when dialect or database changes.
  useEffect(() => {
    void runValidate(sql);
    if (autoOptimize && sql.trim()) {
      void runOptimize(sql, true);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dialect, selectedDbId, schema]);

  useEffect(() => {
    return () => {
      if (autoOptTimer.current) {
        clearTimeout(autoOptTimer.current);
      }
    };
  }, []);

  function handleDebouncedSqlChange(nextSql: string) {
    void runValidate(nextSql);
    if (autoOptTimer.current) {
      clearTimeout(autoOptTimer.current);
    }
    if (autoOptimize && nextSql.trim()) {
      autoOptTimer.current = setTimeout(() => {
        void runOptimize(nextSql, true);
      }, 650);
    }
  }

  async function executeSql(targetSql: string) {
    if (!selectedDbId) {
      setError('Select a database first to run a read-only query.');
      return;
    }
    setError(null);
    setExecuting(true);
    try {
      const res = await executeReadOnlyQuery({
        sql: targetSql,
        connection_id: selectedDbId,
        limit: rowLimit,
      });
      setQueryResult(res);
    } catch (err) {
      setError(apiErrorMessage(err, 'Query execution failed'));
    } finally {
      setExecuting(false);
    }
  }

  async function handlePromptGenerate(runAfterGenerate: boolean, customPrompt?: string) {
    const activePrompt = (customPrompt ?? promptText).trim();
    if (!activePrompt) {
      return;
    }
    setError(null);
    setPromptInfo(null);
    setGenerating(true);
    try {
      const gen = await generateSql({
        prompt: activePrompt,
        dialect,
        connection_id: selectedDbId || null,
      });
      setSql(gen.generated_sql);
      setValidation(gen.validation);
      const sourceLabel = gen.provider ? ` (${gen.provider})` : '';
      setPromptInfo(
        `${gen.explanation || 'Generated SQL from your prompt.'}${sourceLabel}${
          gen.ai_message ? ` — ${gen.ai_message}` : ''
        }`,
      );
      void runOptimize(gen.generated_sql, true);
      if (runAfterGenerate && selectedDbId && gen.is_valid) {
        await executeSql(gen.generated_sql);
      }
    } catch (err) {
      setError(apiErrorMessage(err, 'Prompt-to-SQL generation failed'));
    } finally {
      setGenerating(false);
    }
  }

  function onPromptSubmit(event: FormEvent) {
    event.preventDefault();
    void handlePromptGenerate(false);
  }

  function onSelectDatabaseDropdown(nextId: string) {
    setSelectedDbId(nextId);
    setQueryResult(null);
    if (nextId) {
      navigate(`/workspace/${encodeURIComponent(nextId)}`, { replace: true });
    } else {
      navigate('/workspace', { replace: true });
    }
  }

  function applySuggestedSql(nextSql: string) {
    setSql(nextSql);
    void runValidate(nextSql);
  }

  function previewTable(table: Table) {
    const nextSql = buildStarterQuery(table);
    setSql(nextSql);
    void runValidate(nextSql);
    if (autoOptimize) {
      void runOptimize(nextSql, true);
    }
  }

  const filteredTables = useMemo(() => {
    if (!schema) {
      return [];
    }
    const q = schemaFilter.trim().toLowerCase();
    if (!q) {
      return schema.tables;
    }
    return schema.tables.filter(
      (t) =>
        t.name.toLowerCase().includes(q) ||
        t.columns.some((c) => c.name.toLowerCase().includes(q)),
    );
  }, [schema, schemaFilter]);

  const samplePrompts = useMemo(() => {
    if (!schema || schema.tables.length === 0) {
      return [];
    }
    const first = schema.tables[0];
    const second = schema.tables[1];
    const chips: string[] = [];
    if (first) {
      chips.push(`Show top 10 ${first.name}`);
      chips.push(`Count total ${first.name}`);
    }
    if (first && second) {
      chips.push(`Total ${second.name} per ${first.name}`);
    }
    return chips;
  }, [schema]);

  const currentDb = databases.find((d) => d.db_id === selectedDbId);

  return (
    <div className="page workspace-page">
      <div className="workspace-topbar">
        <div className="workspace-title-group">
          <Link to="/databases" className="back-link">
            ← Databases
          </Link>
          <h1>
            {currentDb ? currentDb.name : selectedDbId || 'AI SQL Workspace'}
          </h1>
          {selectedDbId && (
            <span className="iam-badge">
              {currentDb?.auth_mode === 'iam' ? 'IAM Role · Read-Only' : 'Read-Only'}
            </span>
          )}
        </div>

        <div className="analyzer-toolbar">
          <label>
            Database
            <select
              value={selectedDbId}
              onChange={(e) => onSelectDatabaseDropdown(e.target.value)}
            >
              <option value="">(none — syntax sandbox)</option>
              {databases.map((db) => (
                <option key={db.db_id} value={db.db_id}>
                  {db.name} [{db.auth_mode.toUpperCase()}]
                </option>
              ))}
            </select>
          </label>
          <label>
            Dialect
            <select value={dialect} onChange={(e) => setDialect(e.target.value as Dialect)}>
              {DIALECTS.map((d) => (
                <option key={d} value={d}>
                  {d}
                </option>
              ))}
            </select>
          </label>
          <label>
            Max Rows
            <select value={rowLimit} onChange={(e) => setRowLimit(Number(e.target.value))}>
              <option value={50}>50 rows</option>
              <option value={100}>100 rows</option>
              <option value={200}>200 rows</option>
            </select>
          </label>
        </div>
      </div>

      <div className="workspace-layout">
        {/* Left Sidebar: Introspected Schemas & Table Headers */}
        <aside className="schema-sidebar">
          <div className="sidebar-head">
            <h3>Schemas &amp; Table Headers</h3>
            {selectedDbId && (
              <button
                type="button"
                className="link-button small"
                onClick={() => void loadDbSchema(selectedDbId, true)}
                disabled={schemaLoading}
              >
                {schemaLoading ? 'Reading…' : 'Refresh'}
              </button>
            )}
          </div>

          {!selectedDbId ? (
            <p className="muted small">
              Select a database from the <Link to="/databases">Database List</Link> so AI can read
              its schemas, tables, and column headers.
            </p>
          ) : schemaLoading && !schema ? (
            <p className="muted small">Introspecting database schemas &amp; headers via IAM…</p>
          ) : schemaError ? (
            <p className="form-error">{schemaError}</p>
          ) : schema ? (
            <>
              <input
                type="search"
                className="schema-search"
                placeholder="Filter tables or columns…"
                value={schemaFilter}
                onChange={(e) => setSchemaFilter(e.target.value)}
              />
              <div className="schema-scroll">
                {filteredTables.length === 0 ? (
                  <p className="muted small">No matching tables found.</p>
                ) : (
                  <ul className="schema-tree">
                    {filteredTables.map((tbl) => (
                      <li
                        key={tbl.schema_name ? `${tbl.schema_name}.${tbl.name}` : tbl.name}
                      >
                        <div className="schema-table-row">
                          <strong>
                            {tbl.schema_name && tbl.schema_name !== 'public'
                              ? `${tbl.schema_name}.`
                              : ''}
                            {tbl.name}
                          </strong>
                          <button
                            type="button"
                            className="link-button small"
                            onClick={() => previewTable(tbl)}
                          >
                            Query
                          </button>
                        </div>
                        <ul>
                          {tbl.columns.map((col) => (
                            <li key={col.name}>
                              <span className="col-name">{col.name}</span>{' '}
                              <span className="muted small">{col.data_type}</span>
                              {col.is_primary_key && <span className="badge pk"> PK</span>}
                            </li>
                          ))}
                        </ul>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </>
          ) : null}
        </aside>

        {/* Main Workspace: Prompt-to-SQL + SQL Editor + Auto-Optimization + Read-Only Results */}
        <section className="workspace-main">
          <form onSubmit={onPromptSubmit} className="prompt-bar-card">
            <div className="prompt-bar-header">
              <strong>AI Prompt &amp; Query</strong>
              <span className="muted small">
                Describe what you want in plain English — AI uses your table headers to write an
                optimized read-only query.
              </span>
            </div>
            <div className="prompt-bar-row">
              <input
                type="text"
                value={promptText}
                onChange={(e) => setPromptText(e.target.value)}
                placeholder="e.g., Show top 10 customers by total order amount with order count"
              />
              <button type="submit" disabled={generating || !promptText.trim()}>
                {generating ? 'Generating…' : 'Generate SQL'}
              </button>
              {selectedDbId && (
                <button
                  type="button"
                  className="btn-success"
                  disabled={generating || executing || !promptText.trim()}
                  onClick={() => void handlePromptGenerate(true)}
                >
                  Prompt &amp; Run
                </button>
              )}
            </div>
            {samplePrompts.length > 0 && (
              <div className="prompt-chips">
                {samplePrompts.map((chip) => (
                  <button
                    key={chip}
                    type="button"
                    className="chip-button"
                    onClick={() => {
                      setPromptText(chip);
                      void handlePromptGenerate(false, chip);
                    }}
                  >
                    {chip}
                  </button>
                ))}
              </div>
            )}
            {promptInfo && <p className="prompt-explanation">{promptInfo}</p>}
          </form>

          <div className="editor-actions-bar">
            <div className="editor-toggles">
              <label className="checkbox-label">
                <input
                  type="checkbox"
                  checked={autoOptimize}
                  onChange={(e) => setAutoOptimize(e.target.checked)}
                />
                Auto-suggest optimized query
              </label>
              <label className="checkbox-label">
                <input
                  type="checkbox"
                  checked={useAi}
                  onChange={(e) => setUseAi(e.target.checked)}
                />
                AI Optimization
              </label>
              {optimizing && <span className="inline-spinner">Auto-optimizing…</span>}
            </div>

            <div className="editor-buttons">
              <button
                type="button"
                className="btn-secondary"
                onClick={() => void runOptimize(sql, false)}
                disabled={optimizing || !sql.trim()}
              >
                {optimizing ? 'Optimizing…' : 'Optimize Query'}
              </button>
              <button
                type="button"
                className="btn-success"
                onClick={() => void executeSql(sql)}
                disabled={executing || !selectedDbId || !sql.trim()}
                title={!selectedDbId ? 'Select a database to execute read-only SELECT queries' : ''}
              >
                {executing ? 'Running…' : 'Run Read-Only Query'}
              </button>
            </div>
          </div>

          <div className="analyzer-body">
            <div className="analyzer-editor">
              <SqlEditor
                value={sql}
                onChange={setSql}
                onDebouncedChange={handleDebouncedSqlChange}
              />
            </div>
            <div className="analyzer-results">
              <ResultsPanel result={validation} loading={validating} />
            </div>
          </div>

          {error && <p className="form-error">{error}</p>}

          {queryResult && <QueryResultsTable result={queryResult} />}

          {optimizeResult && (
            <ComparisonView
              result={optimizeResult}
              requestedAi={useAi}
              onApplySuggestion={applySuggestedSql}
              onRunSuggestion={(suggestedSql) => void executeSql(suggestedSql)}
              canRun={Boolean(selectedDbId)}
            />
          )}
        </section>
      </div>
    </div>
  );
}
