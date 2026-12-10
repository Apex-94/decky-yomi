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
        result = await self.plugin.capture_and_analyze(app_id="42")
        self.assertEqual((result["raw_text"], result["text_source"]), (line, "live"))
        self.plugin._capture_stable_frame.assert_not_awaited()
        for kwargs in ({"app_id": "99"}, {"app_id": "42", "region": {"x": 0}}):
            self.assertIn("error", await self.plugin.capture_and_analyze(**kwargs))
        with patch("backend.text_source.boot_time", return_value=self.source.deadline + 5):
            self.assertIn("error", await self.plugin.capture_and_analyze(app_id="42"))
        await self.send(2, "partial")
        await self.wait_for(lambda: self.source.current() is None)
        self.assertIn("error", await self.plugin.capture_and_analyze(app_id="42"))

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
        await self.plugin.update_settings({"live_dialogue_app_id": ""})
        self.assertFalse(self.source.path.exists())
        self.assertEqual(await asyncio.wait_for(reader.read(), 2), b"")
