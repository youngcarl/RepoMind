from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

path = Path("Lib/textwrap.py").resolve(strict=True)
spec = spec_from_file_location("textwrap", path)
target = module_from_spec(spec)
spec.loader.exec_module(target)
assert Path(target.__file__).resolve() == path

wrap = target.wrap
assert wrap("123-4567890", 7) == ["123-", "4567890"], "numeric hyphen"
assert wrap("a 123-4567890", 8) == ["a 123-", "4567890"], "partly occupied line"
assert wrap("12-34-567890", 8) == ["12-34-", "567890"], "last eligible hyphen"
assert wrap("123-456-789-1234", 10) == ["123-456-", "789-1234"], "width budget"
assert wrap("--1234567", 5) == ["--123", "4567"], "leading dashes"
assert wrap("12345-67", 5) == ["12345", "-67"], "hyphen does not fit"
assert wrap("1234567-89", 8) == ["1234567-", "89"], "exact boundary"
assert wrap("123-4567890", 7, break_long_words=False) == ["123-4567890"], "no word breaking"
assert wrap("123-4567890", 7, break_on_hyphens=False) == ["123-456", "7890"], "no hyphen breaking"
assert wrap("1234567890", 6) == ["123456", "7890"], "plain long word"
print("PASS")
