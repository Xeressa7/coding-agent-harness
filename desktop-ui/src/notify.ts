// Desktop notifications: when a task ends or waits for a permission while the window is in the
// background. One switch in Settings turns them off; nothing is sent while the window is in front.
import { T } from "./texts";
import type { Session } from "./types";

const KEY = "openhood.notify";

export const notifyOn = () => localStorage.getItem(KEY) !== "0";
export const setNotify = (on: boolean) => localStorage.setItem(KEY, on ? "1" : "0");
export const canNotify = () => typeof Notification !== "undefined";

/** Tells about a state change of a session: finished (running -> idle) or waiting for a permission. */
export function notifyChange(before: Session | undefined, after: Session, open: (id: string) => void): void {
  if (!canNotify() || !notifyOn() || document.hasFocus() || !before) return;
  const finished = before.state === "running" && after.state === "idle";
  const waiting = before.state !== "waiting" && after.state === "waiting";
  if (!finished && !waiting) return;
  const show = () => {
    const note = new Notification(after.title, { body: T(waiting ? "DESKTOP_NOTIFY_WAITING" : "DESKTOP_NOTIFY_DONE"), tag: after.id });
    note.onclick = () => {
      window.focus();
      open(after.id);
    };
  };
  if (Notification.permission === "granted") show();
  else if (Notification.permission === "default") void Notification.requestPermission().then((p) => p === "granted" && show());
}
