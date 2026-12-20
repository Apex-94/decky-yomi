import asyncio
from backend.plugin_runtime import decky, traced


class TrackpadMixin:
    # ════════════════════════════════════════════════════════════
    #  TRACKPAD REGION SELECTION (evdev)
    # ════════════════════════════════════════════════════════════

    @traced
    async def start_trackpad_selection(self) -> dict:
        """
        Listen to the trackpad/touchscreen for a drag gesture.
        Returns region coords mapped to screen space.
        """
        SCREEN_W = 1280
        SCREEN_H = 800
        TRACKPAD_MAX = 32767  # Default fallback range

        try:
            from evdev import InputDevice, ecodes, list_devices as evdev_list
        except ImportError:
            return {"error": "evdev not installed"}

        devices = []
        trackpad = None
        try:
            device_paths = evdev_list()
            for path in device_paths:
                try:
                    dev = InputDevice(path)
                    devices.append(dev)
                    name_lower = dev.name.lower()
                    caps = dev.capabilities()
                    # Check for explicit trackpad / touchpad
                    if "trackpad" in name_lower or "touchpad" in name_lower:
                        if "right" in name_lower:
                            trackpad = dev
                            break
                        elif trackpad is None:
                            trackpad = dev
                    # Touchscreen (e.g. FTS3528 on Steam Deck) or ABS+TOUCH device
                    elif ecodes.EV_ABS in caps and ecodes.EV_KEY in caps:
                        abs_caps = caps[ecodes.EV_ABS]
                        abs_codes = [c[0] if isinstance(c, tuple) else c for c in abs_caps]
                        key_caps = caps[ecodes.EV_KEY]
                        if ecodes.ABS_X in abs_codes and ecodes.ABS_Y in abs_codes:
                            if ecodes.BTN_TOUCH in key_caps or ecodes.BTN_LEFT in key_caps:
                                if trackpad is None:
                                    trackpad = dev
                except Exception:
                    continue

            if not trackpad:
                configured = self.get_configured_region()
                if configured:
                    decky.logger.info("start_trackpad_selection: No evdev touch device found; falling back to configured preset.")
                    return configured
                return {"error": "No trackpad or touch device found on this system. Please select a dialogue preset in Settings."}

            # Determine dynamic axis ranges
            max_x = TRACKPAD_MAX
            max_y = TRACKPAD_MAX
            try:
                absinfo_x = trackpad.absinfo(ecodes.ABS_X)
                absinfo_y = trackpad.absinfo(ecodes.ABS_Y)
                if absinfo_x and absinfo_x.max > 0:
                    max_x = absinfo_x.max
                if absinfo_y and absinfo_y.max > 0:
                    max_y = absinfo_y.max
            except Exception:
                pass

            current_x = current_y = 0
            start_x = start_y = None
            end_x = end_y = None

            # Read events with a timeout so we don't hang forever
            try:
                events = self._read_trackpad_events(trackpad)
                deadline = asyncio.get_running_loop().time() + 10.0
                while True:
                    event = await asyncio.wait_for(
                        anext(events), max(0.001, deadline - asyncio.get_running_loop().time())
                    )
                    if event is None:
                        break
                    ev_type, ev_code, ev_value = event

                    if ev_type == 3:  # EV_ABS
                        if ev_code == 0:   # ABS_X
                            current_x = ev_value
                        elif ev_code == 1:  # ABS_Y
                            current_y = ev_value
                    elif ev_type == 1:  # EV_KEY
                        if ev_code in (330, 272):  # BTN_TOUCH or BTN_LEFT
                            if ev_value == 1:
                                start_x, start_y = current_x, current_y
                            elif ev_value == 0:
                                end_x, end_y = current_x, current_y
                                break
            except asyncio.TimeoutError:
                return {"error": "Region selection timed out (10s)"}

            if start_x is not None and end_x is not None:
                region = {
                    "x": int(min(start_x, end_x) / max_x * SCREEN_W),
                    "y": int(min(start_y, end_y) / max_y * SCREEN_H),
                    "w": max(10, int(abs(end_x - start_x) / max_x * SCREEN_W)),
                    "h": max(10, int(abs(end_y - start_y) / max_y * SCREEN_H)),
                }
                decky.logger.info(f"Region selected: {region}")
                return region

            return {"error": "No complete drag gesture detected"}

        except Exception as e:
            decky.logger.error(f"Region selection failed: {e}")
            return {"error": str(e)}
        finally:
            for d in devices:
                try:
                    d.close()
                except Exception:
                    pass

    async def _read_trackpad_events(self, device):
        """Async generator yielding (type, code, value) tuples from evdev."""
        try:
            async for event in device.async_read_loop():
                yield (event.type, event.code, event.value)
        except Exception:
            yield None
