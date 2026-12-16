import type { DiffRow } from "./types";

/** A file's changed lines: numbers, a sign and the text, tinted from the theme's own colours. */
export function DiffView({ rows, cut }: { rows: DiffRow[]; cut?: string }) {
  return (
    <div className="diff" role="table">
      {rows.map((row, index) => (
        <div key={index} className={`diff-row ${row.kind}`} role="row">
          <span className="diff-no">{row.kind === "gap" || row.kind === "note" ? "" : row.number}</span>
          <span className="diff-sign">{row.kind === "add" ? "+" : row.kind === "del" ? "−" : ""}</span>
          <span className="diff-text">{row.kind === "gap" ? "⋯" : row.text || " "}</span>
        </div>
      ))}
      {cut && <p className="muted small pad">{cut}</p>}
    </div>
  );
}
