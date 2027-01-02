"""Universal local Decky RPC, event, and frame adapter. Run through npm run sim."""
import argparse
import asyncio
import base64
import importlib.util
import inspect
import json
import logging
import mimetypes
import os
import queue
import sys
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

SIM_DIR = Path(__file__).resolve().parent
SIM_BIN = SIM_DIR / "bin"
DEFAULT_ROOT = SIM_DIR.parent
if str(SIM_DIR) not in sys.path:
    sys.path.insert(0, str(SIM_DIR))

from fixtures import render_fixture_png


def _load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def _install_decky_shim(plugin_dir, data_dir, meta, emit_fn):
    logger = logging.getLogger(meta["name"])
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stdout)
        handler.setFormatter(logging.Formatter(f"[{meta['name']}:%(levelname)s] %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False

    async def emit(event, *args):
        emit_fn(event, list(args))

    mod = types.ModuleType("decky")
    mod.DECKY_PLUGIN_DIR = str(plugin_dir)
    mod.DECKY_PLUGIN_SETTINGS_DIR = str(data_dir)
    mod.DECKY_PLUGIN_RUNTIME_DIR = str(data_dir / "runtime")
    mod.DECKY_PLUGIN_LOG_DIR = str(data_dir / "logs")
    mod.DECKY_PLUGIN_NAME = meta["name"]
    mod.DECKY_PLUGIN_VERSION = meta["version"]
    mod.DECKY_PLUGIN_AUTHOR = meta["author"]
    mod.DECKY_USER_HOME = str(Path.home())
    mod.logger = logger
    mod.emit = emit
    for d in (mod.DECKY_PLUGIN_SETTINGS_DIR, mod.DECKY_PLUGIN_RUNTIME_DIR, mod.DECKY_PLUGIN_LOG_DIR):
        os.makedirs(d, exist_ok=True)

    sys.modules["decky"] = mod
    sys.modules["decky_plugin"] = mod
    return mod


class PluginHost:
    def __init__(self, plugin_dir, data_dir, emit_fn):
        self.plugin_dir = Path(plugin_dir).resolve()
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.frame_path = self.data_dir / "sim_frame.png"

        plugin_json = _load_json(self.plugin_dir / "plugin.json")
        package_json = _load_json(self.plugin_dir / "package.json")
        self.meta = {
            "name": plugin_json.get("name") or package_json.get("name") or self.plugin_dir.name,
            "author": plugin_json.get("author", ""),
            "version": package_json.get("version", "0.0.0"),
        }

        slug = package_json.get("name") or self.plugin_dir.name.lower().replace(" ", "-")
        runtime_override = os.environ.get("DECKY_SIM_RUNTIME") or os.environ.get("YOMI_RUNTIME")
        runtime_dir = Path(runtime_override or f"~/homebrew/settings/{slug}").expanduser()
        if str(self.plugin_dir) not in sys.path:
            sys.path.insert(0, str(self.plugin_dir))
        if (runtime_dir / "py_modules").is_dir() and str(runtime_dir / "py_modules") not in sys.path:
            sys.path.insert(0, str(runtime_dir / "py_modules"))
        if (runtime_dir / "models").is_dir():
            os.environ.setdefault("HF_HOME", str(runtime_dir / "models"))
            os.environ.setdefault("HF_HUB_OFFLINE", "1")

        os.environ["PATH"] = f"{SIM_BIN}:{os.environ.get('PATH', '')}"
        os.environ["DECKY_SIM_FRAME_PATH"] = str(self.frame_path)
        os.environ.setdefault("DISPLAY", ":0")

        _install_decky_shim(self.plugin_dir, self.data_dir, self.meta, emit_fn)
        main_py = self.plugin_dir / "main.py"
        if not main_py.is_file():
            raise FileNotFoundError(f"No main.py found in {self.plugin_dir}")
        spec = importlib.util.spec_from_file_location("decky_sim_plugin_main", main_py)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.plugin = module.Plugin()
        self.lock = asyncio.Lock()

    def set_frame(self, frame_b64):
        if not isinstance(frame_b64, str):
            raise ValueError("Expected base64 PNG frame")
        self.frame_path.write_bytes(base64.b64decode(frame_b64, validate=True))

    async def start(self):
        if hasattr(self.plugin, "_main"):
            await self.plugin._main()

    async def stop(self):
        if hasattr(self.plugin, "_unload"):
            await self.plugin._unload()

    async def dispatch(self, method, args, frame=None):
        if not isinstance(method, str) or method.startswith("_"):
            raise ValueError(f"Invalid RPC method: {method}")
        fn = getattr(self.plugin, method, None)
        if fn is None or not callable(fn):
            raise ValueError(f"Unknown RPC method: {method}")
        if not isinstance(args, list):
            raise ValueError("Expected a positional argument list")
        async with self.lock:
            if frame is not None:
                self.set_frame(frame)
            result = fn(*args)
            if inspect.isawaitable(result):
                return await result
            return result


STATIC = {
    "/": SIM_DIR / "index.html",
    "/screen": SIM_DIR / "screen.html",
    "/host.js": SIM_DIR / "host.js",
    "/ui-model.js": SIM_DIR / "ui-model.js",
    "/decky.js": SIM_DIR / "decky.js",
    "/screen.js": SIM_DIR / "screen.js",
    "/style.css": SIM_DIR / "style.css",
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def reply(self, code, data, content_type="application/json"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def local_request(self):
        return self.headers.get("Host") == self.server.authority

    def do_GET(self):
        if not self.local_request():
            return self.reply(403, b"{}")
        path = urlsplit(self.path).path
        if path == "/version":
            stamp = self.server.bundle.stat().st_mtime_ns if self.server.bundle.is_file() else 0
            return self.reply(200, json.dumps(f"{self.server.started}-{stamp}").encode())
        if path == "/meta":
            payload = {
                **self.server.host.meta,
                "hasSample": self.server.sample.is_file() if self.server.sample else False,
            }
            return self.reply(200, json.dumps(payload).encode())
        if path == "/events":
            return self._handle_sse()
        if path == "/plugin.js":
            source = self.server.bundle
        elif path == "/index.js.map":
            source = self.server.bundle.with_suffix(".js.map")
        elif path == "/capture.png":
            source = self.server.host.data_dir / "capture.png"
        elif path == "/sample.png":
            source = self.server.sample
        elif path.startswith("/fixtures/") and path.endswith(".png"):
            scene_id = path[len("/fixtures/"):-len(".png")]
            data = render_fixture_png(scene_id)
            if data is None:
                return self.reply(404, b"{}")
            return self.reply(200, data, "image/png")
        elif path == "/react.js":
            source = self.server.plugin_dir / "node_modules/react/umd/react.development.js"
        elif path == "/react-dom.js":
            source = self.server.plugin_dir / "node_modules/react-dom/umd/react-dom.development.js"
        elif path in STATIC:
            source = STATIC[path]
        else:
            return self.reply(404, b"{}")
        if not source or not source.is_file():
            return self.reply(404, b"{}")
        self.reply(200, source.read_bytes(), mimetypes.guess_type(source)[0] or "application/octet-stream")

    def _handle_sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = queue.Queue(maxsize=128)
        with self.server.sse_lock:
            self.server.sse_clients.add(q)
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while not self.server.stopping:
                try:
                    msg = q.get(timeout=15)
                    self.wfile.write(f"data: {msg}\n\n".encode("utf-8"))
                    self.wfile.flush()
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with self.server.sse_lock:
                self.server.sse_clients.discard(q)

    def do_POST(self):
        if (not self.local_request() or self.headers.get("Origin") != "http://" + self.server.authority
                or self.headers.get_content_type() != "application/json"):
            return self.reply(403, b"{}")
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 8 * 1024 * 1024:
                return self.reply(413, b"{}")
            request = json.loads(self.rfile.read(size))
            if self.path == "/frame":
                self.server.host.set_frame(request.get("frame"))
                return self.reply(200, b'{"ok":true}')
            if self.path != "/rpc":
                return self.reply(404, b"{}")
            call = self.server.host.dispatch(request["method"], request["args"], request.get("frame"))
            result = asyncio.run_coroutine_threadsafe(call, self.server.loop).result()
            self.reply(200, json.dumps({"result": result}, ensure_ascii=False).encode())
        except (ValueError, KeyError, TypeError) as error:
            self.reply(400, json.dumps({"error": str(error)}).encode())
        except Exception as error:
            logging.exception("Desktop plugin call failed")
            self.reply(500, json.dumps({"error": str(error)}).encode())


def _find_sample(plugin_dir):
    for rel in ("docs/screenshots/katawa-dialogue.png", "sample.png", "assets/sample.png"):
        candidate = plugin_dir / rel
        if candidate.is_file():
            return candidate
    return None


def open_server(port, data, bundle=None, plugin_dir=DEFAULT_ROOT):
    plugin_dir = Path(plugin_dir).resolve()
    bundle = Path(bundle) if bundle else plugin_dir / ".test_data/simulator/bundle/index.js"
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.authority = f"127.0.0.1:{server.server_port}"
    server.started = time.time_ns()
    server.bundle = bundle
    server.plugin_dir = plugin_dir
    server.sample = _find_sample(plugin_dir)
    server.stopping = False
    server.sse_lock = threading.Lock()
    server.sse_clients = set()

    def emit_fn(event, args):
        payload = json.dumps({"event": event, "args": args}, ensure_ascii=False)
        with server.sse_lock:
            for q in list(server.sse_clients):
                try:
                    q.put_nowait(payload)
                except queue.Full:
                    pass

    server.host = PluginHost(plugin_dir, data, emit_fn)
    server.loop = asyncio.new_event_loop()
    threading.Thread(target=server.loop.run_forever, daemon=True).start()
    asyncio.run_coroutine_threadsafe(server.host.start(), server.loop).result()

    orig_shutdown = server.shutdown

    def clean_shutdown():
        server.stopping = True
        try:
            asyncio.run_coroutine_threadsafe(server.host.stop(), server.loop).result(timeout=5)
        except Exception:
            pass
        server.loop.call_soon_threadsafe(server.loop.stop)
        orig_shutdown()

    server.shutdown = clean_shutdown
    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=5174)
    parser.add_argument("--plugin", type=Path, default=DEFAULT_ROOT, help="Target Decky plugin directory")
    parser.add_argument("--bundle", type=Path, default=None, help="Compiled plugin ES module path")
    args = parser.parse_args()
    plugin_dir = args.plugin.resolve()
    data_dir = plugin_dir / ".test_data/simulator/data"
    with open_server(args.port, data_dir, args.bundle, plugin_dir) as server:
        print(f"Simulating {server.host.meta['name']} at http://{server.authority}   (Ctrl+C to stop)", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.stopping = True
            try:
                asyncio.run_coroutine_threadsafe(server.host.stop(), server.loop).result(timeout=5)
            except Exception:
                pass


if __name__ == "__main__":
    main()
