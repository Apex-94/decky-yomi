"""Low-level controller button monitor for Steam Deck / Legion Go S (hidraw) and external pads (evdev).

Provides raw button state (including rear grip buttons L4/L5/R4/R5 and Legion Go S Y1/Y2)
which Steam normally consumes before regular browser window event listeners.
"""

import fcntl
import glob
import mmap
import os
import select
import struct
import threading
import time
from typing import Dict, List, Optional, Set, Tuple

# Steam Deck Controller constants
VALVE_VID = 0x28DE
STEAMDECK_PID = 0x1205
INPUTPLUMBER_PID = 0x12FB
PACKET_SIZE = 64

# Lenovo Legion Go S Controller constants (QinHeng Electronics)
LEGION_GO_S_VID = 0x1A86
LEGION_GO_S_XINPUT_PID = 0xE310
LEGION_GO_S_DINPUT_PID = 0xE311
LEGION_GO_S_PACKET_SIZE = 32

# Button masks in Bytes 0..2 of Legion Go S 32-byte XInputDataReport (msb0 bit order)
LEGION_GO_S_BUTTONS: Tuple[Tuple[int, int, str], ...] = (
    # Byte 0
    (0, 0x80, "DPAD_RIGHT"),
    (0, 0x40, "DPAD_LEFT"),
    (0, 0x20, "DPAD_DOWN"),
    (0, 0x10, "DPAD_UP"),
    (0, 0x08, "R3"),
    (0, 0x04, "L3"),
    (0, 0x02, "QAM"),
    (0, 0x01, "STEAM"),
    # Byte 1
    (1, 0x80, "R2"),
    (1, 0x40, "R1"),
    (1, 0x20, "L2"),
    (1, 0x10, "L1"),
    (1, 0x08, "Y"),
    (1, 0x04, "X"),
    (1, 0x02, "B"),
    (1, 0x01, "A"),
    # Byte 2
    (2, 0x80, "START"),
    (2, 0x40, "SELECT"),
    (2, 0x02, "R4"),  # Y2 (rear right)
    (2, 0x01, "L4"),  # Y1 (rear left)
)

# Linux evdev constants (pure-Python /dev/input/event* reader, no C compiler required)
EV_KEY = 0x01
EV_ABS = 0x03
INPUT_EVENT_STRUCT = struct.Struct("llHHi")

EVDEV_KEY_MAP: Dict[int, str] = {
    0x130: "A",           # BTN_SOUTH
    0x131: "B",           # BTN_EAST
    0x133: "X",           # BTN_NORTH
    0x134: "Y",           # BTN_WEST
    0x136: "L1",          # BTN_TL
    0x137: "R1",          # BTN_TR
    0x138: "L2",          # BTN_TL2
    0x139: "R2",          # BTN_TR2
    0x13A: "SELECT",      # BTN_SELECT
    0x13B: "START",       # BTN_START
    0x13C: "STEAM",       # BTN_MODE
    0x13D: "L3",          # BTN_THUMBL
    0x13E: "R3",          # BTN_THUMBR
    0x220: "DPAD_UP",     # BTN_DPAD_UP
    0x221: "DPAD_DOWN",   # BTN_DPAD_DOWN
    0x222: "DPAD_LEFT",   # BTN_DPAD_LEFT
    0x223: "DPAD_RIGHT",  # BTN_DPAD_RIGHT
    0x224: "L4",          # BTN_GRIPL
    0x225: "R4",          # BTN_GRIPR
    0x226: "L5",          # BTN_GRIPL2
    0x227: "R5",          # BTN_GRIPR2
    0x2C0: "L4",          # BTN_TRIGGER_HAPPY1
    0x2C1: "R4",          # BTN_TRIGGER_HAPPY2
    0x2C2: "L5",          # BTN_TRIGGER_HAPPY3
    0x2C3: "R5",          # BTN_TRIGGER_HAPPY4
}

ABS_Z = 0x02
ABS_RZ = 0x05
ABS_HAT0X = 0x10
ABS_HAT0Y = 0x11

def _eviocgbit(ev_type: int, length: int) -> int:
    return (2 << 30) | (length << 16) | (ord("E") << 8) | (0x20 + ev_type)

def _eviocgabs(abs_code: int) -> int:
    return (2 << 30) | (24 << 16) | (ord("E") << 8) | (0x40 + abs_code)

def _eviocgname(length: int) -> int:
    return (2 << 30) | (length << 16) | (ord("E") << 8) | 0x06

# Button masks in ButtonsL (bytes 8-11, uint32 little-endian)
BUTTONS_L = {
    "R2": 0x00000001,
    "L2": 0x00000002,
    "R1": 0x00000004,
    "L1": 0x00000008,
    "Y": 0x00000010,
    "B": 0x00000020,
    "X": 0x00000040,
    "A": 0x00000080,
    "DPAD_UP": 0x00000100,
    "DPAD_RIGHT": 0x00000200,
    "DPAD_LEFT": 0x00000400,
    "DPAD_DOWN": 0x00000800,
    "SELECT": 0x00001000,
    "STEAM": 0x00002000,
    "START": 0x00004000,
    "L5": 0x00008000,
    "R5": 0x00010000,
    "LEFT_PAD_TOUCH": 0x00080000,
    "RIGHT_PAD_TOUCH": 0x00100000,
    "L3": 0x00400000,
    "R3": 0x04000000,
}

# Button masks in ButtonsH (bytes 12-15, uint32 little-endian)
BUTTONS_H = {
    "L4": 0x00000200,
    "R4": 0x00000400,
    "QAM": 0x00040000,
}

# DroidDeck RBIF (fakeinput-rings/ring0) shared-memory input constants
RBIF_MAGIC = b"RBIF"
RBIF_VERSION = 2
RBIF_HEADER_SIZE = 64
RBIF_IMU_OFFSET = 0x18040
RBIF_IMU_MAGIC = b"IMU1"
RBIF_MIN_TAIL_SIZE = 0x18070

# Bit positions in RBIF header +0x28 (uint32 LE)
RBIF_BASE_BUTTONS = (
    (0x001, "A"),
    (0x002, "B"),
    (0x004, "X"),
    (0x008, "Y"),
    (0x010, "L1"),
    (0x020, "R1"),
    (0x040, "SELECT"),
    (0x080, "START"),
    (0x100, "L3"),
    (0x200, "R3"),
    (0x400, "STEAM"),
    (0x800, "QAM"),
)

# Bit positions in RBIF IMU1 tail +0x28 (ring0 +0x18068, uint32 LE)
RBIF_EXTRA_BUTTONS = (
    (0x01, "L4"),
    (0x02, "R4"),
    (0x04, "L5"),
    (0x08, "R5"),
    (0x10, "LEFT_PAD_TOUCH"),
    (0x20, "RIGHT_PAD_TOUCH"),
)


class ControllerButtonMonitor:
    """Monitors controller inputs via /dev/hidraw (Steam Deck / Legion Go S), evdev, or DroidDeck rings."""

    def __init__(self, logger=None):
        self.logger = logger
        self.device_path: Optional[str] = None
        self.device_fd: Optional[int] = None
        self.device_protocol: str = "steam_deck"
        self.device_is_primary_iface: bool = False
        self.evdev_fds: List[int] = []
        self.evdev_fd_to_path: Dict[int, str] = {}
        self.evdev_states: Dict[int, Set[str]] = {}
        self.evdev_abs_ranges: Dict[int, Dict[int, Tuple[int, int]]] = {}
        self.last_evdev_buttons: Set[str] = set()
        self.evdev_buttons: Set[str] = set()
        self.hidraw_buttons: Set[str] = set()
        self.ring_path: Optional[str] = None
        self.ring_fd: Optional[int] = None
        self.ring_mmap: Optional[mmap.mmap] = None
        self.ring_size: int = 0
        self.running: bool = False
        self.thread: Optional[threading.Thread] = None
        self.evdev_thread: Optional[threading.Thread] = None
        self.lock = threading.Lock()
        self.current_buttons: Set[str] = set()
        self.last_buttons_l: int = 0
        self.last_buttons_h: int = 0
        self.last_ring_buttons: Set[str] = set()
        self._logged_legion_sample: bool = False
        self._logged_hidraw_sample: bool = False
        self._unmapped_evdev_logged: Set[Tuple[int, int]] = set()

    def _log(self, level: str, msg: str):
        if self.logger:
            getattr(self.logger, level, self.logger.info)(f"[ControllerMonitor] {msg}")

    @staticmethod
    def _match_hidraw_protocol(uevent_upper: str) -> Optional[str]:
        # Only match Valve Steam Deck (28DE:1205) and InputPlumber virtual Deck (28DE:12FB).
        # Never open 1A86:* Legion Go S vendor hidraw nodes — InputPlumber hides the gamepad
        # interface (:1.6) and reading the remaining interfaces can stall controller input.
        if "28DE" in uevent_upper and "1205" in uevent_upper:
            return "steam_deck"
        if "28DE" in uevent_upper and "12FB" in uevent_upper:
            return "inputplumber"
        return None

    def find_hidraw_device(self) -> Optional[str]:
        """Find a supported readable Valve gamepad hidraw device (Steam Deck :1.2 or InputPlumber 12FB)."""
        self.device_is_primary_iface = False
        indices = set(range(32))
        for p in glob.glob("/dev/hidraw*"):
            suffix = p.removeprefix("/dev/hidraw")
            if suffix.isdigit():
                indices.add(int(suffix))

        candidates: List[Tuple[int, str, str, str]] = []
        scanned: List[str] = []
        for i in sorted(indices):
            path = f"/dev/hidraw{i}"
            if not os.path.exists(path):
                continue
            readable = os.access(path, os.R_OK)
            uevent_path = f"/sys/class/hidraw/hidraw{i}/device/uevent"
            try:
                if os.path.exists(uevent_path):
                    with open(uevent_path, "r") as f:
                        content = f.read().upper()
                    hid_id = next((ln for ln in content.splitlines() if ln.startswith("HID_ID=")), "")
                    hid_name = next((ln for ln in content.splitlines() if ln.startswith("HID_NAME=")), "")
                    desc = f"{path}[{'R' if readable else '-'}]({hid_id},{hid_name})"
                    proto = self._match_hidraw_protocol(content) if readable else None
                    if proto:
                        candidates.append((i, path, proto, desc))
                    elif hid_id or hid_name:
                        scanned.append(desc)
            except Exception:
                pass

        if not candidates and scanned:
            self._log("info", f"No matching readable hidraw; scanned: {', '.join(scanned[:16])}")

        # Prefer known gamepad USB interfaces (:1.2 for Steam Deck / InputPlumber)
        preferred_iface = {"steam_deck": ":1.2/", "inputplumber": ":1.2/"}
        for i, path, proto, desc in candidates:
            try:
                link = os.readlink(f"/sys/class/hidraw/hidraw{i}")
                if preferred_iface[proto] in link:
                    self.device_protocol = proto
                    self.device_is_primary_iface = proto == "steam_deck"
                    self._log("info", f"Found {proto} gamepad interface: {desc} link={link}")
                    return path
            except Exception:
                pass

        # Fallback to readable candidate that actively yields packets (never blind candidates[-1])
        for i, path, proto, desc in candidates:
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                readable, _, _ = select.select([fd], [], [], 0.05)
                if readable:
                    os.read(fd, PACKET_SIZE)
                    os.close(fd)
                    self.device_protocol = proto
                    self.device_is_primary_iface = False
                    self._log("info", f"Found active {proto} controller: {desc}")
                    return path
                os.close(fd)
            except Exception:
                pass

        return None

    def find_fakeinput_ring(self) -> Optional[str]:
        """Locate DroidDeck's shared-memory input ring when no hidraw device exists.

        DroidDeck only exposes its virtual /dev/hidraw16 device to Steam itself, so
        the plugin reads the underlying RBIF v2 ring buffer directly instead.
        """
        candidates = []
        memfd_paths = os.environ.get("FAKE_EVDEV_MEMFD_PATHS", "")
        for part in memfd_paths.split(";"):
            if "=" in part:
                slot, path = part.split("=", 1)
                if slot.strip() == "0" and path.strip():
                    candidates.append(path.strip())
        fake_evdev_dir = os.environ.get("FAKE_EVDEV_DIR", "")
        if fake_evdev_dir:
            candidates.append(
                os.path.join(os.path.dirname(os.path.normpath(fake_evdev_dir)), "fakeinput-rings", "ring0")
            )
        candidates.append("/data/user/0/com.droiddeck.launcher/files/session/dev/fakeinput-rings/ring0")

        seen = set()
        for path in candidates:
            if not path or path in seen:
                continue
            seen.add(path)
            if not os.path.isfile(path):
                continue
            try:
                if os.path.getsize(path) < RBIF_HEADER_SIZE:
                    continue
                with open(path, "rb") as f:
                    hdr = f.read(16)
                magic, ver, entry_size, _cap = struct.unpack("<4sIII", hdr)
                if magic == RBIF_MAGIC and ver == RBIF_VERSION and entry_size == 24:
                    return path
            except Exception:
                continue
        return None

    def _start_hidraw(self) -> bool:
        self.device_protocol = "steam_deck"
        self.device_is_primary_iface = False
        self.device_path = self.find_hidraw_device()
        if not self.device_path:
            return False

        # Only physical Steam Deck (28DE:1205 on :1.2/) is safe for O_RDWR + CLEAR_DIGITAL_MAPPINGS (0x81).
        # Never send 0x81 to InputPlumber (28DE:12FB) or Legion Go S — doing so can lock up all buttons.
        allow_clear_mappings = self.device_protocol == "steam_deck" and self.device_is_primary_iface
        if allow_clear_mappings:
            try:
                self.device_fd = os.open(self.device_path, os.O_RDWR | os.O_NONBLOCK)
                self._log("info", f"Opened {self.device_path} with O_RDWR")
            except Exception:
                self.device_fd = None
        if self.device_fd is None:
            try:
                self.device_fd = os.open(self.device_path, os.O_RDONLY | os.O_NONBLOCK)
                self._log("info", f"Opened {self.device_path} with O_RDONLY")
            except Exception as e:
                self._log("error", f"Failed to open {self.device_path}: {e}")
                self.device_fd = None
                return False

        if allow_clear_mappings:
            try:
                HIDIOCSFEATURE = lambda size: (0xC0000000 | (size << 16) | (ord('H') << 8) | 0x06)
                buf = bytes([0x81]) + bytes(63)
                fcntl.ioctl(self.device_fd, HIDIOCSFEATURE(64), buf)
                self._log("info", "Sent CLEAR_DIGITAL_MAPPINGS feature report to controller")
            except Exception as e:
                self._log("debug", f"Feature report skipped or failed: {e}")

        self.running = True
        self.thread = threading.Thread(target=self._read_loop, daemon=True)
        self.thread.start()
        self._log("info", f"Started monitoring {self.device_path} ({self.device_protocol})")
        return True

    def _start_fakeinput_ring(self) -> bool:
        self.ring_path = self.find_fakeinput_ring()
        if not self.ring_path:
            return False
        try:
            size = os.path.getsize(self.ring_path)
            fd = os.open(self.ring_path, os.O_RDONLY)
            mm = mmap.mmap(fd, size, access=mmap.ACCESS_READ)
            self.ring_fd = fd
            self.ring_mmap = mm
            self.ring_size = size
            self.running = True
            self.thread = threading.Thread(target=self._ring_read_loop, daemon=True)
            self.thread.start()
            self._log("info", f"Started monitoring DroidDeck RBIF ring at {self.ring_path}")
            return True
        except Exception as e:
            self._log("error", f"Failed to open DroidDeck ring {self.ring_path}: {e}")
            self._close_ring()
            return False

    def _close_ring(self):
        if self.ring_mmap is not None:
            try:
                self.ring_mmap.close()
            except Exception:
                pass
            self.ring_mmap = None
        if self.ring_fd is not None:
            try:
                os.close(self.ring_fd)
            except Exception:
                pass
            self.ring_fd = None
        self.ring_size = 0

    @staticmethod
    def _has_evdev_bit(mask_bytes: bytes, code: int) -> bool:
        byte_idx = code >> 3
        return byte_idx < len(mask_bytes) and bool(mask_bytes[byte_idx] & (1 << (code & 7)))

    def find_evdev_devices(self, quiet: bool = False) -> List[str]:
        """Find all /dev/input/event* devices that expose gamepad buttons."""
        paths = []
        for p in glob.glob("/dev/input/event*"):
            suffix = p.removeprefix("/dev/input/event")
            if suffix.isdigit():
                paths.append((int(suffix), p))
        paths.sort()

        gamepads: List[str] = []
        skipped: List[str] = []
        for _, path in paths:
            fd = None
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
                name_buf = bytearray(256)
                dev_name = path
                try:
                    fcntl.ioctl(fd, _eviocgname(len(name_buf)), name_buf)
                    dev_name = name_buf.split(b"\x00", 1)[0].decode("utf-8", errors="replace") or path
                except Exception:
                    pass
                key_bits = bytearray(96)  # covers up to KEY_MAX (0x2ff)
                fcntl.ioctl(fd, _eviocgbit(EV_KEY, len(key_bits)), key_bits)
                # Match standard gamepads (BTN_SOUTH/BTN_SELECT) or rear grip nodes (BTN_GRIPL/BTN_TRIGGER_HAPPY1)
                if (
                    self._has_evdev_bit(key_bits, 0x130)
                    or self._has_evdev_bit(key_bits, 0x13A)
                    or self._has_evdev_bit(key_bits, 0x224)
                    or self._has_evdev_bit(key_bits, 0x2C0)
                ):
                    gamepads.append(path)
                else:
                    skipped.append(f"{path}({dev_name})")
            except Exception:
                pass
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except Exception:
                        pass
        if skipped and not quiet:
            self._log("info", f"evdev non-gamepad readable nodes: {', '.join(skipped[:12])}")
        return gamepads

    def _open_evdev_path(self, path: str) -> Optional[str]:
        if path in self.evdev_fd_to_path.values():
            return None
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            name_buf = bytearray(256)
            dev_name = path
            try:
                fcntl.ioctl(fd, _eviocgname(len(name_buf)), name_buf)
                dev_name = name_buf.split(b"\x00", 1)[0].decode("utf-8", errors="replace") or path
            except Exception:
                pass
            abs_ranges: Dict[int, Tuple[int, int]] = {}
            for abs_code in (ABS_Z, ABS_RZ):
                try:
                    buf = bytearray(24)
                    fcntl.ioctl(fd, _eviocgabs(abs_code), buf)
                    _val, minimum, maximum, _fuzz, _flat, _res = struct.unpack("6i", buf)
                    if maximum > minimum:
                        abs_ranges[abs_code] = (minimum, maximum)
                except Exception:
                    pass
            self.evdev_fds.append(fd)
            self.evdev_fd_to_path[fd] = path
            self.evdev_states[fd] = set()
            self.evdev_abs_ranges[fd] = abs_ranges
            return f"{path}({dev_name})"
        except Exception as e:
            self._log("warning", f"Failed to open evdev {path}: {e}")
            return None

    def _drop_evdev_fd(self, fd: int, reason: str = ""):
        path = self.evdev_fd_to_path.pop(fd, f"fd={fd}")
        if fd in self.evdev_fds:
            self.evdev_fds.remove(fd)
        self.evdev_states.pop(fd, None)
        self.evdev_abs_ranges.pop(fd, None)
        try:
            os.close(fd)
        except Exception:
            pass
        self._log("info", f"evdev device disconnected: {path}{f' ({reason})' if reason else ''}")

    def _refresh_evdev_devices(self, quiet: bool = True) -> List[str]:
        added: List[str] = []
        for path in self.find_evdev_devices(quiet=quiet):
            label = self._open_evdev_path(path)
            if label:
                added.append(label)
        if added:
            self._log("info", f"Opened evdev gamepad(s): {', '.join(added)}")
        return added

    def _start_evdev(self, allow_empty: bool = False) -> bool:
        added = self._refresh_evdev_devices(quiet=False)
        if not added and not self.evdev_fds and not allow_empty:
            return False

        self.running = True
        self.evdev_thread = threading.Thread(target=self._evdev_read_loop, daemon=True)
        self.evdev_thread.start()
        if self.evdev_fds:
            self._log("info", f"Started evdev monitor ({len(self.evdev_fds)} active)")
        else:
            self._log("info", "Started evdev hotplug watcher (0 gamepads at startup; waiting for game)")
        return True

    def _close_evdev(self):
        for fd in list(self.evdev_fds):
            try:
                os.close(fd)
            except Exception:
                pass
        self.evdev_fds = []
        self.evdev_fd_to_path.clear()
        self.evdev_states.clear()
        self.evdev_abs_ranges.clear()
        self.last_evdev_buttons.clear()
        self.evdev_buttons.clear()

    def start(self) -> bool:
        if self.running:
            return True

        hidraw_ok = self._start_hidraw()
        if hidraw_ok:
            if self.device_protocol != "steam_deck":
                # Keep hotplug-safe evdev watcher running alongside read-only InputPlumber hidraw
                self._start_evdev(allow_empty=True)
            return True
        if self._start_fakeinput_ring():
            return True
        if self._start_evdev(allow_empty=True):
            return True

        self._log("warning", "No compatible hidraw, evdev, or DroidDeck ring device found")
        return False

    def stop(self):
        self.running = False
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.0)
        self.thread = None
        if self.evdev_thread and self.evdev_thread.is_alive():
            self.evdev_thread.join(timeout=1.0)
        self.evdev_thread = None

        if self.device_fd is not None:
            try:
                os.close(self.device_fd)
            except Exception:
                pass
            self.device_fd = None

        self._close_evdev()
        self._close_ring()
        self.hidraw_buttons.clear()

        with self.lock:
            self.current_buttons.clear()
        self._log("info", "Stopped controller monitor")

    @staticmethod
    def _read_seqlock(mm: mmap.mmap, seq_offset: int, reader):
        # Odd sequence numbers mean the Android input bridge is mid-update; retry until consistent.
        for _ in range(4):
            seq1 = struct.unpack_from("<Q", mm, seq_offset)[0]
            if seq1 & 1:
                continue
            val = reader(mm)
            seq2 = struct.unpack_from("<Q", mm, seq_offset)[0]
            if seq1 == seq2:
                return val
        return None

    def _sample_ring_buttons(self) -> Optional[Set[str]]:
        mm = self.ring_mmap
        if mm is None or self.ring_size < RBIF_HEADER_SIZE:
            return None

        state = self._read_seqlock(
            mm, 0x20, lambda buf: struct.unpack_from("<I4x6h", buf, 0x28)
        )
        if state is None:
            return None
        buttons_mask, _ax0, _ax1, trig_r2, trig_l2, dpad_x, dpad_y = state

        active: Set[str] = set()
        for mask, name in RBIF_BASE_BUTTONS:
            if buttons_mask & mask:
                active.add(name)
        if trig_l2 > 0x7F:
            active.add("L2")
        if trig_r2 > 0x7F:
            active.add("R2")
        if dpad_x < 0:
            active.add("DPAD_LEFT")
        elif dpad_x > 0:
            active.add("DPAD_RIGHT")
        if dpad_y < 0:
            active.add("DPAD_UP")
        elif dpad_y > 0:
            active.add("DPAD_DOWN")

        if self.ring_size >= RBIF_MIN_TAIL_SIZE and mm[RBIF_IMU_OFFSET:RBIF_IMU_OFFSET + 4] == RBIF_IMU_MAGIC:
            extra_mask = self._read_seqlock(
                mm, RBIF_IMU_OFFSET + 8, lambda buf: struct.unpack_from("<I", buf, RBIF_IMU_OFFSET + 0x28)[0]
            )
            if extra_mask is not None:
                for mask, name in RBIF_EXTRA_BUTTONS:
                    if extra_mask & mask:
                        active.add(name)

        return active

    def _ring_read_loop(self):
        while self.running and self.ring_mmap is not None:
            try:
                active = self._sample_ring_buttons()
                if active is not None and active != self.last_ring_buttons:
                    self.last_ring_buttons = set(active)
                    with self.lock:
                        self.current_buttons = set(active)
                    if active:
                        self._log("info", f"Buttons active: {sorted(active)}")
                time.sleep(0.016)
            except Exception as e:
                self._log("warning", f"Ring read loop error: {e}")
                time.sleep(0.05)

    def _process_evdev_event(self, fd: int, ev_type: int, code: int, value: int):
        state = self.evdev_states.setdefault(fd, set())
        if ev_type == EV_KEY:
            name = EVDEV_KEY_MAP.get(code)
            if name:
                if value:
                    state.add(name)
                else:
                    state.discard(name)
            elif value == 1 and (ev_type, code) not in self._unmapped_evdev_logged:
                self._unmapped_evdev_logged.add((ev_type, code))
                self._log("info", f"Unmapped evdev EV_KEY code=0x{code:x}")
        elif ev_type == EV_ABS:
            if code == ABS_HAT0X:
                state.discard("DPAD_LEFT")
                state.discard("DPAD_RIGHT")
                if value < 0:
                    state.add("DPAD_LEFT")
                elif value > 0:
                    state.add("DPAD_RIGHT")
            elif code == ABS_HAT0Y:
                state.discard("DPAD_UP")
                state.discard("DPAD_DOWN")
                if value < 0:
                    state.add("DPAD_UP")
                elif value > 0:
                    state.add("DPAD_DOWN")
            elif code in (ABS_Z, ABS_RZ):
                btn = "L2" if code == ABS_Z else "R2"
                lo, hi = self.evdev_abs_ranges.get(fd, {}).get(code, (0, 255))
                if value > lo + (hi - lo) // 2:
                    state.add(btn)
                else:
                    state.discard(btn)
            elif code not in (0, 1, 3, 4) and value != 0 and (ev_type, code) not in self._unmapped_evdev_logged:
                self._unmapped_evdev_logged.add((ev_type, code))
                self._log("info", f"Unmapped evdev EV_ABS code=0x{code:x} val={value}")

    def _merge_buttons(self):
        with self.lock:
            self.current_buttons = self.hidraw_buttons | self.evdev_buttons

    def _sync_evdev_buttons(self):
        merged: Set[str] = set()
        for s in self.evdev_states.values():
            merged |= s
        if merged != self.last_evdev_buttons:
            self.last_evdev_buttons = set(merged)
            self.evdev_buttons = set(merged)
            self._merge_buttons()
            if merged:
                self._log("info", f"Buttons active: {sorted(merged)}")

    def _evdev_read_loop(self):
        ev_size = INPUT_EVENT_STRUCT.size
        next_rescan = time.monotonic() + 2.0
        while self.running:
            now = time.monotonic()
            if now >= next_rescan:
                self._refresh_evdev_devices(quiet=True)
                next_rescan = now + 2.0

            if not self.evdev_fds:
                time.sleep(0.25)
                continue

            try:
                readable, _, _ = select.select(list(self.evdev_fds), [], [], 0.1)
                if not readable:
                    continue
                disconnected = False
                for fd in readable:
                    try:
                        data = os.read(fd, ev_size * 32)
                    except BlockingIOError:
                        continue
                    except OSError as e:
                        self._drop_evdev_fd(fd, reason=str(e))
                        disconnected = True
                        continue
                    if not data:
                        self._drop_evdev_fd(fd, reason="EOF")
                        disconnected = True
                        continue
                    for offset in range(0, len(data) - (len(data) % ev_size), ev_size):
                        _sec, _usec, ev_type, code, value = INPUT_EVENT_STRUCT.unpack_from(data, offset)
                        self._process_evdev_event(fd, ev_type, code, value)
                self._sync_evdev_buttons()
                if disconnected:
                    next_rescan = 0.0
            except (OSError, ValueError):
                for fd in list(self.evdev_fds):
                    try:
                        os.fstat(fd)
                    except OSError:
                        self._drop_evdev_fd(fd, reason="invalid fd")
                self._sync_evdev_buttons()
                next_rescan = 0.0
                time.sleep(0.1)
            except Exception as e:
                self._log("warning", f"evdev read loop error: {e}")
                time.sleep(0.1)

    def _read_loop(self):
        while self.running and self.device_fd is not None:
            try:
                r, _, _ = select.select([self.device_fd], [], [], 0.1)
                if not r:
                    continue

                packet = os.read(self.device_fd, PACKET_SIZE)
                if not self._logged_hidraw_sample and packet and self.device_protocol != "steam_deck":
                    self._logged_hidraw_sample = True
                    self._log("info", f"First {self.device_protocol} packet: len={len(packet)} hdr={packet[:16].hex()}")
                if self.device_protocol == "legion_go_s":
                    if len(packet) >= 3:
                        self._process_legion_go_s_packet(packet)
                elif len(packet) >= 16:
                    self._process_packet(packet)
            except (OSError, ValueError):
                time.sleep(0.1)
            except Exception as e:
                self._log("warning", f"Read loop error: {e}")
                time.sleep(0.1)

    def _process_legion_go_s_packet(self, data: bytes):
        if not self._logged_legion_sample:
            self._logged_legion_sample = True
            self._log("info", f"First Legion Go S packet: len={len(data)} hdr={data[:4].hex()}")
        active: Set[str] = set()
        for byte_idx, mask, name in LEGION_GO_S_BUTTONS:
            if data[byte_idx] & mask:
                active.add(name)

        changed = active != self.hidraw_buttons
        if changed:
            self.hidraw_buttons = active
            self._merge_buttons()

        if changed and active:
            self._log("info", f"Buttons active: {sorted(active)}")

    def _process_packet(self, data: bytes):
        try:
            buttons_l = struct.unpack("<I", data[8:12])[0]
            buttons_h = struct.unpack("<I", data[12:16])[0]
        except Exception:
            return

        if buttons_l == self.last_buttons_l and buttons_h == self.last_buttons_h:
            return

        self.last_buttons_l = buttons_l
        self.last_buttons_h = buttons_h

        active = set()
        for name, mask in BUTTONS_L.items():
            if buttons_l & mask:
                active.add(name)

        for name, mask in BUTTONS_H.items():
            if buttons_h & mask:
                active.add(name)

        self.hidraw_buttons = active
        self._merge_buttons()

        if active:
            self._log("info", f"Buttons active: {sorted(active)}")

    def get_pressed_buttons(self) -> Set[str]:
        with self.lock:
            return set(self.current_buttons)
