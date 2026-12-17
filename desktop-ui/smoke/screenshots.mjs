// Takes the presentation screenshots of the real Electron window (docs/gorseller/*.png): a scripted
// model edits a file in a small project, so the pages have believable content.
// Run: npm run build && node smoke/screenshots.mjs [output folder]
import { _electron as electron } from "playwright-core";
import { execFileSync, spawn } from "node:child_process";
import { mkdirSync, mkdtempSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repo = path.resolve(root, "..");
const out = path.resolve(process.argv[2] ?? path.join(repo, "docs", "gorseller"));
mkdirSync(out, { recursive: true });
const port = 49960;
const token = "gorsel";
const base = mkdtempSync(path.join(tmpdir(), "openhood-gorsel-"));
const server = spawn("uv", ["run", "python", path.join(root, "smoke", "showcase_server.py"), base, String(port), token], { cwd: repo });
server.stderr.on("data", (d) => console.log("server:", String(d).slice(0, 300)));
for (let i = 0; i < 120; i++) {
  try {
    if ((await fetch(`http://127.0.0.1:${port}/health?token=${token}`)).ok) break;
  } catch {
    /* not listening yet */
  }
  await new Promise((r) => setTimeout(r, 250));
}

const app = await electron.launch({ args: [root], env: { ...process.env, OPENHOOD_ATTACH: `${port}:${token}` }, timeout: 120000 });
const page = await app.firstWindow();
let code = 0;
// Views that are not tabs any more (the title bar shows two) are reached from the command palette.
const view = async (name) => {
  await page.keyboard.press("Control+k");
  await page.keyboard.type(name);
  await page.waitForTimeout(500); // the palette filters after a short pause
  await page.keyboard.press("Enter");
};
const shot = (name) => page.screenshot({ path: path.join(out, name) });
const settle = () => page.waitForFunction(() => !document.querySelector(".composer .stop"), null, { timeout: 60000 });
try {
  await app.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].setSize(1440, 900));
  await page.waitForSelector(".composer textarea:not([disabled])", { timeout: 60000 });
  await page.locator(".composer textarea").fill("app.py içindeki topla fonksiyonuna açıklama ekle");
  await page.keyboard.press("Enter");
  await page.waitForSelector(".ask-box", { timeout: 60000 });
  await page.getByRole("button", { name: "İzin ver" }).click();
  await settle();
  await page.waitForTimeout(600);

  await page.getByRole("tab", { name: /İnceleme/ }).click();
  await page.waitForSelector(".diff, [class*=diff]", { timeout: 15000 });
  await page.waitForTimeout(500);
  await shot("masaustu-degisiklik-paneli.png");

  await view("Terminal");
  const box = page.getByPlaceholder(/Komut yaz/);
  await box.fill("git status --short");
  await page.keyboard.press("Enter");
  await page.waitForTimeout(2500);
  await box.fill("python app.py");
  await page.keyboard.press("Enter");
  await page.waitForTimeout(2500);
  await shot("masaustu-terminal.png");

  await view("Dosyalar");
  await page.getByText("app.py", { exact: true }).first().click();
  await page.waitForTimeout(800);
  await shot("masaustu-dosyalar.png");

  await view("Özelleştirme");
  await page.waitForTimeout(1200);
  await shot("masaustu-ozellestirme.png");
  console.log("OK:", out);
} catch (error) {
  console.error("FAIL:", String(error));
  await page.screenshot({ path: path.join(out, "_hata.png") }).catch(() => {});
  code = 1;
}
await app.close();
try {
  if (server.pid) execFileSync("taskkill", ["/PID", String(server.pid), "/T", "/F"], { stdio: "ignore" });
} catch {
  /* some of them were already gone */
}
process.exit(code);
