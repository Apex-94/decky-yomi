"""SQLite vocabulary storage and Anki-compatible TSV export."""
from __future__ import annotations

from contextlib import closing
import csv
import os
import sqlite3


def sanitize_tsv_cell(value) -> str:
    """Escape leading spreadsheet formula triggers while keeping scalar text intact."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


def init_vocab_db(vocab_db_path: str, logger=None) -> None:
    """Create vocabulary SQLite database if needed."""
    with closing(sqlite3.connect(vocab_db_path)) as conn, conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS vocabulary (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                word TEXT NOT NULL,
                reading TEXT DEFAULT '',
                meaning TEXT DEFAULT '',
                pos TEXT DEFAULT '',
                context_sentence TEXT DEFAULT '',
                game_name TEXT DEFAULT '',
                created_at TEXT DEFAULT (datetime('now')),
                review_count INTEGER DEFAULT 0,
                last_reviewed TEXT
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_vocab_word ON vocabulary(word)")
    if logger:
        logger.info(f"Vocab DB ready at {vocab_db_path}")


def save_word(
    vocab_db_path: str,
    word: str,
    reading: str = "",
    meaning: str = "",
    pos: str = "",
    context: str = "",
    game_name: str = "",
    logger=None,
) -> dict:
    """Save a word to the vocabulary database (deduplicated on word, reading, meaning)."""
    try:
        with closing(sqlite3.connect(vocab_db_path)) as conn, conn:
            existing = conn.execute(
                "SELECT id FROM vocabulary WHERE word = ? AND reading = ? AND meaning = ?",
                (word, reading, meaning),
            ).fetchone()
            if existing:
                return {"saved": True, "id": existing[0], "duplicate": True}
            cur = conn.execute(
                """INSERT INTO vocabulary
                   (word, reading, meaning, pos, context_sentence, game_name)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (word, reading, meaning, pos, context, game_name),
            )
            return {"saved": True, "word": word, "id": cur.lastrowid}
    except Exception as e:
        if logger:
            logger.error(f"Failed to save word '{word}': {e}")
        return {"saved": False, "error": str(e)}


def get_vocab_list(vocab_db_path: str, limit: int = 50, offset: int = 0) -> list[dict]:
    """Retrieve saved vocabulary."""
    with closing(sqlite3.connect(vocab_db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM vocabulary ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
    return [dict(row) for row in rows]


def get_vocab_count(vocab_db_path: str) -> int:
    """Return total vocabulary count."""
    with closing(sqlite3.connect(vocab_db_path)) as conn:
        return conn.execute("SELECT COUNT(*) FROM vocabulary").fetchone()[0]


def delete_word(vocab_db_path: str, word_id: int) -> dict:
    """Delete a word from vocabulary."""
    with closing(sqlite3.connect(vocab_db_path)) as conn, conn:
        conn.execute("DELETE FROM vocabulary WHERE id = ?", (word_id,))
    return {"deleted": True, "id": word_id}


def export_vocab_tsv(vocab_db_path: str, data_dir: str, safe: bool = False, logger=None) -> str:
    """Export vocabulary to TSV (Anki-compatible by default, or spreadsheet-safe)."""
    with closing(sqlite3.connect(vocab_db_path)) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute("SELECT * FROM vocabulary ORDER BY created_at ASC, id ASC").fetchall()

    filename = "vocab_export_safe.tsv" if safe else "vocab_export.tsv"
    output_path = os.path.join(data_dir, filename)
    with open(output_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f, delimiter="\t")
        writer.writerow(["word", "reading", "meaning", "pos", "context", "game", "created_at"])
        for row in rows:
            fields = [
                row["word"], row["reading"], row["meaning"],
                row["pos"], row["context_sentence"],
                row["game_name"], row["created_at"],
            ]
            if safe:
                fields = [sanitize_tsv_cell(val) for val in fields]
            writer.writerow(fields)

    if logger:
        logger.info(f"Vocab exported → {output_path} ({len(rows)} words, safe={safe})")
    return output_path
