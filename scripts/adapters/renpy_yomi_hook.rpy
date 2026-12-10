# Drop this file into a Ren'Py game's `game/` folder to stream completed
# dialogue lines directly to Decky Yomi (supports Ren'Py 6.x/7.x Py2 & 8.x Py3).
# Tries the Unix socket first, then falls back to http://127.0.0.1:8767/push.
init -999 python:
    import json
    import os
    import re
    import socket
    import threading
    import time

    try:
        import http.client as _yomi_httplib
    except ImportError:
        import httplib as _yomi_httplib

    _YOMI_APP_ID = os.environ.get("SteamAppId") or os.environ.get("STEAM_APP_ID") or ""
    _YOMI_SOCK = os.path.expanduser(
        "~/homebrew/settings/decky-yomi/live-dialogue/{}.sock".format(_YOMI_APP_ID)
    )
    _YOMI_BRIDGE_HOST = "127.0.0.1"
    _YOMI_BRIDGE_PORT = 8767
    _YOMI_TAG_RE = re.compile(r"\{[^}]*\}")

    def _yomi_to_text(val):
        if val is None:
            return ""
        try:
            unicode_type = unicode
        except NameError:
            unicode_type = str
        if isinstance(val, unicode_type):
            return val
        if isinstance(val, bytes):
            return val.decode("utf-8", "replace")
        try:
            return unicode_type(val)
        except Exception:
            return ""

    def _yomi_clean_tags(text):
        text = _yomi_to_text(text)
        if not text:
            return ""
        return _YOMI_TAG_RE.sub("", text).replace("{{", "{").replace("}}", "}")

    class _YomiRenpyPublisher(object):
        def __init__(self):
            self.lock = threading.Lock()
            self.sock = None
            self.seq = 0
            self.state = "cleared"
            self.text = ""
            self.started = False

        def _ensure_thread(self):
            if self.started:
                return
            self.started = True
            t = threading.Thread(target=self._heartbeat_loop)
            t.daemon = True
            t.start()

        def _send_http_fallback(self, payload):
            try:
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                conn = _yomi_httplib.HTTPConnection(_YOMI_BRIDGE_HOST, _YOMI_BRIDGE_PORT, timeout=0.8)
                conn.request("POST", "/push", body=body, headers={"Content-Type": "application/json"})
                resp = conn.getresponse()
                resp.read()
                conn.close()
                return 200 <= resp.status < 300
            except Exception:
                return False

        def _send_unlocked(self, state, text=""):
            if not _YOMI_APP_ID:
                return
            payload = {"seq": self.seq, "state": state}
            if state == "visible":
                payload["text"] = text
            try:
                if self.sock is None:
                    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                    s.settimeout(0.8)
                    s.connect(_YOMI_SOCK)
                    self.sock = s
                    self.seq = 0
                    payload["seq"] = 0
                raw = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
                self.sock.sendall(raw)
                self.seq += 1
                return
            except Exception:
                if self.sock is not None:
                    try:
                        self.sock.close()
                    except Exception:
                        pass
                    self.sock = None
            if self._send_http_fallback({"state": state, "text": text}):
                self.seq += 1

        def _heartbeat_loop(self):
            while True:
                time.sleep(1.0)
                with self.lock:
                    if self.state in ("visible", "partial", "cleared"):
                        self._send_unlocked(self.state, self.text)

        def publish(self, state, text=""):
            self._ensure_thread()
            with self.lock:
                self.state = state
                self.text = text if state == "visible" else ""
                self._send_unlocked(self.state, self.text)

    def _yomi_get_config(name, default=None):
        try:
            return getattr(config, name)
        except Exception:
            return default

    _yomi_pub = _YomiRenpyPublisher()
    _yomi_current_text = ""
    _yomi_prev_filter = _yomi_get_config("say_menu_text_filter", None)

    def _yomi_text_filter(s):
        global _yomi_current_text
        if _yomi_prev_filter is not None:
            s = _yomi_prev_filter(s)
        cleaned = _yomi_clean_tags(s)
        if cleaned.strip():
            _yomi_current_text = cleaned
        return s

    try:
        config.say_menu_text_filter = _yomi_text_filter
    except Exception:
        pass

    def _yomi_char_callback(event, interact=True, **kwargs):
        global _yomi_current_text
        if not interact:
            return
        if event == "show":
            what = kwargs.get("what")
            if what is None:
                try:
                    what = getattr(renpy.store, "_last_say_what", None)
                except Exception:
                    what = None
            cleaned = _yomi_clean_tags(what)
            if cleaned.strip():
                _yomi_current_text = cleaned
            _yomi_pub.publish("partial")
        elif event == "slow_done":
            if not _yomi_current_text.strip():
                try:
                    what = getattr(renpy.store, "_last_say_what", None)
                except Exception:
                    what = None
                _yomi_current_text = _yomi_clean_tags(what)
            if _yomi_current_text.strip():
                _yomi_pub.publish("visible", _yomi_current_text)
        elif event == "end":
            _yomi_current_text = ""
            _yomi_pub.publish("cleared")

    _cb_list = _yomi_get_config("character_callbacks", None)
    if _cb_list is None:
        _cb_list = _yomi_get_config("all_character_callbacks", None)
    if _cb_list is not None and _yomi_char_callback not in _cb_list:
        _cb_list.append(_yomi_char_callback)
