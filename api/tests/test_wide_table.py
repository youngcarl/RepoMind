from repomind import sandbox
from repomind.indexer import is_complex_python


def test_wide_table_keeps_real_verification():
    old = "rules = {\n" + "".join(f"    {i}: Token.Name,\n" for i in range(540)) + "}\n"
    assert not is_complex_python(old)

    def results(value):
        return [
            r["status"]
            for r in sandbox.verify(
                {"a.py": old}, {"a.py": old.replace("12: Token.Name", "12: " + value)}
            )
        ]

    assert results("Token.Text")[:3] == ["passed"] * 3
    assert results("eval('1')")[:3] == ["passed", "passed", "failed"]
    assert results("a b")[1] == "failed"


def test_depth_and_chain_limits_cannot_hide_inside_wide_assignments():
    rows = "0," * 600
    assert not is_complex_python("a=[" + rows + "]")
    for code in [
        "x=[" + rows + "1+" * 600 + "1]",
        "x=[" + rows + "f(" + "x," * 150 + ")]",
        "x=[" + rows + "] + [" + rows + "]",
        "x=[" + rows + "[" * 121 + "0" + "]" * 122,
        "x=[" + "0," * 4100 + "]",
        "x=[" + rows + "lambda a,b: " * 135 + "a]",
        "x=(" + rows + ")",
    ]:
        assert is_complex_python(code)


def test_classic_receipt_scope_is_strict_and_restored_on_failure():
    from repomind.indexer import classic_index

    table = "rules=[" + "1," * 570 + "]"
    assert not is_complex_python(table)
    try:
        with classic_index():
            assert is_complex_python(table)
            raise RuntimeError("reject")
    except RuntimeError:
        pass
    assert not is_complex_python(table)
