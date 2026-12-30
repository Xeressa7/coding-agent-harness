import { useEffect, useRef, useState, type ReactNode } from "react";
import { T } from "./texts";
import { Icon } from "./ui";

/** The message box: Enter sends, Shift+Enter adds a line. `seed` puts a suggestion into it. */
export function Composer(props: {
  onSend: (text: string) => Promise<boolean> | boolean;
  placeholder: string;
  disabled?: boolean;
  errorText?: string;
  rows?: number;
  /** `before`: put it in front of what is already written instead of replacing it. */
  seed?: { text: string; n: number; before?: boolean };
  stop?: { onStop: () => void } | null;
  autoFocus?: boolean;
  /** Another word on the send button (the start page starts a task). */
  sendLabel?: string;
  /** Controls that sit at the left of the bar (the model in use); without them the bar shows the hint. */
  chips?: ReactNode;
}) {
  const [text, setText] = useState("");
  const [sending, setSending] = useState(false);
  const [failed, setFailed] = useState(false);
  const box = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    if (props.seed) {
      const { text: put, before } = props.seed;
      setText((now) => (before && now.trim() ? `${put}\n${now}` : put));
      setFailed(false);
      box.current?.focus();
    }
  }, [props.seed]);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`;
  }, [text]);

  const send = async () => {
    const value = text.trim();
    if (!value || props.disabled || sending) return;
    setSending(true);
    setFailed(false);
    let ok = false;
    try {
      ok = await props.onSend(value);
    } catch {
      ok = false;
    }
    setSending(false);
    if (ok) setText((current) => (current.trim() === value ? "" : current));
    else setFailed(true);
  };

  return (
    <div className="composer">
      <textarea
        ref={box}
        autoFocus={props.autoFocus}
        rows={props.rows ?? 1}
        value={text}
        disabled={props.disabled || sending}
        placeholder={props.placeholder}
        aria-label={props.placeholder}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            void send();
          }
        }}
      />
      {failed && <p className="note err" role="alert">{props.errorText ?? T("DESKTOP_LINK_LOST")}</p>}
      <div className="composer-bar">
        {props.chips ?? <span className="muted small">{props.disabled ? "" : T("DESKTOP_COMPOSER_HINT")}</span>}
        <span className="grow" />
        {props.stop && (
          <button type="button" className="stop" onClick={props.stop.onStop}>
            <i aria-hidden="true" />
            {T("NATIVE_STOP")}
          </button>
        )}
        {(!props.stop || text.trim()) && (
          <button type="button" className="btn primary" onClick={() => void send()} disabled={props.disabled || sending || !text.trim()}>
            {props.sendLabel ?? T("NATIVE_SEND")}
            {!props.sendLabel && <Icon name="send" size={15} />}
          </button>
        )}
      </div>
    </div>
  );
}
