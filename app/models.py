"""请求与响应模型。温度单位为摄氏度，温区上下限均包含在温区内。"""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .domain import (
    MAX_CAPACITY,
    MAX_CORRECTION_TENTHS,
    MAX_DIFF_TENTHS,
    MAX_PIECES,
    MAX_PROBE_COMPARISONS,
    MAX_PROBE_READING,
)


class PieceCreate(BaseModel):
    """登记一件陶件。"""

    model_config = ConfigDict(extra="forbid")

    code: str | None = Field(
        default=None,
        max_length=64,
        description="工坊自编号，可省略；若填写则必须唯一",
        examples=["P-001"],
    )
    label: str | None = Field(
        default=None, max_length=128, description="名称/备注，可省略", examples=["青釉茶碗"]
    )
    slots: int = Field(
        ge=1, le=MAX_CAPACITY, description="占用格数", examples=[2]
    )
    glaze: str = Field(
        min_length=1,
        max_length=64,
        description="釉号；同一窑内同釉号共用一块占 1 格的试片",
        examples=["GLZ-A"],
    )
    temp_min: int = Field(description="烧成温区下限（含端点，°C）", examples=[1180])
    temp_max: int = Field(description="烧成温区上限（含端点，°C）", examples=[1220])

    @field_validator("code", "label", "glaze", mode="before")
    @classmethod
    def strip_text(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
            if value == "":
                return None
        return value

    @model_validator(mode="after")
    def check_fields(self) -> PieceCreate:
        if not self.glaze:
            raise ValueError("釉号不能为空")
        if self.temp_min > self.temp_max:
            raise ValueError("温区下限不能大于上限")
        return self


class PieceBatchCreate(BaseModel):
    """批量登记；单次最多 60 件，且全库累计不超过 60 件。"""

    model_config = ConfigDict(extra="forbid")

    pieces: list[PieceCreate] = Field(min_length=1, max_length=MAX_PIECES)


class LoadRequest(BaseModel):
    """确认入窑。可一次确认多件，整批成功或整批拒绝。"""

    model_config = ConfigDict(extra="forbid")

    piece_ids: list[int] = Field(
        min_length=1, max_length=MAX_PIECES, description="待确认入窑的陶件 id，不可重复"
    )

    @field_validator("piece_ids")
    @classmethod
    def check_unique(cls, ids: list[int]) -> list[int]:
        if len(set(ids)) != len(ids):
            raise ValueError("piece_ids 不能重复")
        return ids


class CapacityUpdate(BaseModel):
    """调整窑容量，范围 1..30 格。"""

    model_config = ConfigDict(extra="forbid")

    capacity: int = Field(
        ge=1, le=MAX_CAPACITY, description="总格数，最多 30"
    )


class TemperatureRange(BaseModel):
    """共用烧成温区，含端点。"""

    min: int = Field(description="共同温区下限（含）")
    max: int = Field(description="共同温区上限（含）")


class PieceOut(BaseModel):
    id: int
    code: str | None
    label: str | None
    slots: int
    glaze: str
    temp_min: int
    temp_max: int
    loaded: bool
    loaded_at: str | None
    load_order: int | None
    brings_test_tile: bool = Field(
        description="已装件中是否为该釉首件（试片随此件入窑）"
    )


class TestTileOut(BaseModel):
    glaze: str
    slots: int
    owner_piece_id: int
    owner_piece_code: str | None


class RecommendationOut(BaseModel):
    pieces: list[PieceOut] = Field(description="建议补装的未装件（按 id 升序）")
    piece_count: int = Field(description="建议补装件数")
    additional_slots: int = Field(description="补装占用格数，含新增试片")
    additional_test_tiles: list[str] = Field(description="补装会新增的试片釉号")
    resulting_temperature: TemperatureRange | None = Field(
        description="补装后全窑共用温区；无已装件且无补装时为 null"
    )
    resulting_used_slots: int
    resulting_total_pieces: int = Field(description="补装后的已装总件数")


class KilnOut(BaseModel):
    revision: int = Field(description="装窑版本号；每次成功装窑/调整容量/重置递增，查询基于同一快照")
    capacity: int
    loaded_piece_count: int
    registered_piece_count: int
    piece_slots: int = Field(description="已装件自身占格合计")
    test_tile_slots: int = Field(description="试片占格合计，每个已出现釉号 1 格")
    used_slots: int
    remaining_slots: int
    common_temperature: TemperatureRange | None = Field(
        description="当前全窑共用温区；空窑时为 null"
    )
    test_tiles: list[TestTileOut]
    loaded_pieces: list[PieceOut] = Field(description="当前已装件，按入窑顺序")
    recommendation: RecommendationOut


class LoadResult(BaseModel):
    revision: int
    loaded_pieces: list[PieceOut] = Field(description="本次确认入窑的陶件")
    new_test_tiles: list[str] = Field(description="本次新入窑的试片釉号")
    used_slots: int
    remaining_slots: int
    common_temperature: TemperatureRange | None
    message: str


class BatchPiecesOut(BaseModel):
    created: list[PieceOut]
    registered_piece_count: int


class PiecesOut(BaseModel):
    registered_piece_count: int
    pieces: list[PieceOut]


class HealthOut(BaseModel):
    status: Annotated[str, Field(examples=["ok"])]
    version: str


# ---------------------------------------------------------------- 探头试算


class ProbeComparisonIn(BaseModel):
    """一条同温比对。读数为整度（℃），温差上下限为 0.1℃ 整数（在用读数减参比读数）。"""

    model_config = ConfigDict(extra="forbid")

    active_reading: int = Field(
        ge=0,
        le=MAX_PROBE_READING,
        description="在用探头在该同温点的读数（整度，℃），仅作留痕，不参与定界",
        examples=[1203],
    )
    reference_reading: int = Field(
        ge=0,
        le=MAX_PROBE_READING,
        description="参比探头在该同温点的读数（整度，℃），仅作留痕，不参与定界",
        examples=[1200],
    )
    diff_min: int = Field(
        ge=-MAX_DIFF_TENTHS,
        le=MAX_DIFF_TENTHS,
        description="「在用读数 − 参比读数」下限（0.1℃ 整数），含端点",
        examples=[2],
    )
    diff_max: int = Field(
        ge=-MAX_DIFF_TENTHS,
        le=MAX_DIFF_TENTHS,
        description="「在用读数 − 参比读数」上限（0.1℃ 整数），含端点",
        examples=[5],
    )

    @model_validator(mode="after")
    def check_diff_order(self) -> ProbeComparisonIn:
        if self.diff_min > self.diff_max:
            raise ValueError("温差下限 diff_min 不能大于上限 diff_max")
        return self


class ProbeTrialRequest(BaseModel):
    """备用探头只读试算请求。整个请求不写库，结果取自当前装窑版本快照。"""

    model_config = ConfigDict(extra="forbid")

    active_probe: str = Field(
        min_length=1,
        max_length=64,
        description="在用（备用）探头编号",
        examples=["PROBE-SPARE-02"],
    )
    reference_probe: str = Field(
        min_length=1,
        max_length=64,
        description="参比探头编号",
        examples=["PROBE-REF-01"],
    )
    reference_correction: int = Field(
        ge=-MAX_CORRECTION_TENTHS,
        le=MAX_CORRECTION_TENTHS,
        description="参比探头的已知固定修正值（0.1℃ 整数；实际温度 = 读数 + 修正值/10）",
        examples=[3],
    )
    comparisons: list[ProbeComparisonIn] = Field(
        min_length=0,
        max_length=MAX_PROBE_COMPARISONS,
        description=f"同温比对记录，最多 {MAX_PROBE_COMPARISONS} 条；空列表表示无法定界",
    )

    @field_validator("active_probe", "reference_probe", mode="before")
    @classmethod
    def strip_probe_name(cls, value: object) -> object:
        if isinstance(value, str):
            value = value.strip()
        return value

    @model_validator(mode="after")
    def check_distinct_probes(self) -> ProbeTrialRequest:
        if self.active_probe == self.reference_probe:
            raise ValueError("在用探头与参比探头必须不同")
        return self


class BoundEvidenceOut(BaseModel):
    comparison_index: int = Field(description="推出该修正界的比对记录序号（从 1 开始）")
    bound_kind: str = Field(
        description="diff_max 表示该界由温差上限推出（修正下界）；diff_min 表示由温差下限推出（修正上界）"
    )
    diff_value: int = Field(description="所用的温差界值（0.1℃ 整数）")
    correction_bound: int = Field(description="推出的修正界（0.1℃ 整数）")


class ReadingBoundaryOut(BaseModel):
    value: int | None = Field(description="整度读数边界（℃）；无意义时为 null")
    limiting_piece_ids: list[int] = Field(
        description="限制该边界的陶件 id（决定共用温区对应端点的全部实装件，并列全列）"
    )
    limiting_evidence: list[BoundEvidenceOut] = Field(
        description="推出相应修正界的比对记录（并列全列）"
    )


class ProbeTrialOut(BaseModel):
    status: str = Field(
        description="ok / unbounded（无法定界）/ contradiction（比对矛盾）/ "
        "empty_kiln（空窑）/ no_usable_reading（有界却无可用整度读数）"
    )
    message: str
    revision: int = Field(description="试算所依据的装窑版本号（只读快照，不产生新版本）")
    active_probe: str
    reference_probe: str
    reference_correction: int = Field(description="回显参比修正值（0.1℃ 整数）")
    comparison_count: int
    common_temperature: TemperatureRange | None = Field(
        description="当前实装共用温区（含端点，℃）；空窑时为 null"
    )
    correction_min: int | None = Field(
        description="在用探头最紧修正区间下界（0.1℃ 整数）；无法定界时为 null；矛盾时可能大于上界"
    )
    correction_max: int | None = Field(
        description="在用探头最紧修正区间上界（0.1℃ 整数）；无法定界时为 null"
    )
    lower_evidence: list[BoundEvidenceOut] = Field(description="修正下界的全部来源记录")
    upper_evidence: list[BoundEvidenceOut] = Field(description="修正上界的全部来源记录")
    reading_min: ReadingBoundaryOut | None = Field(
        description="整度读数范围下界及限制来源；空窑/无法定界时为 null"
    )
    reading_max: ReadingBoundaryOut | None = Field(
        description="整度读数范围上界及限制来源；空窑/无法定界时为 null"
    )
