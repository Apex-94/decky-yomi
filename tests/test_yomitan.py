import io
import json
import unittest

from backend.yomitan import (
    YOMITAN_MAX_GLOSSARY_CHARS,
    format_bytes,
    iter_json_array_items,
    parse_term_entry,
)


class TestYomitanStreamingParser(unittest.TestCase):
    def test_format_bytes(self):
        self.assertEqual(format_bytes(512 * 1024 * 1024), "512 MiB")
        self.assertEqual(format_bytes(2 * 1024 ** 3), "2 GiB")
        self.assertEqual(format_bytes(1536 * 1024), "1.5 MiB")
        self.assertEqual(format_bytes(2048), "2 KiB")
        self.assertEqual(format_bytes(42), "42 B")

    def test_streams_multibyte_utf8_and_escaped_json_across_tiny_chunks(self):
        entries = [
            ["広辞苑", "こうじえん", "n", "", 100, ["日本の代表的な国語辞典。"], 1, ""],
            ["大辞林", "だいじりん", "n", "", 90, [{"type": "structured-content", "content": "解説"}], 2, "tag"],
        ]
        payload = json.dumps(entries, ensure_ascii=False).encode("utf-8")
        seen_bytes = 0

        def count(n: int) -> None:
            nonlocal seen_bytes
            seen_bytes += n

        # chunk_size=7 splits UTF-8 sequences and JSON tokens mid-character.
        parsed = list(
            iter_json_array_items(
                io.BytesIO(payload),
                max_bytes=len(payload),
                entry_name="term_bank_1.json",
                on_bytes=count,
                chunk_size=7,
            )
        )
        self.assertEqual(parsed, entries)
        self.assertEqual(seen_bytes, len(payload))

        ascii_payload = json.dumps(entries, ensure_ascii=True).encode("utf-8")
        parsed_ascii = list(
            iter_json_array_items(
                io.BytesIO(ascii_payload),
                max_bytes=len(ascii_payload),
                entry_name="term_bank_2.json",
                chunk_size=5,
            )
        )
        self.assertEqual(parsed_ascii, entries)

    def test_empty_array_and_whitespace(self):
        raw = b"  \t\r\n [ \n ] \r\n "
        self.assertEqual(list(iter_json_array_items(io.BytesIO(raw), max_bytes=100, chunk_size=3)), [])

    def test_rejects_malformed_streams_and_limits(self):
        bad_cases = [
            (b"", "unexpected" ),
            (b"{}", "invalid term bank"),
            (b"[123]", "malformed term entry"),
            (b'[["a","b","","",0,["c"],1,""],]', "trailing comma"),
            (b'[["a","b","","",0,["c"],1,""] ["d","e","","",0,["f"],2,""]]', "expected ','"),
            (b'[["a","b","","",0,["c"],1,""]] junk', "trailing data"),
            (b'[["a","b","","",0,["c"],1,""]', "unexpected end"),
            (b"[\xff]", "utf-8"),
        ]
        for raw, expected in bad_cases:
            with self.subTest(raw=raw):
                with self.assertRaises(ValueError) as ctx:
                    list(iter_json_array_items(io.BytesIO(raw), max_bytes=1024, chunk_size=4))
                self.assertIn(expected, str(ctx.exception).lower())

        # Trailing garbage beyond max_bytes still hits byte cap (zip-bomb defense).
        bomb = b"[]" + (b" " * 200)
        with self.assertRaises(ValueError) as ctx:
            list(iter_json_array_items(io.BytesIO(bomb), max_bytes=50, chunk_size=16))
        self.assertIn("limit", str(ctx.exception).lower())

        # Single oversized entry aborts before EOF.
        huge_entry = b'[["a","b","","",0,["' + (b"x" * 1000) + b'"],1,""]]'
        with self.assertRaises(ValueError) as ctx:
            list(
                iter_json_array_items(
                    io.BytesIO(huge_entry),
                    max_bytes=10_000,
                    max_item_chars=200,
                    chunk_size=64,
                )
            )
        self.assertIn("limit", str(ctx.exception).lower())

    def test_parse_term_entry_and_diagnostic_errors(self):
        row = parse_term_entry(["語", "ご", "n", "v", 12, ["word"], 3, "extra"], "term_bank_1.json")
        self.assertEqual(row, ("語", "ご", "n", "v", 12, '["word"]', 3, "extra"))

        with self.assertRaises(ValueError) as ctx:
            parse_term_entry(["日本", "にほん", "", "", 0, ["x" * (YOMITAN_MAX_GLOSSARY_CHARS + 10)], 1, ""], "term_bank_9.json")
        msg = str(ctx.exception)
        self.assertIn("日本", msg)
        self.assertIn("term_bank_9.json", msg)
        self.assertIn("limit", msg.lower())

        with self.assertRaises(ValueError):
            parse_term_entry(["only_six", "a", "", "", 0, []], "term_bank_1.json")


if __name__ == "__main__":
    unittest.main()
