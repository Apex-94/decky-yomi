"""Opt-in registration for unpacked desktop RPG Maker MV and MZ games."""
from pathlib import Path
import os
import stat
import tempfile

SCRIPT = Path(__file__).with_name("DeckyYomi.js")
REGISTRATION = (
    b'\n// Decky Yomi managed RPG Maker adapter v1\n'
    b'$plugins.push({"name":"DeckyYomi","status":true,"description":"Decky Yomi","parameters":{}});\n'
)


def plugin_directory(game_dir):
    if not game_dir or not Path(game_dir).is_absolute():
        return None
    root = Path(game_dir).resolve()
    for base in (root / "www", root):
        js = base / "js"
        registry = js / "plugins.js"
        if (js.resolve() != js or (js / "plugins").is_symlink() or registry.is_symlink()
                or not registry.is_file() or not (js / "plugins").is_dir()
                or not (base / "data" / "System.json").is_file()):
            continue
        if any((js / name).is_file() for name in ("rpg_windows.js", "rmmz_windows.js")):
            return js
    return None


def adapter_bytes(app_id):
    if not (app_id.isascii() and app_id.isdecimal() and 0 < len(app_id) <= 20):
        raise ValueError("Invalid Steam app ID")
    return SCRIPT.read_bytes().replace(b"__STEAM_APP_ID__", app_id.encode("ascii"))


def installed(js, app_id):
    target = js / "plugins" / SCRIPT.name
    try:
        return (not target.is_symlink() and target.is_file()
                and target.read_bytes() == adapter_bytes(app_id)
                and REGISTRATION in (js / "plugins.js").read_bytes())
    except OSError:
        return False


def update_adapter(game_dir, app_id, enable):
    """Preserve the original registry bytes and refuse to overwrite other plugins."""
    js = plugin_directory(game_dir)
    if not js:
        raise ValueError("No editable desktop RPG Maker plugin directory found.")
    registry = js / "plugins.js"
    target = js / "plugins" / SCRIPT.name
    original = registry.read_bytes()
    expected = adapter_bytes(app_id)
    if target.is_symlink() or (target.exists() and
                              (not target.is_file() or target.read_bytes() != expected)):
        raise ValueError("An existing or modified DeckyYomi.js was left untouched.")
    if original.count(REGISTRATION) > 1 or b"DeckyYomi" in original.replace(REGISTRATION, b""):
        raise ValueError("A different DeckyYomi registration already exists.")
    if enable and b"$plugins" not in original:
        raise ValueError("Unrecognized RPG Maker plugin registry.")
    updated = original.replace(REGISTRATION, b"") + (REGISTRATION if enable else b"")
    info = registry.stat()
    created = False
    try:
        if enable and not target.exists():
            with target.open("xb") as out:
                created = True
                out.write(expected)
                if os.geteuid() == 0:
                    os.fchown(out.fileno(), info.st_uid, info.st_gid)
                os.fchmod(out.fileno(), 0o644)
        if updated != original:
            with tempfile.NamedTemporaryFile(dir=js, delete=False) as out:
                tmp = Path(out.name)
                try:
                    out.write(updated)
                    out.flush()
                    if os.geteuid() == 0:
                        os.fchown(out.fileno(), info.st_uid, info.st_gid)
                    os.fchmod(out.fileno(), stat.S_IMODE(info.st_mode) & 0o777)
                    if registry.read_bytes() != original:
                        raise ValueError("Plugin settings changed. Retry after the game update.")
                    os.replace(tmp, registry)
                finally:
                    tmp.unlink(missing_ok=True)
        if not enable and target.exists():
            target.unlink()
    except Exception:
        if created and registry.read_bytes() == original and REGISTRATION not in original:
            target.unlink(missing_ok=True)
        raise
