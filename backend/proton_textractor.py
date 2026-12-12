"""Proton / Wine hook runner and installer for Windows games.

Runs LunaHook (`LunaCLI{32,64}.exe`) or Textractor CLI inside the target game's
Proton Wine prefix as the owning user (`deck` when PluginLoader runs as root)
and forwards extracted Japanese dialogue lines to Decky Yomi's
`live-dialogue/<app_id>.sock`.
"""
from __future__ import annotations

import asyncio
import codecs
from collections import deque
import csv
from dataclasses import dataclass, field
import json
import hashlib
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
from backend.text_source import boot_time
from backend.dialogue import Consensus, dakuten_folded_bigram_containment, dice, pairs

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
_TAG_PATH = Path(__file__).with_name("LunaCLI.tag")
_RELEASE_TAG = _TAG_PATH.read_text("ascii").strip() if _TAG_PATH.is_file() else ""
LUNA_CLI_RELEASE_BASE = "https://github.com/Apex-94/decky-yomi/releases/" + (
    f"download/{_RELEASE_TAG}" if re.fullmatch(r"v[0-9A-Za-z._-]+", _RELEASE_TAG) else "latest/download"
)
LUNA_CLI_MAX_BYTES = 512 * 1024
LUNAHOOK_X64_DLLS = (
    "LunaHost64.dll",
    "LunaHook64.dll",
    "LunaHook32.dll",
    "BakinClrHelper.dll",
    "LunaTmpFontLoader.dll",
)
LUNAHOOK_X86_DLLS = ("LunaHost32.dll",)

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
# Generic multi-engine markup & control-byte stripping patterns:
# - Chunsoft/428 inline ruby/opcode markers (..., [%])
# - HTML / Unity RichText / ruby tags (<color=...>, <b>, <rt>...</rt>, <size=...>)
# - Ren'Py / engine brace tags ({w}, {color=#fff}, etc.) while preserving Japanese 「」『』（）【】
_RUBY_TAG_RE = re.compile(r"\x02\x1c.*?\x02\x1d")
_END_OPCODE_RE = re.compile(r"\x02[\x1b\x1f%].*$")
_HTML_RT_RE = re.compile(r"<rt\b[^>]*>.*?</rt>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"</?[A-Za-z][A-Za-z0-9_-]{0,15}(?:[\s=][^<>]{0,48})?>")
_BRACE_TAG_RE = re.compile(r"\{[^{}]{1,40}\}")
_CTRL_CHAR_RE = re.compile(r"[\x00-\x09\x0b-\x1f\x7f]")


def _clean_extracted_text(raw: str) -> str:
    """Generic multi-engine text sanitizer for live hook streams.

    Strips binary script opcodes, furigana `<rt>` annotations, Unity/HTML rich
    text tags, brace formatting codes, and non-printable control characters
    while preserving real Japanese dialogue punctuation and line breaks.
    """
    text = _END_OPCODE_RE.sub("", raw)
    text = _RUBY_TAG_RE.sub("", text)
    text = _HTML_RT_RE.sub("", text)
    text = _HTML_TAG_RE.sub("", text)
    text = _BRACE_TAG_RE.sub("", text)
    text = _CTRL_CHAR_RE.sub("", text)
    return text.replace("\u2028", "\n").strip()


_RUBY_SPAN = re.compile(
    r"<ruby>(?:<rb>)?([^<]+)(?:</rb>)?<rt>([^<]+)</rt></ruby>"
    r"|\x02\x1c\x01?([^\x02]+)\x02\x1d\x01?([^\x02]+)\x02\x01", re.I
)


def extract_ruby(raw, cleaned):
    spans = []
    for match in _RUBY_SPAN.finditer(raw):
        base, reading, alt_reading, alt_base = match.groups()
        base, reading = base or alt_base, reading or alt_reading
        end = len(_clean_extracted_text(raw[:match.end()]))
        start = end - len(base)
        if start >= 0 and cleaned[start:end] == base:
            spans.append(dict(start=start, end=end, reading=reading))
        if len(spans) >= 128:
            break
    return spans


class HookProfileStore:
    """Per-game hook preferences scoped to a detected executable fingerprint.

    The fingerprint samples the executable header. A matching fingerprint
    alone cannot prove that the rest of the executable is unchanged.
    """

    def __init__(self, path: Path):
        self.path = Path(path)

    def _load_all(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            return raw if isinstance(raw, dict) else {}
        except Exception as exc:
            logger.warning("Failed to load hook profiles %s: %s", self.path.name, exc)
            return {}

    def _save_all(self, data: dict[str, dict[str, Any]]) -> None:
        try:
            self.path.parent.mkdir(mode=0o700, exist_ok=True)
            tmp = self.path.with_suffix(".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self.path)
        except Exception as exc:
            logger.warning("Failed to save hook profiles %s: %s", self.path.name, exc)

    def get(self, app_id: str, exe_fingerprint: str = "") -> Optional[dict[str, Any]]:
        """Return cached profile for `app_id`, invalidating stale binary fingerprints."""
        if not app_id:
            return None
        entry = self._load_all().get(app_id)
        if not isinstance(entry, dict):
            return None
        saved_fp = str(entry.get("exe_fingerprint") or "")
        # Missing build identity also prevents reuse on a known build.
        if exe_fingerprint and saved_fp != exe_fingerprint:
            logger.info(
                "Invalidating stale hook profile for app %s (fingerprint %s -> %s)",
                app_id, saved_fp, exe_fingerprint,
            )
            return None
        return entry

    def save(
        self,
        app_id: str,
        *,
        exe_fingerprint: Optional[str] = None,
        exe_name: Optional[str] = None,
        hook_code: Optional[str] = None,
        thread_id: Optional[str] = None,
        hook_name: Optional[str] = None,
        speaker_thread_id: Optional[str] = None,
        manual: Optional[bool] = None,
    ) -> dict[str, Any]:
        """Persist a verified hook/thread profile atomically with 0600 permissions.

        Every optional field defaults to `None` so partial updates (e.g. saving a
        hook code from `send_textractor_hook`) never clobber previously learned
        fields like `speaker_thread_id` or `exe_fingerprint`.
        """
        data = self._load_all()
        existing = data.get(app_id) if isinstance(data.get(app_id), dict) else {}
        if exe_fingerprint is not None and existing.get("exe_fingerprint") != exe_fingerprint:
            existing = {}
        entry = dict(existing)
        if exe_fingerprint is not None and exe_fingerprint != "":
            entry["exe_fingerprint"] = exe_fingerprint
        else:
            entry.setdefault("exe_fingerprint", "")
        if exe_name is not None and exe_name != "":
            entry["exe_name"] = exe_name
        else:
            entry.setdefault("exe_name", "")
        if hook_code is not None:
            entry["hook_code"] = hook_code
        else:
            entry.setdefault("hook_code", "")
        if thread_id is not None:
            entry["thread_id"] = thread_id
        else:
            entry.setdefault("thread_id", "")
        if hook_name is not None:
            entry["hook_name"] = hook_name
        else:
            entry.setdefault("hook_name", "")
        if speaker_thread_id is not None:
            entry["speaker_thread_id"] = speaker_thread_id
        else:
            entry.setdefault("speaker_thread_id", "")
        if manual is not None:
            entry["manual"] = manual
        entry["updated_at"] = round(time.time(), 2)
        data[app_id] = entry
        self._save_all(data)
        return entry


@dataclass
class TextractorThread:
    """Per-thread rolling telemetry used by the causal dialogue correlator."""
    thread_id: str
    hook_name: str
    last_text: str
    ruby: list = field(default_factory=list)
    jp_hits: int = 0
    stutter_hits: int = 0
    updates: int = 0
    last_updated_at: float = 0.0
    # Causal button-advance correlation counters (populated by `record_advance_event`)
    burst_count: int = 0
    causal_burst_hits: int = 0
    unique_burst_count: int = 0
    last_burst_text: str = ""
    last_burst_at: float = 0.0
    matched_advance_ids: set[int] = field(default_factory=set)
    # Fuzzy OCR tie-breaker score (0.0 if not yet verified against screen OCR)
    ocr_match_score: float = 0.0
    screen_similarity: Optional[int] = None
    # Only settled lines count. Prefixes in a typewriter burst are one line.
    samples: deque = field(default_factory=lambda: deque(maxlen=6))
    advance: int = 0
    unread: deque = field(default_factory=lambda: deque(maxlen=6))

    @property
    def display_hook(self) -> bool:
        return ":Text:set_text:" in self.thread_id or ":TMP_Text:set_text:" in self.thread_id

    @property
    def helper_hook(self) -> bool:
        return any(name in self.thread_id for name in (
            ":System:String:Substring:", ":System:String:op_", ":MultiByteToWideChar:"
        ))

    @property
    def label(self) -> str:
        # Unity labels many unrelated methods JIT. Keep address + context
        # for this session, without including hook payloads in match logs.
        parts = self.thread_id.split(":", 2)
        if len(parts) >= 2 and all(re.fullmatch(r"[0-9A-Fa-f]{1,16}", v) for v in parts[:2]):
            return "/".join(parts[:2])
        return hashlib.sha256(self.thread_id.encode()).hexdigest()[:8]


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
    """Find the Windows PID for `exe_name` from `tasklist /FO CSV /NH` output.

    Uses exact case-insensitive basename matching first and only falls back to
    truncated 25-char tasklist column matching (Windows `tasklist` truncates
    image names at 25 chars) when the candidate name is >= 24 chars, preventing
    short launcher names from accidentally matching unrelated processes.
    """
    target = exe_name.lower()
    exact_pid: Optional[int] = None
    truncated_pid: Optional[int] = None
    reader = csv.reader(io.StringIO(output))
    for row in reader:
        if len(row) < 2:
            continue
        name = row[0].strip().lower()
        pid_str = row[1].strip()
        if not pid_str.isdecimal():
            continue
        pid = int(pid_str)
        if name == target:
            exact_pid = pid
        elif len(name) >= 24 and target.startswith(name.removesuffix(".exe")):
            truncated_pid = pid
    return exact_pid if exact_pid is not None else truncated_pid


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
    """Base linguistic quality score for a single Japanese candidate utterance."""
    jp = len(_JP_CHAR_RE.findall(text))
    if jp == 0:
        return 0
    if _has_hook_stutter(text):
        return 1
    compact = _WHITESPACE_RE.sub("", text)
    # Penalize massive script-preload blobs (>240 chars) so they don't beat real dialogue.
    if len(compact) > 240:
        return 5 + _hook_bonus(hook_name) // 4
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
    manifest = Path(__file__).with_name("LunaCLI.sha256")
    if not manifest.is_file():
        raise ValueError("Missing release checksums. Install a release ZIP or build helpers locally.")
    hashes = {name: digest for digest, name in
              (row.split() for row in manifest.read_text("ascii").splitlines() if row.strip())}
    if hashes.get(target.name) != hashlib.sha256(blob).hexdigest():
        raise ValueError("LunaCLI checksum mismatch")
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
        "has_checksums": (backend_dir / "LunaCLI.sha256").is_file(),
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
        exe_fingerprint: str = "",
        selected_thread_id: str = "",
        preferred_hook_name: str = "",
        hook_code: str = "",
        prefer_backend: str = "auto",
        log: Any = None,
        require_verification: bool = False,
        saved_thread: str = "",
        remember_thread=None,
    ):
        self.tools_dir = Path(tools_dir)
        self.publisher = SocketPublisher(socket_path)
        self.wine_bin = wine_bin
        self.wineprefix = Path(compat_data_path) / "pfx"
        self.exe_name = Path(exe_path).name
        self.exe_fingerprint = exe_fingerprint
        self.cli_path, self.backend_name = resolve_proton_hook_cli(
            self.tools_dir, pe_arch or "x86", prefer_backend=prefer_backend
        )
        # JIT describes a runtime, not a unique hook. A saved address can
        # move between launches, so verify again instead of taking the first JIT.
        if preferred_hook_name == "JIT":
            selected_thread_id = preferred_hook_name = ""
        self.selected_thread_id = selected_thread_id
        # ASLR-stable hook name fallback (raw thread_id addresses shift across launches)
        self.preferred_hook_name = preferred_hook_name
        self.hook_code = hook_code.strip()
        self.log = log or logger

        self.win_pid: Optional[int] = None
        self.require_verification = require_verification
        self.saved_thread = saved_thread
        self.remember_thread = remember_thread
        self.detected = ""
        self.preview_thread = ""
        self._settle_timer = None
        self._pending_lines = set()
        self.consensus = Consensus()
        self.threads: dict[str, TextractorThread] = {}
        self.active_thread_id: str = selected_thread_id
        self.speaker_thread_id: str = ""
        self.detected_engine: str = ""
        self.last_error: str = ""
        self._last_published_text: str = ""
        self._published_at = 0.0
        # Rolling queue of `(advance_seq, monotonic_ts)` recorded when the player
        # presses Confirm/Advance (A / R1 / Enter), used for causal thread locking.
        self._advance_events: deque[tuple[int, float]] = deque(maxlen=16)
        self._advance_seq: int = 0
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._tasks: list[asyncio.Task] = []
        self._running = False
        self._initial_hook_sent = False
        self._stdout_decoder = codecs.getincrementaldecoder("utf-16-le")(errors="replace")
        self._stdout_buf: str = ""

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

    async def _readline_utf16(self, timeout: float = 3.0) -> Optional[str]:
        """Read one UTF-16LE line from `_proc.stdout`, preserving leftover bytes in `_stdout_buf`."""
        if not self._proc or not self._proc.stdout:
            return None
        deadline = time.monotonic() + timeout
        while "\n" not in self._stdout_buf:
            rem = deadline - time.monotonic()
            if rem <= 0:
                return None
            try:
                chunk = await asyncio.wait_for(self._proc.stdout.read(4096), timeout=rem)
            except asyncio.TimeoutError:
                return None
            if not chunk:
                return None
            self._stdout_buf += self._stdout_decoder.decode(chunk)
        line, self._stdout_buf = self._stdout_buf.split("\n", 1)
        return line.strip("\r")

    async def start(self) -> bool:
        if not self.cli_path.exists():
            self.last_error = f"{self.cli_path.name} not installed"
            return False
        if not self.wineprefix.is_dir() or not Path(self.wine_bin).exists():
            self.last_error = "Proton wine binary or prefix missing"
            return False

        prefix, env = _deck_user_cmd_prefix(self.wineprefix)
        self._stdout_decoder = codecs.getincrementaldecoder("utf-16-le")(errors="replace")
        self._stdout_buf = ""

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

        # Negotiate `attach-exe` capability from the CLI's Usage banner so older
        # prebuilt LunaCLI binaries (and TextractorCLI) transparently fall back
        # to `_find_windows_pid` + `attach -P<pid>` instead of exiting on unknown syntax.
        banner = await self._readline_utf16(timeout=3.0) or ""
        supports_attach_exe = (
            self.backend_name == "lunahook"
            and bool(self.exe_name)
            and "attach-exe" in banner
        )

        if supports_attach_exe and self._proc.stdin:
            self._proc.stdin.write(f"attach-exe {self.exe_name}\n".encode("utf-16-le"))
            await self._proc.stdin.drain()
            # Wait synchronously for `resolved_pid:<pid>` (or error) so `self.win_pid`
            # is populated before start() returns and failures are surfaced immediately.
            probe_deadline = time.monotonic() + 3.0
            while time.monotonic() < probe_deadline:
                line = await self._readline_utf16(timeout=max(0.1, probe_deadline - time.monotonic()))
                if line is None:
                    break
                if "LunaHook: resolved_pid:" in line:
                    pid_tok = line.split("LunaHook: resolved_pid:", 1)[1].strip()
                    if pid_tok.isdecimal():
                        self.win_pid = int(pid_tok)
                        break
                if "attach-exe failed" in line:
                    self.last_error = f"Could not find Windows PID for {self.exe_name}"
                    await self.stop()
                    return False
                if "pipe connected" in line:
                    break
            if self.win_pid is None:
                self.last_error = f"Could not resolve Windows PID for {self.exe_name}"
                await self.stop()
                return False
        else:
            win_pid = await self._find_windows_pid()
            if win_pid is None:
                self.last_error = f"Could not find Windows PID for {self.exe_name}"
                await self.stop()
                return False
            self.win_pid = win_pid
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

    def record_advance_event(self, ts: Optional[float] = None) -> int:
        """Record a player dialogue-advance input (e.g. A / R1 / Enter press).

        Opens a `[+20 ms, +600 ms]` causal window; threads that consistently
        emit *new, non-stuttered* Japanese lines inside these windows while
        staying quiet when idle are promoted automatically over HUD/preload
        threads without requiring OCR or manual thread selection.
        """
        if self._running and self._last_published_text:
            # Invalidate the old snapshot until the next emission. An advance
            # can repeat the same sentence, so its occurrence ID must change.
            self._clear_visible()
            self.consensus.probable = ""
        self._pending_lines.clear()
        self._advance_seq += 1
        self._advance_events.append((self._advance_seq, time.monotonic() if ts is None else ts))
        return self._advance_seq

    def has_selection(self) -> bool:
        return bool(self.selected_thread_id or self.consensus.choice or self.detected or self.preview_thread)

    def _saved_match(self, th):
        # Compare context + method, never an address or the generic JIT label.
        _, sep, signature = th.thread_id.partition(":")
        return bool(sep and signature and self.saved_thread.partition(":")[2] == signature)

    def _live_rank(self, th):
        lines = {text for text, _ in th.samples}
        advances = {seq for _, seq in th.samples if seq}
        if not lines or th.helper_hook or th.thread_id == self.speaker_thread_id:
            return 0
        if len(th.samples) >= 4 and len(lines) * 2 < len(th.samples):
            return 0
        return (30 * th.display_hook + 20 * self._saved_match(th)
                + 15 * min(3, len(advances)) + 5 * len(lines)
                + min(15, max(len(line) for line in lines)))

    def forget_unread(self):
        self._pending_lines.clear()
        for th in self.threads.values():
            th.unread.clear()

    def _settle_lines(self):
        self._settle_timer = None
        pending, self._pending_lines = self._pending_lines, set()
        if not self._running or self.selected_thread_id or self.consensus.confirmed or self.detected:
            return
        now = time.monotonic()
        settled = set()
        for key in pending:
            th = self.threads[key]
            if now - th.last_updated_at < 0.20:
                self._pending_lines.add(key)
                continue
            line = th.last_text
            if (not 1 <= len(line) <= 240 or not _JP_CHAR_RE.search(line)
                    or _has_hook_stutter(line) or th.helper_hook):
                continue
            # The settle timer already coalesces typewriter bursts. A later
            # sentence may begin with the entire previous answer (e.g. はい).
            if not th.unread or line != th.unread[-1]:
                th.unread.append(line)
            if len(line) < 4 or len(_JP_CHAR_RE.findall(line)) < 3:
                if th.display_hook:
                    settled.add(key)
                continue
            if th.samples and line.startswith(th.samples[-1][0]):
                th.samples.pop()
            th.samples.append((line, th.advance))
            settled.add(key)
        if self._pending_lines:
            self._settle_timer = asyncio.get_running_loop().call_later(0.25, self._settle_lines)
        if not settled:
            return
        # A display setter and its helper can agree on the first visible line.
        # Publish just that occurrence. Keep learning before saving a preference.
        displays = [th for th in self.threads.values() if th.display_hook
                    and now - th.last_updated_at < 4 and _JP_CHAR_RE.search(th.last_text)]
        if len(displays) == 1 and not self.consensus.choice:
            display = displays[0]
            corroborated = any(
                ":System:String:Substring:" in other.thread_id
                and other.last_text == display.last_text
                and abs(other.last_updated_at - display.last_updated_at) < 0.6
                for other in self.threads.values()
            )
            if (corroborated and display.thread_id in settled and len(display.samples) < 2
                    and not (display.samples and self._saved_match(display))):
                self.preview_thread = self.active_thread_id = display.thread_id
                self.log.info(f"Live first line from {display.label} (provisional)")
                self._publish_visible(display.hook_name, display.last_text)
                return
        ranked = sorted(((self._live_rank(th), key) for key, th in self.threads.items()
                         if now - th.last_updated_at < 4), reverse=True)
        if not ranked or not ranked[0][0]:
            return
        score, key = ranked[0]
        th = self.threads[key]
        if key not in settled or th.last_text != th.samples[-1][0]:
            return
        if len(ranked) > 1 and score - ranked[1][0] < 15:
            return
        distinct = {line for line, _ in th.samples}
        advances = {seq for _, seq in th.samples if seq}
        # Require changing, sentence-like text. A saved profile still has to
        # produce fresh Japanese and compete against this session's threads.
        dialogue = sum(len(line) >= 8 or line.endswith(tuple("。！？!?」』")) for line in distinct)
        if not dialogue or not (
            (self._saved_match(th) and (advances or th.display_hook))
            or (len(distinct) >= 2 and (th.display_hook or len(advances) >= 2))
            or dialogue >= 3
        ):
            return
        self.preview_thread = ""
        self.detected = self.active_thread_id = key
        self.consensus.probable = ""
        self.log.info(f"Live auto selected {th.label} lines={len(distinct)} advances={len(advances)}")
        self._publish_visible(th.hook_name, th.last_text)
        if self.remember_thread:
            self.remember_thread(th)

    def select_thread(self, thread_id: str) -> None:
        self.preview_thread = self.detected = self.saved_thread = ""
        self._pending_lines.clear()
        for candidate in self.threads.values():
            candidate.samples.clear()
        self.consensus = Consensus()
        self.preferred_hook_name = ""
        self.selected_thread_id = thread_id
        self.active_thread_id = thread_id
        if not thread_id:
            self.forget_unread()
            self._clear_visible()
        th = self.threads.get(thread_id)
        if th and th.last_text.strip():
            self._publish_visible(th.hook_name, th.last_text)

    def candidates(self):
        return {key: th.last_text for key, th in self.threads.items()
                if 0 < len(th.last_text) <= 512 and _JP_CHAR_RE.search(th.last_text)
                and not _has_hook_stutter(th.last_text)}

    def match_thread_with_ocr(self, ocr_text: str, snapshot=None) -> Optional[str]:
        if self.selected_thread_id:
            return self.selected_thread_id
        current = self.candidates()
        no_candidates = not current or snapshot == {}
        for th in self.threads.values():
            th.screen_similarity = None
            th.ocr_match_score = 0.0
        if snapshot is not None:
            # Only score text that stayed stable throughout the capture.
            current = {key: text for key, text in current.items() if snapshot.get(key) == text}
        if not current or (snapshot is not None and self.consensus.choice
                           and self.consensus.choice not in current):
            self.consensus.reason = ("No eligible Japanese lines at capture" if no_candidates
                                     else "Text changed during capture. Verify again.")
            self.log.info(f"Dialogue OCR: {self.consensus.reason} (threads={len(self.threads)})")
            return None
        screen = pairs(ocr_text)
        for key, candidate in current.items():
            th = self.threads[key]
            th.ocr_match_score = dakuten_folded_bigram_containment(ocr_text, candidate)
            th.screen_similarity = round(100 * dice(screen, pairs(candidate)))
        # Unity can emit the same line from String.Substring and Text.set_text.
        # Count it once, keeping the display hook. Never merge distinct strings
        # (even when OCR normalization gives them identical scores) or UI hooks.
        displayed = {line for key, line in current.items()
                     if ":UnityEngine.UI:Text:set_text:" in key and key.endswith(":JIT:UNITY")}
        evidence = {key: line for key, line in current.items()
                    if not (line in displayed and ":System:String:Substring:" in key
                            and key.endswith(":JIT:UNITY"))}
        choice = self.consensus.observe(ocr_text, evidence)
        scores = " ".join(f"{self.threads[k].label}={self.threads[k].screen_similarity}%" for k in current)
        selected = self.threads[choice].label if choice else "none"
        self.log.info(f"Dialogue OCR: {self.consensus.reason} selected={selected} similarity={scores}")
        if choice:
            self.preview_thread = self.detected = ""
            self.active_thread_id = choice
            if self.consensus.confirmed and self.remember_thread:
                self.remember_thread(self.threads[choice])
            th = self.threads[choice]
            self._publish_visible(th.hook_name, th.last_text)
        elif self._last_published_text and not self.detected:
            self._clear_visible()
        return choice

    def _thread_rank_score(self, th: TextractorThread, now: float) -> float:
        """Compute composite universal rank for a candidate hook thread.

        Combines:
          1. Base linguistic quality (Japanese char count, bigram diversity,
             non-stutter, penalty on >240-char scene-preload dumps).
          2. Causal button-advance correlation (precision * recall across recent
             `record_advance_event` inputs—heavily rewards threads that fire
             exclusively when the player advances dialogue).
          3. Fuzzy OCR verification boost if `match_thread_with_ocr` ran.
        """
        base = float(_score_text(th.last_text, th.hook_name))
        if base <= 1.0 or th.stutter_hits > 0:
            return 1.0 if base > 0 else 0.0

        # Penalize noisy HUD/timer threads that repeat identical text over and over
        uniqueness = (th.unique_burst_count / th.burst_count) if th.burst_count > 0 else 1.0
        if th.burst_count >= 4 and uniqueness < 0.35:
            return 2.0

        # Causal button-advance correlation (active when player presses exist in last 30s)
        recent_adv = [ev for ev in self._advance_events if (now - ev[1]) <= 30.0]
        causal_bonus = 0.0
        if recent_adv and th.burst_count > 0:
            precision = th.causal_burst_hits / th.burst_count
            recent_ids = {ev[0] for ev in recent_adv}
            recall = len(th.matched_advance_ids & recent_ids) / len(recent_ids)
            # Strong bonus when a thread fires *specifically* on player advances
            causal_bonus = 400.0 * precision * recall + 120.0 * precision

        # Fuzzy OCR verification tie-breaker (when invoked)
        ocr_bonus = 600.0 * th.ocr_match_score if th.ocr_match_score >= 0.55 else 0.0
        return base * (0.5 + 0.5 * uniqueness) + causal_bonus + ocr_bonus

    def _detect_speaker_pair(self, thread_id: str, th: TextractorThread, now: float) -> bool:
        """Detect if `th` is a short speaker-name thread paired with the active dialogue body.

        Many VN engines (Kirikiri, BGI, Artemis, Unity VNs) emit the speaker
        nameplate (`黒沢みさき`) and dialogue body (`ほらほら、時間が無い…`)
        on two separate threads within <=120 ms on the exact same advance.
        Returning True prevents the short nameplate from hijacking `active_thread_id`.
        """
        if not self.active_thread_id or thread_id == self.active_thread_id:
            return False
        cur = self.threads.get(self.active_thread_id)
        if not cur or cur.stutter_hits > 0:
            return False
        txt = th.last_text.strip()
        cur_txt = cur.last_text.strip()
        looks_short_name = (
            1 <= len(txt) <= 10
            and txt[-1] not in "。、！!？?」』…―"
            and len(cur_txt) > max(10, len(txt))
            and abs(now - cur.last_updated_at) <= 0.15
        )
        if looks_short_name:
            self.speaker_thread_id = thread_id
            return True
        return False

    def _on_parsed_line(self, thread_id: str, hook_name: str, text: str, now: Optional[float] = None) -> None:
        cleaned = _clean_extracted_text(text)
        if not cleaned:
            return
        had_controls = cleaned != text.strip()
        ts = time.monotonic() if now is None else now

        th = self.threads.get(thread_id)
        changed = th is None or th.last_text != cleaned
        is_progressive_extension = False
        if th is None:
            th = TextractorThread(
                thread_id=thread_id,
                hook_name=hook_name,
                last_text=cleaned,
                last_updated_at=ts,
            )
            if len(self.threads) < 32:
                self.threads[thread_id] = th
        else:
            # Skip sub-chunk suffix fragments (e.g. post-ruby segments of the same line)
            if (
                had_controls
                and len(cleaned) < len(th.last_text)
                and th.last_text.endswith(cleaned)
                and (ts - th.last_updated_at) < 5.0
            ):
                th.updates += 1
                return
            # Typewriter burst coalescing: if the same thread extends its previous
            # prefix within 250 ms (`こん` -> `こんに` -> `こんにちは`), treat it
            # as the same logical burst rather than double-counting bursts.
            if (ts - th.last_updated_at) <= 0.25 and cleaned.startswith(th.last_text):
                is_progressive_extension = True
            if th.last_text != cleaned:
                th.screen_similarity = None
                th.ocr_match_score = 0.0
            th.last_text = cleaned
            if changed or not self.require_verification:
                th.last_updated_at = ts

        th.ruby = extract_ruby(text, cleaned)
        th.updates += 1
        is_jp = bool(_JP_CHAR_RE.search(cleaned))
        if is_jp:
            th.jp_hits += 1
        stuttered = is_jp and _has_hook_stutter(cleaned)
        if stuttered:
            th.stutter_hits += 1

        # Update burst & causal advance telemetry once per logical utterance burst
        if is_jp and not is_progressive_extension:
            th.advance = 0
            th.burst_count += 1
            if cleaned != th.last_burst_text:
                th.unique_burst_count += 1
            th.last_burst_text = cleaned
            th.last_burst_at = ts
            # Check if this burst landed inside `[+20 ms, +600 ms]` of a player advance
            for adv_id, adv_ts in reversed(self._advance_events):
                delta = ts - adv_ts
                if 0.02 <= delta <= 0.60:
                    th.advance = adv_id
                    th.causal_burst_hits += 1
                    th.matched_advance_ids.intersection_update(i for i, _ in self._advance_events)
                    th.matched_advance_ids.add(adv_id)
                    break
                if delta > 0.60:
                    break

        # ASLR-resilient profile restore: if a cached `selected_thread_id` is from a
        # prior launch whose address shifted under ASLR, re-lock cleanly by `preferred_hook_name`.
        if (
            self.preferred_hook_name
            and hook_name == self.preferred_hook_name
            and th.stutter_hits == 0
            and is_jp
            and (not self.selected_thread_id or self.selected_thread_id not in self.threads)
        ):
            self.selected_thread_id = thread_id
            self.active_thread_id = thread_id

        if self.selected_thread_id or self.consensus.confirmed or self.detected:
            self._detect_speaker_pair(thread_id, th, ts)
        if self.selected_thread_id:
            if thread_id == self.selected_thread_id:
                self._publish_visible(hook_name, cleaned)
            return

        if self.consensus.confirmed or self.detected:
            if thread_id == (self.consensus.confirmed or self.detected):
                if stuttered or not is_jp or len(cleaned) > 512:
                    self.detected = ""
                    self.consensus = Consensus()
                    self._clear_visible()
                else:
                    self._publish_visible(hook_name, cleaned)
            return
        if self.preview_thread == thread_id and cleaned != self._last_published_text:
            self._clear_visible()
        if self.consensus.probable and thread_id == self.consensus.probable:
            if cleaned != self._last_published_text:
                self.consensus.probable = ""
                self._clear_visible()

        if self.require_verification:
            if changed and self._running and thread_id in self.threads and is_jp and not th.helper_hook:
                self._pending_lines.add(thread_id)
                if self._settle_timer is None:
                    self._settle_timer = asyncio.get_running_loop().call_later(0.25, self._settle_lines)
            return

        # Auto-select best clean Japanese thread (never let stuttered glyph hooks
        # or paired short speaker-nameplate threads hijack the dialogue body).
        base_score = _score_text(cleaned, hook_name)
        if base_score == 0:
            return
        if self._detect_speaker_pair(thread_id, th, ts):
            return

        cur = self.threads.get(self.active_thread_id)
        if th.stutter_hits > 0:
            if cur and cur.stutter_hits == 0 and cur.jp_hits > 0:
                return

        cand_rank = self._thread_rank_score(th, ts)
        cur_rank = self._thread_rank_score(cur, ts) if cur else 0.0
        cur_stale = bool(cur and (ts - cur.last_updated_at) > 0.8 and cand_rank > 2.0 and th.stutter_hits == 0)

        # If a previously selected thread was actually a short speaker nameplate
        # and a longer dialogue body arrives within 150 ms, promote the body and
        # remember the previous thread as `speaker_thread_id`.
        replacing_short_speaker = bool(
            cur
            and thread_id != self.active_thread_id
            and 1 <= len(cur.last_text.strip()) <= 10
            and cur.last_text.strip()[-1] not in "。、！!？?」』…―"
            and len(cleaned) > max(10, len(cur.last_text.strip()))
            and abs(ts - cur.last_updated_at) <= 0.15
            and th.stutter_hits == 0
        )
        if replacing_short_speaker:
            self.speaker_thread_id = self.active_thread_id
            self.active_thread_id = thread_id
            self._publish_visible(hook_name, cleaned)
            return

        if (
            not self.active_thread_id
            or thread_id == self.active_thread_id
            or (cur and cur.stutter_hits > 0 and th.stutter_hits == 0)
            or cand_rank >= cur_rank
            or (cur_stale and _hook_bonus(hook_name) >= _hook_bonus(cur.hook_name))
        ):
            self.active_thread_id = thread_id
            self._publish_visible(hook_name, cleaned)

    def _clear_visible(self):
        self.preview_thread = ""
        self._last_published_text = ""
        self.publisher.publish("cleared")

    def _publish_visible(self, hook_name: str, text: str) -> None:
        # Only publish the selected thread, regardless of how it was chosen.
        selected = self.selected_thread_id or self.detected or self.consensus.choice or self.preview_thread
        if self.require_verification and (not selected or selected != self.active_thread_id):
            return
        th = self.threads.get(self.active_thread_id)
        speaker = self.threads.get(self.speaker_thread_id)
        meta = {"source": self.backend_name, "utterance": str(self._advance_seq)}
        if th and th.ruby:
            meta["ruby"] = th.ruby
        if th and speaker and speaker is not th and abs(th.last_updated_at - speaker.last_updated_at) <= 0.15:
            meta["speaker"] = speaker.last_text[:128]
        if th and th.unread:
            previous = list(th.unread)
            if previous[-1] == text:
                previous.pop()
            if previous:
                meta["history_before"] = previous
        if self.publisher.publish("visible", text, **meta):
            if th:
                th.unread.clear()
            self._last_published_text = text
            self._published_at = boot_time()
        else:
            self.log.warning("Failed to publish dialogue from %s", hook_name)

    async def _read_loop(self) -> None:
        assert self._proc and self._proc.stdout
        decoder = self._stdout_decoder
        buf = self._stdout_buf
        self._stdout_buf = ""
        try:
            while self._running:
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    await self._handle_stdout_line(line)
                    if not self._running:
                        break
                if not self._running:
                    break
                chunk = await self._proc.stdout.read(4096)
                if not chunk:
                    break
                buf += decoder.decode(chunk)
            while "\n" in buf and self._running:
                line, buf = buf.split("\n", 1)
                await self._handle_stdout_line(line)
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

    async def _handle_stdout_line(self, line: str) -> None:

        if "Textractor:" in line or "LunaHook:" in line:
            tag = "LunaHook" if "LunaHook:" in line else "Textractor"
            if "LunaHook: engine:" in line:
                self.detected_engine = line.split("LunaHook: engine:", 1)[1].strip()
            if "LunaHook: resolved_pid:" in line:
                pid_tok = line.split("LunaHook: resolved_pid:", 1)[1].strip()
                if pid_tok.isdecimal():
                    self.win_pid = int(pid_tok)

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
                return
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

    async def _heartbeat_loop(self) -> None:
        try:
            while self._running and self._proc and self._proc.returncode is None:
                await asyncio.sleep(1.0)
                if not self._running:
                    break
                try:
                    if self._last_published_text:
                        # The helper can outlive a dialogue box or a suspend.
                        lifetime = 3 if self.consensus.probable else 30
                        if boot_time() - self._published_at >= lifetime:
                            self._clear_visible()
                            self.consensus.probable = ""
                        else:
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
            "selection": ("manual" if self.selected_thread_id else "automatic" if self.detected
                          else "preview" if self.preview_thread else self.consensus.state),
            "active_label": self.threads[self.active_thread_id].label if self.has_selection() and self.active_thread_id in self.threads else "",
            "confidence": "high" if self.detected or self.consensus.confirmed else "learning",
            "verified": self.consensus.verified,
            "last_verification": self.consensus.reason,
            "offsets": self.consensus.offsets,
            "selected_thread_id": self.selected_thread_id,
            "speaker_thread_id": self.speaker_thread_id,
            "last_error": self.last_error,
            "threads": [
                {
                    "thread_id": th.thread_id,
                    "hook_name": th.hook_name,
                    "preview": th.last_text[:40],
                    "label": th.label,
                    "rank": self._live_rank(th),
                    "screen_similarity": th.screen_similarity,
                    "jp_hits": th.jp_hits,
                }
                for th in self.threads.values()
            ],
        }

    async def stop(self) -> None:
        self._running = False
        if self._settle_timer:
            self._settle_timer.cancel()
            self._settle_timer = None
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
