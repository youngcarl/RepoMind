"""Versioned provenance, shared with the offline stdlib verifier.

The producer is declared by the submitter, never authenticated. Only a digest of
the incoming diff survives. Offline verification cannot recover that original.
"""

import re
from hashlib import sha256

from .snapshots import digest

FIELDS = {
    "schema",
    "producer",
    "raw_sha256",
    "patch_sha256",
    "candidate_revision",
    "gate_schema",
    "gate_sha256",
    "verdict",
    "findings",
}
PRODUCERS = ("cursor", "claude-code", "codex", "other")


def fingerprint(text):
    return sha256(text.encode("utf8")).hexdigest()


def receipt(preview):
    gate = preview["gate"]
    return dict(
        schema="repomind.intake/v1",
        producer=preview["producer"],
        raw_sha256=preview["raw_sha256"],
        patch_sha256=preview["patch_sha256"],
        candidate_revision=preview["candidate_revision"],
        gate_schema=gate["schema"],
        gate_sha256=digest(gate),
        verdict=gate["verdict"],
        findings=gate["total"],
    )


def valid(row, patch_hash, candidate):
    if not isinstance(row, dict) or row.keys() != FIELDS:
        return False
    return (
        row["schema"] == "repomind.intake/v1"
        and row["producer"] in PRODUCERS
        and row["gate_schema"] == "repomind.gate/v1"
        and row["patch_sha256"] == patch_hash
        and row["candidate_revision"] == candidate
        and all(
            isinstance(row[k], str) and re.fullmatch("[0-9a-f]{64}", row[k])
            for k in ("raw_sha256", "patch_sha256", "candidate_revision", "gate_sha256")
        )
        and row["verdict"] in ("pass", "review")
        and type(row["findings"]) is int
        and 0 <= row["findings"] <= 2**31 - 1
        and (row["verdict"] == "pass") == (row["findings"] == 0)
    )


def ticket(workspace, actor, prompt, preview):
    """Optimistic concurrency only; the server reruns all checks on submission."""
    return digest(
        [
            "intake-ticket-v1",
            workspace,
            actor,
            preview["repo_id"],
            preview["revision"],
            prompt,
            receipt(preview),
            preview["checks"],
            preview["submittable"],
        ]
    )
