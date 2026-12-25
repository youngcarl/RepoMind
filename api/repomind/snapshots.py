"""Pure snapshot identity and built-in comparison data. Usable without the web server."""

import hashlib
import json
from dataclasses import dataclass

from .sample import SAMPLE_EDITS, SAMPLE_FILES
from .sandbox import validate_edits


def digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class Snapshot:
    id: str
    name: str
    revision: str
    files: dict[str, str]
    graph: dict


def example_files() -> dict[str, str]:
    """Independent v2 fixture, not a claim that a model committed or approved a revision."""
    files, _ = validate_edits(SAMPLE_FILES, SAMPLE_EDITS)
    rules = "THRESHOLD_CENTS = 20_000\nDISCOUNT_CENTS = 2_000"
    if rules not in files["shop/pricing.py"]:
        raise ValueError("示例计价规则已更新，需同步示例对比数据")
    files["shop/pricing.py"] = files["shop/pricing.py"].replace(
        "\n" + rules, "from shop.promotion import DISCOUNT_CENTS, THRESHOLD_CENTS"
    )
    files["shop/promotion.py"] = '"""满减活动参数，单位为分。"""\n\n' + rules + "\n"
    del files["tests/__init__.py"]
    files["tests/test_refund_policy.py"] = files.pop("tests/test_refunds.py")
    return files
