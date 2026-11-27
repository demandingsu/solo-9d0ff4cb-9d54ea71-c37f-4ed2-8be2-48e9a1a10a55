"""装窑领域规则：试片共用、容量与共用温区约束、补装最优化。

本模块不依赖数据库与框架，便于单元测试。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

MAX_CAPACITY = 30
MAX_PIECES = 60

# 探头试算参数：修正值与温差均以 0.1℃ 为 1 个整数单位。
TENTHS_PER_DEGREE = 10
MAX_PROBE_COMPARISONS = 40
MAX_CORRECTION_TENTHS = 500   # 单支探头修正值范围 ±50.0℃
MAX_DIFF_TENTHS = 1000        # 同温温差上下限范围 ±100.0℃
MAX_PROBE_READING = 2000      # 探头整度读数上限（℃）

# 试算状态码。
TRIAL_OK = "ok"
TRIAL_UNBOUNDED = "unbounded"                # 无比对，无法定界
TRIAL_CONTRADICTION = "contradiction"        # 比对推出的修正区间为空
TRIAL_EMPTY_KILN = "empty_kiln"              # 空窑，无共用温区
TRIAL_NO_READING = "no_usable_reading"       # 有界但无整度读数可用


@dataclass(frozen=True)
class PieceRecord:
    id: int
    code: str | None
    label: str | None
    slots: int
    glaze: str
    temp_min: int
    temp_max: int
    loaded: bool = False
    loaded_at: str | None = None
    load_order: int | None = None


@dataclass(frozen=True)
class SlotUsage:
    piece_slots: int
    test_tile_slots: int

    @property
    def total(self) -> int:
        return self.piece_slots + self.test_tile_slots


@dataclass(frozen=True)
class BackfillPlan:
    pieces: tuple[PieceRecord, ...]
    additional_slots: int
    new_test_tiles: tuple[str, ...]
    resulting_temperature: tuple[int, int] | None


def slot_usage(loaded: Sequence[PieceRecord]) -> SlotUsage:
    """已装件占格：陶件自身格数 + 每个已出现釉号一块 1 格试片。"""
    return SlotUsage(
        piece_slots=sum(p.slots for p in loaded),
        test_tile_slots=len({p.glaze for p in loaded}),
    )


def common_temperature(pieces: Sequence[PieceRecord]) -> tuple[int, int] | None:
    """返回全部陶件的共用温区（含端点）；空集合返回 None。

    温区交集为空时返回 ``(lo, hi)`` 且 ``lo > hi``，调用方据此判定无共用温度。
    """
    if not pieces:
        return None
    return (
        max(p.temp_min for p in pieces),
        min(p.temp_max for p in pieces),
    )


def _better(a: tuple[int, int, tuple[int, ...]], b: tuple[int, int, tuple[int, ...]] | None) -> bool:
    """候选 (件数, 占用格, id 序列) 的比较规则。

    件数最多优先；件数相同占用格最少优先；再相同按 id 序列定序，保证结果确定。
    """
    if b is None:
        return True
    if a[0] != b[0]:
        return a[0] > b[0]
    if a[1] != b[1]:
        return a[1] < b[1]
    return a[2] < b[2]


def _max_count_selection(
    eligible: Sequence[PieceRecord],
    existing_glazes: set[str],
    budget: int,
) -> tuple[int, int, tuple[int, ...]]:
    """在给定候选与格数预算下，使件数最多的选择。

    同釉的 k 件共用一块试片：新釉号首次出现时额外占 1 格。
    返回 (件数, 新增占用格, 选中 id 升序元组)。
    """
    groups: dict[str, list[PieceRecord]] = {}
    for piece in eligible:
        groups.setdefault(piece.glaze, []).append(piece)

    # dp[used] = (件数, 选中 id 升序元组)，used 为精确占用格（含试片）。
    dp: list[tuple[int, tuple[int, ...]] | None] = [None] * (budget + 1)
    dp[0] = (0, ())

    for glaze in sorted(groups):
        # 同釉内按格数、id 升序，取前 k 件即为该釉取 k 件时占用最少且确定的方案。
        items = sorted(groups[glaze], key=lambda p: (p.slots, p.id))
        tile_cost = 0 if glaze in existing_glazes else 1
        next_dp = list(dp)  # k = 0
        for used, state in enumerate(dp):
            if state is None:
                continue
            count, chosen = state
            prefix_slots = 0
            picked: list[int] = []
            for k, piece in enumerate(items, start=1):
                prefix_slots += piece.slots
                picked.append(piece.id)
                new_used = used + prefix_slots + tile_cost
                if new_used > budget:
                    break
                candidate = (count + k, tuple(sorted(chosen + tuple(picked))))
                current = next_dp[new_used]
                if current is None or _better((candidate[0], new_used, candidate[1]), (current[0], new_used, current[1])):
                    next_dp[new_used] = candidate
        dp = next_dp

    best: tuple[int, int, tuple[int, ...]] | None = None
    for used, state in enumerate(dp):
        if state is None:
            continue
        candidate = (state[0], used, state[1])
        if _better(candidate, best):
            best = candidate
    assert best is not None
    return best


def plan_backfill(
    loaded: Sequence[PieceRecord],
    candidates: Sequence[PieceRecord],
    capacity: int,
) -> BackfillPlan:
    """计算补装名单：在剩余容量与共用温度约束下使总件数最多。

    温度约束等价于：存在一个温度 t，使已装件与补装件全部包含 t。最优方案中
    t 必等于已装件温区下限 ``low`` 或某件补装件的温区下限，因此只需枚举这些 t。
    """
    usage = slot_usage(loaded)
    if usage.total > capacity:
        raise ValueError("当前装窑占用已超过容量")
    budget = capacity - usage.total
    loaded_glazes = {p.glaze for p in loaded}
    loaded_temperature = common_temperature(loaded)
    if loaded_temperature is not None and loaded_temperature[0] > loaded_temperature[1]:
        raise ValueError("当前已装件不存在共用温度")

    if loaded_temperature is None:
        low, high = None, None
        lo_candidates = {p.temp_min for p in candidates}
    else:
        low, high = loaded_temperature
        lo_candidates = {low}
        lo_candidates.update(
            p.temp_min for p in candidates if low <= p.temp_min <= high
        )

    best_ids: tuple[int, ...] | None = None
    best_score: tuple[int, int, tuple[int, ...]] | None = None
    for lo in sorted(lo_candidates):
        eligible = [p for p in candidates if p.temp_min <= lo <= p.temp_max]
        if not eligible:
            continue
        count, used, ids = _max_count_selection(eligible, loaded_glazes, budget)
        score = (count, used, ids)
        if _better(score, best_score):
            best_score = score
            best_ids = ids

    if best_ids is None:
        best_ids = ()
    by_id = {p.id: p for p in candidates}
    selected = tuple(by_id[i] for i in sorted(best_ids))

    new_glazes = {p.glaze for p in selected if p.glaze not in loaded_glazes}
    # 试片随该釉首件入窑：按选中件的入窑顺序排列新增试片。
    ordered_new_glazes: list[str] = []
    for piece in selected:
        if piece.glaze in new_glazes and piece.glaze not in ordered_new_glazes:
            ordered_new_glazes.append(piece.glaze)

    additional_slots = sum(p.slots for p in selected) + len(new_glazes)
    resulting = common_temperature(list(loaded) + list(selected))
    if resulting is not None and resulting[0] > resulting[1]:  # pragma: no cover - 逻辑保证
        raise AssertionError("补装方案破坏了共用温度")
    return BackfillPlan(
        pieces=selected,
        additional_slots=additional_slots,
        new_test_tiles=tuple(ordered_new_glazes),
        resulting_temperature=resulting,
    )


def validate_load(
    loaded: Sequence[PieceRecord],
    requested: Sequence[PieceRecord],
    capacity: int,
) -> None:
    """校验一次确认入窑；不通过时抛出 :class:`~app.exceptions.DomainError` 子类。"""
    from .exceptions import CapacityConflict, TemperatureConflict

    combined = list(loaded) + list(requested)
    usage = slot_usage(combined)
    if usage.total > capacity:
        raise CapacityConflict(
            "计入共用试片后超出窑容量",
            details={
                "capacity": capacity,
                "used_piece_slots": usage.piece_slots,
                "used_test_tile_slots": usage.test_tile_slots,
                "used_slots": usage.total,
            },
        )
    temperature = common_temperature(combined)
    if temperature is not None and temperature[0] > temperature[1]:
        raise TemperatureConflict(
            "全窑不存在共用烧成温度",
            details={"common_min": temperature[0], "common_max": temperature[1]},
        )


# ============================================================
# 备用探头只读试算
#
# 记号（修正值与温差均以 0.1℃ 为 1 个整数单位）：
#   x        在用探头修正值（未知，本次试算对每支探头视为固定常数）
#   cr       参比探头的已知修正值
#   da, db   一条同温比对中「在用读数 - 参比读数」的下限、上限
#   同温点实际温度一致：(r_a + x/10) - (r_r + cr/10) = 0
#     => x = cr + (r_r - r_a)，而 r_a - r_r ∈ [da, db]
#     => 单条比对给出界：cr - db <= x <= cr - da
# 全部比对取交集即为最紧修正区间；下界 > 上界即比对矛盾。
#
# 实际温度 = 读数 + 修正值/10 必须落在本装窑版本的共用温区 [Tlo, Thi]
# （端点也算）。对所有可行修正值都成立的整度读数 r 满足
#     Tlo - floor(L/10) <= r <= Thi - ceil(H/10)
# （L/H 为修正区间的下/上界，单位 0.1℃；r 单位 ℃，取整后端点仍在温区内）。
# 若整数下界 > 整数上界，则区间有界却没有任何整度读数可用。
# ============================================================


@dataclass(frozen=True)
class ProbeComparison:
    """一条同温比对记录。读数仅作留痕，定界只用温差上下限。"""

    index: int
    active_reading: int
    reference_reading: int
    diff_min: int
    diff_max: int


@dataclass(frozen=True)
class BoundEvidence:
    """一个修正界的来源：哪条比对推出、取的是哪个温差界。"""

    comparison_index: int
    bound_kind: str  # "diff_max" -> 修正下界；"diff_min" -> 修正上界
    diff_value: int
    correction_bound: int


@dataclass(frozen=True)
class ReadingBoundary:
    """一个整度读数边界及其限制来源。"""

    value: int | None
    limiting_piece_ids: tuple[int, ...]
    limiting_evidence: tuple[BoundEvidence, ...]


@dataclass(frozen=True)
class ProbeTrialResult:
    status: str
    message: str
    revision: int
    common_temperature: tuple[int, int] | None
    comparison_count: int
    correction_min: int | None
    correction_max: int | None
    lower_evidence: tuple[BoundEvidence, ...]
    upper_evidence: tuple[BoundEvidence, ...]
    reading_min: ReadingBoundary | None
    reading_max: ReadingBoundary | None


def correction_bounds(
    comparisons: Sequence[ProbeComparison],
    reference_correction: int,
) -> tuple[int | None, int | None, tuple[BoundEvidence, ...], tuple[BoundEvidence, ...]]:
    """由全部比对求在用探头最紧修正区间及每个界的来源（并列全部保留）。"""
    lows = [
        BoundEvidence(
            comparison_index=c.index,
            bound_kind="diff_max",
            diff_value=c.diff_max,
            correction_bound=reference_correction - c.diff_max,
        )
        for c in comparisons
    ]
    highs = [
        BoundEvidence(
            comparison_index=c.index,
            bound_kind="diff_min",
            diff_value=c.diff_min,
            correction_bound=reference_correction - c.diff_min,
        )
        for c in comparisons
    ]
    if not comparisons:
        return None, None, (), ()
    lo = max(e.correction_bound for e in lows)
    hi = min(e.correction_bound for e in highs)
    return (
        lo,
        hi,
        tuple(sorted((e for e in lows if e.correction_bound == lo), key=lambda e: e.comparison_index)),
        tuple(sorted((e for e in highs if e.correction_bound == hi), key=lambda e: e.comparison_index)),
    )


def reading_limits(
    correction_min: int,
    correction_max: int,
    temp_lo: int,
    temp_hi: int,
) -> tuple[int, int]:
    """求对区间内任意修正值（含端点）都成立的整度读数上下界（℃）。"""
    # r + L/10 >= Tlo（含端点）：r >= Tlo - L/10，向上取整。
    r_min = temp_lo - math.floor(correction_min / TENTHS_PER_DEGREE)
    # r + H/10 <= Thi（含端点）：r <= Thi - H/10，向下取整。
    r_max = temp_hi - math.ceil(correction_max / TENTHS_PER_DEGREE)
    return r_min, r_max


def evaluate_probe_trial(
    *,
    revision: int,
    loaded_pieces: Sequence[PieceRecord],
    comparisons: Sequence[ProbeComparison],
    reference_correction: int,
) -> ProbeTrialResult:
    """只读试算主流程：修正区间 → 共用温区 → 整度读数范围与限制来源。"""
    count = len(comparisons)
    lo, hi, lo_ev, hi_ev = correction_bounds(comparisons, reference_correction)
    common = common_temperature(loaded_pieces)
    is_empty = not loaded_pieces
    is_unbounded = lo is None
    is_contradiction = lo is not None and hi is not None and lo > hi

    def result(
        status: str,
        message: str,
        r_min: ReadingBoundary | None = None,
        r_max: ReadingBoundary | None = None,
    ) -> ProbeTrialResult:
        return ProbeTrialResult(
            status=status,
            message=message,
            revision=revision,
            common_temperature=common,
            comparison_count=count,
            correction_min=lo,
            correction_max=hi,
            lower_evidence=lo_ev,
            upper_evidence=hi_ev,
            reading_min=r_min,
            reading_max=r_max,
        )

    # 状态优先级：无法定界 > 比对矛盾 > 空窑 > 无可用读数 > 正常。
    if is_unbounded:
        return result(
            TRIAL_UNBOUNDED,
            "未提供同温比对记录，无法为在用探头定界；请至少提交 1 条比对。",
        )
    if is_contradiction:
        return result(
            TRIAL_CONTRADICTION,
            f"比对记录互相矛盾：推出的修正下界 {lo} 高于上界 {hi}（0.1℃ 整数），"
            "请核对温差上下限与参比修正值。",
        )
    if is_empty:
        return result(
            TRIAL_EMPTY_KILN,
            "当前为空窑，没有实装陶件与共用温区，无法给出读数范围；"
            "修正区间仍按比对记录给出。",
        )

    assert lo is not None and hi is not None and common is not None
    temp_lo, temp_hi = common
    r_lo, r_hi = reading_limits(lo, hi, temp_lo, temp_hi)

    # 读下界由温区下限陶件 + 修正下界证据共同限制；读上界对称。
    min_piece_ids = tuple(
        sorted(p.id for p in loaded_pieces if p.temp_min == temp_lo)
    )
    max_piece_ids = tuple(
        sorted(p.id for p in loaded_pieces if p.temp_max == temp_hi)
    )
    lower = ReadingBoundary(value=r_lo, limiting_piece_ids=min_piece_ids, limiting_evidence=lo_ev)
    upper = ReadingBoundary(value=r_hi, limiting_piece_ids=max_piece_ids, limiting_evidence=hi_ev)

    if r_lo > r_hi:
        return result(
            TRIAL_NO_READING,
            f"修正区间 [{lo}, {hi}]（0.1℃ 整数）与共用温区 {temp_lo}–{temp_hi}℃ 下"
            f"推得整度读数下界 {r_lo}℃ 高于上界 {r_hi}℃，没有任何整度读数可用。",
            lower,
            upper,
        )
    return result(
        TRIAL_OK,
        f"试算成功：在用探头修正区间 {lo}–{hi}（0.1℃ 整数），"
        f"整度读数范围 {r_lo}–{r_hi}℃，对区间内任意修正值换算结果均落在共用温区内。",
        lower,
        upper,
    )
