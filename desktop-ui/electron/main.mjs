// Electron main process: starts the Python sidecar (the agent core behind a loopback server),
// waits until it answers, opens the window and makes sure the sidecar goes away with it.
import { app, BrowserWindow, dialog, ipcMain, session } from "electron";
import { spawn, execFile } from "node:child_process";
import { randomBytes } from "node:crypto";
import { createWriteStream, existsSync, mkdirSync } from "node:fs";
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

// The sidecar binds the port itself (`--port 0`) and prints it, so no other program can take it
// between a probe and the bind. The token travels in the environment: argv shows up in `ps`.
function sidecarCommand() {
  const args = ["sidecar", "--host", "127.0.0.1", "--port", "0"];
  args.push(...passThrough);
  const packaged = path.join(process.resourcesPath ?? "", "sidecar", "openhood-sidecar.exe");
  if (app.isPackaged && existsSync(packaged)) {
    const work = path.join(app.getPath("userData"), "workspace");
    mkdirSync(work, { recursive: true }); // never the home folder: a checkpoint of all of it would never finish
    return { command: packaged, args: args.slice(1), cwd: work }; // entry adds `sidecar`
  }
  // The venv's own script when it exists: `uv run` would sit between us and the python process.
  const venvBin = path.join(repoRoot, ".venv", process.platform === "win32" ? "Scripts" : "bin");
  const script = path.join(venvBin, process.platform === "win32" ? "openhood.exe" : "openhood");
  if (existsSync(script)) return { command: script, args, cwd: repoRoot };
  return { command: "uv", args: ["run", "openhood", ...args], cwd: repoRoot };
}

function readPort(child, log) {
  return new Promise((resolve, reject) => {
    let buffer = "";
    const timer = setTimeout(() => reject(new Error("sidecar did not report its port")), 90000);
    child.stdout.on("data", (chunk) => {
      log.write(chunk);
      buffer += chunk.toString();
      const found = /^OPENHOOD_SIDECAR_PORT=(\d+)$/m.exec(buffer);
      if (found) {
        clearTimeout(timer);
        resolve(Number(found[1]));
      }
      buffer = buffer.slice(-200);
    });
    child.once("exit", (code) => {
      clearTimeout(timer);
      reject(new Error(`sidecar exited early (code ${code})`));
    });
  });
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
      else {
        try {
          process.kill(-child.pid, "SIGKILL"); // its own process group: `uv run` and the python under it
        } catch {
          child.kill("SIGKILL");
        }
      }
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
  const token = randomBytes(24).toString("hex");
  const { command, args, cwd } = sidecarCommand();
  const log = createWriteStream(path.join(app.getPath("userData"), "sidecar.log"), { flags: "a" });
  sidecar = spawn(command, args, {
    cwd,
    env: { ...process.env, OPENHOOD_SIDECAR_TOKEN: token },
    stdio: ["pipe", "pipe", "pipe"],
    windowsHide: true,
    detached: process.platform !== "win32", // own process group, so the whole tree can be killed
  });
  const reported = readPort(sidecar, log);
  sidecar.stderr.pipe(log);
  sidecar.on("exit", (code, signal) => {
    log.write(`\n[shell] sidecar exited (code ${code}, signal ${signal})\n`);
    if (!app.isQuitting) app.quit();
  });
  const port = await reported;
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

function denyPermissions() {
  // Nothing in the page needs the camera, microphone, location and so on: only notifications.
  const asked = (permission) => permission === "notifications";
  session.defaultSession.setPermissionRequestHandler((_contents, permission, callback) =>
    callback(asked(permission)),
  );
  session.defaultSession.setPermissionCheckHandler((_contents, permission) => asked(permission));
}

const single = app.requestSingleInstanceLock();
if (!single) {
  app.quit();
} else {
  app.on("second-instance", () => {
    const [win] = BrowserWindow.getAllWindows();
    if (!win) return;
    if (win.isMinimized()) win.restore();
    win.focus();
  });
  app.whenReady().then(async () => {
    denyPermissions();
    ipcMain.handle("endpoint", () => endpoint);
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
}

app.on("before-quit", () => {
  app.isQuitting = true;
  stopSidecar();
});
app.on("window-all-closed", () => app.quit());
