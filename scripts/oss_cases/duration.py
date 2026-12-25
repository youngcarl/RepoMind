# ruff: noqa: E402, I001 -- import compatibility layer before historical Django
"""Independent regression checks. Run with Python -I from the Django checkout."""

import sys
from pathlib import Path

root = Path.cwd()
sys.path[:0] = [str(root), "/tmp/deps"]
import setuptools  # noqa: F401 -- restore distutils on Python 3.12
import django

assert Path(django.__file__).resolve() == (root / "django/__init__.py").resolve()

from datetime import timedelta as delta

from django.utils.dateparse import parse_duration

rows = [
    ("-P2D", delta(days=-2)),
    ("-P3DT4H25M6.75S", -delta(days=3, hours=4, minutes=25, seconds=6.75)),
    ("-P0.25D", delta(hours=-6)),
    ("-P0,25D", delta(hours=-6)),
    ("-P2DT0.000001S", -delta(days=2, microseconds=1)),
    ("PT1H", delta(hours=1)),
    ("-PT1H", delta(hours=-1)),
    ("P2DT0.5S", delta(days=2, seconds=0.5)),
    ("-2 03:00:00", delta(days=-2, hours=3)),
    ("2 -03:00:00", delta(days=2, hours=-3)),
    ("2 days -03:00:00", delta(days=2, hours=-3)),
    ("-2 days 03:00:00", delta(days=-2, hours=3)),
    ("-30,5", delta(seconds=-30.5)),
    ("-P5Y", None),
]
for value, expected in rows:
    actual = parse_duration(value)
    assert actual == expected, (value, actual, expected)
import unittest

from django.conf import settings

sys.path.insert(0, str(root / "tests"))
settings.configure(USE_TZ=True, LANGUAGE_CODE="en-us", SECRET_KEY="isolated-tests")
django.setup()
suite = unittest.defaultTestLoader.loadTestsFromName("utils_tests.test_dateparse")
result = unittest.TextTestRunner(verbosity=0).run(suite)
assert result.testsRun == 12 and result.wasSuccessful() and not result.skipped

print("PASS django-32269", len(rows), "independent +", result.testsRun, "upstream")
