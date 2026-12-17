// End-to-end smoke test: the real Electron window starts the real Python sidecar (demo model), a
// task is typed on the home page, the session opens, the agent's answer appears, the sidebar lists
// the session, and when the window closes the sidecar is gone too. Run: npm run build && node smoke/smoke.mjs [screenshot.png]
import { _electron as electron } from "playwright-core";
import { execFileSync } from "node:child_process";
import { mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const work = mkdtempSync(path.join(tmpdir(), "openhood-smoke-")); // a small project, not the whole repository
const shot = process.argv[2];
// PACKAGED=release/win-unpacked/Openhood.exe tests the built program instead of the sources.
const packaged = process.env.PACKAGED ? path.resolve(root, process.env.PACKAGED) : null;
const app = await electron.launch(
  packaged ? { executablePath: packaged, args: ["--demo", "--project", work], timeout: 120000 } : { args: [root, "--dev-sidecar", "--demo", "--project", work], timeout: 120000 },
);
const page = await app.firstWindow();
const fail = async (message) => {
  console.error("FAIL:", message);
  await app.close().catch(() => {});
  process.exit(1);
};

try {
  await page.waitForSelector(".composer textarea:not([disabled])", { timeout: 120000 });
  await page.locator(".composer textarea").fill("dosyayi oku ve ozetle");
  await page.keyboard.press("Enter");
  await page.waitForSelector(".col-read .md", { timeout: 60000 });
  await page.waitForFunction(() => !document.querySelector(".composer .stop"), null, { timeout: 60000 }); // task finished
  const rows = await page.locator("nav button").count();
  console.log("agent text:", (await page.locator(".col-read .md").first().innerText()).slice(0, 80));
  console.log("buttons in the rail:", rows);
  const colour = await page.evaluate(() => getComputedStyle(document.body).backgroundColor);
  console.log("body colour from sidecar theme:", colour);
  if (colour === "rgba(0, 0, 0, 0)") await fail("the theme variables were not applied");
  if (shot) await page.screenshot({ path: shot });
} catch (error) {
  await fail(String(error));
}

const pid = app.process().pid;
await app.close();
await new Promise((resolve) => setTimeout(resolve, 6000));
const left = execFileSync("powershell", ["-NoProfile", "-Command",
  "(Get-CimInstance Win32_Process | Where-Object { $_.ProcessId -ne $PID -and $_.Name -ne 'powershell.exe' -and $_.CommandLine -like '*sidecar*--token*' } | Measure-Object).Count"]).toString().trim();
console.log("sidecar processes left after closing:", left);
if (left !== "0") { console.error("FAIL: the sidecar outlived the window"); process.exit(1); }
console.log("OK (electron pid", pid + ")");
