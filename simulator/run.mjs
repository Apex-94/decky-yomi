import { once } from "node:events";
import { spawn } from "node:child_process";
import { existsSync, watch as watchFiles } from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { rollup, watch } from "rollup";

const simDir = path.dirname(fileURLToPath(import.meta.url));
const defaultRoot = path.resolve(simDir, "..");
const argv = process.argv.slice(2);
const pluginFlag = argv.indexOf("--plugin");
const pluginDir = path.resolve(pluginFlag !== -1 && argv[pluginFlag + 1] ? argv[pluginFlag + 1] : defaultRoot);
const testMode = argv.includes("--test");

process.chdir(pluginDir);
const { default: pluginBuild } = await import(pathToFileURL(path.join(pluginDir, "rollup.config.js")).href);

// Decky's normal build clears dist/. The desktop host owns a separate bundle.
const { dir, ...output } = pluginBuild.output;
const bundlePath = path.join(pluginDir, ".test_data/simulator", testMode ? "test-bundle" : "bundle", "index.js");
const config = {
  ...pluginBuild,
  plugins: pluginBuild.plugins.filter(plugin => plugin.name !== "delete"),
  output: { ...output, file: bundlePath },
};
const python = process.env.DECKY_SIM_PYTHON || process.env.YOMI_PYTHON || (existsSync("/usr/bin/python3") ? "/usr/bin/python3" : "python3");
if (testMode) {
  const bundle = await rollup(config);
  await bundle.write(config.output);
  await bundle.close();
  const test = spawn(python, ["-u", path.join(simDir, "smoke.py"), bundlePath], { stdio: "inherit" });
  const [code] = await once(test, "exit");
  process.exit(code ?? 1);
}

const bundler = watch(config);
let server;
let restarting = false;
let stopping = false;
let restartTimer;
const watchers = [];

function startServer() {
  const serverArgs = ["-u", path.join(simDir, "server.py"), "--plugin", pluginDir, "--bundle", bundlePath, ...argv];
  server = spawn(python, serverArgs, { stdio: "inherit" });
  server.on("error", error => { console.error(error.message); void stop(1); });
  server.on("exit", code => {
    server = undefined;
    if (stopping) return;
    if (restarting) {
      restarting = false;
      startServer();
    } else {
      void stop(code ?? 1);
    }
  });
}

async function stop(code) {
  if (stopping) return;
  stopping = true;
  clearTimeout(restartTimer);
  watchers.forEach(watcher => watcher.close());
  server?.kill();
  await bundler.close();
  process.exit(code);
}
for (const signal of ["SIGINT", "SIGTERM"]) process.on(signal, () => void stop(0));

bundler.on("event", async event => {
  if (event.code === "ERROR") console.error(event.error);
  if (event.code === "BUNDLE_END") {
    console.log("Built desktop plugin bundle in " + event.duration + " ms");
    if (!server && !stopping) startServer();
  }
  await event.result?.close();
});

const watchSpecs = [
  [pluginDir, name => name === "main.py" || name === "plugin.json"],
  [path.join(pluginDir, "backend"), name => name.endsWith(".py")],
  [path.join(pluginDir, "defaults"), name => name === "config.json"],
  [simDir, name => name === "server.py"],
];
for (const [directory, changed] of watchSpecs) {
  if (!existsSync(directory)) continue;
  watchers.push(watchFiles(directory, (_, name) => {
    if (!name || !changed(name)) return;
    clearTimeout(restartTimer);
    restartTimer = setTimeout(() => {
      if (server && !stopping) { restarting = true; server.kill(); }
    }, 250);
  }));
}
