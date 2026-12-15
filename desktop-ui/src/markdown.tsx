// A small, safe markdown renderer for agent replies and memory notes: headings, lists, quotes,
// fenced code, inline code, bold and links (shown as text, never followed). Everything is built
// as React elements, so no text is ever treated as HTML.
import type { ReactNode } from "react";

function inline(text: string): ReactNode[] {
  const out: ReactNode[] = [];
  const pattern = /(`[^`]+`)|(\*\*[^*]+\*\*)|(\[[^\]]+\]\([^)]+\))/g;
  let last = 0;
  let key = 0;
  for (const match of text.matchAll(pattern)) {
    const at = match.index ?? 0;
    if (at > last) out.push(text.slice(last, at));
    const token = match[0];
    if (token.startsWith("`")) out.push(<code key={key++}>{token.slice(1, -1)}</code>);
    else if (token.startsWith("**")) out.push(<strong key={key++}>{token.slice(2, -2)}</strong>);
    else out.push(<span key={key++} className="link-text">{token.slice(1, token.indexOf("]"))}</span>);
    last = at + token.length;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}

export function Markdown({ text }: { text: string }) {
  const lines = text.replace(/\r\n/g, "\n").split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  let key = 0;
  while (i < lines.length) {
    const line = lines[i] ?? "";
    if (line.trimStart().startsWith("```")) {
      const code: string[] = [];
      i++;
      while (i < lines.length && !(lines[i] ?? "").trimStart().startsWith("```")) code.push(lines[i++] ?? "");
      i++;
      blocks.push(
        <pre key={key++}>
          <code>{code.join("\n")}</code>
        </pre>,
      );
    } else if (/^#{1,4}\s/.test(line)) {
      const level = Math.min(line.indexOf(" "), 4);
      const Tag = (`h${level + 1}` as "h2" | "h3" | "h4" | "h5");
      blocks.push(<Tag key={key++}>{inline(line.replace(/^#+\s/, ""))}</Tag>);
      i++;
    } else if (/^\s*([-*]|\d+\.)\s/.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items: ReactNode[] = [];
      while (i < lines.length && /^\s*([-*]|\d+\.)\s/.test(lines[i] ?? "")) {
        items.push(<li key={items.length}>{inline((lines[i] ?? "").replace(/^\s*([-*]|\d+\.)\s/, ""))}</li>);
        i++;
      }
      blocks.push(ordered ? <ol key={key++}>{items}</ol> : <ul key={key++}>{items}</ul>);
    } else if (line.startsWith(">")) {
      const quote: string[] = [];
      while (i < lines.length && (lines[i] ?? "").startsWith(">")) quote.push((lines[i++] ?? "").replace(/^>\s?/, ""));
      blocks.push(<blockquote key={key++}>{inline(quote.join(" "))}</blockquote>);
    } else if (!line.trim()) {
      i++;
    } else {
      const paragraph: string[] = [];
      while (i < lines.length && (lines[i] ?? "").trim() && !/^(```|#{1,4}\s|>|\s*([-*]|\d+\.)\s)/.test(lines[i] ?? "")) paragraph.push(lines[i++] ?? "");
      blocks.push(<p key={key++}>{inline(paragraph.join("\n"))}</p>);
    }
  }
  return <div className="md">{blocks}</div>;
}
