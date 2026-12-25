"""Independent regression for pytest-dev/pytest #13530. Run from the checkout root."""

import sys
from decimal import Decimal, FloatOperation, localcontext
from pathlib import Path

sys.path.insert(0, str(Path.cwd() / "src"))
from _pytest import python_api as api

assert Path(api.__file__).resolve() == (Path.cwd() / "src/_pytest/python_api.py").resolve()

with localcontext() as ctx:
    ctx.traps[FloatOperation] = True
    for val, options in [
        ("1.0", {}),
        ("-2.50", {"abs": Decimal("0.25")}),
        ("0.0", {"abs": 0.25}),
        ("1.0", {"rel": 0.001}),
        ("1.0", {"rel": Decimal("0.002")}),
    ]:
        number = Decimal(val)
        ctx.clear_flags()
        rendered = repr(api.approx(number, **options))
        assert rendered.startswith(val + " \u00b1 "), rendered
        assert ctx.traps[FloatOperation], "the user's trap was disabled"
        if options:
            tol = Decimal(rendered.partition("\u00b1 ")[2])
            assert tol == Decimal(str(next(iter(options.values())))), (val, rendered)
    assert Decimal("3.000001") == api.approx(Decimal("3.0"))
    assert Decimal("4.0") != api.approx(Decimal("3.0"))
    assert repr(api.approx(1.0)) == "1.0 \u00b1 1.0e-06"
print("PASS pytest/13530")
