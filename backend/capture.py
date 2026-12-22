"""Screen capture providers, display discovery, region cropping, and frame stability helpers."""
from __future__ import annotations

import asyncio
import os
import shutil
from typing import Callable, Optional
import uuid


def get_candidate_displays() -> list[str]:
    """Find candidate active X11 displays for screen capture.

    In SteamOS Game Mode (gamescope --xwayland-count 2):
      :0 is the Steam CEF / overlay display.
      :1 is the actual running game client.
    Prioritize :1 over :0 so capture targets the active game.
    """
    displays: list[str] = []
    if os.path.exists("/tmp/.X11-unix/X1"):
        displays.append(":1")
    for num in range(2, 6):
        d = f":{num}"
        if os.path.exists(f"/tmp/.X11-unix/X{num}") and d not in displays:
            displays.append(d)
    if os.path.exists("/tmp/.X11-unix/X0") and ":0" not in displays:
        displays.append(":0")
    current_display = os.environ.get("DISPLAY")
    if current_display and current_display not in displays:
        displays.append(current_display)
    if ":0" not in displays:
        displays.append(":0")
    return displays


def get_x11_display() -> str:
    """Find the primary active X11 display for screen capture."""
    candidates = get_candidate_displays()
    return candidates[0] if candidates else ":0"


def resolve_configured_region(config: dict) -> Optional[dict]:
    """Resolve capture region from configured preset or custom coordinates."""
    mode = config.get("ocr_mode", "bottom_30")
    if mode in ("fullscreen", "full", "auto"):
        return None
    if mode in ("bottom_30", "region"):
        return {"x": 0, "y": 70, "w": 100, "h": 30, "unit": "percent"}
    if mode == "bottom_40":
        return {"x": 0, "y": 60, "w": 100, "h": 40, "unit": "percent"}
    if mode == "center":
        return {"x": 15, "y": 25, "w": 70, "h": 50, "unit": "percent"}
    if mode == "custom":
        try:
            return {
                "x": float(config.get("custom_region_x", 0)),
                "y": float(config.get("custom_region_y", 70)),
                "w": float(config.get("custom_region_w", 100)),
                "h": float(config.get("custom_region_h", 30)),
                "unit": "percent",
            }
        except (TypeError, ValueError):
            return {"x": 0, "y": 70, "w": 100, "h": 30, "unit": "percent"}
    return None


def crop_image(path: str, region: dict, logger=None) -> None:
    """Crop an image file in-place to the given region (supports pixels or percentages)."""
    if not region or not all(k in region for k in ("x", "y", "w", "h")):
        return
    try:
        from PIL import Image
        with Image.open(path) as im:
            im_w, im_h = im.size
            is_percent = region.get("unit") in ("percent", "%") or (
                region.get("unit") is None
                and 0 <= float(region["x"]) <= 100
                and 0 <= float(region["y"]) <= 100
                and 0 < float(region["w"]) <= 100
                and 0 < float(region["h"]) <= 100
                and im_w > 200 and im_h > 200
            )
            if is_percent:
                x = int(round(im_w * (float(region["x"]) / 100.0)))
                y = int(round(im_h * (float(region["y"]) / 100.0)))
                w = int(round(im_w * (float(region["w"]) / 100.0)))
                h = int(round(im_h * (float(region["h"]) / 100.0)))
            else:
                x = int(region["x"])
                y = int(region["y"])
                w = int(region["w"])
                h = int(region["h"])

            x = max(0, min(x, im_w - 1))
            y = max(0, min(y, im_h - 1))
            w = max(1, min(w, im_w - x))
            h = max(1, min(h, im_h - y))

            if w > 10 and h > 10:
                im.crop((x, y, x + w, y + h)).save(path)
                if logger:
                    logger.info(f"Cropped screenshot ({im_w}x{im_h}) to ({x}, {y}, {w}, {h})")
    except Exception as e:
        if logger:
            logger.warning(f"Failed to crop region from screenshot: {e}")


def session_cmd_and_env(
    cmd: list,
    display: Optional[str] = None,
    geteuid_fn: Callable[[], int] = os.geteuid,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
) -> tuple[list, dict]:
    """Build command/env for screen capture, dropping to user 'deck' only when it exists."""
    env = dict(os.environ)
    if display:
        env["DISPLAY"] = display
    if "XDG_RUNTIME_DIR" not in env and os.path.exists("/run/user/1000"):
        env["XDG_RUNTIME_DIR"] = "/run/user/1000"
    if geteuid_fn() == 0 and which_fn("runuser"):
        try:
            import pwd
            pwd.getpwnam("deck")
            cmd = ["runuser", "-u", "deck", "--"] + cmd
        except KeyError:
            pass
    return cmd, env


def cleanup_file(path: str) -> None:
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass


def publish_latest_capture(data_dir: str, source_path: str, logger=None) -> str:
    """Atomically publish a completed capture image for diagnostics without racing callers."""
    latest_path = os.path.join(data_dir, "capture.png")
    staging_path = os.path.join(data_dir, f"capture-latest-{uuid.uuid4().hex}.png")
    try:
        shutil.copyfile(source_path, staging_path)
        os.replace(staging_path, latest_path)
        return latest_path
    except Exception as e:
        if logger:
            logger.warning(f"Failed to publish latest capture image: {e}")
        cleanup_file(staging_path)
        return ""


def frame_mad(path_a: str, path_b: str) -> float:
    """Compute 160x90 grayscale mean absolute difference between two frame files."""
    import numpy as np
    from PIL import Image
    with Image.open(path_a) as ia, Image.open(path_b) as ib:
        a = np.asarray(ia.convert("L").resize((160, 90)), dtype=np.float32)
        b = np.asarray(ib.convert("L").resize((160, 90)), dtype=np.float32)
    return float(np.mean(np.abs(a - b)))


async def run_pipewire_capture(
    output_path: str,
    region: Optional[dict] = None,
    cmd_env_fn: Callable = session_cmd_and_env,
    logger=None,
) -> bool:
    """Capture screen using GStreamer pipewiresrc (native Gamescope compositor capture on SteamOS)."""
    gst_bin = shutil.which("gst-launch-1.0") or "/usr/bin/gst-launch-1.0"
    if not os.path.exists(gst_bin):
        return False

    cleanup_file(output_path)
    cmd, env = cmd_env_fn([
        gst_bin, "-e", "pipewiresrc", "do-timestamp=true", "num-buffers=5",
        "!", "videoconvert", "!", "pngenc", "snapshot=true", "!", "filesink",
        f"location={output_path}",
    ])
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env
        )
        _, stderr = await proc.communicate()
        if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 10000:
            if region and all(k in region for k in ("x", "y", "w", "h")):
                crop_image(output_path, region, logger=logger)
            if logger:
                logger.info(f"Screen captured via PipeWire → {output_path} ({os.path.getsize(output_path)} bytes)")
            return True
        if logger:
            err_msg = stderr.decode(errors="replace")[-300:].strip()
            logger.warning(f"PipeWire capture failed (rc={proc.returncode}): {err_msg}")
    except Exception as e:
        if logger:
            logger.warning(f"PipeWire capture exception: {e}")
    return False


async def run_ffmpeg_capture(
    output_path: str,
    region: Optional[dict] = None,
    candidate_displays: Optional[list[str]] = None,
    cmd_env_fn: Callable = session_cmd_and_env,
    logger=None,
) -> bool:
    """Capture screen using ffmpeg x11grab across candidate displays."""
    ffmpeg_bin = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
    for display in (candidate_displays or get_candidate_displays()):
        cmd, env = cmd_env_fn(
            [ffmpeg_bin, "-y", "-f", "x11grab", "-i", display, "-vframes", "1", output_path],
            display=display,
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env
            )
            _, stderr = await proc.communicate()
            if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                if region and all(k in region for k in ("x", "y", "w", "h")):
                    crop_image(output_path, region, logger=logger)
                if logger:
                    logger.info(f"ffmpeg captured screen on display {display} → {output_path}")
                return True
            if logger:
                err_msg = stderr.decode(errors="replace")[-500:].strip()
                logger.warning(f"ffmpeg capture failed on {display} (rc={proc.returncode}): {err_msg}")
        except Exception as e:
            if logger:
                logger.warning(f"ffmpeg capture exception on {display}: {e}")
    return False


async def run_grim_capture(output_path: str, region: Optional[dict] = None, logger=None) -> bool:
    """Capture screen using grim."""
    cmd = ["grim"]
    if region and all(k in region for k in ("x", "y", "w", "h")):
        cmd.extend(["-g", f"{region['x']},{region['y']} {region['w']}x{region['h']}"])
    cmd.append(output_path)
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        _, stderr = await proc.communicate()
        if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
            return True
        if logger:
            logger.warning(f"grim capture failed (rc={proc.returncode}): {stderr.decode(errors='replace')[:200]}")
    except Exception as e:
        if logger:
            logger.warning(f"grim exception: {e}")
    return False


async def run_spectacle_capture(
    output_path: str,
    region: Optional[dict] = None,
    display: Optional[str] = None,
    cmd_env_fn: Callable = session_cmd_and_env,
    logger=None,
) -> bool:
    """Capture screen using spectacle."""
    cmd, env = cmd_env_fn(
        ["spectacle", "-b", "-n", "-f", "-o", output_path],
        display=display or get_x11_display(),
    )
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env
        )
        await proc.communicate()
        if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
            if region and all(k in region for k in ("x", "y", "w", "h")):
                crop_image(output_path, region, logger=logger)
            return True
    except Exception:
        pass
    return False
