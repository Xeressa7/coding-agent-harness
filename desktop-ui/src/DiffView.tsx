import type { ReactNode } from "react";
import type { DiffRow } from "./types";

/** The line's text; the words that changed inside it are marked. */
function Text({ row }: { row: DiffRow }) {
  if (!row.parts) return <>{row.text || " "}</>;
  return (
    <>
      {row.parts.map(([text, changed], index) => (changed ? <mark key={index}>{text}</mark> : text))}
    </>
  );
}

/** A file's changed lines: numbers, a sign and the text, tinted from the theme's own colours. */
export function DiffView({ rows, cut }: { rows: DiffRow[]; cut?: string }) {
  return (
    <div className="diff" role="table">
      {rows.map((row, index) => (
        <div key={index} className={`diff-row ${row.kind}`} role="row">
          <span className="diff-no">{row.kind === "gap" ? "" : row.number}</span>
          <span className="diff-sign">{row.kind === "add" ? "+" : row.kind === "del" ? "−" : ""}</span>
          <span className="diff-text">{row.kind === "gap" ? "⋯" : <Text row={row} />}</span>
        </div>
      ))}
      {cut && <p className="muted small pad">{cut}</p>}
    </div>
  );
}

/** The same rows with both line numbers, a box per changed place; `head` is drawn above a place. */
export function SplitDiff({ rows, cut, head }: { rows: DiffRow[]; cut?: string; head?: (place: number) => ReactNode }) {
  const places: { row: DiffRow; old: string; now: string }[][] = [[]];
  let shift = 0; // how far the new numbering has moved from the old one
  for (const row of rows) {
    if (row.kind === "gap") {
      places.push([]);
      continue;
    }
    if (row.kind === "add") shift++;
    if (row.kind === "del") shift--;
    const old = row.kind === "add" ? "" : String(row.kind === "del" ? row.number : row.number - shift);
    places[places.length - 1]!.push({ row, old, now: row.kind === "del" ? "" : String(row.number) });
  }
  return (
    <>
      {places.map((place, index) => (
        <div key={index} className="hunk">
          {head?.(index)}
          <div className="diff" role="table">
            {place.map(({ row, old, now }, line) => (
              <div key={line} className={`diff-row ${row.kind}`} role="row">
                <span className="diff-no">{old}</span>
                <span className="diff-no">{now}</span>
                <span className="diff-sign">{row.kind === "add" ? "+" : row.kind === "del" ? "−" : ""}</span>
                <span className="diff-text"><Text row={row} /></span>
              </div>
            ))}
          </div>
        </div>
      ))}
      {cut && <p className="muted small">{cut}</p>}
    </>
  );
}
