// Electron main process: starts the Python sidecar (the agent core behind a loopback server),
// waits until it answers, opens the window and makes sure the sidecar goes away with it.
import { app, BrowserWindow, dialog, ipcMain } from "electron";
import { spawn, execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createWriteStream, existsSync, mkdirSync } from "node:fs";
import { createServer } from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";

const here = path.dirname(fileURLToPath(import.meta.url));
const repoRoot = path.resolve(here, "..", "..");
// Flags the shell hands to the sidecar: `--demo` (scripted model) and `--project <folder>`.
const passThrough = [];
process.argv.slice(1).forEach((arg, index, all) => {
  if (arg === "--demo") passThrough.push(arg);
  if (arg === "--project" && all[index + 1]) passThrough.push(arg, all[index + 1]);
});

let sidecar = null;
let endpoint = null;

function freePort() {
  return new Promise((resolve, reject) => {
    const probe = createServer();
    probe.once("error", reject);
    probe.listen(0, "127.0.0.1", () => {
      const { port } = probe.address();
      probe.close(() => resolve(port));
    });
  });
}

function sidecarCommand(port, token) {
  const args = ["sidecar", "--host", "127.0.0.1", "--port", String(port), "--token", token];
  args.push(...passThrough);
  const packaged = path.join(process.resourcesPath ?? "", "sidecar", "openhood-sidecar.exe");
  if (app.isPackaged && existsSync(packaged)) {
    const work = path.join(app.getPath("userData"), "workspace");
    mkdirSync(work, { recursive: true }); // never the home folder: a checkpoint of all of it would never finish
    return { command: packaged, args: args.slice(1), cwd: work }; // entry adds `sidecar`
  }
  return { command: "uv", args: ["run", "openhood", ...args], cwd: repoRoot };
}

async function waitUntilHealthy(port, token, seconds = 90) {
  const deadline = Date.now() + seconds * 1000;
  while (Date.now() < deadline) {
    if (sidecar?.exitCode !== null && sidecar?.exitCode !== undefined) {
      throw new Error(`sidecar exited early (code ${sidecar.exitCode})`);
    }
    try {
      const reply = await fetch(`http://127.0.0.1:${port}/health?token=${token}`);
      if (reply.ok) return;
    } catch {
      /* not listening yet */
    }
    await new Promise((resolve) => setTimeout(resolve, 250));
  }
  throw new Error("sidecar did not become healthy in time");
}

function stopSidecar() {
  const child = sidecar;
  if (!child || child.exitCode !== null) return;
  child.stdin?.end(); // the sidecar watches its stdin and stops cleanly when it closes
  setTimeout(() => {
    if (child.exitCode === null && child.pid) {
      // still alive: kill the whole tree (its background jobs included)
      if (process.platform === "win32") execFile("taskkill", ["/pid", String(child.pid), "/T", "/F"]);
      else child.kill("SIGKILL");
    }
  }, 4000).unref();
}

async function start() {
  // Test hook (never in the built program): attach to a server the test started itself.
  const attach = !app.isPackaged ? process.env.OPENHOOD_ATTACH : undefined;
  if (attach) {
    const [port, token] = attach.split(":");
    endpoint = { port: Number(port), token };
    return;
  }
  const port = await freePort();
  const token = randomBytes(24).toString("hex");
  const { command, args, cwd } = sidecarCommand(port, token);
  const log = createWriteStream(path.join(app.getPath("userData"), "sidecar.log"), { flags: "a" });
  sidecar = spawn(command, args, { cwd, stdio: ["pipe", "pipe", "pipe"], windowsHide: true });
  sidecar.stdout.pipe(log);
  sidecar.stderr.pipe(log);
  sidecar.on("exit", (code, signal) => {
    log.write(`\n[shell] sidecar exited (code ${code}, signal ${signal})\n`);
    if (!app.isQuitting) app.quit();
  });
  await waitUntilHealthy(port, token);
  endpoint = { port, token };
}

function openWindow() {
  const win = new BrowserWindow({
    width: 1280,
    height: 860,
    minWidth: 900,
    minHeight: 600,
    title: "Openhood",
    autoHideMenuBar: true,
    // The page draws its own 44 px title bar. The system draws only the window controls over it.
    titleBarStyle: "hidden",
    titleBarOverlay: { height: 44 },
    webPreferences: {
      preload: path.join(here, "preload.cjs"),
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
    },
  });
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  win.webContents.on("will-navigate", (event) => event.preventDefault());
  win.loadFile(path.join(here, "..", "dist", "index.html"));
}

const single = app.requestSingleInstanceLock();
if (!single) app.quit();

app.whenReady().then(async () => {
  ipcMain.handle("endpoint", () => endpoint);
  // The page tells the shell the theme's colours so the window controls match it.
  ipcMain.handle("title-bar", (event, colours) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    const ok = (value) => typeof value === "string" && value.length < 64;
    if (win && typeof win.setTitleBarOverlay === "function" && colours && ok(colours.color) && ok(colours.symbolColor))
      win.setTitleBarOverlay({ color: colours.color, symbolColor: colours.symbolColor, height: 44 });
  });
  // The folder dialog is the shell's job: the page never touches the file system itself.
  ipcMain.handle("pick-folder", async (_event, title) => {
    const picked = await dialog.showOpenDialog({
      title: typeof title === "string" ? title : undefined,
      properties: ["openDirectory"],
    });
    return picked.canceled ? null : picked.filePaths[0];
  });
  try {
    await start();
  } catch (error) {
    console.error(error);
    stopSidecar();
    app.exit(1);
    return;
  }
  openWindow();
});

app.on("before-quit", () => {
  app.isQuitting = true;
  stopSidecar();
});
app.on("window-all-closed", () => app.quit());
