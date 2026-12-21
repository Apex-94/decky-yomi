"""Bounded Yomitan .zip dictionary importer, Pixiv downloader, and SQLite CRUD."""
from __future__ import annotations

from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import urllib.request
import uuid
import zipfile

try:
    from backend.local_ai import build_ssl_context
except ImportError:
    from local_ai import build_ssl_context

YOMITAN_MAX_ARCHIVE_BYTES = 512 * 1024 * 1024
YOMITAN_MAX_ZIP_ENTRIES = 1_000
YOMITAN_MAX_INDEX_BYTES = 512 * 1024
YOMITAN_MAX_ENTRY_BYTES = 32 * 1024 * 1024
YOMITAN_MAX_TOTAL_BYTES = 4 * 1024 * 1024 * 1024
YOMITAN_MAX_TERMS = 1_500_000
YOMITAN_MAX_FIELD_CHARS = 1_024
YOMITAN_MAX_GLOSSARY_CHARS = 131_072
PIXIV_YOMITAN_RELEASE_API = "https://api.github.com/repos/MarvNC/pixiv-yomitan/releases/latest"


def read_zip_entry_limited(zf: zipfile.ZipFile, info: zipfile.ZipInfo, max_bytes: int) -> bytes:
    """Read a zip member bounded to max_bytes even if central directory metadata lies."""
    if info.file_size > max_bytes:
        raise ValueError(f"Archive entry '{info.filename}' exceeds {max_bytes} byte limit")
    with zf.open(info, "r") as fp:
        data = fp.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Archive entry '{info.filename}' decompressed size exceeds {max_bytes} byte limit")
    return data


def import_yomitan_dict_sync(data_dir: str, zip_path: str, logger=None) -> dict:
    """Synchronous bounded Yomitan .zip importer."""
    if not os.path.isfile(zip_path):
        raise FileNotFoundError(f"Dictionary archive not found: {zip_path}")
    if os.path.getsize(zip_path) > YOMITAN_MAX_ARCHIVE_BYTES:
        raise ValueError(f"Dictionary archive exceeds {YOMITAN_MAX_ARCHIVE_BYTES} byte limit")

    custom_db_path = os.path.join(data_dir, "custom_dicts.db")
    total_bytes = 0
    count = 0
    conn = None

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            infos = zf.infolist()
            if len(infos) > YOMITAN_MAX_ZIP_ENTRIES:
                raise ValueError(f"Dictionary archive has {len(infos)} entries (max {YOMITAN_MAX_ZIP_ENTRIES})")

            info_by_name = {info.filename: info for info in infos}
            if "index.json" not in info_by_name:
                raise ValueError("Missing index.json in dictionary archive")

            index_bytes = read_zip_entry_limited(zf, info_by_name["index.json"], YOMITAN_MAX_INDEX_BYTES)
            total_bytes += len(index_bytes)
            index_data = json.loads(index_bytes)
            if not isinstance(index_data, dict):
                raise ValueError("Invalid index.json format")

            dict_title = str(index_data.get("title", "Unknown"))[:128]
            safe_name = "".join(c if c.isalnum() or c == "_" else "_" for c in dict_title.lower())[:32] or "custom"
            table = f"dict_{safe_name}"

            conn = sqlite3.connect(custom_db_path)
            conn.execute("BEGIN")
            conn.execute(f"""
                CREATE TABLE IF NOT EXISTS [{table}] (
                    expression TEXT, reading TEXT, tags TEXT, rules TEXT,
                    score INTEGER, glossary TEXT, sequence INTEGER, extra TEXT
                )
            """)
            conn.execute(f"DELETE FROM [{table}]")
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{safe_name}_expr ON [{table}](expression)")
            conn.execute(f"CREATE INDEX IF NOT EXISTS idx_{safe_name}_reading ON [{table}](reading)")

            ignored_banks = set()
            for info in infos:
                if not (info.filename.startswith("term_bank_") and info.filename.endswith(".json")):
                    if "_bank_" in info.filename:
                        ignored_banks.add(info.filename.split("_bank_")[0])
                    continue
                remaining = YOMITAN_MAX_TOTAL_BYTES - total_bytes
                if remaining <= 0:
                    raise ValueError(f"Total uncompressed size exceeds {YOMITAN_MAX_TOTAL_BYTES} byte limit")
                raw_entry = read_zip_entry_limited(zf, info, min(YOMITAN_MAX_ENTRY_BYTES, remaining))
                total_bytes += len(raw_entry)

                terms = json.loads(raw_entry)
                if not isinstance(terms, list):
                    raise ValueError(f"Invalid term bank format in '{info.filename}'")

                batch = []
                for t in terms:
                    if count >= YOMITAN_MAX_TERMS:
                        raise ValueError(f"Dictionary exceeds {YOMITAN_MAX_TERMS} term limit")
                    if not isinstance(t, list) or len(t) < 7:
                        raise ValueError(f"Malformed term entry in '{info.filename}'")

                    expr, reading, tags, rules = str(t[0]), str(t[1]), str(t[2]), str(t[3])
                    extra = str(t[7]) if len(t) > 7 and t[7] is not None else ""
                    for field_name, val in (
                        ("expression", expr), ("reading", reading),
                        ("tags", tags), ("rules", rules), ("extra", extra),
                    ):
                        if len(val) > YOMITAN_MAX_FIELD_CHARS:
                            raise ValueError(f"Field '{field_name}' exceeds {YOMITAN_MAX_FIELD_CHARS} char limit")

                    glossary_json = json.dumps(t[5], ensure_ascii=False)
                    if len(glossary_json) > YOMITAN_MAX_GLOSSARY_CHARS:
                        raise ValueError(f"Glossary entry exceeds {YOMITAN_MAX_GLOSSARY_CHARS} char limit")

                    score = int(t[4]) if isinstance(t[4], (int, float)) else 0
                    sequence = int(t[6]) if isinstance(t[6], (int, float)) else 0
                    batch.append((expr, reading, tags, rules, score, glossary_json, sequence, extra))
                    count += 1

                if batch:
                    conn.executemany(f"INSERT INTO [{table}] VALUES (?,?,?,?,?,?,?,?)", batch)
                del raw_entry, terms, batch

        if count == 0:
            raise ValueError(
                "No terms to import. Supported bank type: term_bank. Found: "
                + (", ".join(sorted(ignored_banks)) or "no term banks")
            )
        if conn is not None:
            conn.commit()
        if logger:
            logger.info(f"Imported Yomitan dict '{dict_title}': {count} terms")
        return {"imported": True, "title": dict_title, "terms": count, "ignored_banks": sorted(ignored_banks)}
    except Exception:
        if conn is not None:
            try:
                conn.rollback()
            except Exception:
                pass
        raise
    finally:
        if conn is not None:
            conn.close()


def select_pixiv_asset(assets: list, variant: str = "full") -> dict | None:
    """Select the matching Pixiv Yomitan .zip asset from a GitHub release."""
    zips = [
        a for a in (assets or [])
        if isinstance(a, dict)
        and str(a.get("name", "")).lower().endswith(".zip")
        and str(a.get("browser_download_url", "")).startswith("https://")
    ]
    if not zips:
        return None
    want_light = variant == "light"
    for asset in zips:
        if want_light == ("light" in asset["name"].lower()):
            return asset
    return zips[0]


def download_pixiv_dict_sync(data_dir: str, variant: str = "full", logger=None) -> dict:
    """Download and import the latest Pixiv Yomitan dictionary release."""
    ssl_ctx = build_ssl_context()
    req = urllib.request.Request(
        PIXIV_YOMITAN_RELEASE_API,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "Decky-Yomi"},
    )
    with urllib.request.urlopen(req, timeout=30, context=ssl_ctx) as resp:
        release = json.loads(resp.read().decode("utf-8"))

    asset = select_pixiv_asset(release.get("assets", []), variant=variant)
    if not asset:
        raise ValueError("No downloadable .zip asset found in Pixiv Yomitan release")

    if int(asset.get("size") or 0) > YOMITAN_MAX_ARCHIVE_BYTES:
        raise ValueError(f"Release archive exceeds {YOMITAN_MAX_ARCHIVE_BYTES} byte limit")

    os.makedirs(data_dir, exist_ok=True)
    tmp_path = os.path.join(data_dir, f".pixiv_{uuid.uuid4().hex}.zip")
    try:
        dl_req = urllib.request.Request(asset["browser_download_url"], headers={"User-Agent": "Decky-Yomi"})
        written = 0
        with urllib.request.urlopen(dl_req, timeout=300, context=ssl_ctx) as resp, open(tmp_path, "wb") as out:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > YOMITAN_MAX_ARCHIVE_BYTES:
                    raise ValueError(f"Downloaded archive exceeds {YOMITAN_MAX_ARCHIVE_BYTES} byte limit")
                out.write(chunk)
        result = import_yomitan_dict_sync(data_dir, tmp_path, logger=logger)
        result["asset"] = asset.get("name", "")
        return result
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def list_custom_dicts(data_dir: str) -> list[dict]:
    """Return installed custom Yomitan dictionary tables and term counts."""
    db_path = Path(data_dir, "custom_dicts.db")
    if not db_path.exists():
        return []
    with closing(sqlite3.connect(db_path)) as conn:
        tables = [
            r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name GLOB 'dict_*'"
            )
            if r[0].replace("_", "").isalnum()
        ]
        tables.sort(key=lambda t: (0 if "pixiv" in t.lower() else 1, t))
        return [
            {"table": table, "name": table[5:], "terms": conn.execute(f"SELECT COUNT(*) FROM [{table}]").fetchone()[0]}
            for table in tables
        ]


def delete_custom_dict(data_dir: str, table: str) -> dict:
    """Remove an imported custom Yomitan dictionary table."""
    if not table or not table.startswith("dict_") or not table.replace("_", "").isalnum():
        return {"deleted": False, "error": "Invalid dictionary table name"}
    db_path = Path(data_dir, "custom_dicts.db")
    if not db_path.exists():
        return {"deleted": False, "error": "No custom dictionaries installed"}
    with closing(sqlite3.connect(db_path)) as conn, conn:
        conn.execute(f"DROP TABLE IF EXISTS [{table}]")
    return {"deleted": True, "table": table}
