"""Controller shortcuts from Steam Deck HID reports, evdev or a DroidDeck ring."""

import fcntl
import glob
import mmap
import os
import select
import struct
import threading
import time
from collections import deque
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Dict, Optional, Set, Tuple

# Valve HID constants
VALVE_VID = 0x28DE
BUS_USB = 0x0003
BUS_BLUETOOTH = 0x0005
STEAMDECK_PID = 0x1205
# InputPlumber src/drivers/steam_deck/mod.rs (ProductId) and steam_deck_uhid.rs.
INPUTPLUMBER_PIDS = {
    0x12FE: "Legion Go",
    0x12FF: "Legion Go S",
    0x12FB: "Legion Go 2",
    0x12F0: "Generic Deck",
}
# Steam Controller (2026 / Triton) hardware constants from libsdl-org/SDL
# (src/joystick/hidapi/SDL_hidapi_steam_triton.c and steam/controller_structs.h):
# wired (0x1302), BLE (0x1303), Proteus dongle (0x1304), Nereid receiver (0x1305).
SC2_USB_BT_PIDS = (0x1302, 0x1303, 0x1304, 0x1305)
SC2_STATE_REPORTS = (0x42, 0x45, 0x47)
SC2_WIRELESS_REPORTS = (0x46, 0x79)
SC2_WIRELESS_DISCONNECTED = 1
SC2_WIRELESS_CONNECTED = 2
# Packed TritonMTUNoQuat_t prefix preceding IMU data (report_id, seq, buttons,
# triggers, both sticks, left/right trackpad x/y/pressure).
SC2_STATE_PREFIX = struct.Struct("<BBIhh4hhhHhhH")
SC2_RESCAN_SECONDS = 2.5
SC2_DIAG_DELAY_SECONDS = 12.0
PACKET_SIZE = 64

# TritonButtons bitfield (uint32 LE at offset 2 in SC2 state reports).
# Source: libsdl-org/SDL src/joystick/hidapi/SDL_hidapi_steam_triton.c.
SC2_BUTTON_BITS: Tuple[Tuple[int, str], ...] = (
    (0x00000001, "A"),
    (0x00000002, "B"),
    (0x00000004, "X"),
    (0x00000008, "Y"),
    (0x00000010, "QAM"),
    (0x00000020, "R3"),
    (0x00000040, "SELECT"),
    (0x00000080, "R4"),
    (0x00000100, "R5"),
    (0x00000200, "R1"),
    (0x00000400, "DPAD_DOWN"),
    (0x00000800, "DPAD_RIGHT"),
    (0x00001000, "DPAD_LEFT"),
    (0x00002000, "DPAD_UP"),
    (0x00004000, "START"),
    (0x00008000, "L3"),
    (0x00010000, "STEAM"),
    (0x00020000, "L4"),
    (0x00040000, "L5"),
    (0x00080000, "L1"),
    (0x00200000, "RIGHT_PAD_TOUCH"),
    (0x00800000, "R2"),
    (0x02000000, "LEFT_PAD_TOUCH"),
    (0x08000000, "L2"),
)


@dataclass
class _SteamControllerSlot:
    """Isolated per-descriptor state for one Steam Controller (2026) interface."""

    path: str
    buttons: Set[str] = field(default_factory=set)
    saw_state_report: bool = False


def decode_sc2_buttons(data: bytes) -> Optional[Set[str]]:
    """Decode button flags from an SDL3 Triton state report (0x42/0x45/0x47).

    Returns None when the report ID is unrelated or shorter than SC2_STATE_PREFIX.
    """
    if len(data) < SC2_STATE_PREFIX.size or data[0] not in SC2_STATE_REPORTS:
        return None
    buttons = SC2_STATE_PREFIX.unpack_from(data, 0)[2]
    return {name for mask, name in SC2_BUTTON_BITS if buttons & mask}


def decode_sc2_wireless_event(data: bytes) -> Optional[str]:
    """Decode an SDL3 Triton wireless status report (0x46/0x79)."""
    if len(data) < 2 or data[0] not in SC2_WIRELESS_REPORTS:
        return None
    if data[1] == SC2_WIRELESS_DISCONNECTED:
        return "disconnected"
    if data[1] == SC2_WIRELESS_CONNECTED:
        return "connected"
    return None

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
    """Monitors controller inputs via /dev/hidraw (Steam Deck / InputPlumber), evdev, or DroidDeck rings."""

    def __init__(self, logger=None):
        self.logger = logger
        self.device_path: Optional[str] = None
        self.device_fd: Optional[int] = None
        self.device_protocol: str = "steam_deck"
        self.device_is_primary_iface: bool = False
        self.evdev_fd_to_path: Dict[int, str] = {}
        self.evdev_states: Dict[int, Set[str]] = {}
        self.evdev_abs_ranges: Dict[int, Dict[int, Tuple[int, int]]] = {}
        self.evdev_buttons: Set[str] = set()
        self.hidraw_buttons: Set[str] = set()
        self.ring_buttons: Set[str] = set()
        self._sc_slots: Dict[int, _SteamControllerSlot] = {}
        self._sc_unrecognized_reports: Dict[int, int] = {}
        self._sc_open_errors_logged: Set[str] = set()
        self._sc_opened_at: float = 0.0
        self._sc_diag_logged: bool = False
        self._sc_errors: int = 0
        self._sc_stop_event: threading.Event = threading.Event()
        self._sc_thread: Optional[threading.Thread] = None
        self.ring_path: Optional[str] = None
        self.ring_fd: Optional[int] = None
        self.ring_mmap: Optional[mmap.mmap] = None
        self.ring_size: int = 0
        self.running: bool = False
        self.thread: Optional[threading.Thread] = None
        self.evdev_thread: Optional[threading.Thread] = None
        self.lock = threading.Lock()
        self.current_buttons: Set[str] = set()
        self._button_changes = deque(maxlen=32)
        self.last_buttons_l: int = 0
        self.last_buttons_h: int = 0
        self.last_ring_buttons: Set[str] = set()
        self.inputplumber_active = False
        self._unmapped_evdev_logged: Set[Tuple[int, int]] = set()

    def _log(self, level: str, msg: str):
        if self.logger:
            getattr(self.logger, level, self.logger.info)(f"[ControllerMonitor] {msg}")

    @staticmethod
    def _match_hidraw_protocol(uevent: str) -> Optional[str]:
        for line in uevent.splitlines():
            if not line.startswith("HID_ID="):
                continue
            try:
                bus, vid, pid = (int(part, 16) for part in line[7:].split(":"))
            except ValueError:
                return None
            if vid != VALVE_VID:
                return None
            if pid in SC2_USB_BT_PIDS and bus in (BUS_USB, BUS_BLUETOOTH):
                return "steam_controller"
            if bus != BUS_USB:
                return None
            if pid == STEAMDECK_PID:
                return "steam_deck"
            if pid in INPUTPLUMBER_PIDS:
                return "inputplumber"
            return None
        return None

    def find_hidraw_device(self, virtual_only: bool = False) -> Optional[str]:
        """Select by HID_ID. A UHID target has no physical USB interface number."""
        self.device_is_primary_iface = False
        virtual = None
        deck_fallbacks = []
        scanned = []
        for path in sorted(glob.glob("/dev/hidraw*")):
            sys_path = f"/sys/class/hidraw/{os.path.basename(path)}"
            try:
                with open(f"{sys_path}/device/uevent") as f:
                    content = f.read()
                hid_id = next((ln for ln in content.splitlines() if ln.startswith("HID_ID=")), "")
                readable = os.access(path, os.R_OK)
                scanned.append(f"{path}[{'R' if readable else '-'}]({hid_id})")
                if not readable:
                    continue
                protocol = self._match_hidraw_protocol(hid_id)
                if protocol == "inputplumber":
                    pid = int(hid_id.split(":")[-1], 16)
                    if virtual is None or pid != 0x12F0:
                        virtual = path, pid
                elif protocol == "steam_deck" and not virtual_only:
                    if ":1.2/" not in os.readlink(sys_path):
                        deck_fallbacks.append(path)
                        continue
                    self.device_protocol = protocol
                    self.device_is_primary_iface = True
                    self._log("info", f"Found Steam Deck gamepad: {path} ({hid_id})")
                    return path
            except OSError:
                continue
        if virtual:
            path, pid = virtual
            self.device_protocol = "inputplumber"
            self._log("info", f"Found InputPlumber {INPUTPLUMBER_PIDS[pid]}: {path} (28de:{pid:04x})")
            return path
        # Some Deck-compatible devices omit USB interface numbers. Exclude
        # mouse and keyboard interfaces by checking the actual input report.
        for path in deck_fallbacks:
            try:
                with open(path, "rb", buffering=0) as device:
                    if select.select([device], [], [], 0.05)[0] and self._is_deck_report(device.read(PACKET_SIZE)):
                        self.device_protocol = "steam_deck"
                        return path
            except OSError:
                continue
        if scanned and not virtual_only:
            self._log("info", f"No matching readable hidraw; scanned: {', '.join(scanned)}")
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

        if self.device_protocol == "inputplumber":
            return self._open_inputplumber(self.device_path)

        allow_clear_mappings = self.device_protocol == "steam_deck" and self.device_is_primary_iface
        if allow_clear_mappings:
            try:
                self.device_fd = os.open(self.device_path, os.O_RDWR | os.O_NONBLOCK)
                self._log("info", f"Opened {self.device_path} with O_RDWR")
            except Exception:
                allow_clear_mappings = False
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

    def _open_inputplumber(self, path: str) -> bool:
        try:
            self.device_fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
        except OSError as exc:
            self._log("warning", f"Cannot read {path}: {exc}")
            return False
        self.device_path = path
        self._log("info", f"Opened {path} read-only, waiting for Deck reports")
        return True

    @staticmethod
    def _is_deck_report(packet: bytes) -> bool:
        return len(packet) == PACKET_SIZE and packet[:3] == b"\x01\x00\x09"

    def _read_inputplumber(self):
        try:
            packet = os.read(self.device_fd, PACKET_SIZE)
            if not packet:
                raise OSError("EOF")
        except BlockingIOError:
            return
        except OSError as exc:
            self._log("info", f"InputPlumber disconnected: {self.device_path} ({exc})")
            os.close(self.device_fd)
            self.device_fd = None
            self.device_path = None
            self.device_protocol = "steam_deck"
            self.device_is_primary_iface = False
            self.inputplumber_active = False
            self.last_buttons_l = self.last_buttons_h = 0
            with self.lock:
                self.hidraw_buttons.clear()
                self._merge_buttons_locked()
            return

        if not self._is_deck_report(packet):
            return
        if not self.inputplumber_active:
            # Steam's Xbox clone can turn a paddle press into A, X or a bumper.
            # Use only the pre-remap reports once we know they are arriving.
            self._close_evdev()
            self._merge_buttons()
            self.inputplumber_active = True
            self._log("info", f"Using InputPlumber Deck reports from {self.device_path}")
        self._process_packet(packet)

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
        with self.lock:
            self.ring_buttons.clear()
            self._merge_buttons_locked()

    @staticmethod
    def _has_evdev_bit(mask_bytes: bytes, code: int) -> bool:
        byte_idx = code >> 3
        return byte_idx < len(mask_bytes) and bool(mask_bytes[byte_idx] & (1 << (code & 7)))

    def _refresh_evdev_devices(self):
        """Probe new event nodes and keep the same descriptor for reading."""
        paths = []
        for path in glob.glob("/dev/input/event*"):
            suffix = path.removeprefix("/dev/input/event")
            if suffix.isdigit():
                paths.append((int(suffix), path))
        for _, path in sorted(paths):
            if path in self.evdev_fd_to_path.values():
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError:
                continue
            try:
                key_bits = bytearray(96)
                fcntl.ioctl(fd, _eviocgbit(EV_KEY, len(key_bits)), key_bits)
                # BTN_SOUTH, BTN_SELECT, BTN_GRIPL or BTN_TRIGGER_HAPPY1.
                if not any(self._has_evdev_bit(key_bits, code) for code in (0x130, 0x13A, 0x224, 0x2C0)):
                    continue
                self.evdev_abs_ranges[fd] = self._evdev_trigger_ranges(fd)
                self.evdev_states[fd] = set()
                self.evdev_fd_to_path[fd] = path
            except OSError:
                continue
            finally:
                if fd not in self.evdev_fd_to_path:
                    with suppress(OSError):
                        os.close(fd)

            name = bytearray(256)
            with suppress(OSError):
                fcntl.ioctl(fd, _eviocgname(len(name)), name)
            label = name.split(b"\x00", 1)[0].decode("utf-8", errors="replace")
            self._log("info", f"Opened evdev gamepad: {path} ({label})")

    @staticmethod
    def _evdev_trigger_ranges(fd: int) -> Dict[int, Tuple[int, int]]:
        ranges = {}
        for code in (ABS_Z, ABS_RZ):
            buf = bytearray(24)
            try:
                fcntl.ioctl(fd, _eviocgabs(code), buf)
            except OSError:
                continue
            _, minimum, maximum, _, _, _ = struct.unpack("6i", buf)
            if maximum > minimum:
                ranges[code] = (minimum, maximum)
        return ranges

    def _drop_evdev_fd(self, fd: int, reason: str = ""):
        path = self.evdev_fd_to_path.pop(fd, f"fd={fd}")
        self.evdev_states.pop(fd, None)
        self.evdev_abs_ranges.pop(fd, None)
        with suppress(OSError):
            os.close(fd)
        self._log("info", f"evdev device disconnected: {path}{f' ({reason})' if reason else ''}")

    def _start_evdev(self) -> bool:
        # Start the watcher even when Steam has yet to create the gamepad.
        if self.device_fd is None:
            self._refresh_evdev_devices()
        self.running = True
        self.evdev_thread = threading.Thread(target=self._evdev_read_loop, daemon=True)
        self.evdev_thread.start()
        if self.device_fd is not None:
            self._log("info", "Started InputPlumber monitor")
        elif self.evdev_fd_to_path:
            self._log("info", f"Started evdev monitor ({len(self.evdev_fd_to_path)} active)")
        else:
            self._log("info", "Started evdev hotplug watcher (0 gamepads at startup; waiting for game)")
        return True

    def _close_evdev(self):
        for fd in self.evdev_fd_to_path:
            with suppress(OSError):
                os.close(fd)
        self.evdev_fd_to_path.clear()
        self.evdev_states.clear()
        self.evdev_abs_ranges.clear()
        self.evdev_buttons.clear()

    @staticmethod
    def _hidraw_sort_key(path: str) -> Tuple[int, str]:
        suffix = os.path.basename(path).removeprefix("hidraw")
        return (int(suffix), path) if suffix.isdigit() else (1 << 30, path)

    def find_steam_controller_devices(self):
        """Enumerate hidraw interfaces matching Steam Controller (2026) USB/BLE IDs."""
        matched = []
        for path in sorted(glob.glob("/dev/hidraw*"), key=self._hidraw_sort_key):
            sys_path = f"/sys/class/hidraw/{os.path.basename(path)}"
            try:
                with open(f"{sys_path}/device/uevent") as f:
                    content = f.read()
                if self._match_hidraw_protocol(content) == "steam_controller":
                    matched.append(path)
            except OSError:
                continue
        return matched

    def _scan_sc2_nodes(self):
        with self.lock:
            had_slots = bool(self._sc_slots)
            open_paths = {slot.path for slot in self._sc_slots.values()}
        for path in self.find_steam_controller_devices():
            if path in open_paths:
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as exc:
                if path not in self._sc_open_errors_logged:
                    self._sc_open_errors_logged.add(path)
                    self._log("warning", f"Steam Controller {path} unavailable: {exc}")
                continue
            with self.lock:
                self._sc_slots[fd] = _SteamControllerSlot(path=path)
            open_paths.add(path)
            self._log("info", f"Attached Steam Controller interface {path} (read-only)")
        if open_paths and not had_slots:
            with self.lock:
                self._sc_opened_at = time.monotonic()
                self._sc_unrecognized_reports.clear()
                self._sc_diag_logged = False

    def _drop_sc2_slot(self, fd: int):
        with self.lock:
            slot = self._sc_slots.pop(fd, None)
            self._merge_buttons_locked()
        with suppress(OSError):
            os.close(fd)
        if slot is not None:
            self._sc_open_errors_logged.discard(slot.path)
            self._log("info", f"Detached Steam Controller interface {slot.path}")

    def _close_sc2(self):
        with self.lock:
            fds = list(self._sc_slots)
        for fd in fds:
            self._drop_sc2_slot(fd)
        self._sc_open_errors_logged.clear()

    def _handle_sc2_packet(self, fd: int, data: bytes):
        if not data:
            return
        report_id = data[0]
        wireless_event = decode_sc2_wireless_event(data)
        if wireless_event is not None:
            with self.lock:
                slot = self._sc_slots.get(fd)
                path = slot.path if slot is not None else f"fd={fd}"
                if wireless_event == "disconnected" and slot is not None:
                    # Retain the receiver fd so later reconnects resume automatically.
                    slot.buttons.clear()
                    slot.saw_state_report = False
                    self._merge_buttons_locked()
            self._log("info", f"Steam Controller {path} wireless link {wireless_event} (report 0x{report_id:02x})")
            return

        buttons = decode_sc2_buttons(data)
        if buttons is None:
            with self.lock:
                slot = self._sc_slots.get(fd)
                if slot is not None and not slot.saw_state_report:
                    self._sc_unrecognized_reports[report_id] = self._sc_unrecognized_reports.get(report_id, 0) + 1
            return

        with self.lock:
            slot = self._sc_slots.get(fd)
            if slot is None:
                return
            first_state = not slot.saw_state_report
            slot.saw_state_report = True
            changed = slot.buttons != buttons
            if changed:
                slot.buttons = set(buttons)
                self._merge_buttons_locked()
            path = slot.path
        if first_state:
            self._log(
                "info",
                f"Steam Controller state stream active on {path} (report 0x{report_id:02x}, {len(data)} bytes)",
            )
        if changed and buttons:
            self._log("info", f"Buttons active: {sorted(buttons)}")

    def _log_sc2_diagnostics(self):
        with self.lock:
            if (
                self._sc_diag_logged
                or not self._sc_unrecognized_reports
                or any(slot.saw_state_report for slot in self._sc_slots.values())
                or time.monotonic() - self._sc_opened_at < SC2_DIAG_DELAY_SECONDS
            ):
                return
            self._sc_diag_logged = True
            summary = ", ".join(
                f"0x{rid:02x}:{count}" for rid, count in sorted(self._sc_unrecognized_reports.items())
            )
        self._log("info", f"Steam Controller returned non-state report IDs only: {summary}")

    def _sc2_read_loop(self, stop_event: threading.Event):
        watching_logged = False
        next_scan = 0.0
        while not stop_event.is_set():
            try:
                now = time.monotonic()
                if now >= next_scan:
                    next_scan = now + SC2_RESCAN_SECONDS
                    self._scan_sc2_nodes()
                with self.lock:
                    fds = list(self._sc_slots)
                if not fds:
                    if not watching_logged:
                        self._log("info", "Watching for Steam Controller (0x1302-0x1305) connections")
                        watching_logged = True
                    stop_event.wait(SC2_RESCAN_SECONDS)
                    continue
                watching_logged = False
                readable, _, _ = select.select(fds, [], [], 0.1)
                for fd in readable:
                    try:
                        data = os.read(fd, PACKET_SIZE)
                    except BlockingIOError:
                        continue
                    except OSError as exc:
                        with self.lock:
                            self._sc_errors += 1
                            slot = self._sc_slots.get(fd)
                            path = slot.path if slot is not None else f"fd={fd}"
                        self._log("info", f"Steam Controller read error on {path}: {exc}")
                        self._drop_sc2_slot(fd)
                        continue
                    if not data:
                        self._drop_sc2_slot(fd)
                        continue
                    self._handle_sc2_packet(fd, data)
                self._log_sc2_diagnostics()
            except Exception as exc:
                with self.lock:
                    self._sc_errors += 1
                self._log("warning", f"Steam Controller loop error: {exc}")
                stop_event.wait(0.1)

    def _start_sc2_watcher(self):
        self._sc_stop_event = threading.Event()
        self._sc_thread = threading.Thread(
            target=self._sc2_read_loop, args=(self._sc_stop_event,), daemon=True
        )
        self._sc_thread.start()

    def start(self) -> bool:
        if self.running:
            return True

        started = False
        if self._start_hidraw():
            # InputPlumber and its evdev fallback share one polling thread.
            started = self._start_evdev() if self.device_protocol == "inputplumber" else True
        elif self._start_fakeinput_ring():
            started = True
        else:
            started = self._start_evdev()

        # Monitor Steam Controller (2026) nodes alongside Deck/InputPlumber/ring/evdev.
        self._start_sc2_watcher()
        return started

    def stop(self):
        self.running = False
        self._sc_stop_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.0)
        self.thread = None
        if self.evdev_thread and self.evdev_thread.is_alive():
            self.evdev_thread.join(timeout=1.0)
        self.evdev_thread = None
        if self._sc_thread and self._sc_thread.is_alive():
            self._sc_thread.join(timeout=1.0)
        self._sc_thread = None

        if self.device_fd is not None:
            try:
                os.close(self.device_fd)
            except Exception:
                pass
            self.device_fd = None
        self.device_path = None
        self.device_protocol = "steam_deck"
        self.device_is_primary_iface = False

        self._close_evdev()
        self._close_sc2()
        self._close_ring()
        self.inputplumber_active = False
        self.last_buttons_l = self.last_buttons_h = 0
        with self.lock:
            self.hidraw_buttons.clear()
            self.evdev_buttons.clear()
            self.ring_buttons.clear()
            self._merge_buttons_locked()
            self._button_changes.clear()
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
                        self.ring_buttons = set(active)
                        self._merge_buttons_locked()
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

    def _merge_buttons_locked(self):
        merged = set(self.hidraw_buttons) | set(self.evdev_buttons) | set(self.ring_buttons)
        for slot in self._sc_slots.values():
            merged.update(slot.buttons)
        if merged != self.current_buttons:
            self._button_changes.append((time.monotonic_ns() / 1_000_000, sorted(merged)))
        self.current_buttons = merged

    def get_button_sample(self) -> dict:
        """Keep recent edges for polling clients. A modal's own read must not drain them."""
        with self.lock:
            now = time.monotonic_ns() / 1_000_000
            return {
                "sample_ms": now,
                "buttons": sorted(self.current_buttons),
                "changes": [
                    {"at": at, "buttons": buttons}
                    for at, buttons in self._button_changes if now - at <= 250
                ],
            }

    def _merge_buttons(self):
        with self.lock:
            self._merge_buttons_locked()

    def _sync_evdev_buttons(self):
        merged = set().union(*self.evdev_states.values())
        if merged != self.evdev_buttons:
            self.evdev_buttons = merged
            self._merge_buttons()
            if merged:
                self._log("info", f"Buttons active: {sorted(merged)}")

    def _evdev_read_loop(self):
        ev_size = INPUT_EVENT_STRUCT.size
        next_rescan = time.monotonic() + 2.0
        while self.running:
            now = time.monotonic()
            if now >= next_rescan and not self.inputplumber_active:
                if self.device_fd is None:
                    path = self.find_hidraw_device(virtual_only=True)
                    if path:
                        self._open_inputplumber(path)
                self._refresh_evdev_devices()
                next_rescan = now + 2.0

            fds = list(self.evdev_fd_to_path)
            if self.device_fd is not None:
                fds.append(self.device_fd)
            if not fds:
                time.sleep(0.25)
                continue

            try:
                readable, _, _ = select.select(fds, [], [], 0.1)
                if not readable:
                    continue
                if self.device_fd in readable:
                    readable.remove(self.device_fd)
                    self._read_inputplumber()
                    if self.device_fd is None:
                        next_rescan = 0.0
                    if self.inputplumber_active:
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
                for fd in list(self.evdev_fd_to_path):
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
                if self._is_deck_report(packet):
                    self._process_packet(packet)
            except (OSError, ValueError):
                time.sleep(0.1)
            except Exception as e:
                self._log("warning", f"Read loop error: {e}")
                time.sleep(0.1)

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

    def get_status(self) -> dict:
        """Return live controller monitor diagnostics."""
        with self.lock:
            pressed = sorted(self.current_buttons)
            primary_live = self.device_fd is not None and bool(self.device_path)
            primary_path = self.device_path if primary_live else None
            primary_kind = self.device_protocol if primary_live else None
            sc_opened = sorted(slot.path for slot in self._sc_slots.values())
            sc_active = sorted(slot.path for slot in self._sc_slots.values() if slot.saw_state_report)
            sc_errors = self._sc_errors
            evdev_paths = list(self.evdev_fd_to_path.values())
            ring_active = self.ring_mmap is not None
        return {
            "running": self.running,
            "pressed": pressed,
            "primary": {
                "path": primary_path,
                "kind": primary_kind,
            },
            "steam_controllers": {
                "opened": sc_opened,
                "active": sc_active,
                "errors": sc_errors,
            },
            "evdev": evdev_paths,
            "ring_active": ring_active,
        }
