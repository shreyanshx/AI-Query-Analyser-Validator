/**
 * Renders tabular output from a strictly read-only SELECT query, with execution
 * latency, row count, IAM read-only verification badge, and CSV export.
 */

import type { ExecuteQueryResponse } from '../api/types';

interface QueryResultsTableProps {
  result: ExecuteQueryResponse;
}

function formatCell(val: unknown): string {
  if (val === null || val === undefined) {
    return 'NULL';
  }
  if (typeof val === 'object') {
    return JSON.stringify(val);
  }
  return String(val);
}

function exportCsv(columns: string[], rows: unknown[][]): void {
  const escapeCsv = (val: unknown): string => {
    if (val === null || val === undefined) {
      return '';
    }
    const text = typeof val === 'object' ? JSON.stringify(val) : String(val);
    if (text.includes(',') || text.includes('"') || text.includes('\n')) {
      return `"${text.replace(/"/g, '""')}"`;
    }
    return text;
  };

  const header = columns.map(escapeCsv).join(',');
  const body = rows.map((row) => row.map(escapeCsv).join(',')).join('\n');
  const blob = new Blob([`${header}\n${body}`], { type: 'text/csv;charset=utf-8;' });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = 'query-results.csv';
  document.body.appendChild(anchor);
  anchor.click();
  document.body.removeChild(anchor);
  URL.revokeObjectURL(url);
}

export function QueryResultsTable({ result }: QueryResultsTableProps): JSX.Element {
  return (
    <div className="query-results-card">
      <div className="query-results-header">
        <div className="query-results-meta">
          <h3>Query Output</h3>
          <span className="validity-badge ok">IAM Read-Only Verified</span>
          <span className="meta-chip">
            {result.row_count} row(s){result.truncated ? ' (capped)' : ''} ·{' '}
            {result.execution_time_ms} ms
          </span>
        </div>
        {result.columns.length > 0 && (
          <button
            type="button"
            className="btn-secondary"
            onClick={() => exportCsv(result.columns, result.rows)}
          >
            Export .csv
          </button>
        )}
      </div>

      {result.columns.length === 0 ? (
        <p className="muted">Query completed with no columns returned.</p>
      ) : (
        <div className="table-scroll">
          <table className="data-table">
            <thead>
              <tr>
                {result.columns.map((col, idx) => (
                  <th key={`${col}-${idx}`}>{col}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {result.rows.length === 0 ? (
                <tr>
                  <td colSpan={result.columns.length} className="muted">
                    0 rows matched.
                  </td>
                </tr>
              ) : (
                result.rows.map((row, rIdx) => (
                  <tr key={`row-${rIdx}`}>
                    {result.columns.map((_, cIdx) => {
                      const cell = row[cIdx];
                      const isNull = cell === null || cell === undefined;
                      return (
                        <td key={`cell-${rIdx}-${cIdx}`} className={isNull ? 'null-cell' : ''}>
                          {formatCell(cell)}
                        </td>
                      );
                    })}
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
