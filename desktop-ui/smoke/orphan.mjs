// The harder case: the shell is killed (not closed). The sidecar must notice (its stdin closes)
// and stop by itself, so no agent process is left running in the background.
import { _electron as electron } from "playwright-core";
import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const work = mkdtempSync(path.join(tmpdir(), "openhood-smoke-")); // a small project, not the whole repository
const count = () =>
  execFileSync("powershell", ["-NoProfile", "-Command",
    "(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.Name -ne 'powershell.exe' -and $_.CommandLine -like '*sidecar*--token*' } | Measure-Object).Count"]).toString().trim();

// PACKAGED=release/win-unpacked/Openhood.exe tests the built program instead of the sources.
const packaged = process.env.PACKAGED ? path.resolve(root, process.env.PACKAGED) : null;
const app = await electron.launch(
  packaged ? { executablePath: packaged, args: ["--demo", "--project", work], timeout: 120000 } : { args: [root, "--dev-sidecar", "--demo", "--project", work], timeout: 120000 },
);
await (await app.firstWindow()).waitForSelector(".composer textarea", { timeout: 120000 });
console.log("sidecar processes while running:", count());
const mainPid = await app.evaluate(() => process.pid); // the real main process
execFileSync("taskkill", ["/PID", String(mainPid), "/F"]); // the shell only, without /T: its children are not touched
await new Promise((resolve) => setTimeout(resolve, 8000));
const left = count();
console.log("sidecar processes after the shell was killed:", left);
if (left !== "0") { console.error("FAIL: orphaned sidecar"); process.exit(1); }
console.log("OK");
