"""Read the current visible dialogue snapshot from a cooperating local producer."""
import asyncio
from collections import deque
import json
import logging
import os
import stat
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


def boot_time():
    # Expire pre-suspend snapshots even when the event loop was suspended too.
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def load_dialogue_history(history_path: Path, limit: int = 50) -> list[dict[str, Any]]:
    """Read preserved dialogue history entries from a private JSON file."""
    if not history_path.is_file():
        return []
    try:
        raw = json.loads(history_path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        cleaned: list[dict[str, Any]] = []
        for item in raw[-limit:]:
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                ts = item.get("ts")
                cleaned.append({"text": item["text"], "ts": float(ts) if isinstance(ts, (int, float)) else 0.0})
        return cleaned
    except Exception as exc:
        logger.warning("Failed to load dialogue history %s: %s", history_path.name, exc)
        return []


def save_dialogue_history(history_path: Path, entries: list[dict[str, Any]]) -> None:
    """Persist dialogue history atomically with 0600 permissions."""
    try:
        history_path.parent.mkdir(mode=0o700, exist_ok=True)
        tmp = history_path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(entries, fh, ensure_ascii=False)
        os.replace(tmp, history_path)
    except Exception as exc:
        logger.warning("Failed to save dialogue history %s: %s", history_path.name, exc)


class DialogueSource:
    def __init__(
        self,
        directory: Path,
        app_id: str,
        history_path: Optional[Path] = None,
        history_limit: int = 50,
    ):
        if not (app_id.isascii() and app_id.isdecimal() and 0 < len(app_id) <= 20):
            raise ValueError("Expected a numeric Steam app ID")
        self.app_id = app_id
        self.path = directory / f"{app_id}.sock"
        self.server = None
        self.client = None
        self.text = None
        self.deadline = 0.0
        self.history_path = history_path
        self.history: deque[dict[str, Any]] = deque(
            load_dialogue_history(history_path, limit=history_limit) if history_path else (),
            maxlen=history_limit,
        )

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

    def _record_history(self, line: str) -> None:
        if self.history and self.history[-1]["text"] == line:
            return
        self.history.append({"text": line, "ts": time.time()})
        if self.history_path:
            save_dialogue_history(self.history_path, list(self.history))

    def recent_history(self, limit: int = 30) -> list[dict[str, Any]]:
        """Return recent unique dialogue lines ordered newest-first."""
        if limit <= 0:
            return []
        return list(reversed(self.history))[:limit]

    def clear_history(self) -> None:
        self.history.clear()
        if self.history_path:
            self.history_path.unlink(missing_ok=True)

    async def _receive(self, reader, writer):
        # Reject connections only if the server is shutting down.
        if self.server is None:
            writer.close()
            return

        # Stale-only preemption:
        # - If an existing producer is still actively heartbeating (`boot_time() < self.deadline`),
        #   reject the duplicate so an accidental `:8767/push` can NEVER evict an active LunaHook session.
        # - If the existing producer's 3s deadline has already expired (hung/restarting), preempt it
        #   immediately instead of blocking the new producer until the 5s read timeout fires.
        if self.client is not None:
            if boot_time() < self.deadline:
                logger.warning("DialogueSource rejected duplicate active client on %s", self.path.name)
                writer.close()
                return
            old_client = self.client
            logger.info("DialogueSource preempting stale client on %s", self.path.name)
            self.client = writer
            try:
                old_client.close()
            except Exception:
                pass
        else:
            self.client = writer
        close_reason = "eof"
        try:
            sequence = -1
            while self.client is writer:
                frame = await asyncio.wait_for(reader.readline(), timeout=5)
                if not frame or not frame.endswith(b"\n"):
                    close_reason = "incomplete-eof" if frame else "eof"
                    break
                event = json.loads(frame.decode("utf-8"))
                if not isinstance(event, dict):
                    close_reason = "non-dict"
                    break
                revision = event.get("seq")
                if type(revision) is not int or revision <= sequence:
                    close_reason = f"bad-seq({revision}<={sequence})"
                    break
                sequence = revision
                state = event.get("state")
                if state == "visible":
                    line = event.get("text")
                    if not isinstance(line, str) or not line.strip():
                        close_reason = "empty-visible"
                        break
                    line.encode("utf-8")  # Reject isolated surrogates inside JSON escapes.
                    self.text = line
                    self._record_history(line)
                elif state in ("partial", "cleared"):
                    self.text = None
                else:
                    close_reason = f"bad-state({state})"
                    break
                # Each message describes the complete current state, including heartbeats.
                self.deadline = boot_time() + 3
        except asyncio.TimeoutError:
            close_reason = "timeout"
        except (ValueError, ConnectionError, RecursionError) as exc:
            close_reason = f"error:{type(exc).__name__}"
        finally:
            if close_reason != "eof":
                logger.info("DialogueSource %s closed (%s)", self.path.name, close_reason)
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
