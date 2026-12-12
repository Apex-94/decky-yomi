"""Publish lines typed in a terminal to the opted-in game's dialogue socket."""
import argparse
import json
import selectors
import socket
import sys
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app_id", type=int)
    parser.add_argument("--settings-dir", type=Path,
                        default=Path.home() / "homebrew/settings/decky-yomi")
    args = parser.parse_args()
    path = args.settings_dir / "live-dialogue" / f"{args.app_id}.sock"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client, selectors.DefaultSelector() as selector:
        client.connect(str(path))
        selector.register(sys.stdin, selectors.EVENT_READ)
        print("Enter a line to display, a blank line to clear, or EOF to disconnect.", file=sys.stderr)
        line = ""
        sequence = 0
        while True:
            if selector.select(timeout=1):
                entry = sys.stdin.readline()
                if entry == "":
                    return
                line = entry.rstrip("\r\n")
            snapshot = {"seq": sequence, "state": "visible" if line.strip() else "cleared", "text": line}
            client.sendall((json.dumps(snapshot, ensure_ascii=False) + "\n").encode("utf-8"))
            sequence += 1


if __name__ == "__main__":
    main()
