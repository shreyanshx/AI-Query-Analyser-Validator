/**
 * Shows original vs AI/rule-suggested optimized SQL side by side with Apply,
 * Copy, Export .sql, provider chip, validity badge, and optimization findings.
 */

import { useState } from 'react';

import type { OptimizeResponse } from '../api/types';
import { downloadSql } from './exportSql';

interface ComparisonViewProps {
  result: OptimizeResponse;
  requestedAi?: boolean;
  onApplySuggestion?: (sql: string) => void;
  onRunSuggestion?: (sql: string) => void;
  canRun?: boolean;
}

function CopyExport({
  sql,
  label,
  onApply,
  onRun,
  canRun,
}: {
  sql: string;
  label: string;
  onApply?: (sql: string) => void;
  onRun?: (sql: string) => void;
  canRun?: boolean;
}): JSX.Element {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(sql);
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="copy-export">
      {onApply && sql && (
        <button type="button" className="btn-secondary" onClick={() => onApply(sql)}>
          Apply to Editor
        </button>
      )}
      {onRun && canRun && sql && (
        <button type="button" className="btn-success" onClick={() => onRun(sql)}>
          Run Optimized
        </button>
      )}
      <button type="button" onClick={copy} disabled={!sql}>
        {copied ? 'Copied!' : 'Copy'}
      </button>
      <button type="button" onClick={() => downloadSql(sql, label)} disabled={!sql}>
        Export .sql
      </button>
    </div>
  );
}

export function ComparisonView({
  result,
  requestedAi = true,
  onApplySuggestion,
  onRunSuggestion,
  canRun = false,
}: ComparisonViewProps): JSX.Element {
  const suggested = result.suggested_sql ?? result.rewritten_sql ?? '';
  const hasSuggestion = suggested.trim().length > 0;

  return (
    <div className="comparison-view">
      <h3>Auto-Suggested Optimization</h3>

      {requestedAi && !result.ai_available && result.ai_message && (
        <div className="ai-unavailable">{result.ai_message}</div>
      )}

      <div className="comparison-columns">
        <div className="comparison-col">
          <div className="comparison-col-head">
            <h4>Current Query</h4>
            <CopyExport sql={result.original_sql} label="original-query" />
          </div>
          <pre className="sql-block">{result.original_sql}</pre>
        </div>
        <div className="comparison-col">
          <div className="comparison-col-head">
            <h4>Suggested Optimized Query</h4>
            <CopyExport
              sql={suggested}
              label="suggested-query"
              onApply={onApplySuggestion}
              onRun={onRunSuggestion}
              canRun={canRun}
            />
          </div>
          {hasSuggestion ? (
            <pre className="sql-block">{suggested}</pre>
          ) : (
            <p className="muted">Query is already concise — no structural rewrite required.</p>
          )}
        </div>
      </div>

      <div className="suggestion-meta">
        {result.provider && <span className="meta-chip">Provider: {result.provider}</span>}
        {result.is_suggestion_valid !== null && result.is_suggestion_valid !== undefined && (
          <span className={`validity-badge ${result.is_suggestion_valid ? 'ok' : 'bad'}`}>
            Suggestion {result.is_suggestion_valid ? 'validated' : 'not validated'}
          </span>
        )}
      </div>

      {result.explanation && (
        <div className="explanation">
          <h4>AI Explanation</h4>
          <p>{result.explanation}</p>
        </div>
      )}

      {result.optimizations.length > 0 && (
        <div className="optimizations">
          <h4>Optimization Findings ({result.optimizations.length})</h4>
          <ul>
            {result.optimizations.map((opt, idx) => (
              <li key={`${opt.rule}-${idx}`} className={`opt-${opt.severity}`}>
                <span className="opt-rule">{opt.rule}</span>
                <span className="opt-severity">{opt.severity}</span>
                <span className="opt-message">{opt.message}</span>
                {opt.rewritten_sql && <pre className="sql-block">{opt.rewritten_sql}</pre>}
              </li>
            ))}
          </ul>
        </div>
      )}

      <p className="perf-disclaimer">{result.performance_note}</p>
    </div>
  );
}
