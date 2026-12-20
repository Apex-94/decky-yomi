import os
import sqlite3
from backend.plugin_runtime import decky, traced


def _sanitize_tsv_cell(value) -> str:
    """Escape leading spreadsheet formula triggers while keeping scalar text intact."""
    text = "" if value is None else str(value)
    if text and text[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + text
    return text


class VocabularyMixin:
    # ════════════════════════════════════════════════════════════
    #  VOCABULARY STORAGE (SQLite)
    # ════════════════════════════════════════════════════════════

    def _init_vocab_db(self):
        """Create vocabulary SQLite database if needed."""
        conn = sqlite3.connect(self.vocab_db_path)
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
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_vocab_word ON vocabulary(word)"
        )
        conn.commit()
        conn.close()
        decky.logger.info(f"Vocab DB ready at {self.vocab_db_path}")

    @traced
    async def save_word(
        self,
        word: str,
        reading: str = "",
        meaning: str = "",
        pos: str = "",
        context: str = "",
        game_name: str = "",
    ) -> dict:
        """Save a word to the vocabulary database."""
        try:
            conn = sqlite3.connect(self.vocab_db_path)
            existing = conn.execute(
                "SELECT id FROM vocabulary WHERE word = ? AND reading = ? AND meaning = ?",
                (word, reading, meaning),
            ).fetchone()
            if existing:
                conn.close()
                return {"saved": True, "id": existing[0], "duplicate": True}
            cur = conn.execute(
                """INSERT INTO vocabulary
                   (word, reading, meaning, pos, context_sentence, game_name)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (word, reading, meaning, pos, context, game_name),
            )
            word_id = cur.lastrowid
            conn.commit()
            conn.close()
            return {"saved": True, "word": word, "id": word_id}
        except Exception as e:
            decky.logger.error(f"Failed to save word '{word}': {e}")
            return {"saved": False, "error": str(e)}

    @traced
    async def get_vocab_list(self, limit: int = 50, offset: int = 0) -> list:
        """Retrieve saved vocabulary."""
        conn = sqlite3.connect(self.vocab_db_path)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM vocabulary ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
        conn.close()
        return [dict(row) for row in rows]

    @traced
    async def get_vocab_count(self) -> int:
        """Return total vocabulary count."""
        conn = sqlite3.connect(self.vocab_db_path)
        count = conn.execute("SELECT COUNT(*) FROM vocabulary").fetchone()[0]
        conn.close()
        return count

    @traced
    async def delete_word(self, word_id: int) -> dict:
        """Delete a word from vocabulary."""
        conn = sqlite3.connect(self.vocab_db_path)
        conn.execute("DELETE FROM vocabulary WHERE id = ?", (word_id,))
        conn.commit()
        conn.close()
        return {"deleted": True, "id": word_id}

    @traced
    async def export_vocab_csv(self, spreadsheet_safe: bool | None = None) -> str:
        """Export vocabulary to TSV (Anki-compatible by default, or spreadsheet-safe)."""
        import csv

        safe = bool(self.config.get("spreadsheet_safe_export", False)) if spreadsheet_safe is None else bool(spreadsheet_safe)

        conn = sqlite3.connect(self.vocab_db_path)
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT * FROM vocabulary ORDER BY created_at ASC, id ASC"
        ).fetchall()
        conn.close()

        filename = "vocab_export_safe.tsv" if safe else "vocab_export.tsv"
        output_path = os.path.join(self.data_dir, filename)
        with open(output_path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f, delimiter="\t")  # TSV for Anki
            writer.writerow([
                "word", "reading", "meaning", "pos",
                "context", "game", "created_at",
            ])
            for row in rows:
                fields = [
                    row["word"], row["reading"], row["meaning"],
                    row["pos"], row["context_sentence"],
                    row["game_name"], row["created_at"],
                ]
                if safe:
                    fields = [_sanitize_tsv_cell(val) for val in fields]
                writer.writerow(fields)

        decky.logger.info(f"Vocab exported → {output_path} ({len(rows)} words, safe={safe})")
        return output_path
