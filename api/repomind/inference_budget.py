"""Sol completion allowances include reasoning. Never persist prompts or reasoning text."""

from contextlib import contextmanager
from contextvars import ContextVar

from .provider_reply import ProviderError

# The independent locator has a single 4k allowance. Worker calls share 28k.
WORKER = 28_000
PLAN = 4_000
POLICY_PLAN = 6_000
EDIT = 12_000
RESERVE = 12_000
REPAIR = 16_000

_trace = ContextVar("sol_usage", default=None)


@contextmanager
def observe(records):
    """Opt-in request-local accounting for the isolated acceptance runner."""
    token = _trace.set(records)
    try:
        yield
    finally:
        _trace.reset(token)


class Allowance:
    def __init__(self):
        self.remaining = WORKER
        self.pressure = False

    def reserve(self, stage, restart=False, *, semantic=False, policy=False):
        if stage in ("locate", "plan"):
            cap = min(POLICY_PLAN if policy and stage == "plan" else PLAN, self.remaining)
        elif stage == "edit":
            cap = min(EDIT, self.remaining - RESERVE)
        elif stage == "repair":
            cap = min(REPAIR, self.remaining)
        else:
            raise ValueError("unknown generation stage")
        if cap < 1024:
            raise ProviderError("Sol completion allowance exhausted")
        effort = "low" if restart or (stage == "repair" and self.pressure) else "medium"
        if semantic and stage == "edit" and not restart and not self.pressure:
            effort = "high"
        self.remaining -= cap
        record = dict(
            stage=stage, limit=cap, effort=effort, input=None, output=None, status="unconfirmed"
        )
        records = _trace.get()
        if records is not None:
            records.append(record)
        return record

    def settle(self, record, pair):
        # No refund for missing/malformed usage. Never extrapolate billing.
        if pair is None:
            self.pressure = True
            return
        record["input"] = pair[0]
        spent = pair[1]
        record["output"] = spent
        self.remaining += record["limit"] - spent
        if spent > record["limit"]:
            raise ProviderError("Sol completion allowance exceeded")
        if record["stage"] == "edit" and spent * 4 >= record["limit"] * 3:
            self.pressure = True
