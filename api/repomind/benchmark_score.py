"""Strict, transport-free scoring of OSS benchmark result rows.

A rate of zero is an observed failure. None means the measurement is unavailable;
never shrink a denominator to remove a blocked or unrecognised result.
"""

# These are model/patch outcomes rather than availability or harness errors.
_MODEL_ERRORS = {
    "provider_protocol",
    "provider_refused",
    "provider_tool",
    "provider_truncated",
    "plan_scope",
    "edit_scope",
    "edit_budget",
    "edit_invalid",
    "sensitive_edit",
    "python_syntax",
    "risk_scan",
    "checks_failed",
    "test_failed",
}
_PATCH_ERRORS = {"scope", "static", "gate", "git_apply", "independent", "upstream"}


def _outcome(row):
    """Return (behavior, delivery); keep observed test results on a later outage."""
    usage = row.get("usage") or {}
    calls, reported = usage.get("calls"), usage.get("reported_calls")
    if (
        row.get("mode") != "openai"
        or row.get("http") is not None
        or type(calls) is not int
        or type(reported) is not int
        or not 1 <= calls == reported <= 3
        or row.get("stages") != ["planning", "edit", "repair"][:calls]
    ):
        return None, None

    failure, diagnosis = row.get("failure"), row.get("diagnosis")
    if row.get("ok") is False and not row.get("behavior_passed"):
        if failure == "not_reviewable" and diagnosis in _MODEL_ERRORS:
            return False, False
        if calls >= 2 and not diagnosis and failure in _PATCH_ERRORS:
            return False, False
    if calls >= 2 and not diagnosis and row.get("behavior_passed") is True:
        if row.get("ok") is True and row.get("stage") == "verified" and not failure:
            return True, True
        if row.get("stage") in {"independent_approval", "handoff"}:
            return True, None
    return None, None


def score(rows, expected, *, remote, retry=False):
    """Score one batch; expected always names the original six, even on retries."""
    rows, expected = list(rows), list(expected)
    ids = {row.get("id") for row in rows}
    rates = dict(first_round_rate=None, behavior_rate=None, delivery_rate=None)
    if (
        not remote
        or not rows
        or len(expected) != 6
        or len(set(expected)) != 6
        or len(ids) != len(rows)
        or not ids.issubset(expected)
        or (not retry and len(rows) != 6)
    ):
        return rates
    behavior, delivery = zip(*map(_outcome, rows))
    if None not in behavior:
        rates["behavior_rate"] = sum(behavior) / len(rows)
    if None not in delivery:
        rates["delivery_rate"] = sum(delivery) / len(rows)
        if not retry:
            rates["first_round_rate"] = rates["delivery_rate"]
    return rates
