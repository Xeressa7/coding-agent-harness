// Small building blocks shared by every view: icons, buttons, badges, cards, chips, an empty
// state and the hook that reads one resource from the sidecar.
import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { get } from "./api";
import { ALIASES, SYMBOLS, TURNS, type SymbolName } from "./icons";

export type IconName = keyof typeof ALIASES | SymbolName;

export function Icon({ name, size = 16 }: { name: IconName; size?: number }) {
  const symbol: SymbolName = name in ALIASES ? ALIASES[name as keyof typeof ALIASES] : (name as SymbolName);
  const turn = TURNS[name as keyof typeof ALIASES];
  return (
    <svg
      className="i"
      width={size}
      height={size}
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.5"
      strokeLinecap="square"
      strokeLinejoin="miter"
      style={turn ? { transform: `rotate(${turn}deg)` } : undefined}
      aria-hidden="true"
      dangerouslySetInnerHTML={{ __html: SYMBOLS[symbol] }}
    />
  );
}

/** The logo: a base line (the vehicle body) and a filled wedge lifted from its left hinge (the open hood). */
export function Mark({ size = 22 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden="true">
      <path d="M3 18.5h18" stroke="var(--text)" strokeWidth="2" strokeLinecap="square" fill="none" />
      <path d="M4 15 20 6.5V15z" fill="var(--harness)" />
    </svg>
  );
}

export function Button(props: {
  children?: ReactNode;
  kind?: "primary" | "ghost" | "danger" | "link";
  icon?: IconName;
  title?: string;
  disabled?: boolean;
  onClick?: () => void;
  type?: "button" | "submit";
}) {
  const { kind, icon, children, ...rest } = props;
  return (
    <button type={props.type ?? "button"} className={`btn ${kind ?? ""}`} {...rest} aria-label={props.title}>
      {icon && <Icon name={icon} size={16} />}
      {children}
    </button>
  );
}

export function IconButton(props: { icon: IconName; title: string; onClick: () => void; active?: boolean; disabled?: boolean }) {
  return (
    <button type="button" className={`icon-btn ${props.active ? "on" : ""}`} title={props.title} aria-label={props.title} onClick={props.onClick} disabled={props.disabled}>
      <Icon name={props.icon} size={17} />
    </button>
  );
}

export function Badge({ tone, children }: { tone?: "ok" | "warn" | "active" | "err" | ""; children: ReactNode }) {
  return <span className={`badge ${tone ?? ""}`}>{children}</span>;
}

export function Card({ title, children, className }: { title?: string; children: ReactNode; className?: string }) {
  return (
    <section className={`card ${className ?? ""}`}>
      {title && <h3 className="card-title">{title}</h3>}
      {children}
    </section>
  );
}

export function Page({ title, note, actions, children }: { title: string; note?: string; actions?: ReactNode; children: ReactNode }) {
  return (
    <div className="page">
      <header className="page-head">
        <div>
          <h1>{title}</h1>
          {note && <p className="muted">{note}</p>}
        </div>
        {actions && <div className="row">{actions}</div>}
      </header>
      <div className="page-body">{children}</div>
    </div>
  );
}

export function Empty(props: { title: string; text?: string; action?: { label: string; onClick: () => void }; icon?: IconName }) {
  return (
    <div className="empty">
      {props.icon && (
        <div className="empty-icon">
          <Icon name={props.icon} size={22} />
        </div>
      )}
      <strong>{props.title}</strong>
      {props.text && <p className="muted">{props.text}</p>}
      {props.action && (
        <Button kind="primary" onClick={props.action.onClick}>
          {props.action.label}
        </Button>
      )}
    </div>
  );
}

export function Chips<V extends string>(props: { value: V; options: { value: V; label: string }[]; onPick: (value: V) => void }) {
  return (
    <div className="chips" role="tablist">
      {props.options.map((option) => (
        <button key={option.value} type="button" role="tab" aria-selected={option.value === props.value} className={`chip ${option.value === props.value ? "on" : ""}`} onClick={() => props.onPick(option.value)}>
          {option.label}
        </button>
      ))}
    </div>
  );
}

export function Stat({ value, label }: { value: number | string; label: string }) {
  return (
    <div className="stat">
      <strong>{value}</strong>
      <span className="muted">{label}</span>
    </div>
  );
}

/** One resource from the sidecar. It is read again when `tick` changes (a push said so). */
export function useResource<T>(path: string | null, params: Record<string, string | undefined> = {}, tick = 0) {
  // The answer is kept with the key it belongs to: after a key change the old data is never
  // handed out under the new selection, not even for one render.
  const [stored, setStored] = useState<{ key: string; value: T | null; failed: boolean } | null>(null);
  const key = JSON.stringify([path, params]);
  // Only the newest request may write: a late answer for an old key or an older tick is dropped.
  const generation = useRef(0);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const load = useCallback(() => {
    const current = ++generation.current;
    if (!path) return Promise.resolve();
    return get<T>(path, params)
      .then((value) => {
        if (generation.current !== current) return;
        setStored({ key, value, failed: false });
      })
      .catch(() => {
        if (generation.current !== current) return;
        setStored((old) => ({
          key,
          value: old?.key === key ? old.value : null,
          failed: true,
        }));
      });
  }, [key]);
  useEffect(() => {
    load();
    return () => {
      generation.current += 1;
    };
  }, [load, tick]);
  const mine = stored && stored.key === key ? stored : null;
  return { data: mine?.value ?? null, failed: mine?.failed ?? false, reload: load };
}

export function useDebounced<V>(value: V, ms = 200): V {
  const [shown, setShown] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setShown(value), ms);
    return () => window.clearTimeout(timer);
  }, [value, ms]);
  return shown;
}
