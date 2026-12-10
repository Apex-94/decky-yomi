"""Read the current visible dialogue snapshot from a cooperating local producer."""
import asyncio
import json
import os
import stat
import time
from pathlib import Path


def boot_time():
    # Expire pre-suspend snapshots even when the event loop was suspended too.
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class DialogueSource:
    def __init__(self, directory: Path, app_id: str):
        if not (app_id.isascii() and app_id.isdecimal() and 0 < len(app_id) <= 20):
            raise ValueError("Expected a numeric Steam app ID")
        self.path = directory / f"{app_id}.sock"
        self.server = None
        self.client = None
        self.text = None
        self.deadline = 0.0

    async def start(self):
        self.path.parent.mkdir(mode=0o700, exist_ok=True)
        directory = self.path.parent.lstat()
        if (not stat.S_ISDIR(directory.st_mode) or directory.st_uid != os.getuid()
                or directory.st_mode & 0o077):
            raise PermissionError("Live dialogue needs a user-private directory")
        self.server = await asyncio.start_unix_server(self._receive, self.path, limit=16_384)

    def current(self):
        if self.client and boot_time() < self.deadline:
            return self.text
        return None

    async def _receive(self, reader, writer):
        if self.client is not None or self.server is None:
            writer.close()
            return
        self.client = writer
        try:
            sequence = -1
            while self.client is writer:
                frame = await asyncio.wait_for(reader.readline(), timeout=5)
                if not frame or not frame.endswith(b"\n"):
                    break
                event = json.loads(frame.decode("utf-8"))
                if not isinstance(event, dict):
                    break
                revision = event.get("seq")
                if type(revision) is not int or revision <= sequence:
                    break
                sequence = revision
                state = event.get("state")
                if state == "visible":
                    line = event.get("text")
                    if not isinstance(line, str) or not line.strip():
                        break
                    line.encode("utf-8")  # Reject isolated surrogates inside JSON escapes.
                    self.text = line
                elif state in ("partial", "cleared"):
                    self.text = None
                else:
                    break
                # Each message describes the complete current state, including heartbeats.
                self.deadline = boot_time() + 3
        except (ValueError, ConnectionError, asyncio.TimeoutError, RecursionError):
            pass
        finally:
            if self.client is writer:
                self.text = None
                self.client = None
            writer.close()

    async def stop(self):
        if self.server:
            server, self.server = self.server, None
            server.close()
            self.path.unlink(missing_ok=True)
            if self.client:
                self.client.close()
                self.client = None
            self.text = None
            await server.wait_closed()
