#!/usr/bin/env python3
"""Universal bridge feeding live dialogue from any game type into Decky Yomi.

Modes:
  pipe       Read newline-delimited lines from stdin (Textractor, Agent, etc.).
  retroarch  Poll a RetroArch core's guest RAM record via UDP READ_CORE_MEMORY.
  proc       Poll a Linux/Proton process's memory record via process_vm_readv.
  bridge     Run localhost-only HTTP/WebSocket bridge (127.0.0.1:8767).
"""
from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import selectors
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.live_adapters import (  # noqa: E402
    LoopbackHookBridge,
    ProcessMemoryReader,
    RetroArchMemoryClient,
    SocketPublisher,
    read_stable_memory_record,
)


def _run_pipe(pub: SocketPublisher) -> None:
    selector = selectors.DefaultSelector()
    selector.register(sys.stdin, selectors.EVENT_READ)
    pub.connect()
    try:
        while True:
            if selector.select(timeout=1.0):
                line = sys.stdin.readline()
                if line == "":
                    return
                text = line.rstrip("\r\n")
                if text.strip():
                    pub.publish("visible", text)
                else:
                    pub.publish("cleared")
            else:
                pub.heartbeat()
    finally:
        selector.close()
        pub.close()


def _run_memory_poll(
    pub: SocketPublisher,
    read_fn,
    address: int,
    interval_ms: int,
) -> None:
    interval_s = max(0.016, interval_ms / 1000.0)
    pub.connect()
    last_heartbeat = 0.0
    last_state = "cleared"
    last_text = ""
    try:
        while True:
            state, text = read_stable_memory_record(read_fn, address)
            now = time.monotonic()
            if state == "visible" and text:
                if state != last_state or text != last_text or (now - last_heartbeat) >= 1.0:
                    pub.publish("visible", text)
                    last_state, last_text, last_heartbeat = "visible", text, now
            elif state == "cleared":
                if last_state != "cleared" or (now - last_heartbeat) >= 1.0:
                    pub.publish("cleared")
                    last_state, last_text, last_heartbeat = "cleared", "", now
            elif (now - last_heartbeat) >= 1.0:
                pub.heartbeat()
                last_heartbeat = now
            time.sleep(interval_s)
    finally:
        pub.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app_id", type=int, help="Numeric Steam app ID")
    parser.add_argument(
        "--mode",
        choices=("pipe", "retroarch", "proc", "bridge"),
        default="bridge",
    )
    parser.add_argument(
        "--settings-dir",
        type=Path,
        default=Path.home() / "homebrew/settings/decky-yomi",
    )
    parser.add_argument("--address", type=lambda v: int(v, 0), default=0, help="Memory base address (hex/dec)")
    parser.add_argument("--pid", type=int, default=0, help="Target PID for --mode proc")
    parser.add_argument("--ra-port", type=int, default=55355, help="RetroArch UDP port")
    parser.add_argument("--interval-ms", type=int, default=50, help="Memory poll interval in ms")
    parser.add_argument("--port", type=int, default=8767, help="Loopback HTTP/WS bridge port")
    args = parser.parse_args()

    sock_path = args.settings_dir / "live-dialogue" / f"{args.app_id}.sock"
    pub = SocketPublisher(sock_path)

    if args.mode == "pipe":
        _run_pipe(pub)
    elif args.mode == "retroarch":
        if args.address <= 0:
            parser.error("--address is required for --mode retroarch")
        client = RetroArchMemoryClient(port=args.ra_port)
        _run_memory_poll(pub, client.read_memory, args.address, args.interval_ms)
    elif args.mode == "proc":
        if args.pid <= 0 or args.address <= 0:
            parser.error("--pid and --address are required for --mode proc")
        reader = ProcessMemoryReader(args.pid)
        _run_memory_poll(pub, reader.read_memory, args.address, args.interval_ms)
    elif args.mode == "bridge":
        bridge = LoopbackHookBridge(sock_path, port=args.port)

        async def _serve() -> None:
            port = await bridge.start()
            print(f"Listening on http://127.0.0.1:{port}/push and ws://127.0.0.1:{port}/ws", flush=True)
            try:
                while True:
                    await asyncio.sleep(3600)
            finally:
                await bridge.stop()

        try:
            asyncio.run(_serve())
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
