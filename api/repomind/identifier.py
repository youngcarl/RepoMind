"""Opt-in structural alignment. Never tokenize source bodies or mutate the stored graph."""

from __future__ import annotations

import re
import unicodedata
from collections import defaultdict
from pathlib import PurePosixPath

RULES = frozenset(("suffix", "compact", "initials", "typo"))
MAX_NAMES = 24
MAX_LENGTH = 80
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]*")
_PART = re.compile(r"[A-Z]+(?=[A-Z][a-z]|[^A-Za-z]|$)|[A-Z]?[a-z]+|[0-9]+")
_PATH = re.compile(r"[A-Za-z0-9_./-]+")
_SEPARATOR = str.maketrans("", "", "-_")


def _key(text):
    return text.lower().translate(_SEPARATOR)


def _one_edit(left: str, right: str) -> bool:
    """Exactly one insertion, deletion, substitution or adjacent transposition."""
    if abs(len(left) - len(right)) > 1 or left == right:
        return False
    if len(left) > len(right):
        left, right = right, left
    for i, (a, b) in enumerate(zip(left, right)):
        if a == b:
            continue
        if len(left) != len(right):
            return left[i:] == right[i + 1 :]
        return left[i + 1 :] == right[i + 1 :] or (
            left[i : i + 2] == right[i : i + 2][::-1] and left[i + 2 :] == right[i + 2 :]
        )
    return True  # shorter is a prefix; the length difference is exactly one


def _names(query):
    names = {}
    for match in _NAME.finditer(query):
        raw = match.group()
        key = _key(raw)
        if 3 <= len(key) <= MAX_LENGTH and len(raw) <= MAX_LENGTH:
            names.setdefault(raw, key)
            if len(names) == MAX_NAMES:
                break
    return names


def _paths(query):
    for match in _PATH.finditer(query):
        path = match.group().lstrip("/").rstrip(".")
        if "/" not in path:
            continue
        if len(path) <= 220 and not {".", "..", ""}.intersection(path.split("/")):
            yield path


def _targets(chunks):
    """Inventory symbol leaves and real filename stems, not extension-like pseudo-symbols."""
    inventory = defaultdict(list)
    for i, chunk in enumerate(chunks):
        path = PurePosixPath(chunk["path"])
        symbol = chunk["symbol"]
        if symbol != path.name:
            inventory["symbol", symbol, symbol.rsplit(".", 1)[-1]].append(i)
        inventory["path", str(path), path.stem].append(i)
    return inventory


def align(chunks, query, *, rules=RULES):
    """One strongest explanation per span. Equal contributions keep stable source order."""
    text = unicodedata.normalize("NFKC", query).replace("\\", "/")[:1500]
    names = _names(text)
    paths = list(_paths(text))[:8]
    best = {}
    if not (names or paths):
        return best

    def offer(indices, raw, target, field, rule, amount):
        if rule not in rules:
            return
        for i in indices:
            if i not in best or best[i]["contribution"] < amount:
                best[i] = dict(
                    query=raw, target=target, field=field, rule=rule, contribution=amount
                )

    catalog = _targets(chunks)
    by_name = defaultdict(list)
    initials = defaultdict(list)
    for (field, target, leaf), indices in catalog.items():
        if field == "path":
            full = "/" + target.casefold()
            stem = "/" + str(PurePosixPath(target).with_suffix("")).casefold()
            for path in paths:
                suffix = "/" + path.lower()
                if full.endswith(suffix) or stem.endswith(suffix):
                    offer(indices, path, target, field, "suffix", 9.0)
        if len(leaf) > MAX_LENGTH or not _NAME.fullmatch(leaf.strip("_")):
            continue
        key = _key(leaf)
        entry = (indices, target, field)
        by_name[key].append(entry)
        words = _PART.findall(leaf)
        if 3 <= len(words) <= 8 and not any(w.isdigit() for w in words):
            initials["".join(w[0].lower() for w in words)].append((key, entry))

    for raw, key in names.items():
        if key in by_name:
            for indices, target, field in by_name[key]:
                if len(key) >= 4 or raw.isupper():
                    offer(indices, raw, target, field, "compact", 7.0 if field == "symbol" else 5.0)
            continue  # An existing literal wins over speculative corrections.
        if "initials" in rules and raw.isalpha() and raw.isupper() and key in initials:
            matches = initials[key]
            if len({name for name, _ in matches}) == 1:
                for _, (indices, target, field) in matches:
                    offer(
                        indices, raw, target, field, "initials", 4.5 if field == "symbol" else 3.5
                    )
                continue
        if "typo" not in rules or len(key) < 6 or not key.isalpha():
            continue
        # Reject ambiguous alternatives; never silently change a digit/version.
        matches = [
            name for name in by_name if len(name) >= 6 and name.isalpha() and _one_edit(key, name)
        ]
        if len(matches) == 1:
            for indices, target, field in by_name[matches[0]]:
                offer(indices, raw, target, field, "typo", 4.0 if field == "symbol" else 3.0)
    return best
