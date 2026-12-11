import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from main import Plugin


class LiveDialogueTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.plugin = Plugin()
        self.plugin.data_dir = directory.name
        self.plugin.config_path = str(Path(directory.name, "config.json"))
        self.plugin._load_config()
        self.plugin.config["auto_segment"] = False
        await self.plugin.update_settings({"live_dialogue_app_id": "42"})
        self.source = self.plugin.live_source
        self.addAsyncCleanup(self.plugin._set_dialogue_source, "")
        self.reader, self.writer = await asyncio.open_unix_connection(self.source.path)
        self.addCleanup(self.writer.close)
        self.plugin._capture_stable_frame = AsyncMock(return_value="ERROR: OCR fallback")

    async def send(self, seq, state, text=""):
        data = json.dumps({"seq": seq, "state": state, "text": text})
        self.writer.write((data + "\n").encode())
        await self.writer.drain()

    async def wait_for(self, condition):
        async with asyncio.timeout(2):
            while not condition():
                await asyncio.sleep(0.001)

    async def test_shortcut_reads_verbatim_and_respects_game_and_region(self):
        line = "  次の行。　"
        await self.send(1, "visible", line)
        await self.wait_for(lambda: self.source.current() == line)

        # Separated live dialogue RPC returns verbatim text without calling OCR
        status = await self.plugin.get_live_dialogue_status()
        self.assertTrue(status["enabled"])
        self.assertEqual(status["app_id"], "42")
        self.assertTrue(status["connected"])
        self.assertTrue(status["has_line"])

        result = await self.plugin.capture_live_dialogue(app_id="42")
        self.assertTrue(result["available"])
        self.assertEqual((result["raw_text"], result["text_source"]), (line, "live"))
        self.plugin._capture_stable_frame.assert_not_awaited()

        # capture_and_analyze stays strictly OCR-only even when live source has a line
        ocr_res = await self.plugin.capture_and_analyze()
        self.assertIn("error", ocr_res)
        self.plugin._capture_stable_frame.assert_awaited()

        # Wrong app ID returns available=False
        wrong_app = await self.plugin.capture_live_dialogue(app_id="99")
        self.assertFalse(wrong_app["available"])
        self.assertIn("error", wrong_app)

        # Expired snapshot returns available=False
        with patch("backend.text_source.boot_time", return_value=self.source.deadline + 5):
            expired = await self.plugin.capture_live_dialogue(app_id="42")
            self.assertFalse(expired["available"])
            self.assertIn("error", expired)

        # Partial state clears live line
        await self.send(2, "partial")
        await self.wait_for(lambda: self.source.current() is None)
        cleared = await self.plugin.capture_live_dialogue(app_id="42")
        self.assertFalse(cleared["available"])
        self.assertIn("error", cleared)

    async def test_bad_sequence_invalidates_source_and_allows_reconnect(self):
        await self.send(1, "visible", "続く")
        await self.wait_for(lambda: self.source.current() is not None)
        await self.send(1, "visible", "再送")
        self.assertEqual(await asyncio.wait_for(self.reader.read(), 2), b"")
        self.assertIsNone(self.source.current())
        reader, writer = await asyncio.open_unix_connection(self.source.path)
        self.addCleanup(writer.close)
        writer.write(b'{"seq":0,"state":"visible","text":"again"}\n')
        await writer.drain()
        await self.wait_for(lambda: self.source.current() == "again")
        # Switching straight to another game preserves the bridge cleanly
        prev_status = await self.plugin.get_live_dialogue_status()
        await self.plugin.update_settings({"live_dialogue_app_id": "99"})
        switched = await self.plugin.get_live_dialogue_status()
        self.assertTrue(switched["enabled"])
        self.assertEqual(switched["app_id"], "99")
        if prev_status["bridge_port"] > 0:
            self.assertEqual(switched["bridge_port"], 8767)

        await self.plugin.update_settings({"live_dialogue_app_id": ""})
        self.assertFalse(self.source.path.exists())
        self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")

    async def test_preserves_and_persists_live_dialogue_history(self):
        # Consecutive identical lines (heartbeats) deduplicate; cleared does not wipe history.
        await self.send(1, "visible", "一行目。")
        await self.wait_for(lambda: self.source.current() == "一行目。")
        await self.send(2, "visible", "一行目。")
        await self.send(3, "visible", "二行目。")
        await self.wait_for(lambda: self.source.current() == "二行目。")
        await self.send(4, "cleared")
        await self.wait_for(lambda: self.source.current() is None)

        hist = await self.plugin.get_live_dialogue_history("42", 10)
        self.assertEqual([item["text"] for item in hist["lines"]], ["二行目。", "一行目。"])

        # History survives live_source teardown / reload on disk with private 0600 perms.
        history_file = self.source.history_path
        self.assertIsNotNone(history_file)
        self.assertEqual(history_file.stat().st_mode & 0o777, 0o600)
        await self.plugin._set_dialogue_source("")
        persisted = await self.plugin.get_live_dialogue_history("42", 10)
        self.assertEqual([item["text"] for item in persisted["lines"]], ["二行目。", "一行目。"])

        # Re-enabling app 42 restores the preserved history into the fresh DialogueSource.
        await self.plugin._set_dialogue_source("42")
        restored = await self.plugin.get_live_dialogue_history("42", 10)
        self.assertEqual([item["text"] for item in restored["lines"]], ["二行目。", "一行目。"])

        cleared = await self.plugin.clear_live_dialogue_history("42")
        self.assertTrue(cleared["ok"])
        after_clear = await self.plugin.get_live_dialogue_history("42", 10)
        self.assertEqual(after_clear["lines"], [])

    async def test_dialogue_source_protects_active_client_and_preempts_stale(self):
        # Producer 1 connects and publishes a fresh visible line (deadline = boot_time + 3s)
        await self.send(1, "visible", "こんにちは")
        await self.wait_for(lambda: self.source.current() == "こんにちは")

        # Producer 2 while Producer 1 is active must be rejected (e.g. accidental :8767/push)
        r_dup, w_dup = await asyncio.open_unix_connection(str(self.source.path))
        try:
            w_dup.write(b'{"seq": 0, "state": "visible", "text": "\u4e57\u3063\u53d6\u308a"}\n')
            await w_dup.drain()
            await asyncio.sleep(0.05)
            self.assertEqual(self.source.current(), "こんにちは")
        finally:
            w_dup.close()

        # Once Producer 1's deadline expires (stale/hung), Producer 3 preempts cleanly
        self.source.deadline = 0.0
        r3, w3 = await asyncio.open_unix_connection(str(self.source.path))
        try:
            w3.write(b'{"seq": 0, "state": "visible", "text": "\u304a\u306f\u3088\u3046"}\n')
            await w3.drain()
            await self.wait_for(lambda: self.source.current() == "おはよう")
        finally:
            w3.close()
