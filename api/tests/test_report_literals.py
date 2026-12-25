import json

import pytest

from scripts import oss50_report as report


def test_serialized_quoted_python_literal():
    quote = '"' * 3
    row = {"source": f"import pkg\ntoken = '{quote}example{quote}'\nassert token"}
    assert json.loads(report.encode(row)) == row


@pytest.mark.parametrize("bad", ["token = 'adifferentvalue'", "api_key = 'bad'", "secret = 'bad'"])
def test_real_alert_alongside_fixture_still_blocks(bad):
    quote = '"' * 3
    with pytest.raises(ValueError, match="sensitive evidence"):
        report.encode([{"source": f"token = '{quote}example{quote}'"}, bad])
