"""Proton / Wine hook runner and installer for Windows games.

Runs LunaHook (`LunaCLI{32,64}.exe`) or Textractor CLI inside the target game's
Proton Wine prefix as the owning user (`deck` when PluginLoader runs as root)
and forwards extracted Japanese dialogue lines to Decky Yomi's
`live-dialogue/<app_id>.sock`.
"""
from __future__ import annotations

import asyncio
import codecs
import csv
from dataclasses import dataclass
import io
import logging
import os
from pathlib import Path
import pwd
import re
import shutil
import ssl
import struct
import subprocess
import tempfile
import time
import urllib.request
import zipfile
import zlib
from typing import Any, Optional

from backend.live_adapters import SocketPublisher

logger = logging.getLogger(__name__)

TEXTRACTOR_RELEASE_ZIP = (
    "https://github.com/Artikash/Textractor/releases/download/v5.2.0/"
    "Textractor-5.2.0-Zip-Version-English-Only.zip"
)
TEXTRACTOR_MAX_ZIP_BYTES = 80 * 1024 * 1024

LUNAHOOK_X64_ZIP = (
    "https://github.com/HIllya51/LunaTranslator/releases/download/v12.1.4.8/"
    "LunaTranslator_x64_win7.zip"
)
LUNAHOOK_X86_ZIP = (
    "https://github.com/HIllya51/LunaTranslator/releases/download/v12.1.4.8/"
    "LunaTranslator_x86_winxp.zip"
)
LUNAHOOK_MAX_ZIP_BYTES = 90 * 1024 * 1024
LUNAHOOK_MAX_ENTRY_BYTES = 16 * 1024 * 1024
LUNA_CLI_RELEASE_BASE = "https://github.com/Apex-94/decky-yomi/releases/latest/download"
LUNA_CLI_MAX_BYTES = 512 * 1024
LUNAHOOK_X64_DLLS = (
    "LunaHost64.dll",
    "LunaHook64.dll",
    "LunaHook32.dll",
    "BakinClrHelper.dll",
    "LunaTmpFontLoader.dll",
)
LUNAHOOK_X86_DLLS = ("LunaHost32.dll",)

KNOWN_APP_HOOK_CODES: dict[str, str] = {
    # 428: Shibuya Scramble (Steam x86): op 0x01 handler loads dialogue object into EDX;
    # [EDX+0x14] points to the UTF-8 script text chunk right at 0x52e865.
    "648580": "/HVFN-C*14@52E865",
}

_JP_CHAR_RE = re.compile(r"[\u3040-\u309f\u30a0-\u30ff\u4e00-\u9fff]")
_WHITESPACE_RE = re.compile(r"\s+")
_THREAD_LINE_RE = re.compile(r"^\[([^\]]+)\]\s*(.*)$")
_WINAPI_HOOK_NAMES = frozenset({
    "TextOutA", "TextOutW", "ExtTextOutA", "ExtTextOutW",
    "DrawTextA", "DrawTextW", "DrawTextExA", "DrawTextExW",
    "GetTextExtentPoint32A", "GetTextExtentPoint32W",
    "GetTextExtentExPointA", "GetTextExtentExPointW",
    "GetGlyphOutlineA", "GetGlyphOutlineW",
    "MultiByteToWideChar", "WideCharToMultiByte",
    "GetStringTypeA", "GetStringTypeW", "GetStringTypeExA", "GetStringTypeExW",
    "lstrlenA", "lstrlenW", "lstrcpyA", "lstrcpyW",
})
_RUBY_TAG_RE = re.compile(r"\x02\x1c.*?\x02\x1d")
_END_OPCODE_RE = re.compile(r"\x02[\x1b\x1f%].*$")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")


def _clean_extracted_text(raw: str) -> str:
    """Strip inline dialogue bytecode/ruby markers and restore LunaHook line breaks."""
    text = _END_OPCODE_RE.sub("", raw)
    text = _RUBY_TAG_RE.sub("", text)
    text = _CTRL_CHAR_RE.sub("", text)
    return text.replace("\u2028", "\n").strip()


@dataclass
class TextractorThread:
    thread_id: str
    hook_name: str
    last_text: str
    jp_hits: int = 0
    stutter_hits: int = 0
    updates: int = 0
    last_updated_at: float = 0.0


def parse_textractor_line(line: str) -> Optional[tuple[str, str, str]]:
    """Parse `[handle:pid:addr:ctx:ctx2:name:hook] text` -> (thread_id, hook_name, text)."""
    stripped = (line or "").strip("\r\n")
    if not stripped:
        return None
    m = _THREAD_LINE_RE.match(stripped)
    if not m:
        return None
    header, text = m.group(1), m.group(2)
    parts = header.split(":")
    if len(parts) < 6:
        return None
    # Console system messages: [0:0:FFFF...:Console:HB0@0] Textractor/LunaHook: ...
    if parts[-2] == "Console" or text.startswith(("Textractor:", "LunaHook:")):
        return None
    if not text.strip():
        return None
    hook_name = parts[-2] or parts[-1]
    thread_id = ":".join(parts[2:])
    return thread_id, hook_name, text


def parse_tasklist_csv(output: str, exe_name: str) -> Optional[int]:
    """Find the Windows PID for `exe_name` from `tasklist /FO CSV /NH` output."""
    target = exe_name.lower()
    reader = csv.reader(io.StringIO(output))
    for row in reader:
        if len(row) < 2:
            continue
        name = row[0].strip().lower()
        pid_str = row[1].strip()
        if name == target or target.startswith(name.removesuffix(".exe")):
            if pid_str.isdecimal():
                return int(pid_str)
    return None


def _has_hook_stutter(text: str) -> bool:
    """Detect doubled-char / typewriter-echo hook output (e.g. KiriKiriZ progressive buffer)."""
    compact = _WHITESPACE_RE.sub("", text)
    n = len(compact)
    if n >= 8:
        adj_dups = sum(1 for a, b in zip(compact, compact[1:]) if a == b)
        if adj_dups / (n - 1) >= 0.25:
            return True
    if n >= 16:
        bigrams = [compact[i : i + 2] for i in range(n - 1)]
        if (len(set(bigrams)) / len(bigrams)) < 0.55:
            return True
    return False


def _hook_bonus(hook_name: str) -> int:
    if hook_name.startswith("UserHook"):
        return 200
    if hook_name and hook_name not in _WINAPI_HOOK_NAMES:
        return 50
    return 0


def _score_text(text: str, hook_name: str = "") -> int:
    jp = len(_JP_CHAR_RE.findall(text))
    if jp == 0:
        return 0
    if _has_hook_stutter(text):
        return 1
    compact = _WHITESPACE_RE.sub("", text)
    unique_bigrams = len({compact[i : i + 2] for i in range(max(len(compact) - 1, 0))})
    return jp * 10 + min(unique_bigrams, 80) + _hook_bonus(hook_name)


def _ssl_context() -> ssl.SSLContext:
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def textractor_cli_path(tools_dir: Path, arch: str = "x86") -> Path:
    sub = "x64" if arch == "x64" else "x86"
    return Path(tools_dir) / "textractor" / "Textractor" / sub / "TextractorCLI.exe"


def is_textractor_installed(tools_dir: Path) -> bool:
    return (
        textractor_cli_path(tools_dir, "x86").exists()
        and textractor_cli_path(tools_dir, "x64").exists()
    )


def lunahook_cli_path(tools_dir: Path, arch: str = "x86") -> Path:
    name = "LunaCLI64.exe" if arch == "x64" else "LunaCLI32.exe"
    return Path(tools_dir) / "lunahook" / name


def is_lunahook_installed(tools_dir: Path) -> bool:
    base = Path(tools_dir) / "lunahook"
    required = (
        "LunaCLI32.exe",
        "LunaHost32.dll",
        "LunaHook32.dll",
        "LunaCLI64.exe",
        "LunaHost64.dll",
        "LunaHook64.dll",
    )
    return all((base / name).exists() for name in required)


def is_proton_hooker_installed(tools_dir: Path) -> bool:
    return is_lunahook_installed(tools_dir) or is_textractor_installed(tools_dir)


def resolve_proton_hook_cli(
    tools_dir: Path, arch: str = "x86", prefer_backend: str = "auto"
) -> tuple[Path, str]:
    """Return `(cli_path, backend_name)` preferring LunaHook over Textractor."""
    luna_cli = lunahook_cli_path(tools_dir, arch)
    text_cli = textractor_cli_path(tools_dir, arch)
    if prefer_backend == "lunahook":
        return luna_cli, "lunahook"
    if prefer_backend == "textractor":
        return text_cli, "textractor"
    if is_lunahook_installed(tools_dir) and luna_cli.exists():
        return luna_cli, "lunahook"
    return text_cli, "textractor"


def _fetch_zip_entries_range(
    url: str,
    wanted_names: tuple[str, ...],
    dest_dir: Path,
    ctx: ssl.SSLContext,
    marker: str = "/LunaHook/",
) -> dict[str, int]:
    """Fetch selected ZIP members using HTTP Range requests to avoid downloading 50+ MB."""
    wanted = set(wanted_names)
    head_req = urllib.request.Request(url, method="HEAD", headers={"User-Agent": "decky-yomi/1.0"})
    with urllib.request.urlopen(head_req, context=ctx, timeout=30) as resp:
        final_url = resp.geturl()
        size = int(resp.headers.get("Content-Length") or 0)
    if size <= 22 or size > LUNAHOOK_MAX_ZIP_BYTES:
        raise ValueError("Remote archive size unexpected")

    tail_len = min(size, 262144)
    tail_req = urllib.request.Request(
        final_url,
        headers={"User-Agent": "decky-yomi/1.0", "Range": f"bytes={size - tail_len}-{size - 1}"},
    )
    with urllib.request.urlopen(tail_req, context=ctx, timeout=30) as resp:
        if resp.status != 206:
            raise ValueError("Range requests unsupported")
        tail = resp.read()
    eocd = tail.rfind(b"PK\x05\x06")
    if eocd < 0 or eocd + 20 > len(tail):
        raise ValueError("ZIP end-of-central-directory missing")
    cd_size, cd_off = struct.unpack("<II", tail[eocd + 12 : eocd + 20])
    if cd_size > 8 * 1024 * 1024 or cd_off + cd_size > size:
        raise ValueError("ZIP central directory invalid")

    cd_req = urllib.request.Request(
        final_url,
        headers={"User-Agent": "decky-yomi/1.0", "Range": f"bytes={cd_off}-{cd_off + cd_size - 1}"},
    )
    with urllib.request.urlopen(cd_req, context=ctx, timeout=30) as resp:
        cd = resp.read()

    pos = 0
    extracted: dict[str, int] = {}
    while pos + 46 <= len(cd):
        if cd[pos : pos + 4] != b"PK\x01\x02":
            raise ValueError("Corrupt central directory entry")
        comp_method, _, _, _, comp_size, uncomp_size = struct.unpack("<HHHIII", cd[pos + 10 : pos + 28])
        nlen, xlen, clen = struct.unpack("<HHH", cd[pos + 28 : pos + 34])
        lhoff = struct.unpack("<I", cd[pos + 42 : pos + 46])[0]
        name = cd[pos + 46 : pos + 46 + nlen].decode("utf-8", "replace")
        pos += 46 + nlen + xlen + clen

        base = Path(name).name
        if base not in wanted or marker not in name:
            continue
        if comp_size > LUNAHOOK_MAX_ENTRY_BYTES or uncomp_size > LUNAHOOK_MAX_ENTRY_BYTES:
            raise ValueError(f"Archive entry exceeds size cap: {base}")
        span = 64 + nlen + 256 + comp_size
        entry_req = urllib.request.Request(
            final_url,
            headers={"User-Agent": "decky-yomi/1.0", "Range": f"bytes={lhoff}-{lhoff + span - 1}"},
        )
        with urllib.request.urlopen(entry_req, context=ctx, timeout=60) as resp:
            blob = resp.read()
        if len(blob) < 30 or blob[0:4] != b"PK\x03\x04":
            raise ValueError(f"Corrupt local ZIP header: {base}")
        lnlen, lxlen = struct.unpack("<HH", blob[26:30])
        start = 30 + lnlen + lxlen
        payload = blob[start : start + comp_size]
        if len(payload) != comp_size:
            raise ValueError(f"Truncated payload: {base}")
        if comp_method == 0:
            data = payload
        elif comp_method == 8:
            data = zlib.decompress(payload, -zlib.MAX_WBITS)
        else:
            raise ValueError(f"Unsupported compression method {comp_method}: {base}")
        if len(data) != uncomp_size:
            raise ValueError(f"Uncompressed size mismatch: {base}")
        (dest_dir / base).write_bytes(data)
        extracted[base] = len(data)
    return extracted


def _fetch_zip_entries_full(
    url: str,
    wanted_names: tuple[str, ...],
    dest_dir: Path,
    ctx: ssl.SSLContext,
    marker: str = "/LunaHook/",
) -> dict[str, int]:
    """Fallback full-ZIP download if the host does not support HTTP Range."""
    wanted = set(wanted_names)
    req = urllib.request.Request(url, headers={"User-Agent": "decky-yomi/1.0"})
    with tempfile.NamedTemporaryFile(suffix=".zip", dir=dest_dir.parent, delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        total = 0
        with urllib.request.urlopen(req, context=ctx, timeout=180) as resp, open(tmp_path, "wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > LUNAHOOK_MAX_ZIP_BYTES:
                    raise ValueError("LunaHook archive exceeds size limit")
                out.write(chunk)
        extracted: dict[str, int] = {}
        with zipfile.ZipFile(tmp_path, "r") as zf:
            for info in zf.infolist():
                base = Path(info.filename).name
                if base not in wanted or marker not in info.filename:
                    continue
                if info.file_size > LUNAHOOK_MAX_ENTRY_BYTES:
                    raise ValueError(f"Archive entry exceeds size cap: {base}")
                data = zf.read(info)
                (dest_dir / base).write_bytes(data)
                extracted[base] = len(data)
        return extracted
    finally:
        tmp_path.unlink(missing_ok=True)


def _download_lunahook_cli_asset(
    url: str, target: Path, ctx: ssl.SSLContext
) -> None:
    """Download a prebuilt LunaCLI helper from GitHub Releases with PE validation."""
    req = urllib.request.Request(url, headers={"User-Agent": "decky-yomi/1.0"})
    with urllib.request.urlopen(req, context=ctx, timeout=60) as resp:
        blob = resp.read(LUNA_CLI_MAX_BYTES + 1)
    if len(blob) > LUNA_CLI_MAX_BYTES or not blob.startswith(b"MZ"):
        raise ValueError(f"Invalid or oversized LunaCLI binary at {url}")
    target.write_bytes(blob)


def get_lunahook_install_plan(
    tools_dir: Path,
    x64_url: str = LUNAHOOK_X64_ZIP,
    x86_url: str = LUNAHOOK_X86_ZIP,
    release_base: str = LUNA_CLI_RELEASE_BASE,
) -> dict[str, Any]:
    """Inspect whether LunaCLI helpers build locally or need CI release-asset downloads."""
    backend_dir = Path(__file__).resolve().parent
    src_c = backend_dir / "lunahook_cli.c"
    specs = (
        ("LunaCLI32.exe", "i686-w64-mingw32-gcc"),
        ("LunaCLI64.exe", "x86_64-w64-mingw32-gcc"),
    )
    cli_files = [exe for exe, _ in specs]
    can_compile = src_c.exists() and all(bool(shutil.which(cc)) for _, cc in specs)
    has_prebuilt = all((backend_dir / "bin" / exe).exists() for exe, _ in specs)
    if can_compile:
        cli_source = "local_compile"
        cli_urls: list[str] = []
    elif has_prebuilt:
        cli_source = "local_prebuilt"
        cli_urls = []
    else:
        cli_source = "github_release_asset"
        base = release_base.rstrip("/")
        cli_urls = [f"{base}/{exe}" for exe in cli_files] if base else []
    return {
        "dest_dir": str(Path(tools_dir) / "lunahook"),
        "cli_source": cli_source,
        "needs_cli_download": cli_source == "github_release_asset",
        "dll_files": [*LUNAHOOK_X64_DLLS, *LUNAHOOK_X86_DLLS],
        "dll_urls": [x64_url, x86_url],
        "cli_files": cli_files,
        "cli_urls": cli_urls,
    }


def _install_lunahook_cli_helpers(
    dest_dir: Path,
    ctx: Optional[ssl.SSLContext] = None,
    release_base: str = LUNA_CLI_RELEASE_BASE,
    allow_release_download: bool = False,
) -> None:
    """Compile `LunaCLI{32,64}.exe` from `backend/lunahook_cli.c`, or use local/approved CI builds."""
    backend_dir = Path(__file__).resolve().parent
    src_c = backend_dir / "lunahook_cli.c"
    specs = (
        ("LunaCLI32.exe", "i686-w64-mingw32-gcc"),
        ("LunaCLI64.exe", "x86_64-w64-mingw32-gcc"),
    )
    ssl_ctx = ctx or _ssl_context()
    for exe_name, compiler in specs:
        prebuilt = backend_dir / "bin" / exe_name
        target = dest_dir / exe_name
        cc = shutil.which(compiler)
        if cc and src_c.exists():
            subprocess.run(
                [cc, "-std=c11", "-Os", "-s", "-Wall", "-Wextra", "-Werror", str(src_c), "-o", str(target)],
                check=True,
            )
            continue
        if prebuilt.exists():
            shutil.copy2(prebuilt, target)
            continue
        if release_base:
            if not allow_release_download:
                raise PermissionError(
                    f"User confirmation required to download CI asset {exe_name} from {release_base}"
                )
            try:
                _download_lunahook_cli_asset(f"{release_base.rstrip('/')}/{exe_name}", target, ssl_ctx)
                continue
            except Exception as exc:
                raise FileNotFoundError(
                    f"Missing {exe_name}: install {compiler} or publish release assets ({exc})"
                ) from exc
        raise FileNotFoundError(f"Missing {exe_name} and no {compiler} available to build it")


def install_lunahook_sync(
    tools_dir: Path,
    x64_url: str = LUNAHOOK_X64_ZIP,
    x86_url: str = LUNAHOOK_X86_ZIP,
    allow_cli_download: bool = False,
) -> dict[str, Any]:
    """Download LunaHook/LunaHost x86 & x64 DLLs from LunaTranslator and stage CLI hosts."""
    tools_dir = Path(tools_dir)
    plan = get_lunahook_install_plan(tools_dir, x64_url=x64_url, x86_url=x86_url)
    if plan["needs_cli_download"] and not allow_cli_download:
        return {
            "installed": False,
            "requires_confirmation": True,
            "plan": plan,
        }
    dest_dir = tools_dir / "lunahook"
    staging = tools_dir / "lunahook.staging"
    tools_dir.mkdir(parents=True, exist_ok=True)
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True, exist_ok=True)
    ctx = _ssl_context()
    try:
        for url, wanted in (
            (x64_url, LUNAHOOK_X64_DLLS),
            (x86_url, LUNAHOOK_X86_DLLS),
        ):
            try:
                got = _fetch_zip_entries_range(url, wanted, staging, ctx)
            except Exception:
                got = _fetch_zip_entries_full(url, wanted, staging, ctx)
            missing = [name for name in wanted if name not in got]
            if missing:
                raise FileNotFoundError(f"Missing LunaHook binaries in archive: {missing}")

        _install_lunahook_cli_helpers(staging, ctx=ctx, allow_release_download=allow_cli_download)
        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        os.replace(staging, dest_dir)
        return {
            "installed": is_lunahook_installed(tools_dir),
            "backend": "lunahook",
            "path": str(dest_dir),
        }
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def install_textractor_sync(tools_dir: Path, url: str = TEXTRACTOR_RELEASE_ZIP) -> dict[str, Any]:
    """Download and extract Textractor v5.2.0 into `<tools_dir>/textractor`."""
    tools_dir = Path(tools_dir)
    dest_dir = tools_dir / "textractor"
    tools_dir.mkdir(parents=True, exist_ok=True)
    ctx = _ssl_context()
    req = urllib.request.Request(url, headers={"User-Agent": "decky-yomi/1.0"})
    with tempfile.NamedTemporaryFile(suffix=".zip", dir=tools_dir, delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        total = 0
        with urllib.request.urlopen(req, context=ctx, timeout=120) as resp, open(tmp_path, "wb") as out:
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > TEXTRACTOR_MAX_ZIP_BYTES:
                    raise ValueError("Textractor archive exceeds size limit")
                out.write(chunk)

        staging = tools_dir / "textractor.staging"
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(tmp_path, "r") as zf:
            for info in zf.infolist():
                rel = Path(info.filename)
                if rel.is_absolute() or ".." in rel.parts:
                    raise ValueError(f"Unsafe zip entry: {info.filename}")
                target = (staging / rel).resolve()
                if not str(target).startswith(str(staging.resolve())):
                    raise ValueError(f"Zip slip rejected: {info.filename}")
            zf.extractall(staging)

        if dest_dir.exists():
            shutil.rmtree(dest_dir, ignore_errors=True)
        os.replace(staging, dest_dir)
        return {"installed": is_textractor_installed(tools_dir), "path": str(dest_dir)}
    finally:
        tmp_path.unlink(missing_ok=True)


def _deck_user_cmd_prefix(wineprefix: Path) -> tuple[list[str], dict[str, str]]:
    """Run Wine as the Wine prefix owner (or `deck`) when PluginLoader executes as root."""
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "WINEPREFIX": str(wineprefix),
        "WINEDEBUG": "-all",
    }
    if os.geteuid() == 0:
        pw = None
        for probe in (wineprefix, wineprefix.parent):
            try:
                uid = probe.stat().st_uid
                if uid != 0:
                    pw = pwd.getpwuid(uid)
                    break
            except (OSError, KeyError):
                continue
        if pw is None:
            try:
                pw = pwd.getpwnam("deck")
            except KeyError:
                pw = None
        if pw is not None:
            env["HOME"] = pw.pw_dir
            env["XDG_RUNTIME_DIR"] = f"/run/user/{pw.pw_uid}"
            return ["runuser", "-u", pw.pw_name, "--"], env
    return [], env


class ProtonTextractorRunner:
    """Manage a LunaHook or Textractor CLI session attached to a Proton game."""

    def __init__(
        self,
        *,
        tools_dir: Path,
        socket_path: Path,
        wine_bin: str,
        compat_data_path: str,
        exe_path: str,
        pe_arch: str = "x86",
        selected_thread_id: str = "",
        hook_code: str = "",
        prefer_backend: str = "auto",
        log: Any = None,
    ):
        self.tools_dir = Path(tools_dir)
        self.publisher = SocketPublisher(socket_path)
        self.wine_bin = wine_bin
        self.wineprefix = Path(compat_data_path) / "pfx"
        self.exe_name = Path(exe_path).name
        self.cli_path, self.backend_name = resolve_proton_hook_cli(
            self.tools_dir, pe_arch or "x86", prefer_backend=prefer_backend
        )
        self.selected_thread_id = selected_thread_id
        self.hook_code = hook_code.strip()
        self.log = log or logger

        self.win_pid: Optional[int] = None
        self.threads: dict[str, TextractorThread] = {}
        self.active_thread_id: str = selected_thread_id
        self.detected_engine: str = ""
        self.last_error: str = ""
        self._last_published_text: str = ""
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._tasks: list[asyncio.Task] = []
        self._running = False
        self._initial_hook_sent = False

    async def _find_windows_pid(self) -> Optional[int]:
        prefix, env = _deck_user_cmd_prefix(self.wineprefix)
        cmd = [*prefix, self.wine_bin, "cmd", "/c", "tasklist", "/FO", "CSV", "/NH"]
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=8.0)
        except Exception as exc:
            self.last_error = f"tasklist failed: {exc}"
            return None
        decoded = out.decode("utf-8", errors="ignore")
        return parse_tasklist_csv(decoded, self.exe_name)

    async def start(self) -> bool:
        if not self.cli_path.exists():
            self.last_error = f"{self.cli_path.name} not installed"
            return False
        if not self.wineprefix.is_dir() or not Path(self.wine_bin).exists():
            self.last_error = "Proton wine binary or prefix missing"
            return False

        win_pid = await self._find_windows_pid()
        if win_pid is None:
            self.last_error = f"Could not find Windows PID for {self.exe_name}"
            return False
        self.win_pid = win_pid

        prefix, env = _deck_user_cmd_prefix(self.wineprefix)
        cmd = [*prefix, self.wine_bin, str(self.cli_path)]
        self._proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
        )
        self._running = True
        self._initial_hook_sent = False
        if self._proc.stdin:
            self._proc.stdin.write(f"attach -P{win_pid}\n".encode("utf-16-le"))
            await self._proc.stdin.drain()

        self._tasks = [
            asyncio.create_task(self._read_loop()),
            asyncio.create_task(self._heartbeat_loop()),
        ]
        return True

    async def apply_hook_code(self, hook_code: str) -> bool:
        code = (hook_code or "").strip()
        self.hook_code = code
        if not code or not self._proc or not self._proc.stdin or self.win_pid is None:
            return False
        self._proc.stdin.write(f"{code} -P{self.win_pid}\n".encode("utf-16-le"))
        await self._proc.stdin.drain()
        return True

    def select_thread(self, thread_id: str) -> None:
        self.selected_thread_id = thread_id
        self.active_thread_id = thread_id
        th = self.threads.get(thread_id)
        if th and th.last_text.strip():
            self.publisher.publish("visible", th.last_text)

    def _on_parsed_line(self, thread_id: str, hook_name: str, text: str) -> None:
        cleaned = _clean_extracted_text(text)
        if not cleaned:
            return
        had_controls = cleaned != text.strip()
        now = time.monotonic()

        th = self.threads.get(thread_id)
        if th is None:
            th = TextractorThread(
                thread_id=thread_id,
                hook_name=hook_name,
                last_text=cleaned,
                last_updated_at=now,
            )
            if len(self.threads) < 32:
                self.threads[thread_id] = th
        else:
            # Skip sub-chunk suffix fragments (e.g. post-ruby segments of the same line)
            if (
                had_controls
                and len(cleaned) < len(th.last_text)
                and th.last_text.endswith(cleaned)
                and (now - th.last_updated_at) < 5.0
            ):
                th.updates += 1
                return
            th.last_text = cleaned
            th.last_updated_at = now
        th.updates += 1
        is_jp = bool(_JP_CHAR_RE.search(cleaned))
        if is_jp:
            th.jp_hits += 1
        stuttered = is_jp and _has_hook_stutter(cleaned)
        if stuttered:
            th.stutter_hits += 1

        if self.selected_thread_id:
            if thread_id == self.selected_thread_id:
                self._publish_visible(hook_name, cleaned)
            return

        # Auto-select best clean Japanese thread (never let stuttered glyph hooks hijack)
        score = _score_text(cleaned, hook_name)
        if score == 0:
            return
        cur = self.threads.get(self.active_thread_id)
        if th.stutter_hits > 0:
            if cur and cur.stutter_hits == 0 and cur.jp_hits > 0:
                return
            score = 1
        cur_score = (
            1
            if (cur and cur.stutter_hits > 0)
            else (_score_text(cur.last_text, cur.hook_name) if cur else 0)
        )
        cur_stale = bool(cur and (now - cur.last_updated_at) > 0.8 and score > 1 and th.stutter_hits == 0)
        if (
            not self.active_thread_id
            or thread_id == self.active_thread_id
            or (cur and cur.stutter_hits > 0 and th.stutter_hits == 0)
            or score >= cur_score
            or (cur_stale and _hook_bonus(hook_name) >= _hook_bonus(cur.hook_name))
        ):
            self.active_thread_id = thread_id
            self._publish_visible(hook_name, cleaned)

    def _publish_visible(self, hook_name: str, text: str) -> None:
        tag = "LunaHook" if self.backend_name == "lunahook" else "Textractor"
        ok = self.publisher.publish("visible", text)
        if not ok:
            self.log.warning(f"[{tag}] Failed to publish line on {self.publisher.socket_path}")
        elif text != self._last_published_text:
            self._last_published_text = text
            self.log.info(f"[{tag}] Published ({hook_name}): {text[:48]!r}")

    async def _read_loop(self) -> None:
        assert self._proc and self._proc.stdout
        decoder = codecs.getincrementaldecoder("utf-16-le")(errors="replace")
        buf = ""
        try:
            while self._running:
                chunk = await self._proc.stdout.read(4096)
                if not chunk:
                    break
                buf += decoder.decode(chunk)
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    if "Textractor:" in line or "LunaHook:" in line:
                        tag = "LunaHook" if "LunaHook:" in line else "Textractor"
                        if "LunaHook: engine:" in line:
                            self.detected_engine = line.split("LunaHook: engine:", 1)[1].strip()
                        if (
                            "pipe connected" in line
                            or "process disconnected" in line
                            or "engine:" in line
                            or "UserHook" in line
                            or "failed" in line.lower()
                            or "error" in line.lower()
                        ):
                            self.log.info(f"[{tag}] {line.strip()}")
                        if "process disconnected" in line:
                            self._running = False
                            break
                        if (
                            "pipe connected" in line
                            and self.hook_code
                            and not self._initial_hook_sent
                        ):
                            self._initial_hook_sent = True
                            await self.apply_hook_code(self.hook_code)
                    parsed = parse_textractor_line(line)
                    if parsed:
                        if parsed[0] not in self.threads:
                            tag = "LunaHook" if self.backend_name == "lunahook" else "Textractor"
                            self.log.info(f"[{tag}] Discovered thread {parsed[1]} ({parsed[0]})")
                        self._on_parsed_line(*parsed)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            self.last_error = str(exc)
        finally:
            self._running = False
            if self._proc and self._proc.stdin:
                try:
                    self._proc.stdin.close()
                except Exception:
                    pass
            self.publisher.close()

    async def _heartbeat_loop(self) -> None:
        try:
            while self._running and self._proc and self._proc.returncode is None:
                await asyncio.sleep(1.0)
                if not self._running:
                    break
                try:
                    self.publisher.heartbeat()
                except Exception as exc:
                    self.log.warning(f"[{self.backend_name}] Heartbeat failed: {exc}")
        except asyncio.CancelledError:
            pass

    def status(self) -> dict[str, Any]:
        return {
            "running": self._running and bool(self._proc and self._proc.returncode is None),
            "backend": self.backend_name,
            "detected_engine": self.detected_engine,
            "win_pid": self.win_pid,
            "active_thread_id": self.active_thread_id,
            "selected_thread_id": self.selected_thread_id,
            "last_error": self.last_error,
            "threads": [
                {
                    "thread_id": th.thread_id,
                    "hook_name": th.hook_name,
                    "preview": th.last_text[:40],
                    "jp_hits": th.jp_hits,
                }
                for th in list(self.threads.values())[:12]
            ],
        }

    async def stop(self) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._tasks = []
        if self._proc and self._proc.returncode is None:
            try:
                if self._proc.stdin:
                    if self.win_pid is not None:
                        self._proc.stdin.write(f"detach -P{self.win_pid}\n".encode("utf-16-le"))
                        await self._proc.stdin.drain()
                    self._proc.stdin.close()
            except Exception:
                pass
            try:
                await asyncio.wait_for(self._proc.wait(), timeout=1.5)
            except Exception:
                try:
                    self._proc.terminate()
                    await asyncio.wait_for(self._proc.wait(), timeout=1.5)
                except Exception:
                    try:
                        self._proc.kill()
                    except Exception:
                        pass
        self._proc = None
        self.publisher.close()
