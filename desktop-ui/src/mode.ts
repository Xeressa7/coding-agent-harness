// Sade or Kaput: how much of the harness the work area shows. The title bar sets it, the work view
// reads it, and it is remembered on this computer.
import { useSyncExternalStore } from "react";

export type Mode = "sade" | "hood";

const KEY = "openhood.mode";
const listeners = new Set<() => void>();

function read(): Mode {
  return localStorage.getItem(KEY) === "hood" ? "hood" : "sade";
}

export function setMode(next: Mode): void {
  localStorage.setItem(KEY, next);
  listeners.forEach((fn) => fn());
}

export function toggleMode(): void {
  setMode(read() === "hood" ? "sade" : "hood");
}

export function useMode(): Mode {
  return useSyncExternalStore((fn) => {
    listeners.add(fn);
    return () => {
      listeners.delete(fn);
    };
  }, read);
}
