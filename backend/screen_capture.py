import os
import asyncio
import uuid
import shutil
from typing import Optional
from backend.plugin_runtime import decky, traced


class ScreenCaptureMixin:
    # ════════════════════════════════════════════════════════════
    #  SCREEN CAPTURE
    # ════════════════════════════════════════════════════════════

    def _get_x11_display(self) -> str:
        """Find the active X11 display for screen capture."""
        candidates = self._get_candidate_displays()
        return candidates[0] if candidates else ":0"

    def _get_candidate_displays(self) -> list:
        """Find candidate active X11 displays for screen capture.

        In SteamOS Game Mode (gamescope --xwayland-count 2):
          :0 is the Steam CEF / overlay display (1920x1080 UI canvas).
          :1 is the actual running game client (e.g. Proton, Wine, native Linux game).
        We prioritize :1 over :0 so screen capture targets the active game,
        not the Steam UI menu.
        """
        displays = []
        # In Game Mode, :1 is the dedicated game display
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

    def get_configured_region(self) -> Optional[dict]:
        """Resolve capture region from configured preset or custom coordinates."""
        mode = self.config.get("ocr_mode", "bottom_30")
        if mode in ("fullscreen", "full", "auto"):
            return None
        elif mode == "bottom_30":
            return {"x": 0, "y": 70, "w": 100, "h": 30, "unit": "percent"}
        elif mode == "bottom_40":
            return {"x": 0, "y": 60, "w": 100, "h": 40, "unit": "percent"}
        elif mode == "center":
            return {"x": 15, "y": 25, "w": 70, "h": 50, "unit": "percent"}
        elif mode == "custom":
            try:
                x = float(self.config.get("custom_region_x", 0))
                y = float(self.config.get("custom_region_y", 70))
                w = float(self.config.get("custom_region_w", 100))
                h = float(self.config.get("custom_region_h", 30))
                return {"x": x, "y": y, "w": w, "h": h, "unit": "percent"}
            except (TypeError, ValueError):
                return {"x": 0, "y": 70, "w": 100, "h": 30, "unit": "percent"}
        elif mode == "region":
            # Backward-compatibility for existing configs
            return {"x": 0, "y": 70, "w": 100, "h": 30, "unit": "percent"}
        return None

    def _crop_image(self, path: str, region: dict):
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
                    and (im_w > 200 and im_h > 200)
                )

                if is_percent:
                    rx = float(region["x"])
                    ry = float(region["y"])
                    rw = float(region["w"])
                    rh = float(region["h"])
                    x = int(round(im_w * (rx / 100.0)))
                    y = int(round(im_h * (ry / 100.0)))
                    w = int(round(im_w * (rw / 100.0)))
                    h = int(round(im_h * (rh / 100.0)))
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
                    cropped = im.crop((x, y, x + w, y + h))
                    cropped.save(path)
                    decky.logger.info(f"Cropped screenshot ({im_w}x{im_h}) to ({x}, {y}, {w}, {h})")
        except Exception as e:
            decky.logger.warning(f"Failed to crop region from screenshot: {e}")

    def _session_cmd_and_env(self, cmd: list, display: str = None) -> tuple:
        """Build command/env for screen capture, dropping to user 'deck' only when it actually exists."""
        env = dict(os.environ)
        if display:
            env["DISPLAY"] = display
        if "XDG_RUNTIME_DIR" not in env and os.path.exists("/run/user/1000"):
            env["XDG_RUNTIME_DIR"] = "/run/user/1000"
        if os.geteuid() == 0 and shutil.which("runuser"):
            try:
                import pwd
                pwd.getpwnam("deck")
                cmd = ["runuser", "-u", "deck", "--"] + cmd
            except KeyError:
                pass
        return cmd, env

    async def _capture_pipewire(self, output_path: str, region: dict = None) -> bool:
        """Capture screen using GStreamer pipewiresrc (native Gamescope compositor capture on SteamOS)."""
        gst_bin = shutil.which("gst-launch-1.0") or "/usr/bin/gst-launch-1.0"
        if not os.path.exists(gst_bin):
            return False

        if os.path.exists(output_path):
            try:
                os.remove(output_path)
            except OSError:
                pass

        cmd = [
            gst_bin,
            "-e",
            "pipewiresrc",
            "do-timestamp=true",
            "num-buffers=5",
            "!",
            "videoconvert",
            "!",
            "pngenc",
            "snapshot=true",
            "!",
            "filesink",
            f"location={output_path}",
        ]
        cmd, env = self._session_cmd_and_env(cmd)

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            _, stderr = await proc.communicate()
            if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 10000:
                if region and all(k in region for k in ("x", "y", "w", "h")):
                    self._crop_image(output_path, region)
                decky.logger.info(f"Screen captured via PipeWire → {output_path} ({os.path.getsize(output_path)} bytes)")
                return True
            err_msg = stderr.decode(errors="replace")[-300:].strip()
            decky.logger.warning(f"PipeWire capture failed (rc={proc.returncode}): {err_msg}")
        except Exception as e:
            decky.logger.warning(f"PipeWire capture exception: {e}")

        return False

    @staticmethod
    def _cleanup_file(path: str):
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass

    def _publish_latest_capture(self, source_path: str) -> str:
        """Atomically publish a completed capture image for diagnostics without racing callers."""
        latest_path = os.path.join(self.data_dir, "capture.png")
        staging_path = os.path.join(self.data_dir, f"capture-latest-{uuid.uuid4().hex}.png")
        try:
            shutil.copyfile(source_path, staging_path)
            os.replace(staging_path, latest_path)
            return latest_path
        except Exception as e:
            decky.logger.warning(f"Failed to publish latest capture image: {e}")
            self._cleanup_file(staging_path)
            return ""

    @traced
    async def capture_screen(self, region: dict = None) -> str:
        """
        Capture the screen (or a region) using the best available tool on SteamOS.
        Primary: GStreamer pipewiresrc (Gamescope compositor stream, instant & pixel-perfect).
        Fallback 1: ffmpeg x11grab.
        Fallback 2: grim (Wayland screencopy protocol).
        Fallback 3: spectacle (KDE Plasma desktop mode).

        Args:
            region: Optional {"x": int, "y": int, "w": int, "h": int}
        Returns:
            Path to the captured PNG, or error string starting with "ERROR:"
        """
        os.makedirs(self.data_dir, exist_ok=True)
        output_path = os.path.join(self.data_dir, f"capture-{uuid.uuid4().hex}.png")
        if region is None:
            region = self.get_configured_region()

        # 1. Primary: GStreamer pipewiresrc (native to Gamescope/SteamOS)
        if shutil.which("gst-launch-1.0"):
            success = await self._capture_pipewire(output_path, region)
            if success:
                return output_path
            self._cleanup_file(output_path)

        # 2. Secondary fallback: ffmpeg x11grab
        if shutil.which("ffmpeg"):
            success = await self._capture_ffmpeg(output_path, region)
            if success:
                decky.logger.info(f"Screen captured via ffmpeg → {output_path}")
                return output_path
            self._cleanup_file(output_path)

        # 3. Fallback: grim (custom Wayland session)
        if shutil.which("grim"):
            success = await self._capture_grim(output_path, region)
            if success:
                decky.logger.info(f"Screen captured via grim → {output_path}")
                return output_path
            self._cleanup_file(output_path)

        # 4. Fallback: spectacle (KDE Plasma desktop mode)
        if shutil.which("spectacle"):
            success = await self._capture_spectacle(output_path, region)
            if success:
                decky.logger.info(f"Screen captured via spectacle → {output_path}")
                return output_path
            self._cleanup_file(output_path)

        return (
            "ERROR: Capture failed: No working screenshot tool found. Checked GStreamer PipeWire, ffmpeg, grim, and spectacle. "
            "Please ensure gst-launch-1.0 or ffmpeg is present on SteamOS."
        )

    async def _capture_once(self, region: dict = None) -> str:
        """Capture one frame using the configured capture_screen pipeline."""
        return await self.capture_screen(region)

    @staticmethod
    def _frame_mad(path_a: str, path_b: str) -> float:
        import numpy as np
        from PIL import Image
        with Image.open(path_a) as ia, Image.open(path_b) as ib:
            a = np.asarray(ia.convert("L").resize((160, 90)), dtype=np.float32)
            b = np.asarray(ib.convert("L").resize((160, 90)), dtype=np.float32)
        return float(np.mean(np.abs(a - b)))

    async def _capture_stable_frame(self, region: dict = None) -> str:
        """Capture and wait briefly for typewriter dialogue animation to settle if enabled."""
        first = await self._capture_once(region)
        if not self.config.get("stable_capture", False) or first.startswith("ERROR"):
            return first
        current = first
        for _ in range(2):
            await asyncio.sleep(0.09)
            nxt = await self._capture_once(region)
            if nxt.startswith("ERROR"):
                return current
            try:
                diff = self._frame_mad(current, nxt)
            except Exception:
                diff = 0.0
            self._cleanup_file(current)
            current = nxt
            if diff <= 1.2:
                break
        return current

    async def _capture_ffmpeg(self, output_path: str, region: dict = None) -> bool:
        """Capture screen using ffmpeg x11grab across candidate displays."""
        ffmpeg_bin = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
        candidate_displays = self._get_candidate_displays()

        for display in candidate_displays:
            cmd = [ffmpeg_bin, "-y", "-f", "x11grab", "-i", display, "-vframes", "1", output_path]
            cmd, env = self._session_cmd_and_env(cmd, display=display)

            try:
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=env,
                )
                _, stderr = await proc.communicate()
                if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                    if region and all(k in region for k in ("x", "y", "w", "h")):
                        self._crop_image(output_path, region)
                    decky.logger.info(f"ffmpeg captured screen on display {display} → {output_path}")
                    return True
                err_msg = stderr.decode(errors="replace")[-500:].strip()
                decky.logger.warning(f"ffmpeg capture failed on {display} (rc={proc.returncode}): {err_msg}")
            except Exception as e:
                decky.logger.warning(f"ffmpeg capture exception on {display}: {e}")

        return False

    async def _capture_grim(self, output_path: str, region: dict = None) -> bool:
        """Capture screen using grim."""
        cmd = ["grim"]
        if region and all(k in region for k in ("x", "y", "w", "h")):
            geometry = f"{region['x']},{region['y']} {region['w']}x{region['h']}"
            cmd.extend(["-g", geometry])
        cmd.append(output_path)
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, stderr = await proc.communicate()
            if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                return True
            decky.logger.warning(f"grim capture failed (rc={proc.returncode}): {stderr.decode(errors='replace')[:200]}")
        except Exception as e:
            decky.logger.warning(f"grim exception: {e}")
        return False

    async def _capture_spectacle(self, output_path: str, region: dict = None) -> bool:
        """Capture screen using spectacle."""
        display = self._get_x11_display()
        cmd, env = self._session_cmd_and_env(
            ["spectacle", "-b", "-n", "-f", "-o", output_path],
            display=display,
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
            await proc.communicate()
            if proc.returncode == 0 and os.path.exists(output_path) and os.path.getsize(output_path) > 0:
                if region and all(k in region for k in ("x", "y", "w", "h")):
                    self._crop_image(output_path, region)
                return True
        except Exception:
            pass
        return False
