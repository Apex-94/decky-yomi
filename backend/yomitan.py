"""Pure, stdlib-only Yomitan archive limits and streaming term-bank parser."""
from __future__ import annotations

import codecs
from collections.abc import Callable, Iterator
import json
import re
from typing import BinaryIO

# Remote download cap stays tighter than local user-selected archives.
YOMITAN_MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
YOMITAN_MAX_LOCAL_ARCHIVE_BYTES = 2 * 1024 * 1024 * 1024
YOMITAN_MAX_ZIP_ENTRIES = 100_000
YOMITAN_MAX_TERM_BANKS = 2_000
YOMITAN_MAX_INDEX_BYTES = 2 * 1024 * 1024
YOMITAN_MAX_ENTRY_BYTES = 512 * 1024 * 1024
YOMITAN_MAX_TOTAL_BYTES = 4 * 1024 * 1024 * 1024
YOMITAN_MAX_TERMS = 1_500_000
YOMITAN_MAX_FIELD_CHARS = 1_024
YOMITAN_MAX_GLOSSARY_CHARS = 1_048_576
# Allows \uXXXX escapes (~6x expansion) and pretty-printing for a max-sized glossary entry.
YOMITAN_MAX_TERM_RAW_CHARS = 8 * 1024 * 1024
YOMITAN_INSERT_BATCH_SIZE = 2_000

_STREAM_CHUNK_BYTES = 65_536
_COMPACT_THRESHOLD = 65_536
_JSON_WS_RE = re.compile(r"[ \t\r\n]*")


def format_bytes(num_bytes: int) -> str:
    """Format a byte count as a concise human-readable binary unit."""
    units = (("GiB", 1024 ** 3), ("MiB", 1024 ** 2), ("KiB", 1024))
    for label, unit in units:
        if num_bytes >= unit:
            if num_bytes % unit == 0:
                return f"{num_bytes // unit} {label}"
            return f"{num_bytes / unit:.1f} {label}"
    return f"{num_bytes} B"


def iter_json_array_items(
    stream: BinaryIO,
    *,
    max_bytes: int,
    max_item_chars: int = YOMITAN_MAX_TERM_RAW_CHARS,
    entry_name: str = "term_bank",
    on_bytes: Callable[[int], None] | None = None,
    chunk_size: int = _STREAM_CHUNK_BYTES,
) -> Iterator[list]:
    """Stream top-level array entries from a UTF-8 JSON term bank with bounded memory.

    Every yielded element is guaranteed to be a JSON array (``list``). Byte limits
    are enforced on the actual bytes read from ``stream`` (immune to forged zip
    metadata), and trailing non-whitespace bytes after the closing ``]`` are rejected.
    """
    utf8_decoder = codecs.getincrementaldecoder("utf-8")(errors="strict")
    json_decoder = json.JSONDecoder()
    entry_bytes = 0
    buf = ""
    pos = 0
    started = False
    after_item = False
    after_comma = False
    finished = False
    eof = False

    while True:
        if not eof:
            chunk = stream.read(chunk_size)
            if not chunk:
                eof = True
                try:
                    decoded = utf8_decoder.decode(b"", final=True)
                except UnicodeDecodeError as err:
                    raise ValueError(f"Invalid UTF-8 in '{entry_name}': {err}") from err
            else:
                entry_bytes += len(chunk)
                if entry_bytes > max_bytes:
                    raise ValueError(
                        f"Archive entry '{entry_name}' decompressed size exceeds "
                        f"{format_bytes(max_bytes)} limit"
                    )
                if on_bytes is not None:
                    on_bytes(len(chunk))
                try:
                    decoded = utf8_decoder.decode(chunk, final=False)
                except UnicodeDecodeError as err:
                    raise ValueError(f"Invalid UTF-8 in '{entry_name}': {err}") from err
            if decoded:
                buf += decoded

        if finished:
            pos = _JSON_WS_RE.match(buf, pos).end()
            if pos < len(buf):
                raise ValueError(f"Unexpected trailing data in '{entry_name}'")
            if pos >= _COMPACT_THRESHOLD:
                buf = ""
                pos = 0
            if eof:
                return
            continue

        while True:
            pos = _JSON_WS_RE.match(buf, pos).end()
            if pos >= len(buf):
                break

            if not started:
                if buf[pos] != "[":
                    raise ValueError(f"Invalid term bank format in '{entry_name}'")
                started = True
                pos += 1
                continue

            ch = buf[pos]
            if ch == "]":
                if after_comma:
                    raise ValueError(f"Invalid JSON in '{entry_name}': trailing comma")
                finished = True
                pos += 1
                pos = _JSON_WS_RE.match(buf, pos).end()
                if pos < len(buf):
                    raise ValueError(f"Unexpected trailing data in '{entry_name}'")
                break

            if after_item:
                if ch != ",":
                    raise ValueError(f"Invalid JSON in '{entry_name}': expected ',' or ']'")
                pos += 1
                after_item = False
                after_comma = True
                continue

            # Every Yomitan term entry is a JSON array, so checking '[' avoids
            # ambiguous partial tokens (like truncated numbers) across chunk boundaries.
            if ch != "[":
                raise ValueError(f"Malformed term entry in '{entry_name}'")

            try:
                item, end_pos = json_decoder.raw_decode(buf, pos)
            except json.JSONDecodeError as err:
                if eof:
                    raise ValueError(f"Invalid JSON in '{entry_name}': {err.msg}") from err
                if len(buf) - pos > max_item_chars:
                    raise ValueError(
                        f"Term entry in '{entry_name}' exceeds {max_item_chars:,} char raw JSON limit"
                    ) from err
                break

            pos = end_pos
            after_item = True
            after_comma = False
            if pos >= _COMPACT_THRESHOLD:
                buf = buf[pos:]
                pos = 0
            yield item

        if pos >= _COMPACT_THRESHOLD:
            buf = buf[pos:]
            pos = 0

        if finished:
            if eof:
                return
            continue

        if eof:
            raise ValueError(f"Invalid term bank format in '{entry_name}': unexpected end of file")


def parse_term_entry(
    term: object,
    entry_name: str,
    *,
    max_field_chars: int = YOMITAN_MAX_FIELD_CHARS,
    max_glossary_chars: int = YOMITAN_MAX_GLOSSARY_CHARS,
) -> tuple[str, str, str, str, int, str, int, str]:
    """Validate and normalize a single Yomitan term entry into a SQLite row tuple."""
    if not isinstance(term, list) or len(term) < 7:
        raise ValueError(f"Malformed term entry in '{entry_name}'")

    expr = str(term[0])
    reading = str(term[1])
    tags = str(term[2])
    rules = str(term[3])
    extra = str(term[7]) if len(term) > 7 and term[7] is not None else ""
    for field_name, val in (
        ("expression", expr),
        ("reading", reading),
        ("tags", tags),
        ("rules", rules),
        ("extra", extra),
    ):
        if len(val) > max_field_chars:
            raise ValueError(
                f"Field '{field_name}' in '{entry_name}' ({len(val):,} chars) exceeds "
                f"{max_field_chars:,} char limit"
            )

    glossary_json = json.dumps(term[5], ensure_ascii=False)
    if len(glossary_json) > max_glossary_chars:
        raise ValueError(
            f"Glossary entry for '{expr[:32]}' in '{entry_name}' ({len(glossary_json):,} chars) "
            f"exceeds {max_glossary_chars:,} char limit"
        )

    score = int(term[4]) if isinstance(term[4], (int, float)) else 0
    sequence = int(term[6]) if isinstance(term[6], (int, float)) else 0
    return (expr, reading, tags, rules, score, glossary_json, sequence, extra)
