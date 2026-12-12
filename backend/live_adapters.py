"""Universal live dialogue adapters for all game types.

Supports feeding Decky Yomi's `live-dialogue/<app_id>.sock` receiver from:
1. Stdin / pipe streams (Textractor, Frida/Agent, LunaTranslator)
2. RetroArch Network Control Interface (`READ_CORE_MEMORY` UDP)
3. Linux `process_vm_readv` memory polling with odd/even torn-read guards
4. Local loopback (`127.0.0.1`) WebSocket/HTTP push bridge for Proton/Unity/web
"""
from __future__ import annotations

import asyncio
from urllib.parse import urlsplit
import ctypes
from dataclasses import dataclass
import json
import logging
import socket
import struct
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)

MAX_PAYLOAD_BYTES = 8192
MAX_JSONL_BYTES = 16384


def _decode_text(raw: bytes, encoding: str = "utf-8") -> Optional[str]:
    """Decode a NUL-terminated or fixed-length byte buffer safely."""
    if not raw:
        return None
    enc = encoding.lower().replace("_", "-")
    if enc in ("utf-16", "utf-16le", "utf-16-le"):
        # Trim at first double-NUL pair on 2-byte boundary
        end = len(raw) - (len(raw) % 2)
        for i in range(0, end, 2):
            if raw[i] == 0 and raw[i + 1] == 0:
                end = i
                break
        try:
            text = raw[:end].decode("utf-16-le", errors="strict")
        except UnicodeDecodeError:
            return None
    else:
        nul = raw.find(b"\x00")
        chunk = raw[:nul] if nul != -1 else raw
        try:
            text = chunk.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return None
    return text if text.strip() else None


@dataclass(frozen=True)
class DialogueRecordHeader:
    """Published header layout for memory-backed dialogue buffers.

    Layout (16 bytes, little-endian):
      magic(4s) = b"YOMI"
      version(H) = 1
      flags(H): bit 0 = visible
      revision(I): odd while writer updates, even when stable
      encoding(H): 0 = utf-8, 1 = utf-16le
      length(H): payload byte length (<= MAX_PAYLOAD_BYTES)
    """

    version: int
    visible: bool
    revision: int
    encoding: str
    length: int

    STRUCT_FMT = "<4sHHII"  # magic(4), version(2), flags(2), revision(4), enc_len(4)
    SIZE = 16

    @classmethod
    def parse(cls, data: bytes) -> Optional["DialogueRecordHeader"]:
        if len(data) < cls.SIZE:
            return None
        magic, version, flags, revision, enc_and_len = struct.unpack(cls.STRUCT_FMT, data[:cls.SIZE])
        if magic != b"YOMI" or version != 1:
            return None
        enc_code = enc_and_len & 0xFFFF
        length = (enc_and_len >> 16) & 0xFFFF
        if length > MAX_PAYLOAD_BYTES:
            return None
        encoding = "utf-16le" if enc_code == 1 else "utf-8"
        return cls(
            version=version,
            visible=bool(flags & 1),
            revision=revision,
            encoding=encoding,
            length=length,
        )


def read_stable_memory_record(
    read_bytes: Callable[[int, int], Optional[bytes]],
    base_addr: int,
) -> tuple[str, Optional[str]]:
    """Read a versioned dialogue record with odd/even torn-read protection.

    Returns (state, text) where state is "visible", "cleared", or "torn".
    """
    hdr1_raw = read_bytes(base_addr, DialogueRecordHeader.SIZE)
    if not hdr1_raw:
        return "torn", None
    hdr1 = DialogueRecordHeader.parse(hdr1_raw)
    if hdr1 is None or (hdr1.revision % 2) == 1:
        return "torn", None
    if not hdr1.visible or hdr1.length == 0:
        hdr2_raw = read_bytes(base_addr, DialogueRecordHeader.SIZE)
        hdr2 = DialogueRecordHeader.parse(hdr2_raw or b"")
        if hdr2 is None or hdr2.revision != hdr1.revision:
            return "torn", None
        return "cleared", None

    payload = read_bytes(base_addr + DialogueRecordHeader.SIZE, hdr1.length)
    hdr2_raw = read_bytes(base_addr, DialogueRecordHeader.SIZE)
    hdr2 = DialogueRecordHeader.parse(hdr2_raw or b"")
    if payload is None or len(payload) < hdr1.length or hdr2 is None or hdr2.revision != hdr1.revision:
        return "torn", None

    text = _decode_text(payload[:hdr1.length], hdr1.encoding)
    return ("visible", text) if text else ("cleared", None)


class RetroArchMemoryClient:
    """Poll guest RAM via RetroArch's UDP network control interface."""

    def __init__(self, host: str = "127.0.0.1", port: int = 55355, timeout: float = 0.25):
        self.host = host
        self.port = port
        self.timeout = timeout

    def read_memory(self, address: int, size: int) -> Optional[bytes]:
        if size <= 0 or size > MAX_PAYLOAD_BYTES + DialogueRecordHeader.SIZE:
            return None
        cmd = f"READ_CORE_MEMORY {address:x} {size}\n".encode("ascii")
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.settimeout(self.timeout)
            try:
                sock.sendto(cmd, (self.host, self.port))
                resp, _ = sock.recvfrom(65536)
            except OSError:
                return None
        # Expected: "READ_CORE_MEMORY <addr> <hex bytes...>\n" (or "-1" on error)
        parts = resp.decode("ascii", errors="ignore").strip().split()
        if len(parts) < 3 or parts[0] != "READ_CORE_MEMORY":
            return None
        if parts[2] == "-1":
            return None
        try:
            data = bytes(int(tok, 16) for tok in parts[2 : 2 + size])
            return data if len(data) == size else None
        except ValueError:
            return None


class ProcessMemoryReader:
    """Read another Linux/Proton process's memory via process_vm_readv."""

    class _IoVec(ctypes.Structure):
        _fields_ = [("iov_base", ctypes.c_void_p), ("iov_len", ctypes.c_size_t)]

    def __init__(self, pid: int):
        self.pid = int(pid)
        self._libc = ctypes.CDLL("libc.so.6", use_errno=True)
        self._readv = self._libc.process_vm_readv
        self._readv.argtypes = [
            ctypes.c_int,
            ctypes.POINTER(self._IoVec),
            ctypes.c_ulong,
            ctypes.POINTER(self._IoVec),
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        self._readv.restype = ctypes.c_ssize_t

    def read_memory(self, address: int, size: int) -> Optional[bytes]:
        if size <= 0 or size > MAX_PAYLOAD_BYTES + DialogueRecordHeader.SIZE:
            return None
        buf = (ctypes.c_ubyte * size)()
        local = self._IoVec(ctypes.cast(buf, ctypes.c_void_p), size)
        remote = self._IoVec(ctypes.c_void_p(address), size)
        nread = self._readv(self.pid, ctypes.byref(local), 1, ctypes.byref(remote), 1, 0)
        if nread != size:
            return None
        return bytes(buf)


class SocketPublisher:
    """Maintain connection and 1s heartbeat to live-dialogue/<app_id>.sock."""

    def __init__(self, socket_path: Path):
        self.socket_path = Path(socket_path)
        self._sock: Optional[socket.socket] = None
        self._seq = 0
        self._last_state = "cleared"
        self._last_text = ""
        self._metadata = {}

    def connect(self) -> None:
        self.close()
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.setblocking(False)
            sock.connect(str(self.socket_path))
        except OSError:
            sock.close()
            raise
        self._sock = sock
        self._seq = 0

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            self._sock = None

    def publish(self, state: str, text: str = "", **metadata) -> bool:
        if state not in ("visible", "partial", "cleared"):
            raise ValueError(f"Unsupported state: {state}")
        if state == "visible" and not text.strip():
            state = "cleared"
            text = ""
        for _attempt in range(2):
            if self._sock is None:
                try:
                    self.connect()
                except OSError:
                    self.close()
                    return False
            assert self._sock is not None
            payload: dict[str, Any] = {"seq": self._seq, "state": state}
            if state == "visible":
                payload["text"] = text
                payload.update({k: metadata[k] for k in ("ruby", "speaker", "source", "utterance", "history_before") if k in metadata})
            encoded = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
            if len(encoded) > MAX_JSONL_BYTES:
                return False
            try:
                self._sock.sendall(encoded)
                self._seq += 1
                metadata.pop("history_before", None)  # Never replay history on a heartbeat.
                self._metadata = metadata if state == "visible" else {}
                self._last_state = state
                self._last_text = text if state == "visible" else ""
                return True
            except OSError:
                self.close()
        return False

    def heartbeat(self) -> bool:
        return self.publish(self._last_state, self._last_text, **self._metadata)


class LoopbackHookBridge:
    """Localhost-only HTTP/WebSocket bridge forwarding lines to DialogueSource.

    Allows Windows/Proton tools (Textractor, Agent, BepInEx, Ren'Py) that
    cannot easily open AF_UNIX sockets to POST JSON or stream WebSocket lines
    to `http://127.0.0.1:<port>/push` or `ws://127.0.0.1:<port>/ws`.
    """

    def __init__(
        self,
        socket_path: Path,
        host: str = "127.0.0.1",
        port: int = 8767,
    ):
        if host != "127.0.0.1":
            raise ValueError("LoopbackHookBridge must bind strictly to 127.0.0.1")
        self.host = host
        self.port = port
        self.publisher = SocketPublisher(socket_path)
        self._runner = None
        self._owner = None
        self._received = 0

    def _is_valid_local_request(self, request) -> bool:
        if request.remote != "127.0.0.1":
            return False
        allowed = {"127.0.0.1", "localhost"}
        try:
            host = urlsplit("//" + request.headers.get("Host", ""))
            if host.hostname not in allowed or host.username is not None or host.path:
                return False
            origin = request.headers.get("Origin")
            if origin is None:
                return True
            parsed = urlsplit(origin)
            return (parsed.scheme in ("http", "https") and parsed.hostname in allowed
                    and parsed.username is None and not (parsed.path or parsed.query or parsed.fragment)
                    and parsed.port != 0)
        except ValueError:
            return False

    def _handle_payload(self, raw_text: str, owner=None, source="bridge") -> tuple[bool, str]:
        if len(raw_text.encode("utf-8")) > MAX_JSONL_BYTES:
            return False, "payload_too_large"
        state, text, metadata = "visible", raw_text, {}
        if raw_text.lstrip().startswith("{"):
            try:
                obj = json.loads(raw_text)
                state = obj.get("state", "visible")
                text = obj.get("text", "")
                metadata = {k: obj[k] for k in ("speaker", "utterance") if k in obj}
                if not isinstance(text, str) or state not in ("visible", "partial", "cleared"):
                    return False, "invalid_event"
                text.encode("utf-8")
                for value in metadata.values():
                    if not isinstance(value, str) or len(value) > 128:
                        return False, "invalid_event"
                    value.encode("utf-8")
            except (ValueError, RecursionError):
                return False, "invalid_event"
        ok = self.publisher.publish(state, text, source=source, **metadata)
        if ok:
            self._received += 1
            self._owner = owner
        return ok, ("ok" if ok else "socket_unavailable")

    async def start(self) -> int:
        from aiohttp import web

        app = web.Application()

        async def health(request):
            if not self._is_valid_local_request(request):
                return web.json_response({"error": "forbidden"}, status=403)
            return web.json_response({"ok": True, "recent_count": self._received})

        async def check_game(request):
            if (not self._is_valid_local_request(request)
                    or request.match_info["app_id"] != self.publisher.socket_path.stem):
                return web.Response(status=403)
            return web.Response(status=204, headers={"X-Decky-Yomi": request.match_info["engine"] + "-v1"})

        async def push(request):
            if not self._is_valid_local_request(request):
                return web.json_response({"error": "forbidden"}, status=403)
            body = await request.text()
            app_id = request.match_info.get("app_id")
            if app_id is not None and app_id != self.publisher.socket_path.stem:
                return web.json_response({"error": "inactive_game"}, status=403)
            ok, reason = self._handle_payload(body, source=request.match_info.get("engine", "bridge"))
            status = 200 if ok else (503 if reason == "socket_unavailable" else 400)
            return web.json_response({"ok": ok, "reason": reason}, status=status)

        async def ws_handler(request):
            if not self._is_valid_local_request(request):
                return web.json_response({"error": "forbidden"}, status=403)
            ws = web.WebSocketResponse(max_msg_size=MAX_JSONL_BYTES, heartbeat=30)
            await ws.prepare(request)
            try:
                async for msg in ws:
                    if msg.type == web.WSMsgType.TEXT:
                        ok, reason = self._handle_payload(msg.data, ws)
                        await ws.send_json({"ok": ok, "reason": reason})
            finally:
                if self._owner is ws:
                    self._owner = None
                    self.publisher.close()
            return ws

        app.router.add_get("/health", health)
        app.router.add_post("/push", push)
        engine_route = "/{engine:rpgmaker|renpy|godot|unity}/{app_id}"
        app.router.add_head(engine_route, check_game)
        app.router.add_post(engine_route, push)
        app.router.add_get("/ws", ws_handler)

        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.host, self.port, reuse_address=True)
        await site.start()
        # Resolve actual port if port=0 was passed
        sockets = getattr(site, "_server", None)
        if sockets and getattr(sockets, "sockets", None):
            self.port = sockets.sockets[0].getsockname()[1]
        return self.port

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()
            self._runner = None
        self.publisher.close()
