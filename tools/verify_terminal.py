"""Exercise terminal/scientific tests with display variables removed and Tk imports blocked."""

import argparse
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import platform
import sys
import unittest


class HeadlessImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split(".")[0] in ("_tkinter", "tkinter", "tkinterdnd2") or fullname.startswith("app.ui"):
            raise AssertionError(f"The terminal edition attempted a GUI import: {fullname}")
        return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--require-no-tk", action="store_true", help="Require an interpreter without tkinter installed")
    parser.add_argument("--release-tree", action="store_true", help="Require the source tree to omit GUI and image assets")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root))
    import terminal_release

    tk_installed = importlib.util.find_spec("tkinter") is not None
    if args.require_no_tk and tk_installed:
        parser.error("tkinter is present in this interpreter")
    for var in ("DISPLAY", "WAYLAND_DISPLAY"):
        os.environ.pop(var, None)
    os.environ["MPLBACKEND"] = "Agg"
    if args.release_tree:
        forbidden = [name for name in ("app/ui", "app/resources", "docs/screenshots", "app/core/release_self_test.py")
                     if (root / name).exists()]
        if forbidden:
            parser.error("Unexpected GUI files: " + ", ".join(forbidden))
    sys.meta_path.insert(0, HeadlessImports())
    test_files = sorted(terminal_release.tests(terminal_release.runtime_files()))
    suite = unittest.TestSuite()
    for filename in test_files:
        suite.addTests(unittest.defaultTestLoader.discover(str(root / "tests"), pattern=Path(filename).name))
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    report = {"version": terminal_release.VERSION, "python": platform.python_version(), "host": platform.node(),
              "tkinter_installed": tk_installed, "gui_imports_blocked": True, "display": os.environ.get("DISPLAY"),
              "matplotlib_backend": os.environ["MPLBACKEND"], "test_modules": test_files,
              "tests_run": result.testsRun, "skipped": [str(t) + ": " + why for t, why in result.skipped],
              "errors": len(result.errors), "failures": len(result.failures), "ok": result.wasSuccessful()}
    if args.report:
        args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
