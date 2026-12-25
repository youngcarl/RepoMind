from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

path = Path("Lib/calendar.py").resolve(strict=True)
spec = spec_from_file_location("calendar", path)
target = module_from_spec(spec)
spec.loader.exec_module(target)
assert Path(target.__file__).resolve() == path

txt = target.TextCalendar()
html = target.HTMLCalendar()
checks = (
    txt.formatmonth,
    html.formatmonth,
    html.formatmonthname,
    target.monthrange,
    lambda y, m: txt.formatmonthname(y, m, 20),
)
for month in (13, 0, -1, 24, -20):
    for method in checks:
        try:
            method(2024, month)
        except target.IllegalMonthError as exc:
            assert exc.month == month, "exception month"
            assert isinstance(exc, ValueError) and isinstance(exc, IndexError), "legacy callers"
        else:
            raise AssertionError(f"accepted invalid month {month}")
assert target.monthrange(2024, 2) == (3, 29)
assert txt.formatmonthname(2024, 1, 20).strip() == "January 2024"
assert "December 2024" in html.formatmonthname(2024, 12)
assert "February 2024" in txt.formatmonth(2024, 2)
assert "February 2024" in html.formatmonth(2024, 2)
print("PASS")
