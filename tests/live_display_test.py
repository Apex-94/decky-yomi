"""Live X11/PipeWire display capture check (kept separate from deterministic unit tests)."""
import asyncio
import os
import shutil
import tempfile
import unittest
from main import Plugin


class TestLiveDisplayCapture(unittest.TestCase):
    def setUp(self):
        self.plugin = Plugin()
        self.test_dir = tempfile.mkdtemp(prefix="decky_yomi_live_test_")
        self.plugin.data_dir = self.test_dir
        self.plugin.config_path = os.path.join(self.test_dir, "config.json")
        self.plugin._load_config()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_live_screen_capture(self):
        async def run():
            capture_path = await self.plugin.capture_screen()
            self.assertFalse(capture_path.startswith("ERROR:"), f"Capture returned error: {capture_path}")
            self.assertTrue(os.path.exists(capture_path))
            self.assertGreater(os.path.getsize(capture_path), 0)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
