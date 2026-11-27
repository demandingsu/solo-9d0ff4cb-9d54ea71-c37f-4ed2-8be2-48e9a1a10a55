"""探头试算领域规则单元测试（不依赖数据库与框架）。"""

from __future__ import annotations

import pytest

from app.domain import (
    ProbeComparison,
    TRIAL_CONTRADICTION,
    TRIAL_EMPTY_KILN,
    TRIAL_NO_READING,
    TRIAL_OK,
    TRIAL_UNBOUNDED,
    correction_bounds,
    evaluate_probe_trial,
    reading_limits,
)
from app.domain import PieceRecord


def piece(pid: int, lo: int, hi: int) -> PieceRecord:
    return PieceRecord(
        id=pid,
        code=f"P{pid}",
        label=None,
        slots=1,
        glaze="A",
        temp_min=lo,
        temp_max=hi,
        loaded=True,
        loaded_at="2026-01-01T00:00:00Z",
        load_order=pid,
    )


def cmp(index: int, diff_min: int, diff_max: int, ra: int = 1200, rr: int = 1200) -> ProbeComparison:
    return ProbeComparison(
        index=index,
        active_reading=ra,
        reference_reading=rr,
        diff_min=diff_min,
        diff_max=diff_max,
    )


# ------------------------------------------------------------ 修正区间定界


def test_single_comparison_gives_correction_bounds():
    # 参比修正 cr=3（0.1℃），温差 [2,5] => x = cr - d，d∈[2,5] => x∈[-2,1]
    lo, hi, lo_ev, hi_ev = correction_bounds([cmp(1, 2, 5)], reference_correction=3)
    assert (lo, hi) == (-2, 1)
    assert lo_ev[0].comparison_index == 1
    assert lo_ev[0].bound_kind == "diff_max"
    assert lo_ev[0].diff_value == 5
    assert lo_ev[0].correction_bound == -2
    assert hi_ev[0].bound_kind == "diff_min"
    assert hi_ev[0].diff_value == 2
    assert hi_ev[0].correction_bound == 1


def test_multiple_comparisons_tighten_interval():
    # c1: d∈[2,5]  => x∈[-2,1]；c2: d∈[-1,3] => x∈[0,4]；交集 [0,1]
    lo, hi, lo_ev, hi_ev = correction_bounds(
        [cmp(1, 2, 5), cmp(2, -1, 3)], reference_correction=3
    )
    assert (lo, hi) == (0, 1)
    # 下界 0 由第 2 条的温差上限 3 推出；上界 1 由第 1 条的温差下限 2 推出
    assert [e.comparison_index for e in lo_ev] == [2]
    assert lo_ev[0].diff_value == 3
    assert [e.comparison_index for e in hi_ev] == [1]
    assert hi_ev[0].diff_value == 2


def test_evidence_keeps_all_ties():
    # 两条都给出下界 -5（温差上限同为 5），下界证据并列全列
    lo, hi, lo_ev, hi_ev = correction_bounds(
        [cmp(1, 2, 5), cmp(2, 3, 5)], reference_correction=0
    )
    assert (lo, hi) == (-5, -3)
    assert sorted(e.comparison_index for e in lo_ev) == [1, 2]
    assert [e.comparison_index for e in hi_ev] == [2]


def test_no_comparison_means_unbounded():
    lo, hi, lo_ev, hi_ev = correction_bounds([], reference_correction=3)
    assert lo is None and hi is None
    assert lo_ev == () and hi_ev == ()


# ------------------------------------------------------------ 整度读数取整


@pytest.mark.parametrize(
    "lo, hi, temp_lo, temp_hi, expected",
    [
        (0, 1, 1190, 1220, (1190, 1219)),       # 上界非整度，端点 1220 被排除
        (-10, 10, 1200, 1210, (1201, 1209)),    # 整度修正，两端各退一度
        (20, 30, 1200, 1210, (1198, 1207)),
        (-15, -5, 1200, 1200, (1202, 1200)),    # 负修正、单点温区 -> 下界>上界
    ],
)
def test_reading_limits_inclusive_endpoints(lo, hi, temp_lo, temp_hi, expected):
    assert reading_limits(lo, hi, temp_lo, temp_hi) == expected


def test_reading_limits_cover_every_correction_in_interval():
    # 对任意 x∈[L,H]（0.1℃）与推出的每个整度读数，换算结果必须落在温区内（含端点）
    L, H, t_lo, t_hi = -17, 23, 1180, 1220
    r_lo, r_hi = reading_limits(L, H, t_lo, t_hi)
    for r in range(r_lo, r_hi + 1):
        for x in range(L, H + 1):
            actual = r + x / 10
            assert t_lo <= actual <= t_hi
    # 再外扩一度必越界（区间已最紧）
    assert any(not (t_lo <= (r_lo - 1) + x / 10 <= t_hi) for x in range(L, H + 1))
    assert any(not (t_lo <= (r_hi + 1) + x / 10 <= t_hi) for x in range(L, H + 1))


# ------------------------------------------------------------ 试算主流程


def _loaded_pieces():
    return [piece(1, 1180, 1220), piece(2, 1190, 1230)]  # 共用温区 [1190,1220]


def test_trial_ok_reports_interval_range_and_limits():
    result = evaluate_probe_trial(
        revision=7,
        loaded_pieces=_loaded_pieces(),
        comparisons=[cmp(1, 2, 5), cmp(2, -1, 3)],
        reference_correction=3,
    )
    assert result.status == TRIAL_OK
    assert result.revision == 7
    assert result.common_temperature == (1190, 1220)
    assert (result.correction_min, result.correction_max) == (0, 1)
    assert result.comparison_count == 2

    assert result.reading_min.value == 1190
    assert result.reading_max.value == 1219
    # 读下界受温区下限陶件（件 2）+ 修正下界证据（比对 2）限制
    assert result.reading_min.limiting_piece_ids == (2,)
    assert [e.comparison_index for e in result.reading_min.limiting_evidence] == [2]
    # 读上界受温区上限陶件（件 1）+ 修正上界证据（比对 1）限制
    assert result.reading_max.limiting_piece_ids == (1,)
    assert [e.comparison_index for e in result.reading_max.limiting_evidence] == [1]


def test_trial_contradiction_keeps_evidence_but_no_reading():
    result = evaluate_probe_trial(
        revision=1,
        loaded_pieces=_loaded_pieces(),
        comparisons=[cmp(1, 2, 5), cmp(2, -5, -2)],
        reference_correction=0,
    )
    # c1 => x∈[-5,-2]，c2 => x∈[2,5]：交集为空
    assert result.status == TRIAL_CONTRADICTION
    assert result.correction_min == 2 and result.correction_max == -2
    assert result.reading_min is None and result.reading_max is None
    assert [e.comparison_index for e in result.lower_evidence] == [2]
    assert [e.comparison_index for e in result.upper_evidence] == [1]


def test_trial_unbounded_with_empty_comparisons():
    result = evaluate_probe_trial(
        revision=3,
        loaded_pieces=_loaded_pieces(),
        comparisons=[],
        reference_correction=3,
    )
    assert result.status == TRIAL_UNBOUNDED
    assert result.correction_min is None and result.correction_max is None
    assert result.reading_min is None and result.reading_max is None
    assert result.common_temperature == (1190, 1220)


def test_trial_empty_kiln_still_reports_correction_interval():
    result = evaluate_probe_trial(
        revision=0,
        loaded_pieces=[],
        comparisons=[cmp(1, 2, 5)],
        reference_correction=3,
    )
    assert result.status == TRIAL_EMPTY_KILN
    assert (result.correction_min, result.correction_max) == (-2, 1)
    assert result.common_temperature is None
    assert result.reading_min is None and result.reading_max is None


def test_trial_bounded_but_no_usable_reading_keeps_boundaries():
    # 单点温区 [1200,1200]，修正区间 [-15,-5]（0.1℃）：任何整度读数都无法对区间内
    # 任意修正值换算到同一点 -> 有界却无可用读数，但边界与来源仍回传。
    result = evaluate_probe_trial(
        revision=2,
        loaded_pieces=[piece(9, 1200, 1200)],
        comparisons=[cmp(1, 5, 15)],  # cr=0 => x∈[-15,-5]
        reference_correction=0,
    )
    assert result.status == TRIAL_NO_READING
    assert (result.correction_min, result.correction_max) == (-15, -5)
    assert result.reading_min.value == 1202
    assert result.reading_max.value == 1200
    assert result.reading_min.limiting_piece_ids == (9,)
    assert result.reading_max.limiting_piece_ids == (9,)
    assert result.reading_min.limiting_evidence[0].comparison_index == 1
    assert result.reading_max.limiting_evidence[0].comparison_index == 1


def test_status_precedence_unbounded_beats_empty_kiln():
    result = evaluate_probe_trial(
        revision=0, loaded_pieces=[], comparisons=[], reference_correction=0
    )
    assert result.status == TRIAL_UNBOUNDED


def test_status_precedence_contradiction_beats_empty_kiln():
    result = evaluate_probe_trial(
        revision=0,
        loaded_pieces=[],
        comparisons=[cmp(1, 2, 5), cmp(2, -5, -2)],
        reference_correction=0,
    )
    assert result.status == TRIAL_CONTRADICTION
