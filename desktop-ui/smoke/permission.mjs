// The window's permission card, for real: a scripted model asks to write a file, the card shows,
// "Reddet" sends the refusal and the file is not written, then a second task is allowed and the
// file appears. Run: npm run build && node smoke/permission.mjs [screenshot.png]
import { _electron as electron } from "playwright-core";
import { execFileSync, spawn } from "node:child_process";
import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const repo = path.resolve(root, "..");
const port = 49950;
const token = "deneme";
const server = spawn("uv", ["run", "python", path.join(root, "smoke", "permission_server.py"), String(port), token], { cwd: repo });
let folder = "";
server.stderr.on("data", (d) => console.log("server:", String(d).slice(0, 400)));
server.stdout.on("data", (d) => { folder ||= String(d).split("\n")[0].trim(); });
for (let i = 0; i < 120 && !folder; i++) await new Promise((r) => setTimeout(r, 250));

const app = await electron.launch({ args: [root], env: { ...process.env, OPENHOOD_ATTACH: `${port}:${token}` }, timeout: 120000 });
const page = await app.firstWindow();
let code = 0;
try {
  await page.waitForSelector(".composer textarea:not([disabled])", { timeout: 60000 }); // connected
  await page.locator(".composer textarea").fill("not yaz");
  await page.keyboard.press("Enter");
  await page.waitForSelector(".ask-card", { timeout: 60000 });
  console.log("card text:", (await page.locator(".ask-card").innerText()).replace(/\n/g, " | "));
  if (process.argv[2]) await page.screenshot({ path: process.argv[2] });
  await page.getByRole("button", { name: "Reddet" }).click();
  await page.waitForFunction(() => !document.querySelector(".composer .btn.danger"), null, { timeout: 60000 });
  console.log("file after refusal:", existsSync(path.join(folder, "not.txt")));
  if (existsSync(path.join(folder, "not.txt"))) throw new Error("the refused file was written");
  await page.getByRole("button", { name: "Yeni oturum" }).click();
  await page.locator(".composer textarea").fill("tekrar yaz");
  await page.keyboard.press("Enter");
  await page.waitForSelector(".ask-card", { timeout: 60000 });
  await page.getByRole("button", { name: "İzin ver" }).click();
  await page.waitForFunction(() => !document.querySelector(".composer .btn.danger"), null, { timeout: 60000 });
  console.log("file after permission:", existsSync(path.join(folder, "not.txt")));
  if (!existsSync(path.join(folder, "not.txt"))) throw new Error("the allowed file was not written");
} catch (error) {
  console.error("FAIL:", String(error));
  console.log("body:", (await page.locator("body").innerText().catch(() => "")).slice(0, 400));
  code = 1;
}
await app.close();
try {
  if (server.pid) execFileSync("taskkill", ["/PID", String(server.pid), "/T", "/F"], { stdio: "ignore" }); // uv and its python child
} catch {
  /* some of them were already gone */
}
process.exit(code);
