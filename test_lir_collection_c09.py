"""/lir & /mes: the C09 REQUIRE_HTF_ALIGNMENT_FOR_B contract resolution must NOT
reintroduce the removed HTF/direction condition through the back door.

A complete 3/3 ordered Collection with a non-aligned HTF is Grade B. The approved live
conflict map pins C09 to REQUIRE_HTF_ALIGNMENT_FOR_B, which fail-closes Grade B in the
old strict mode — correct for /vjeter, but in /lir and /mes the owner removed every
direction/HTF check, so there Grade B must be authorized (same spirit as the G09/G10/G25
lir bypasses). Flagged live by the owner's second-opinion review of the skill's map.
"""
from test_zf_v6 import XAU_SPEC, base_short_contract, make_clean_short_bars
from zf_v6 import mode_store
from zf_v6.collection import evaluate_collection
from zf_v6.contract import parse_and_validate_contract

T0 = 1_700_000_400_000


def _grade_b_result():
    contract = parse_and_validate_contract(base_short_contract(), XAU_SPEC)
    assert contract["conflict_resolutions"]["C09_CONVICTION_B_HTF_ALIGNMENT"] == \
        "REQUIRE_HTF_ALIGNMENT_FOR_B"
    return evaluate_collection(contract, make_clean_short_bars(), htf_aligned=False)


def test_vjeter_keeps_grade_b_blocked_under_c09(tmp_path):
    mode_store.configure(tmp_path)
    try:
        mode_store.set_mode("vjeter", T0)
        res = _grade_b_result()
        assert res["grade"] == "B"
        assert res["status"] == "FAIL" and res["authorized"] is False
        assert "C09 requires HTF alignment" in res["reason"]
    finally:
        mode_store.configure(None)


def test_lir_authorizes_grade_b_despite_c09(tmp_path):
    mode_store.configure(tmp_path)
    try:
        for mode in ("lir", "mes"):
            mode_store.set_mode(mode, T0)
            res = _grade_b_result()
            assert res["grade"] == "B", mode
            assert res["status"] == "PASS" and res["authorized"] is True, mode
            assert "LIR: HTF alignment requirement removed" in res["reason"], mode
    finally:
        mode_store.configure(None)
