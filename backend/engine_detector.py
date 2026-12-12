"""Generic game engine detection and reversible live-hook management via /proc.

Inspects a running Steam game (`SteamLaunch AppId=<app_id>`) and its child
processes to identify the underlying engine (Ren'Py, Unity, RPG Maker,
Proton/Wine, RetroArch, Godot, or native) and attach reversible live dialogue
hooks where supported.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import hashlib
import os
from pathlib import Path
import re
import socket
from typing import Any, Optional

from backend import rpgmaker

MANAGED_HOOK_MARKER = "# DECKY_YOMI_MANAGED_HOOK"
HOOK_FILENAME = "yomi_live_hook.rpy"

# Python 2.7 (Ren'Py 6/7) + Python 3.x (Ren'Py 8) compatible live dialogue hook.
# Tries the private Unix socket first, then falls back to Decky Yomi's loopback
# HTTP bridge (127.0.0.1:8767) so sandboxed pressure-vessel games work too.
RENPY_HOOK_SOURCE = """# DECKY_YOMI_MANAGED_HOOK
# Managed automatically by Decky Yomi while Live Dialogue is enabled.
init -999 python:
    import json
    import os
    import re
    import socket
    import threading
    import time

    try:
        import http.client as _yomi_httplib
    except ImportError:
        import httplib as _yomi_httplib

    _YOMI_APP_ID = __APP_ID_JSON__
    _YOMI_SOCK = __SOCK_PATH_JSON__
    _YOMI_BRIDGE_HOST = "127.0.0.1"
    _YOMI_BRIDGE_PORT = __BRIDGE_PORT__
    _YOMI_TAG_RE = re.compile(r"\\{[^}]*\\}")

    def _yomi_to_text(val):
        if val is None:
            return ""
        try:
            unicode_type = unicode
        except NameError:
            unicode_type = str
        if isinstance(val, unicode_type):
            return val
        if isinstance(val, bytes):
            return val.decode("utf-8", "replace")
        try:
            return unicode_type(val)
        except Exception:
            return ""

    def _yomi_clean_tags(text):
        text = _yomi_to_text(text)
        if not text:
            return ""
        return _YOMI_TAG_RE.sub("", text).replace("{{", "{").replace("}}", "}")

    class _YomiRenpyPublisher(object):
        def __init__(self):
            self.lock = threading.Lock()
            self.ready = threading.Event()
            self.utterance = 0
            self.sock = None
            self.seq = 0
            self.state = "cleared"
            self.text = ""
            self.started = False

        def _ensure_thread(self):
            if self.started:
                return
            self.started = True
            t = threading.Thread(target=self._heartbeat_loop)
            t.daemon = True
            t.start()

        def _send_http_fallback(self, payload):
            conn = None
            try:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                conn = _yomi_httplib.HTTPConnection(_YOMI_BRIDGE_HOST, _YOMI_BRIDGE_PORT, timeout=0.8)
                path = "/renpy/" + _YOMI_APP_ID
                conn.request("HEAD", path)
                resp = conn.getresponse()
                resp.read()
                if resp.status != 204 or resp.getheader("X-Decky-Yomi") != "renpy-v1":
                    return False
                conn.request("POST", path, body=body, headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
                return 200 <= resp.status < 300
            except Exception:
                return False
            finally:
                if conn is not None:
                    conn.close()

        def _send_unlocked(self, state, text, utterance):
            if not _YOMI_APP_ID:
                return
            payload = {"seq": self.seq, "state": state, "source": "renpy", "utterance": str(utterance)}
            if state == "visible":
                payload["text"] = text
            try:
                if self.sock is None:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.settimeout(0.8)
                    s.connect(_YOMI_SOCK)
                    self.sock = s
                    self.seq = 0
                    payload["seq"] = 0
                raw = (json.dumps(payload, ensure_ascii=False) + "\\n").encode("utf-8")
                self.sock.sendall(raw)
                self.seq += 1
                return
            except Exception:
                if self.sock is not None:
                    try:
                        self.sock.close()
                    except Exception:
                        pass
                    self.sock = None
            if self._send_http_fallback(payload):
                self.seq += 1

        def _heartbeat_loop(self):
            while True:
                self.ready.wait(1.0)
                with self.lock:
                    if not self.ready.is_set() and self.state != "visible":
                        continue
                    self.ready.clear()
                    snapshot = self.state, self.text, self.utterance
                self._send_unlocked(*snapshot)

        def publish(self, state, text=""):
            self._ensure_thread()
            with self.lock:
                if state == "partial":
                    self.utterance += 1
                self.state = state
                self.text = text if state == "visible" else ""
                self.ready.set()

    def _yomi_get_config(name, default=None):
        try:
            return getattr(config, name)
        except Exception:
            return default

    _yomi_pub = _YomiRenpyPublisher()
    _yomi_current_text = ""
    _yomi_filtered_text = ""
    _yomi_showing = False
    _yomi_prev_filter = _yomi_get_config("say_menu_text_filter", None)

    def _yomi_text_filter(s):
        global _yomi_filtered_text
        if _yomi_prev_filter is not None:
            s = _yomi_prev_filter(s)
        _yomi_filtered_text = _yomi_to_text(s)
        return s

    try:
        config.say_menu_text_filter = _yomi_text_filter
    except Exception:
        pass

    def _yomi_char_callback(event, interact=True, **kwargs):
        global _yomi_current_text, _yomi_filtered_text, _yomi_showing
        if not interact:
            return
        if event == "show":
            what = kwargs.get("what")
            if what is None:
                try:
                    what = getattr(renpy.store, "_last_say_what", None)
                except Exception:
                    what = None
            # Character callbacks give offsets in the original, tagged string.
            # Keep earlier text still on screen, excluding future pause segments.
            raw = _yomi_to_text(what) or _yomi_filtered_text
            end = kwargs.get("end")
            if isinstance(end, int):
                raw = raw[:max(0, end)]
            _yomi_current_text = _yomi_clean_tags(raw)
            _yomi_showing = True
            _yomi_pub.publish("partial")
        elif event == "slow_done" and _yomi_showing:
            if _yomi_current_text.strip():
                _yomi_pub.publish("visible", _yomi_current_text)
        elif event == "end" or (event == "interact_done" and kwargs.get("exception")):
            _yomi_showing = False
            _yomi_filtered_text = ""
            _yomi_current_text = ""
            _yomi_pub.publish("cleared")

    _cb_list = _yomi_get_config("character_callbacks", None)
    if _cb_list is None:
        _cb_list = _yomi_get_config("all_character_callbacks", None)
    if _cb_list is not None and _yomi_char_callback not in _cb_list:
        _cb_list.append(_yomi_char_callback)
"""


@dataclass
class DetectedGameEngine:
    """Composable runtime + framework capability profile for a running game.

    Separating `runtime` (how the binary executes: Proton/Wine, native Linux,
    RetroArch) from `framework` (the engine inside: Ren'Py, Unity, RPG Maker,
    Godot, unknown) prevents framework detection from shadowing Proton/Wine
    hooking—for example, a Windows Unity VN running under Proton gets *both*
    `lunahook` and `loopback_bridge` in `providers` instead of losing LunaHook.
    """
    app_id: str
    running: bool = False
    engine: str = "unknown"
    engine_detail: str = "Not detected (OCR fallback)"
    runtime: str = "unknown"          # proton_x64 | proton_x86 | proton | native_linux | retroarch | unknown
    framework: str = "unknown"        # renpy | unity_mono | unity_il2cpp | rpgmaker | godot | unknown
    providers: list[str] = field(default_factory=lambda: ["ocr"])
    game_pid: int = 0
    game_dir: str = ""
    exe_path: str = ""
    exe_fingerprint: str = ""         # "<file_size>:<sha256_first_64kb[:16]>" for patch-safe hook caching
    compat_data_path: str = ""
    proton_wine_bin: str = ""
    pe_arch: str = ""
    hook_supported: bool = False
    hook_installed: bool = False
    hook_path: str = ""
    needs_restart: bool = False
    anti_cheat_detected: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _read_proc_cmdline(pid_dir: Path) -> list[str]:
    try:
        raw = (pid_dir / "cmdline").read_bytes()
    except OSError:
        return []
    if not raw:
        return []
    return [part.decode("utf-8", errors="ignore") for part in raw.split(b"\x00") if part]


def _read_proc_stat_ppid(pid_dir: Path) -> Optional[int]:
    try:
        text = (pid_dir / "stat").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return None
    rparen = text.rfind(")")
    if rparen == -1:
        return None
    parts = text[rparen + 2 :].split()
    if len(parts) < 2:
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def _read_proc_maps(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/maps").read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def _read_proc_environ(pid: int) -> dict[str, str]:
    try:
        raw = Path(f"/proc/{pid}/environ").read_bytes()
    except OSError:
        return {}
    env: dict[str, str] = {}
    for entry in raw.split(b"\x00"):
        if not entry:
            continue
        k, _, v = entry.decode("utf-8", errors="ignore").partition("=")
        if k:
            env[k] = v
    return env


def _collect_steam_app_procs(app_id: str, proc_root: Path = Path("/proc")) -> tuple[list[tuple[int, list[str]]], Optional[int]]:
    """Return all (pid, cmdline) processes belonging to SteamLaunch AppId=<app_id>."""
    if not app_id or not app_id.isdecimal():
        return [], None

    children: dict[int, list[int]] = {}
    cmdlines: dict[int, list[str]] = {}
    root_pids: list[int] = []
    marker = f"AppId={app_id}"

    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        cmd = _read_proc_cmdline(entry)
        if not cmd:
            continue
        cmdlines[pid] = cmd
        ppid = _read_proc_stat_ppid(entry)
        if ppid is not None:
            children.setdefault(ppid, []).append(pid)
        joined = " ".join(cmd)
        if re.search(r"(?<!\w)" + re.escape(marker) + r"(?!\d)", joined) and ("reaper" in cmd[0] or "SteamLaunch" in joined):
            root_pids.append(pid)

    if not root_pids:
        return [], None

    # Walk descendants of the reaper / SteamLaunch root
    visited: set[int] = set()
    queue = list(root_pids)
    tree: list[tuple[int, list[str]]] = []
    while queue:
        cur = queue.pop(0)
        if cur in visited:
            continue
        visited.add(cur)
        if cur in cmdlines:
            tree.append((cur, cmdlines[cur]))
        for child in children.get(cur, ()):
            if child not in visited:
                queue.append(child)
    return tree, root_pids[0]


def _detect_pe_arch(exe_path: str) -> str:
    """Return 'x86' or 'x64' for a Windows PE binary, or '' if unknown."""
    if not exe_path:
        return ""
    try:
        with open(exe_path, "rb") as f:
            dos = f.read(64)
            if len(dos) < 64 or dos[:2] != b"MZ":
                return ""
            pe_offset = int.from_bytes(dos[60:64], "little")
            f.seek(pe_offset)
            pe_hdr = f.read(6)
            if len(pe_hdr) < 6 or pe_hdr[:4] != b"PE\x00\x00":
                return ""
            machine = int.from_bytes(pe_hdr[4:6], "little")
            if machine == 0x014C:
                return "x86"
            if machine == 0x8664:
                return "x64"
    except OSError:
        return ""
    return ""


def compute_exe_fingerprint(exe_path: str) -> str:
    """Compute a fast (<1 ms) binary fingerprint: `<size>:<sha256_head_64kb[:16]>`.

    Used to key cached hook profiles (`hook_profiles.json`) so a Steam game
    update automatically invalidates stale memory RVAs / H-codes instead of
    injecting an outdated address that could crash the process.
    """
    if not exe_path:
        return ""
    try:
        p = Path(exe_path)
        size = p.stat().st_size
        with open(p, "rb") as fh:
            head = fh.read(65536)
        digest = hashlib.sha256(head).hexdigest()[:16]
        return f"{size}:{digest}"
    except OSError:
        return ""


_PROTON_WRAPPER_NAMES = frozenset({
    "reaper",
    "steam-launch-wrapper",
    "_v2-entry-point",
    "srt-bwrap",
    "pv-adverb",
    "steam-runtime-launch-client",
    "steam-runtime-supervisor",
    "fexinterpreter",
    "fexbash",
    "box64",
    "box86",
    "qemu-x86_64",
    "qemu-x86_64-static",
    "wineserver",
    "steam.exe",
    "wineboot.exe",
    "services.exe",
    "winedevice.exe",
    "plugplay.exe",
    "svchost.exe",
    "rpcss.exe",
    "explorer.exe",
    "tabtip.exe",
    "conhost.exe",
    "start.exe",
    "lunacli32.exe",
    "lunacli64.exe",
    "textractorcli.exe",
})

_ANTI_CHEAT_MARKERS = (
    ("EasyAntiCheat", "EasyAntiCheat"),
    ("EasyAntiCheat_EOS", "EasyAntiCheat"),
    ("BattlEye", "BattlEye"),
    ("BEService", "BattlEye"),
    ("XIGNCODE", "XIGNCODE"),
    ("GameGuard", "nProtect GameGuard"),
    ("vgc.exe", "Vanguard"),
)


def _is_proton_wrapper_cmd(cmd: list[str]) -> bool:
    if not cmd:
        return True
    base = cmd[0].replace("\\", "/").rsplit("/", 1)[-1].lower()
    if base in _PROTON_WRAPPER_NAMES:
        return True
    if base.startswith("python") and any(a == "proton" or a.endswith("/proton") for a in cmd[1:]):
        return True
    return False


def _has_live_proton_game_process(tree: list[tuple[int, list[str]]]) -> bool:
    for _, cmd in tree:
        if _is_proton_wrapper_cmd(cmd):
            continue
        if any(".exe" in part.lower() for part in cmd):
            return True
    return False


def _detect_anti_cheat(tree: list[tuple[int, list[str]]], game_dir: str) -> str:
    cmd_blob = " ".join(" ".join(cmd) for _, cmd in tree).lower()
    for marker, label in _ANTI_CHEAT_MARKERS:
        if marker.lower() in cmd_blob:
            return label
    if game_dir:
        gdir = Path(game_dir)
        for marker, label in _ANTI_CHEAT_MARKERS:
            if (gdir / marker).exists():
                return label
    return ""


def _extract_proton_paths(tree: list[tuple[int, list[str]]], pe_arch: str = "") -> tuple[str, str]:
    """Find (proton_wine_bin, host_exe_path) from a Proton launch tree."""
    proton_root: Optional[Path] = None
    host_exe = ""
    live_exe_name = ""
    for _, cmd in tree:
        for arg in cmd:
            if proton_root is None and (arg.endswith("/proton") or arg == "proton"):
                p = Path(arg).parent
                if p.exists():
                    proton_root = p
            if not host_exe and arg.lower().endswith(".exe") and Path(arg).exists():
                host_exe = arg

    # Prefer the live child game .exe over a bootstrapper (e.g. Launcher.exe -> DR1_us.exe).
    for _, cmd in reversed(tree):
        if _is_proton_wrapper_cmd(cmd):
            continue
        exe_tok = next((part for part in cmd if part.lower().endswith(".exe")), "")
        if exe_tok:
            live_exe_name = exe_tok.replace("\\", "/").rsplit("/", 1)[-1]
            break

    if host_exe and live_exe_name and Path(host_exe).name.lower() != live_exe_name.lower():
        game_root = Path(host_exe).parent
        direct = game_root / live_exe_name
        if direct.is_file():
            host_exe = str(direct)
        else:
            nested = next((p for p in game_root.rglob(live_exe_name) if p.is_file()), None)
            if nested is not None:
                host_exe = str(nested)

    if not pe_arch and host_exe:
        pe_arch = _detect_pe_arch(host_exe)

    proton_wine = ""
    if proton_root is not None:
        rel_candidates = (
            ("files/bin/wine64", "dist/bin/wine64", "files/bin/wine", "dist/bin/wine", "bin/wine")
            if pe_arch == "x64"
            else ("files/bin/wine", "dist/bin/wine", "bin/wine")
        )
        for rel in rel_candidates:
            candidate = proton_root / rel
            if candidate.exists():
                proton_wine = str(candidate)
                break
    return proton_wine, host_exe


def _extract_game_paths(tree: list[tuple[int, list[str]]]) -> tuple[int, str, str]:
    """Identify the leaf game PID, executable path, and game directory."""
    ignore_tokens = (
        "steam-runtime",
        "srt-bwrap",
        "pv-adverb",
        "reaper",
        "steam-launch-wrapper",
        "_v2-entry-point",
        "pressure-vessel",
        "FEXInterpreter",
        "box64",
        "box86",
    )
    best_pid = 0
    best_exe = ""
    best_dir = ""

    for pid, cmd in reversed(tree):
        if not cmd:
            continue
        exe = cmd[0]
        if any(tok in exe for tok in ignore_tokens):
            # Look inside cmd args for game launch path (.sh / .exe / .py)
            for arg in reversed(cmd[1:]):
                if arg.startswith("-") or arg in ("--",):
                    continue
                if Path(arg).exists():
                    p = Path(arg)
                    best_pid = best_pid or pid
                    best_exe = str(p)
                    best_dir = str(p.parent)
                    break
            if best_dir:
                break
            continue

        best_pid = pid
        best_exe = exe
        # Ren'Py launches `<dir>/lib/linux-x86_64/<Game> -EO <dir>/<Game>.py`
        py_arg = next((a for a in cmd[1:] if a.endswith(".py") and Path(a).exists()), "")
        if py_arg:
            best_dir = str(Path(py_arg).parent)
        else:
            p = Path(exe)
            if (p.parent.name.removeprefix("py3-") in ("linux-x86_64", "linux-i686", "linux-aarch64", "linux-arm64")
                    and p.parent.parent.name == "lib"):
                best_dir = str(p.parent.parent.parent)
            elif p.exists():
                best_dir = str(p.parent)
        if best_dir:
            break

    return best_pid, best_exe, best_dir


def _probe_retroarch_udp(host: str = "127.0.0.1", port: int = 55355) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(0.12)
        try:
            sock.sendto(b"VERSION\n", (host, port))
            data, _ = sock.recvfrom(256)
            return bool(data.strip())
        except OSError:
            return False


def detect_game_engine(app_id: str, proc_root: Path = Path("/proc")) -> DetectedGameEngine:
    """Detect decoupled runtime + framework capabilities for a running Steam game.

    Discovery runs in three independent phases so no engine check shadows another:
      1. Runtime probe: determines whether the process executes under Proton/Wine,
         RetroArch, or native Linux, and resolves Wine binary, PE arch, binary
         fingerprint, and anti-cheat presence.
      2. Framework probe: inspects process memory maps and game directory layout
         for Ren'Py, Unity (Mono/IL2CPP), RPG Maker MV/MZ, or Godot.
      3. Provider composition: builds the ordered list of compatible live-text
         providers (e.g., `["lunahook", "loopback_bridge", "ocr"]` for a Windows
         Unity game under Proton) while preserving legacy `engine` / `hook_supported`
         fields for existing UI and callers.
    """
    info = DetectedGameEngine(app_id=app_id)
    tree, _ = _collect_steam_app_procs(app_id, proc_root=proc_root)
    if not tree:
        return info

    info.running = True
    game_pid, exe_path, game_dir = _extract_game_paths(tree)
    info.game_pid = game_pid
    info.exe_path = exe_path
    info.game_dir = game_dir

    env = _read_proc_environ(game_pid) if game_pid else {}
    info.compat_data_path = env.get("STEAM_COMPAT_DATA_PATH", "")

    cmd_blob = " ".join(" ".join(cmd) for _, cmd in tree).lower()
    maps_blob = _read_proc_maps(game_pid).lower() if game_pid else ""

    # ── Phase 1: Runtime probe (Proton/Wine vs RetroArch vs Native Linux) ──
    is_proton = (
        "wine" in cmd_blob
        or "proton" in cmd_blob
        or exe_path.lower().endswith(".exe")
    )
    proton_hook_ready = False
    if is_proton:
        _, host_exe = _extract_proton_paths(tree)
        if host_exe:
            info.exe_path = host_exe
            info.game_dir = str(Path(host_exe).parent)
        info.pe_arch = _detect_pe_arch(info.exe_path)
        proton_wine, _ = _extract_proton_paths(tree, pe_arch=info.pe_arch)
        info.proton_wine_bin = proton_wine
        info.runtime = f"proton_{info.pe_arch}" if info.pe_arch else "proton"

        # If only Proton wrapper/reaper/wineserver remain, the game is exiting.
        if not _has_live_proton_game_process(tree):
            info.running = False
            info.engine = "proton_win32"
            info.hook_supported = False
            info.providers = ["ocr"]
            info.engine_detail = "Proton/Wine game exiting (OCR fallback)"
            return info

        anti_cheat = _detect_anti_cheat(tree, info.game_dir)
        info.anti_cheat_detected = anti_cheat
        proton_hook_ready = bool(
            not anti_cheat
            and proton_wine
            and info.compat_data_path
            and info.exe_path
        )
    elif "retroarch" in cmd_blob or "retroarch" in exe_path.lower():
        info.runtime = "retroarch"
    else:
        info.runtime = "native_linux"

    info.exe_fingerprint = compute_exe_fingerprint(info.exe_path)
    gdir = Path(info.game_dir) if info.game_dir else None

    # ── Phase 2: Framework probe (independent of Runtime) ──────────────────
    if gdir and (gdir / "renpy").is_dir() and (gdir / "game").is_dir():
        info.framework = "renpy"
    elif (
        "unityplayer" in maps_blob
        or "gameassembly" in maps_blob
        or (
            gdir
            and (
                (gdir / "UnityPlayer.dll").exists()
                or (gdir / "GameAssembly.dll").exists()
                or (gdir / "GameAssembly.so").exists()
            )
        )
    ):
        is_il2cpp = (
            "gameassembly" in maps_blob
            or (gdir is not None and ((gdir / "GameAssembly.dll").exists() or (gdir / "GameAssembly.so").exists()))
        )
        info.framework = "unity_il2cpp" if is_il2cpp else "unity_mono"
    elif gdir and ((gdir / "www" / "data").is_dir() or ((gdir / "data").is_dir() and (gdir / "js").is_dir())):
        info.framework = "rpgmaker"
    elif "godot" in cmd_blob or (gdir and any(gdir.glob("*.pck"))):
        info.framework = "godot"
    else:
        info.framework = "unknown"

    # ── Phase 3: Provider composition & backward-compatible summary ────────
    providers: list[str] = []

    if info.framework == "renpy" and gdir is not None:
        hook_file = gdir / "game" / HOOK_FILENAME
        info.engine = "renpy"
        info.hook_supported = True
        info.hook_path = str(hook_file)
        info.hook_installed = hook_file.exists()
        providers.append("renpy_hook")
        if proton_hook_ready:
            providers.append("lunahook")
        providers.extend(["loopback_bridge", "ocr"])
        info.providers = providers
        info.engine_detail = "Ren'Py (auto-hook supported)"
        return info

    if info.runtime == "retroarch":
        udp_ok = _probe_retroarch_udp()
        info.engine = "retroarch"
        info.hook_supported = udp_ok
        info.providers = ["retroarch_udp", "ocr"] if udp_ok else ["ocr"]
        info.engine_detail = "RetroArch (UDP ready)" if udp_ok else "RetroArch (enable network_cmd_enable)"
        return info

    if info.framework in ("unity_mono", "unity_il2cpp"):
        backend = "IL2CPP" if info.framework == "unity_il2cpp" else "Mono"
        info.engine = "unity"
        if proton_hook_ready:
            # Windows Unity under Proton: LunaHook supports Mono/IL2CPP hooks
            # dynamically AND the :8767 loopback bridge remains available.
            info.hook_supported = True
            providers.extend(["lunahook", "loopback_bridge", "ocr"])
            arch_label = f"/{info.pe_arch}" if info.pe_arch else ""
            info.engine_detail = f"Unity ({backend}, Proton{arch_label}) — LunaHook + :8767 bridge"
        else:
            providers.extend(["loopback_bridge", "ocr"])
            if info.anti_cheat_detected:
                info.engine_detail = f"Unity ({backend}) — {info.anti_cheat_detected} detected (process hook disabled)"
            else:
                info.engine_detail = f"Unity ({backend}) — bridge ready on :8767"
        info.providers = providers
        return info

    if info.framework == "rpgmaker":
        info.engine = "rpgmaker"
        js = rpgmaker.plugin_directory(info.game_dir)
        if js and not info.anti_cheat_detected:
            providers.append("rpgmaker_plugin")
            info.hook_installed = rpgmaker.installed(js, app_id)
            info.hook_path = str(js / "plugins" / rpgmaker.SCRIPT.name)
        if proton_hook_ready:
            info.hook_supported = True
            providers.extend(["lunahook", "loopback_bridge", "ocr"])
            info.engine_detail = "RPG Maker MV/MZ (Proton) — LunaHook + :8767 bridge"
        else:
            providers.extend(["loopback_bridge", "ocr"])
            info.engine_detail = "RPG Maker MV/MZ — bridge ready on :8767"
        if "rpgmaker_plugin" in providers:
            info.engine_detail = "RPG Maker MV/MZ — desktop dialogue plugin available"
        info.providers = providers
        return info

    if info.framework == "godot":
        info.engine = "godot"
        if proton_hook_ready:
            info.hook_supported = True
            providers.extend(["lunahook", "loopback_bridge", "ocr"])
            info.engine_detail = "Godot (Proton) — LunaHook + :8767 bridge"
        else:
            providers.extend(["loopback_bridge", "ocr"])
            info.engine_detail = "Godot — bridge ready on :8767"
        info.providers = providers
        return info

    if is_proton:
        info.engine = "proton_win32"
        arch_label = f" ({info.pe_arch})" if info.pe_arch else ""
        if info.anti_cheat_detected:
            info.hook_supported = False
            info.providers = ["ocr"]
            info.engine_detail = f"Proton/Wine{arch_label} — {info.anti_cheat_detected} detected (process hook disabled for safety)"
        else:
            info.hook_supported = proton_hook_ready
            info.providers = ["lunahook", "loopback_bridge", "ocr"] if proton_hook_ready else ["loopback_bridge", "ocr"]
            info.engine_detail = f"Proton/Wine{arch_label} — Manual hook / :8767 bridge"
        return info

    info.engine = "native"
    info.providers = ["loopback_bridge", "ocr"]
    info.engine_detail = "Native Linux game (OCR fallback / :8767 bridge)"
    return info

def install_renpy_hook(
    game_dir: str,
    app_id: str,
    sock_path: str,
    bridge_port: int = 8767,
) -> tuple[bool, str]:
    """Write the managed Ren'Py live dialogue hook into `<game_dir>/game/`."""
    import json

    game_folder = Path(game_dir) / "game"
    if not game_folder.is_dir():
        return False, ""
    target = game_folder / HOOK_FILENAME
    if target.exists():
        try:
            existing = target.read_text(encoding="utf-8", errors="ignore")
            if MANAGED_HOOK_MARKER not in existing:
                return False, str(target)
        except OSError:
            return False, str(target)

    content = (
        RENPY_HOOK_SOURCE
        .replace("__APP_ID_JSON__", json.dumps(app_id))
        .replace("__SOCK_PATH_JSON__", json.dumps(sock_path))
        .replace("__BRIDGE_PORT__", str(int(bridge_port)))
    )
    tmp = game_folder / f".{HOOK_FILENAME}.tmp"
    tmp.write_text(content, encoding="utf-8")
    try:
        st = game_folder.stat()
        os.chown(tmp, st.st_uid, st.st_gid)
    except OSError:
        pass
    os.replace(tmp, target)
    # Remove any stale compiled bytecode so Ren'Py recompiles the updated hook.
    rpyc = target.with_suffix(".rpyc")
    rpyc.unlink(missing_ok=True)
    return True, str(target)


def uninstall_renpy_hook(game_dir: str) -> bool:
    """Remove only a Decky Yomi-managed Ren'Py hook file and its .rpyc."""
    game_folder = Path(game_dir) / "game"
    target = game_folder / HOOK_FILENAME
    if not target.exists():
        return False
    try:
        content = target.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return False
    if MANAGED_HOOK_MARKER not in content:
        return False
    target.unlink(missing_ok=True)
    target.with_suffix(".rpyc").unlink(missing_ok=True)
    return True
