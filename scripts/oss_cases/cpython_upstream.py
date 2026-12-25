"""Run the original CPython tests for a selected fixture on Python 3.12 slim."""

import importlib.util
import sys
import unittest
from pathlib import Path

name = {"1": "textwrap", "2": "calendar"}[sys.argv[1]]
path = Path(f"Lib/{name}.py").resolve(strict=True)
spec = importlib.util.spec_from_file_location(name, path)
module = importlib.util.module_from_spec(spec)
sys.modules[name] = module
spec.loader.exec_module(module)
sys.path.append("Lib")
classes = {
    "textwrap": ["test.test_textwrap"],
    "calendar": [
        "test.test_calendar.OutputTestCase",
        "test.test_calendar.MonthRangeTestCase",
        "test.test_calendar.CalendarTestCase",
    ],
}
suite = unittest.defaultTestLoader.loadTestsFromNames(classes[name])
assert (
    Path(sys.modules[f"test.test_{name}"].__file__).resolve()
    == Path(f"Lib/test/test_{name}.py").resolve()
)
result = unittest.TextTestRunner(verbosity=0).run(suite)
if not result.wasSuccessful() or result.skipped or result.testsRun < 1:
    raise SystemExit(1)
print(f"PASS: {result.testsRun}")
