import os
import functools
import time
import traceback
import uuid

PLUGIN_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(PLUGIN_DIR, "backend")

try:
    import decky  # type: ignore
except ImportError:
    # Standalone / testing fallback when outside of Decky Loader environment
    class MockDeckyLogger:
        @staticmethod
        def info(msg): print(f"[DeckyYomi:INFO] {msg}")
        @staticmethod
        def warning(msg): print(f"[DeckyYomi:WARN] {msg}")
        @staticmethod
        def error(msg): print(f"[DeckyYomi:ERR] {msg}")

    class MockDecky:
        DECKY_PLUGIN_SETTINGS_DIR = os.path.join(PLUGIN_DIR, ".test_data")
        DECKY_PLUGIN_DIR = PLUGIN_DIR
        logger = MockDeckyLogger()

    decky = MockDecky()  # type: ignore


def traced(method):
    @functools.wraps(method)
    async def wrapper(self, *args, **kwargs):
        request = uuid.uuid4().hex[:8]
        started = time.monotonic()
        self._diagnostic("start", method.__name__, request)
        try:
            result = await method(self, *args, **kwargs)
            status = "error_response" if isinstance(result, dict) and result.get("error") else "end"
            self._diagnostic(status, method.__name__, request, elapsed_ms=round((time.monotonic()-started)*1000), error=str(result.get("error", ""))[:2000] if isinstance(result, dict) else "")
            return result
        except BaseException:
            self._diagnostic("exception", method.__name__, request, traceback=traceback.format_exc()[-6000:])
            raise
    return wrapper
