# ruff: noqa: E402, I001 -- import compatibility layer before historical Django
"""Independent regression checks. Run with Python -I from the Django checkout."""

import sys
from pathlib import Path

root = Path.cwd()
sys.path[:0] = [str(root), "/tmp/deps"]
import setuptools  # noqa: F401 -- restore distutils on Python 3.12
import django

assert Path(django.__file__).resolve() == (root / "django/__init__.py").resolve()

from django.utils.text import slugify

rows = [
    ("_Blue Sky_", False, "blue-sky"),
    ("---hello-world---", False, "hello-world"),
    ("_-_-_  A__B \t c  -_-_", False, "a__b-c"),
    ("_--", False, ""),
    (" !!!_foo_!!! ", False, "foo"),
    ("   _--A-- B --_   ", False, "a-b"),
    ("Déjà Vu", False, "deja-vu"),
    ("_DÉJÀ--VU_", True, "déjà-vu"),
    ("--白 云_--", True, "白-云"),
    ("_-繁體_-", False, ""),
    ("--A_--_B--", False, "a_-_b"),
    ("", False, ""),
    (1002, False, "1002"),
]
for value, unicode, expected in rows:
    actual = slugify(value, allow_unicode=unicode)
    assert actual == expected, (value, actual, expected)
import unittest

from django.conf import settings

sys.path.insert(0, str(root / "tests"))
settings.configure(USE_TZ=True, LANGUAGE_CODE="en-us", SECRET_KEY="isolated-tests")
django.setup()
suite = unittest.defaultTestLoader.loadTestsFromName(
    "utils_tests.test_text.TestUtilsText.test_slugify"
)
result = unittest.TextTestRunner(verbosity=0).run(suite)
assert result.testsRun == 1 and result.wasSuccessful() and not result.skipped

print("PASS django-28694", len(rows), "independent +", result.testsRun, "upstream")
