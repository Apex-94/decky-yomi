"""Read the current visible dialogue snapshot from a cooperating local producer."""
import asyncio
from collections import deque
import json
import logging
import os
import stat
import time
from uuid import uuid4
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)


def boot_time():
    # Expire pre-suspend snapshots even when the event loop was suspended too.
    return time.clock_gettime(time.CLOCK_BOOTTIME)


def line_metadata(event, text):
    fields = {}
    for key in ("source", "speaker", "utterance", "session", "id"):
        value = event.get(key)
        if isinstance(value, str) and 0 < len(value) <= 128:
            value.encode("utf-8")
            fields[key] = value
    ruby = event.get("ruby")
    if isinstance(ruby, list):
        spans = []
        for span in ruby[:128]:
            if not isinstance(span, dict):
                continue
            start, end, reading = span.get("start"), span.get("end"), span.get("reading")
            if (type(start) is int and type(end) is int and 0 <= start < end <= len(text)
                    and isinstance(reading, str) and 0 < len(reading) <= 128):
                reading.encode("utf-8")
                spans.append(dict(start=start, end=end, reading=reading))
        if spans:
            fields["ruby"] = spans
    return fields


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
                fields = line_metadata(item, item["text"])
                # Legacy entries have no reliable session boundaries.
                if not fields.get("id") or not fields.get("session"):
                    fields.update(id=uuid4().hex, session=uuid4().hex)
                cleaned.append({**fields, "text": item["text"],
                                "ts": float(ts) if isinstance(ts, (int, float)) else 0.0})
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
        self.session = ""
        self.entry = None
        self.changed_at = 0.0
        self.on_line = None
        self.fallbacks = 0
        self.ocr_only = False
        self._forgotten = None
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

    def previous(self, entry_id, text):
        previous = []
        for item in self.history:
            if item.get("id") == entry_id and item["text"] == text:
                return [e["text"] for e in previous if e.get("session") == item.get("session")][-4:]
            previous.append(item)
        return []

    def _record_history(self, line, event, now):
        fields = line_metadata(event, line)
        key = (line, fields.get("utterance"))
        if self._forgotten == key:
            return
        self._forgotten = None
        old = self.entry
        if old and key == (old["text"], old.get("utterance")):
            return
        extends = (old and old.get("utterance") == fields.get("utterance")
                   and now - self.changed_at <= 0.25 and line.startswith(old["text"]))
        # Earlier settled candidates belong only in history. Do not mark
        # them visible, prefetch them or change the current snapshot.
        earlier = event.get("history_before")
        if isinstance(earlier, list) and not extends:
            for prior in earlier[-6:]:
                if not isinstance(prior, str) or not prior.strip() or len(prior) > 240:
                    continue
                prior.encode("utf-8")
                self.history.append({"id": uuid4().hex, "session": self.session,
                                     "source": fields.get("source", "socket"),
                                     "text": prior, "ts": time.time()})
        self.changed_at = now
        if extends:
            self.history.pop()
        self.entry = {**fields, "text": line, "ts": time.time(), "session": self.session,
                      "id": old["id"] if extends else uuid4().hex}
        self.history.append(self.entry)
        if self.history_path:
            save_dialogue_history(self.history_path, list(self.history))
        if self.on_line:
            self.on_line(self.entry)

    def ingest(self, state, event, now):
        """Apply a complete producer observation using the supplied boot clock."""
        if state == "visible":
            line = event.get("text")
            if not isinstance(line, str) or not line.strip():
                raise ValueError("empty visible line")
            line.encode("utf-8")
            self._record_history(line, event, now)
            self.text = line if self.entry else None
        elif state in ("partial", "cleared"):
            self.entry = self.text = self._forgotten = None
        else:
            raise ValueError("invalid dialogue state")
        self.deadline = now + 3

    def recent_history(self, limit: int = 30) -> list[dict[str, Any]]:
        """Return recent unique dialogue lines ordered newest-first."""
        if limit <= 0:
            return []
        return list(reversed(self.history))[:limit]

    def clear_history(self) -> None:
        if self.entry:
            self._forgotten = (self.entry["text"], self.entry.get("utterance"))
        self.entry = None
        self.text = None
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
        self.session = uuid4().hex
        self.entry = self.text = self._forgotten = None
        self.deadline = 0
        close_reason = "eof"
        try:
            sequence = -1
            while self.client is writer:
                frame = await asyncio.wait_for(reader.readline(), timeout=5)
                if self.client is not writer:
                    break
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
                self.ingest(event.get("state"), event, boot_time())
        except asyncio.TimeoutError:
            close_reason = "timeout"
        except (ValueError, ConnectionError, RecursionError) as exc:
            close_reason = f"error:{type(exc).__name__}"
        finally:
            if close_reason != "eof":
                logger.info("DialogueSource %s closed (%s)", self.path.name, close_reason)
            if self.client is writer:
                self.entry = self.text = None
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
