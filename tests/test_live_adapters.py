import asyncio
import ctypes
import json
import os
import socket
import struct
import tempfile
import threading
import importlib.util
import unittest

HAS_AIOHTTP = importlib.util.find_spec("aiohttp") is not None
from pathlib import Path

from backend.live_adapters import (
    DialogueRecordHeader,
    LoopbackHookBridge,
    ProcessMemoryReader,
    RetroArchMemoryClient,
    SocketPublisher,
    read_stable_memory_record,
)
from backend.text_source import DialogueSource


def _pack_record(text: str, *, revision: int = 2, visible: bool = True, utf16: bool = False) -> bytes:
    encoding = "utf-16-le" if utf16 else "utf-8"
    payload = text.encode(encoding) if (visible and text) else b""
    flags = 1 if visible else 0
    enc_code = 1 if utf16 else 0
    enc_and_len = enc_code | (len(payload) << 16)
    hdr = struct.pack(DialogueRecordHeader.STRUCT_FMT, b"YOMI", 1, flags, revision, enc_and_len)
    return hdr + payload


class LiveAdaptersTest(unittest.TestCase):
    def test_memory_record_utf8_utf16_and_torn_guards(self):
        # 1. Valid UTF-8
        blob = _pack_record("  次の行。", revision=4, visible=True, utf16=False)
        state, text = read_stable_memory_record(lambda addr, n: blob[addr : addr + n], 0)
        self.assertEqual((state, text), ("visible", "  次の行。"))

        # 2. Valid UTF-16LE
        blob16 = _pack_record("日本語テスト", revision=6, visible=True, utf16=True)
        state, text = read_stable_memory_record(lambda addr, n: blob16[addr : addr + n], 0)
        self.assertEqual((state, text), ("visible", "日本語テスト"))

        # 3. Odd revision -> torn
        odd_blob = _pack_record("途中", revision=5, visible=True)
        self.assertEqual(
            read_stable_memory_record(lambda addr, n: odd_blob[addr : addr + n], 0),
            ("torn", None),
        )

        # 4. Revision mutates between first and second header read -> torn
        reads = [0]
        blob_v2 = _pack_record("古い文", revision=2, visible=True)
        blob_v4 = _pack_record("新しい", revision=4, visible=True)

        def mutating_read(addr: int, n: int) -> bytes:
            reads[0] += 1
            src = blob_v2 if reads[0] <= 2 else blob_v4
            return src[addr : addr + n]

        self.assertEqual(read_stable_memory_record(mutating_read, 0), ("torn", None))

        # 5. Cleared flag -> cleared
        cleared = _pack_record("", revision=8, visible=False)
        self.assertEqual(
            read_stable_memory_record(lambda addr, n: cleared[addr : addr + n], 0),
            ("cleared", None),
        )

    def test_process_memory_reader_reads_live_buffer(self):
        raw = _pack_record("メモリ直読テスト", revision=2, visible=True)
        buf = ctypes.create_string_buffer(raw, len(raw))
        addr = ctypes.addressof(buf)
        reader = ProcessMemoryReader(os.getpid())
        state, text = read_stable_memory_record(reader.read_memory, addr)
        self.assertEqual((state, text), ("visible", "メモリ直読テスト"))

    def test_retroarch_udp_memory_client(self):
        raw = _pack_record("レトロアーチ", revision=2, visible=True)
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as srv:
            srv.bind(("127.0.0.1", 0))
            port = srv.getsockname()[1]

            def serve_once():
                req, peer = srv.recvfrom(1024)
                parts = req.decode("ascii").strip().split()
                addr = int(parts[1], 16)
                size = int(parts[2])
                chunk = raw[addr : addr + size]
                hex_bytes = " ".join(f"{b:02x}" for b in chunk)
                srv.sendto(f"READ_CORE_MEMORY {addr:x} {hex_bytes}\n".encode("ascii"), peer)

            # Two requests per read_stable_memory_record (header, payload, header = 3)
            def serve_three():
                for _ in range(3):
                    serve_once()

            t = threading.Thread(target=serve_three, daemon=True)
            t.start()
            client = RetroArchMemoryClient(port=port, timeout=1.0)
            state, text = read_stable_memory_record(client.read_memory, 0)
            t.join(timeout=2.0)
            self.assertEqual((state, text), ("visible", "レトロアーチ"))

    @unittest.skipUnless(HAS_AIOHTTP, "aiohttp not installed in test environment")
    def test_loopback_bridge_http_ws_and_origin_check(self):
        async def run():
            import aiohttp

            with tempfile.TemporaryDirectory() as tmp:
                sock_dir = Path(tmp) / "live-dialogue"
                source = DialogueSource(sock_dir, "400420")
                await source.start()
                bridge = LoopbackHookBridge(source.path, port=0)
                port = await bridge.start()
                try:
                    async with aiohttp.ClientSession() as session:
                        for engine in ("renpy", "rpgmaker", "godot", "unity"):
                            url = f"http://127.0.0.1:{port}/{engine}"
                            async with session.head(url + "/400420") as resp:
                                self.assertEqual(resp.status, 204)
                                self.assertEqual(resp.headers["X-Decky-Yomi"], engine + "-v1")
                            async with session.head(url + "/40042") as resp:
                                self.assertEqual(resp.status, 403)
                            async with session.post(url + "/40042", data="別のゲーム") as resp:
                                self.assertEqual(resp.status, 403)
                            self.assertIsNone(source.current())
                        # Forbidden external Host/Origin rejected
                        async with session.post(
                            f"http://127.0.0.1:{port}/push",
                            data="悪意",
                            headers={"Origin": "https://evil.example"},
                        ) as resp:
                            self.assertEqual(resp.status, 403)

                        # Valid HTTP /push updates DialogueSource verbatim
                        async with session.post(
                            f"http://127.0.0.1:{port}/push",
                            data=json.dumps({"state": "visible", "text": "  プロトン連携。"}),
                        ) as resp:
                            self.assertEqual(resp.status, 200)
                        await asyncio.sleep(0.05)
                        self.assertEqual(source.current(), "  プロトン連携。")

                        # Valid WebSocket /ws updates and clears
                        async with session.ws_connect(f"http://127.0.0.1:{port}/ws") as ws:
                            await ws.send_str("ウェブソケット行")
                            ack = await ws.receive_json()
                            self.assertTrue(ack["ok"])
                            await asyncio.sleep(0.05)
                            self.assertEqual(source.current(), "ウェブソケット行")

                            await ws.send_str("")
                            ack2 = await ws.receive_json()
                            self.assertTrue(ack2["ok"])
                            await asyncio.sleep(0.05)
                            self.assertIsNone(source.current())
                finally:
                    await bridge.stop()
                    await source.stop()

        asyncio.run(run())

    @unittest.skipUnless(HAS_AIOHTTP, "aiohttp not installed in test environment")
    def test_idle_loopback_bridge_does_not_steal_dialogue_source(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmp:
                sock_dir = Path(tmp) / "live-dialogue"
                source = DialogueSource(sock_dir, "648580")
                await source.start()
                bridge = LoopbackHookBridge(source.path, port=0)
                await bridge.start()
                pub = SocketPublisher(source.path)
                try:
                    # Wait past the bridge's 1.0s heartbeat tick while idle.
                    await asyncio.sleep(1.15)
                    self.assertIsNone(source.client)
                    self.assertTrue(pub.publish("visible", "加納慎也は時計を見た。"))
                    await asyncio.sleep(0.05)
                    self.assertEqual(source.current(), "加納慎也は時計を見た。")
                finally:
                    pub.close()
                    await bridge.stop()
                    await source.stop()

        asyncio.run(run())




if __name__ == "__main__":
    unittest.main()
