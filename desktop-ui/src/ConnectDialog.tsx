// The provider sign-in window: opens on its own the first time nothing is connected, and from the
// start page. It shows the same list as Settings > Connections.
import { useEffect } from "react";
import { ConnectionsView } from "./ConnectionsView";
import { T } from "./texts";
import { Button } from "./ui";

export function ConnectDialog({ onClose }: { onClose: () => void }) {
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("keydown", onKey);
    };
  }, [onClose]);
  return (
    <div className="scrim" role="presentation" onClick={onClose}>
      <div className="dialog wide" role="dialog" aria-modal="true" aria-label={T("DESKTOP_CONN_DIALOG_TITLE")} onClick={(e) => e.stopPropagation()}>
        <h3>{T("DESKTOP_CONN_DIALOG_TITLE")}</h3>
        <p className="muted">{T("DESKTOP_CONN_DIALOG_TEXT")}</p>
        <div className="dialog-body">
          <ConnectionsView bare onChange={() => {}} />
        </div>
        <div className="row end">
          <Button onClick={onClose}>{T("DESKTOP_CONN_DIALOG_CLOSE")}</Button>
        </div>
      </div>
    </div>
  );
}
