"""Exercise the built plugin in an offscreen WebKit window on a Linux desktop."""
import os
import sqlite3
import sys
import threading
from pathlib import Path
from tempfile import TemporaryDirectory

os.environ.setdefault("WEBKIT_DISABLE_DMABUF_RENDERER", "1")
try:
    import gi
    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import GLib, Gtk, WebKit2
except (ImportError, ValueError) as error:
    sys.exit(f"The browser test requires PyGObject, GTK 3 and WebKitGTK 4.1: {error}")

from server import open_server


def exercise(server):
    loop = GLib.MainLoop()
    failure = ["Browser test timed out"]
    view = WebKit2.WebView()
    view.get_settings().set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.NEVER)
    window = Gtk.OffscreenWindow()
    window.set_default_size(1440, 1000)
    window.add(view)
    window.show_all()

    def completed(view, result):
        try:
            view.call_async_javascript_function_finish(result)
            failure.clear()
        except GLib.Error as error:
            failure[:] = [error.message]
        loop.quit()

    def loaded(view, event):
        if event == WebKit2.LoadEvent.FINISHED:
            script = Path(__file__).with_name("smoke.js").read_text()
            view.call_async_javascript_function(script, -1, None, None, None, None, completed)

    def timeout():
        loop.quit()
        return False

    view.connect("load-changed", loaded)
    view.load_uri("http://" + server.authority)
    GLib.timeout_add_seconds(100, timeout)
    loop.run()
    window.destroy()
    if failure:
        raise RuntimeError(failure[0])


if __name__ == "__main__":
    if not Gtk.init_check()[0]:
        sys.exit("The offscreen WebKit test needs a desktop display or Xvfb")
    with TemporaryDirectory(prefix="yomi-sim-test-") as directory:
        data = Path(directory)
        with open_server(0, data, Path(sys.argv[1])) as server:
            threading.Thread(target=server.serve_forever, daemon=True).start()
            try:
                exercise(server)
            finally:
                server.shutdown()
        with sqlite3.connect(data / "vocab.db") as db:
            count, sentence = db.execute("SELECT COUNT(*), context_sentence FROM vocabulary").fetchone()
            assert count == 1 and "風" in sentence, "Expected one word saved from the screenshot"
    print("Passed desktop screenshot, OCR, vocabulary, input focus and reload checks.")
