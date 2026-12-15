// Small building blocks shared by every view: icons, buttons, badges, cards, chips, an empty
// state and the hook that reads one resource from the sidecar.
import { useCallback, useEffect, useState, type ReactNode } from "react";
import { get } from "./api";

const PATHS = {
  home: "M3 11l9-8 9 8M5 10v10h5v-6h4v6h5V10",
  folder: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z",
  tasks: "M9 6h11M9 12h11M9 18h11M4 6l1 1 2-2M4 12l1 1 2-2M4 18l1 1 2-2",
  terminal: "M4 5h16a1 1 0 0 1 1 1v12a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V6a1 1 0 0 1 1-1zM7 10l3 2-3 2M12 15h5",
  file: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5",
  changes: "M7 4v10M7 4 4 7M7 4l3 3M17 20V10M17 20l-3-3M17 20l3-3",
  work: "M4 6h16v10H9l-5 4z",
  memory: "M5 4h11a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM5 17a3 3 0 0 1 3-3h11",
  sliders: "M4 7h10M18 7h2M4 17h2M10 17h10M14 4v6M6 14v6",
  settings:
    "M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 13a7.5 7.5 0 0 0 0-2l2-1.5-2-3.5-2.3.9a7.5 7.5 0 0 0-1.7-1L15 3h-4l-.4 2.9a7.5 7.5 0 0 0-1.7 1l-2.3-.9-2 3.5 2 1.5a7.5 7.5 0 0 0 0 2l-2 1.5 2 3.5 2.3-.9a7.5 7.5 0 0 0 1.7 1L11 21h4l.4-2.9a7.5 7.5 0 0 0 1.7-1l2.3.9 2-3.5z",
  plus: "M12 5v14M5 12h14",
  search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM21 21l-4.3-4.3",
  close: "M6 6l12 12M18 6 6 18",
  send: "M5 12h14M13 6l6 6-6 6",
  stop: "M7 7h10v10H7z",
  left: "M15 6l-6 6 6 6",
  right: "M9 6l6 6-6 6",
  down: "M6 9l6 6 6-6",
  branch: "M6 3v12M18 9a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM6 21a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM18 9a9 9 0 0 1-9 9",
  pin: "M12 17v5M9 3h6l-1 6 3 3H7l3-3z",
  panel: "M4 5h16v14H4zM15 5v14",
  check: "M5 12l5 5 9-10",
  spark: "M12 3l2 6 6 2-6 2-2 6-2-6-6-2 6-2z",
  refresh: "M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7",
  up: "M6 15l6-6 6 6",
  history: "M12 8v4l3 2M3 12a9 9 0 1 0 3-6.7M3 4v5h5",
} as const;

export type IconName = keyof typeof PATHS;

export function Icon({ name, size = 18 }: { name: IconName; size?: number }) {
  return (
    <svg className="icon" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      <path d={PATHS[name]} />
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
  const [data, setData] = useState<T | null>(null);
  const [failed, setFailed] = useState(false);
  const key = JSON.stringify([path, params]);
  // eslint-disable-next-line react-hooks/exhaustive-deps
  const load = useCallback(() => {
    if (!path) return;
    get<T>(path, params)
      .then((value) => {
        setData(value);
        setFailed(false);
      })
      .catch(() => setFailed(true));
  }, [key]);
  useEffect(() => {
    setData(null);
  }, [key]);
  useEffect(() => {
    load();
  }, [load, tick]);
  return { data, failed, reload: load };
}

export function useDebounced<V>(value: V, ms = 200): V {
  const [shown, setShown] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setShown(value), ms);
    return () => window.clearTimeout(timer);
  }, [value, ms]);
  return shown;
}
