"""MULTISNIPER07 v6.0 — Unified Zero Float Live Execution Engine (manual MT5 execution alerts only; zero order code)."""

STRATEGY_VERSION = "MULTISNIPER07_v6.0"
CONTRACT_VERSION = "6.1"  # v6.1 introduces canonical SKILL.md §07.B 22-model IDs & unified policy fields
DEPRECATED_CONTRACT_VERSIONS = ("6.0",)  # v6.0 used misnumbered model IDs and MUST be rejected on ingest
LEGACY_CONTRACT_VERSION = "legacy_v0"
POLICY_VERSION = "unified_v6_1.0"

__all__ = [
    "STRATEGY_VERSION",
    "CONTRACT_VERSION",
    "DEPRECATED_CONTRACT_VERSIONS",
    "LEGACY_CONTRACT_VERSION",
    "POLICY_VERSION",
]

# Live per-evaluation diagnostics: one "v6 eval ..." line per evaluation (coalesced while
# identical) in the Railway logs + a `last_eval` snapshot in get_v6_status. Read-only wrappers;
# failures inside the diagnostics are swallowed and never affect an evaluation.
from . import eval_diag as _eval_diag  # noqa: E402

_eval_diag.install()
