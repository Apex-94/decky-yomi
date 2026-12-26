"""Run the Python unit suite and fail CI if any test is skipped."""
from pathlib import Path
import sys
import unittest


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    suite = unittest.defaultTestLoader.discover(str(root / "tests"))
    result = unittest.TextTestRunner(verbosity=1).run(suite)
    if result.skipped:
        print(f"\nERROR: {len(result.skipped)} test(s) were skipped in CI:", file=sys.stderr)
        for test, reason in result.skipped:
            print(f"  - {test}: {reason}", file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() else 1


if __name__ == "__main__":
    raise SystemExit(main())
