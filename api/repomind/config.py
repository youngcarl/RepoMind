"""Configuration is explicit: merely having an API key does not enable outbound calls."""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from urllib.parse import urlsplit

# A pre-scope worker also checks route_id, but cannot enforce exclusions. Domain
# separate this protocol so mixed-version queues fail closed before any inference.
CONTEXT_VERSION = "repomind-context-v1"


_LIMIT_ERROR = "Invalid daily model request limits"
_MAX_LIMIT = 1_000_000_000


def _limit(value):
    if type(value) is not int or not 0 <= value <= _MAX_LIMIT:
        raise ValueError(_LIMIT_ERROR)
    return value


def _workspace_limits(values):
    if not isinstance(values, dict) or len(values) > 256:
        raise ValueError(_LIMIT_ERROR)
    for name, count in values.items():
        if not isinstance(name, str) or not name.strip() or len(name) > 90:
            raise ValueError(_LIMIT_ERROR)
        name.encode("utf8")
        _limit(count)
    return values


def _unique_object(pairs):
    # Check decoded property names, including JSON escape aliases, at every depth.
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def _read_limits(env):
    try:
        daily = env.get("REPOMIND_DAILY_CALLS", "")
        overrides = env.get("REPOMIND_WORKSPACE_LIMITS", "")
        if daily and not re.fullmatch(r"0|[1-9][0-9]{0,9}", daily):
            raise ValueError(_LIMIT_ERROR)
        if len(overrides) > 32_768:
            raise ValueError(_LIMIT_ERROR)
        values = json.loads(overrides, object_pairs_hook=_unique_object) if overrides else {}
        return _limit(int(daily)) if daily else None, _workspace_limits(values)
    except (ValueError, RecursionError, OverflowError):
        raise RuntimeError(_LIMIT_ERROR) from None


@dataclass(frozen=True)
class Principal:
    workspace: str
    actor: str
    role: str


def _read_keys(env) -> dict[str, Principal]:
    """Validate the complete team map before accepting any credentials."""
    try:
        raw = env.get("REPOMIND_KEYS", "")
        if not raw or len(raw) > 65_536:
            raise ValueError
        records = json.loads(raw, object_pairs_hook=_unique_object)
        if not isinstance(records, dict) or not 1 <= len(records) <= 512:
            raise ValueError
        keys = {}
        for token, row in records.items():
            if (
                not re.fullmatch(r"[!-~]{32,512}", token)
                or not isinstance(row, dict)
                or row.keys() != {"workspace", "actor", "role"}
                or row["workspace"] == "Studio"
                or row["role"] not in ("developer", "reviewer")
                or any(
                    not isinstance(value, str)
                    or not 1 <= len(value) <= 90
                    or not value.isprintable()
                    or value.strip() != value
                    for value in (row["workspace"], row["actor"])
                )
            ):
                raise ValueError
            keys[token] = Principal(**row)
        return keys
    except (ValueError, RecursionError, OverflowError):
        # Do not include the decoder error or an offending field name in logs.
        raise RuntimeError("Invalid REPOMIND_KEYS for team mode") from None


def sol_excerpt_route(*, legacy=False, semantic=False, screen=False):
    """A team may explicitly choose the narrower production multi-window protocol."""
    return hashlib.sha256(
        json.dumps(
            [
                CONTEXT_VERSION
                + (
                    ":team-sol-screen-v4"
                    if screen
                    else ":team-sol-semantic-v3"
                    if semantic
                    else ":team-sol-excerpts-v1"
                    if legacy
                    else ":team-sol-excerpts-budget-v2"
                ),
                "openai",
                "https://api.openai.com/v1",
                "gpt-6.2-sol",
            ]
        ).encode()
    ).hexdigest()


def benchmark_route(
    model,
    *,
    recovery=False,
    grounded=False,
    legacy=False,
    refine=False,
    semantic=False,
    screen=False,
    execute=False,
    challenge=False,
    contract=False,
    judge=False,
    policy=False,
    critic=False,
):
    """Separate the explicit public project profile from ordinary API jobs."""
    suffix = ":structured-sol-v1" if recovery else ":pinned-project-v2"
    if grounded:
        suffix = ":grounded-sol-v2" if legacy else ":grounded-sol-budget-v3"
        if refine:
            suffix = ":grounded-sol-refine-v4"
        if semantic:
            suffix = ":grounded-sol-semantic-v5"
        if screen:
            suffix = ":grounded-sol-screen-v6"
        if execute:
            suffix = ":grounded-sol-execute-v7"
        if challenge:
            suffix = ":grounded-sol-challenge-v8"
        if contract:
            suffix = ":grounded-sol-contract-v9"
        if judge:
            suffix = ":grounded-sol-judge-v10"
        if policy:
            suffix = ":grounded-sol-policy-v11"
    if critic:
        suffix = ":grounded-sol-critic-v12"
    return hashlib.sha256(
        json.dumps(
            [
                CONTEXT_VERSION + suffix,
                "openai",
                "https://api.openai.com/v1",
                model,
            ]
        ).encode()
    ).hexdigest()


@dataclass(frozen=True)
class Config:
    database: str = field(default="sqlite:///repomind.db", repr=False)
    demo: bool = True
    keys: dict[str, Principal] = field(default_factory=dict, repr=False)
    provider: str = "off"
    base_url: str = ""
    model: str = ""
    key: str = field(default="", repr=False)
    bearer: bool = False
    verify_sample: bool = False
    embedded: bool = True
    daily_call_limit: int | None = None
    gate_policy_json: str = field(default="", repr=False)
    workspace_call_limits: dict[str, int] = field(default_factory=dict, repr=False)

    # Only the loopback factory supplies a revocable credential. A fresh
    # non-secret revision binds previews to each enable, even for the same model.
    local_revision: str = field(default="", kw_only=True, repr=False)
    local_key: Callable[[Config], str] | None = field(default=None, kw_only=True, repr=False)

    # Not exposed by Config.load. Only the opt-in, isolated synthetic live check
    # can choose this path. Never downgrade missing production credentials.
    public_sample: bool = field(default=False, kw_only=True)

    oss_benchmark: bool = field(default=False, kw_only=True)

    sol_recovery: bool = field(default=False, kw_only=True)

    sol_grounded: bool = field(default=False, kw_only=True)

    # Explicitly keep the historical Sol50 wire contract reproducible.
    sol_legacy: bool = field(default=False, kw_only=True)

    sol_refine: bool = field(default=False, kw_only=True)

    sol_critic: bool = field(default=False, kw_only=True)
    sol_policy: bool = field(default=False, kw_only=True)
    sol_judge: bool = field(default=False, kw_only=True)
    sol_contract: bool = field(default=False, kw_only=True)
    sol_challenge: bool = field(default=False, kw_only=True)
    sol_execute: bool = field(default=False, kw_only=True)
    sol_screen: bool = field(default=False, kw_only=True)
    sol_semantic: bool = field(default=False, kw_only=True)

    sol_excerpts: bool = field(default=False, kw_only=True)

    @property
    def guided_repair(self):
        return (
            self.sol_screen
            or self.sol_semantic
            or self.sol_refine
            or (self.official_sol and not self.oss_benchmark)
        )

    def __post_init__(self):
        if self.sol_critic and not self.sol_policy:
            raise ValueError("Independent patch review requires policy trials")
        if self.sol_policy and not self.sol_judge:
            raise ValueError("Policy trials require independent judging")
        if self.sol_judge and not self.sol_contract:
            raise ValueError("Independent judging requires contract trials")
        if self.sol_contract and not self.sol_challenge:
            raise ValueError("Contract trials require independent agents")
        if self.sol_challenge and not self.sol_execute:
            raise ValueError("Challenge mode requires isolated execution")
        if self.sol_execute and not (self.oss_benchmark and self.sol_grounded and self.sol_screen):
            raise ValueError("Execution trials require an isolated screened checkout")
        if self.sol_screen and (
            self.sol_semantic
            or self.sol_refine
            or self.sol_legacy
            or not (self.sol_grounded or self.sol_excerpts)
        ):
            raise ValueError("Screening requires isolated Sol or team Sol excerpts")
        if self.sol_semantic and (
            self.sol_legacy or self.sol_refine or not (self.sol_grounded or self.sol_excerpts)
        ):
            raise ValueError("Semantic plans require isolated Sol or team Sol excerpts")
        if self.sol_refine and (not self.sol_grounded or self.sol_legacy):
            raise ValueError("Refinement requires independent grounded evaluation")
        if self.sol_legacy and not self.sol_grounded:
            raise ValueError("Historical profile requires grounded evaluation")
        if self.sol_excerpts and (self.demo or self.oss_benchmark or not self.official_sol):
            raise ValueError("Team excerpts require the official Sol route")
        if self.sol_grounded and (
            self.sol_recovery or not self.oss_benchmark or not self.official_sol
        ):
            raise ValueError("Grounded evaluation requires an independent official Sol route")
        if self.sol_recovery and (not self.oss_benchmark or self.model != "gpt-6.2-sol"):
            raise ValueError("Structured recovery requires the isolated Sol route")
        if self.oss_benchmark and (
            self.demo
            or self.public_sample
            or self.provider != "openai"
            or not self.model
            or self.base_url != "https://api.openai.com/v1"
            or self.bearer
        ):
            raise ValueError("OSS evaluation requires the official OpenAI route")
        if self.public_sample and (
            self.demo
            or self.provider != "openai"
            or self.key
            or self.bearer
            or self.base_url != "https://ai-gateway.kilo.ai/api/v1"
            or not re.fullmatch(r"nvidia/[a-z0-9._-]{1,100}:free", self.model)
        ):
            raise ValueError("Anonymous acceptance requires a keyless free fixture route")
        if self.daily_call_limit is not None:
            _limit(self.daily_call_limit)
        _workspace_limits(self.workspace_call_limits)
        if self.gate_policy_json:
            self.gate_policy()

    def gate_policy(self):
        if not self.gate_policy_json:
            return None
        from .change_gate_policy import read

        try:
            return read(self.gate_policy_json.encode())
        except (ValueError, AttributeError):
            raise RuntimeError("Invalid REPOMIND_GATE_POLICY") from None

    def call_limit(self, workspace: str) -> int | None:
        return self.workspace_call_limits.get(workspace, self.daily_call_limit)

    @property
    def remote(self):
        return self.provider != "off"

    @property
    def official_sol(self):
        return (
            self.provider == "openai"
            and self.model == "gpt-6.2-sol"
            and self.base_url == "https://api.openai.com/v1"
        )

    @property
    def route_id(self):
        if self.sol_excerpts:
            return sol_excerpt_route(semantic=self.sol_semantic, screen=self.sol_screen)
        if self.oss_benchmark:
            return benchmark_route(
                self.model,
                recovery=self.sol_recovery,
                grounded=self.sol_grounded,
                legacy=self.sol_legacy,
                refine=self.sol_refine,
                semantic=self.sol_semantic,
                screen=self.sol_screen,
                execute=self.sol_execute,
                challenge=self.sol_challenge,
                contract=self.sol_contract,
                judge=self.sol_judge,
                policy=self.sol_policy,
                critic=self.sol_critic,
            )
        domain = CONTEXT_VERSION + (":public-sample" if self.public_sample else "")
        if self.official_sol:
            domain += ":team-sol-budget-v2"
        if self.local_revision:
            domain += ":desktop:" + self.local_revision
        return hashlib.sha256(
            json.dumps([domain, self.provider, self.base_url, self.model]).encode()
        ).hexdigest()

    @classmethod
    def load(cls, *, worker=False):
        env = os.environ
        mode = env.get("REPOMIND_DEMO", "1")
        if mode not in ("0", "1"):
            raise RuntimeError("Set REPOMIND_DEMO to 0 or 1")
        demo = mode == "1"
        provider = env.get("REPOMIND_PROVIDER", "off")
        if provider not in ("off", "anthropic", "openai"):
            raise RuntimeError("Invalid REPOMIND_PROVIDER")
        if demo and provider != "off":
            raise RuntimeError("Remote inference requires REPOMIND_DEMO=0 and team authentication")
        embedded = env.get("REPOMIND_EMBEDDED", "1") == "1" and not worker
        keys = {} if demo or worker else _read_keys(env)
        url = env.get("REPOMIND_BASE_URL", "").rstrip("/")
        key = env.get("REPOMIND_API_KEY", "") if worker or embedded else ""
        model = env.get("REPOMIND_MODEL", "")
        if provider != "off":
            message = "Set HTTPS base URL, model and API key for remote mode"
            try:
                parts = urlsplit(url)
                port = parts.port
            except ValueError:
                raise RuntimeError(message) from None
            # Check the original delimiters too: urlsplit removes even a bare
            # question mark or fragment, but appending an API path does not.
            if (
                parts.scheme != "https"
                or not parts.hostname
                or port == 0
                or parts.username is not None
                or any(c in "?#" or c.isspace() or not c.isprintable() for c in url)
                or not model
                or model != model.strip()
                or not model.isprintable()
                or len(model) > 150
                or (
                    (worker or embedded)
                    and (
                        not key or key != key.strip() or not key.isascii() or not key.isprintable()
                    )
                )
            ):
                raise RuntimeError(message)
        option = env.get("REPOMIND_SOL_EXCERPTS", "0")
        if option not in ("0", "1") or (
            option == "1"
            and (
                provider != "openai" or url != "https://api.openai.com/v1" or model != "gpt-6.2-sol"
            )
        ):
            raise RuntimeError("REPOMIND_SOL_EXCERPTS=1 requires official GPT-6.2 Sol")
        semantic = env.get("REPOMIND_SOL_SEMANTIC", "0")
        if semantic not in ("0", "1") or (semantic == "1" and option != "1"):
            raise RuntimeError("REPOMIND_SOL_SEMANTIC=1 requires REPOMIND_SOL_EXCERPTS=1")
        screen = env.get("REPOMIND_SOL_SCREEN", "0")
        if screen not in ("0", "1") or (screen == "1" and (option != "1" or semantic != "0")):
            raise RuntimeError("REPOMIND_SOL_SCREEN=1 requires excerpts without semantic-v5")
        daily_limit, overrides = _read_limits(env)
        return cls(
            sol_screen=screen == "1",
            sol_excerpts=option == "1",
            sol_semantic=semantic == "1",
            daily_call_limit=daily_limit,
            workspace_call_limits=overrides,
            gate_policy_json="" if worker else env.get("REPOMIND_GATE_POLICY", ""),
            database=env.get("REPOMIND_DATABASE", "sqlite:///repomind.db"),
            demo=demo,
            keys=keys,
            provider=provider,
            base_url=url,
            model=model,
            key=key,
            bearer=env.get("REPOMIND_BEARER") == "1",
            verify_sample=(worker or embedded) and env.get("REPOMIND_VERIFY_SAMPLE") == "1",
            embedded=embedded,
        )
