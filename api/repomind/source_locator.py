"""Optional one-call symbol locator for public Python repositories only.

This layer never accepts an answer path, test fixture or commit message.
Only already screened paths, symbols and the public issue are sent.
"""

import re

from . import wire
from .provider import BOUNDARY, Remote, Selection

SYSTEM = (
    BOUNDARY
    + """
Select the most likely Python implementation of the public bug. The file index maps paths
to available symbol names; empty lists mean no symbols are shown, not an empty file.
Output JSON {"paths":["primary.py","backup.py"],"plan":["primary_symbol","other_symbol"]}.
Choose 1 to 3 existing paths. Put the most likely path FIRST. In plan return only
one to three existing symbol names in the primary file where the bug should be fixed, or
["unknown"]. Prefer the exact method that performs the wrong behavior, not a caller,
generic base class, import aggregator or test. Do not answer the issue yet."""
)


def outline(question, inventory, size=22000, *, guided=False):
    """Keep a path inventory even when declarations would crowd out entire modules."""
    terms = set(re.findall("[A-Za-z_][A-Za-z_0-9]+", question.lower()))
    pieces = set(re.findall("[a-z]{3,}", question.lower())) - {
        "self",
        "with",
        "class",
        "from",
        "for",
        "this",
        "that",
        "return",
        "the",
    }
    selected = {}
    budget = size
    for ix, (name, symbols) in enumerate(inventory.items()):
        if budget < 64:
            break
        ordered = sorted(
            dict.fromkeys(s for s in symbols if s.isidentifier() and len(s) <= 80),
            key=lambda s: (s.lower() not in terms, s.startswith("_")),
        )
        limit = 32 if ix < 16 else 12 if ix < 45 else 3 if ix < 95 else 0
        if guided:

            def priority(symbol):
                words = set(re.findall("[a-z]{3,}", symbol.lower()))
                return (symbol.lower() not in terms, -len(words & pieces), symbol.startswith("__"))

            ordered.sort(key=priority)
            limit = 65 if ix < 10 else 24 if ix < 32 else 9 if ix < 76 else 2 if ix < 130 else 0
        shown = ordered[:limit]
        used = len(wire.encode([name, shown])) + 1
        if used <= budget:
            selected[name] = shown
            budget -= used
    return selected


class Locator:
    def __init__(self, config, record, transport=None, *, alternate=False, previous_path=None):
        if (
            not config.oss_benchmark
            or config.provider != "openai"
            or config.model != "gpt-6.2-sol"
            or config.base_url != "https://api.openai.com/v1"
        ):
            raise ValueError("public locator requires official Sol route")
        self.record = record
        self.config = config
        self.transport = transport
        self.alternate = alternate
        if config.sol_grounded and (alternate or previous_path is not None):
            raise ValueError("fresh route must not receive prior hints")
        self.previous_path = previous_path

    def __call__(self, question, inventory):
        guided = self.config.sol_grounded
        names = outline(
            question, inventory, 38_000 if self.alternate or guided else 22_000, guided=guided
        )
        if not names:
            raise ValueError("no implementation inventory")
        client = Remote(self.config, lambda u: self.record.update(usage=u), self.transport)
        self.record.update(count=len(names), paths=[], focus="")
        system = SYSTEM
        if self.alternate:
            system += (
                "\nTrace the public API to the actual implementation. Prefer the definition "
                "whose behavior is wrong to its caller. Check the traceback, module names, "
                "inherited methods, visitors and type-specific dispatch. If available, "
                "give the responsible METHOD first, then its enclosing class in plan."
            )
        if guided:
            system += (
                "\nLocate the failing layer, not just the first API named. Distinguish "
                "computation, string representation, parsing and dispatch by checking what "
                "the reproduction actually observes. Trace derived implementations and overrides. "
                "For mappings and operators, consider the consumer and reflected dispatch. "
                "In plan, list the specific method first, then its owner class and a related "
                "implementation or consumer in the primary file if needed. Lists are abbreviated; "
                "an unlisted name is permitted if it will be found verbatim in the primary file."
            )
        payload = {"question": question, "inventory": names}
        if self.alternate and self.previous_path in names:
            # Only a screened implementation name already in the same source archive.
            payload["unsolved_path"] = self.previous_path
            self.record["unsolved_path"] = self.previous_path
            system += (
                "\nTwo edits failed the behavioral check, last modification in unsolved_path. "
                "Look for a different layer that owns the behavior, especially shared helpers, "
                "formatters or wrappers used by the public example. Reuse this path only if "
                "the source strongly suggests it, and include the best alternative second."
            )
        proposal = client.ask(system, payload, Selection)
        ordered = list(dict.fromkeys(p for p in proposal.paths if p in names))[:3]
        if not ordered:
            ordered = [next(iter(names))]
            self.record["lexical_fallback"] = True
        proposed = proposal.plan
        if guided:
            proposed = list(
                dict.fromkeys(
                    token
                    for name in proposed
                    for token in reversed(name.removesuffix("()").split("."))
                    if token.isidentifier() and token in inventory[ordered[0]]
                )
            )[:3]
        focus = " ".join(s for s in proposed if s in inventory[ordered[0]] and s.isidentifier())
        self.record.update(paths=ordered, focus=focus[:85])
        return ordered

    def query(self, files, question):
        """Pin only what the locator saw. The worker still plans, edits and verifies."""
        path = self.record["paths"][0]
        if path not in files:
            raise ValueError("locator context missing")
        prompt = question.strip()
        suffix = "\nEdit ONE existing implementation file only. No tests. Use unique short exact anchors. Preserve existing behavior outside the issue."
        if self.alternate:
            suffix = (
                "\nEdit ONE implementation file only, never tests. Check repro, defaults, types, "
                "error wording and boundaries. Reuse nearby conventions. Copy unique short anchors."
            )
        focus = self.record["focus"]
        prefix = f"Inspect {focus}.\n" if focus else ""
        if self.alternate:
            prefix = f"Focus: {focus}\n" if focus else ""
            extra = (
                " Map concrete inputs to expected results in the plan. Check non-default "
                "branches and preserved behavior. Prefer a small change to existing control "
                "flow. If repairing, re-evaluate assumptions rather than repeating the patch."
            )
            if len(prefix + prompt + suffix + extra) <= 1500:
                suffix += extra
        if self.config.sol_grounded:
            prefix = f"Focus: {focus}\n" if focus else ""
            suffix = (
                "\nEdit ONE implementation file only; no tests. Use short unique original anchors, "
                "never cross an omitted lines marker. Trace the reproduction to its actual effect."
            )
            for hint in (
                " Check adjacent branches, all uses of changed values, errors and boundaries.",
                " Plan concrete input/output checks. Inspect callers, inherited and symmetric paths; "
                "preserve return types, ordering and established wording.",
                " Use a minimal robust fix. The plan and locator are hypotheses. Re-evaluate them "
                "against actual source. Never hardcode examples. When repairing, explicitly check "
                "which case the previous attempt still misses and return a distinct solution.",
            ):
                if len(prefix + prompt + suffix + hint) <= 1500:
                    suffix += hint
        if len(prefix + prompt + suffix) > 1500:
            prefix = ""
        pins = [path]
        if self.alternate and not focus:
            # A large ungrounded primary pin would consume the whole edit budget.
            # Keep the next candidate visible rather than excluding it before planning.
            for other in self.record["paths"][1:]:
                if other in files and other != path and files[other].strip():
                    pins.append(other)
                    break
        return dict(prompt=prefix + prompt + suffix, pinned_paths=pins)


def refocus(files, graph, refs, path, prompt):
    """Resolve a locator hint to one real definition; never trust raw line numbers.

    Only called on the recovery route, after exclusions and before both the
    preview digest and evidence are prepared. Ambiguous methods keep the ranker.
    """
    header, _, issue = prompt.partition("\n")
    if not header.startswith("Focus: ") or not refs or refs[0]["path"] != path:
        return refs
    symbols = header[7:].split()
    if not 1 <= len(symbols) <= 3 or not all(s.isidentifier() for s in symbols):
        return refs
    candidates = {}
    for chunk in graph["chunks"]:
        if chunk["path"] != path:
            continue
        name = chunk["symbol"]
        if name.rsplit(".", 1)[-1] == symbols[0]:
            candidates.setdefault(name, chunk)
    if len(candidates) > 1:
        # Do not promote an arbitrary __init__ when several classes define it.
        owners = set(symbols[1:]) | set(re.findall(r"\b\w+\b", issue))
        candidates = {k: v for k, v in candidates.items() if set(k.split(".")[:-1]) & owners}
    if len(candidates) != 1:
        return refs
    name, hit = next(iter(candidates.items()))
    if refs[0]["symbol"] == name or refs[0]["symbol"].startswith(name + "."):
        return refs
    lines = files[path].splitlines()
    ref = dict(
        path=path,
        start=hit["start"],
        end=hit["end"],
        symbol=name,
        snippet="\n".join(lines[hit["start"] - 1 : hit["end"]]),
    )
    # Retain the best lexical alternative and the normal overall span limit.
    return ([ref] + [r for r in refs if r != ref])[: len(refs)]
