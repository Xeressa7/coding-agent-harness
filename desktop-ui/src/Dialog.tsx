import { useCallback, useRef, useState, type ReactNode } from "react";
import { Button } from "./ui";

interface Ask {
  title: string;
  text: string;
  yes: string;
  no: string;
}

/** A confirmation inside the window: `const [dialog, confirm] = useConfirm()`, render `dialog`,
 *  then `if (await confirm({...}))`. */
export function useConfirm(): [ReactNode, (ask: Ask) => Promise<boolean>] {
  const [ask, setAsk] = useState<Ask | null>(null);
  const done = useRef<((value: boolean) => void) | null>(null);
  const confirm = useCallback(
    (next: Ask) =>
      new Promise<boolean>((resolve) => {
        done.current = resolve;
        setAsk(next);
      }),
    [],
  );
  const finish = (value: boolean) => {
    done.current?.(value);
    setAsk(null);
  };
  const dialog = ask && (
    <div className="scrim" role="presentation" onClick={() => finish(false)}>
      <div className="dialog" role="alertdialog" aria-modal="true" aria-label={ask.title} onClick={(e) => e.stopPropagation()}>
        <h3>{ask.title}</h3>
        <p className="muted">{ask.text}</p>
        <div className="row end">
          <Button onClick={() => finish(false)}>{ask.no}</Button>
          <Button kind="danger" onClick={() => finish(true)}>
            {ask.yes}
          </Button>
        </div>
      </div>
    </div>
  );
  return [dialog, confirm];
}
