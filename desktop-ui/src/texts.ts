// Every Turkish text of the window comes from the sidecar (`GET /api/texts`, built from
// cli/copy.py), so the project keeps one place for user-visible text. Code asks for a text by its
// catalog name: `T("DESKTOP_NAV_HOME")`. A name that is not in the catalog shows as itself, and
// tests/test_desktop_ui_guard.py fails the build for it.
import { get } from "./api";

type Catalog = Record<string, unknown>;
let catalog: Catalog = {};

export async function loadTexts(): Promise<void> {
  catalog = await get<Catalog>("/api/texts");
}

export function T(name: string): string {
  const value = catalog[name];
  return typeof value === "string" ? value : name;
}

/** One entry of a catalog table: `L("DESKTOP_STAGE_LABELS", "read")`. */
export function L(name: string, key: string): string {
  const table = catalog[name];
  if (table && typeof table === "object" && !Array.isArray(table)) {
    const value = (table as Record<string, unknown>)[key];
    if (typeof value === "string") return value;
  }
  return key;
}

export function table(name: string): Record<string, string> {
  const value = catalog[name];
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, string>) : {};
}
