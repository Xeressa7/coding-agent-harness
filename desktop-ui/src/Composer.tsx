import { useEffect, useRef, useState, type ReactNode } from "react";
import { T } from "./texts";
import { Icon } from "./ui";

/** The message box: Enter sends, Shift+Enter adds a line. `seed` puts a suggestion into it. */
export function Composer(props: {
  onSend: (text: string) => void;
  placeholder: string;
  disabled?: boolean;
  hint?: string;
  rows?: number;
  seed?: { text: string; n: number };
  stop?: { onStop: () => void } | null;
  autoFocus?: boolean;
  /** Controls that sit at the left of the bar (the model in use); without them the bar shows the hint. */
  chips?: ReactNode;
}) {
  const [text, setText] = useState("");
  const box = useRef<HTMLTextAreaElement | null>(null);

  useEffect(() => {
    if (props.seed) {
      setText(props.seed.text);
      box.current?.focus();
    }
  }, [props.seed]);

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 220)}px`;
  }, [text]);

  const send = () => {
    const value = text.trim();
    if (!value || props.disabled) return;
    props.onSend(value);
    setText("");
  };

  return (
    <div className="composer">
      <textarea
        ref={box}
        autoFocus={props.autoFocus}
        rows={props.rows ?? 1}
        value={text}
        disabled={props.disabled}
        placeholder={props.disabled && props.hint ? props.hint : props.placeholder}
        aria-label={props.placeholder}
        onChange={(e) => setText(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            send();
          }
        }}
      />
      <div className="composer-bar">
        {props.chips ?? <span className="muted small">{props.disabled ? "" : T("DESKTOP_COMPOSER_HINT")}</span>}
        <span className="grow" />
        {props.stop ? (
          <button type="button" className="stop" onClick={props.stop.onStop}>
            <i aria-hidden="true" />
            {T("NATIVE_STOP")}
          </button>
        ) : (
          <button type="button" className="btn primary" onClick={send} disabled={props.disabled || !text.trim()}>
            {T("NATIVE_SEND")}
            <Icon name="send" size={15} />
          </button>
        )}
      </div>
    </div>
  );
}
