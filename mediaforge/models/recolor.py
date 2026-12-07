from typing import Annotated, Literal
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    field_validator,
    model_validator,
)

EntryId = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")]
Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64)]
Photo = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2048)]
Instruction = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
MAX_COLORS = 12
MAX_SLOTS = 12
MAX_IMAGES = 100


class RecolorInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RecolorColor(RecolorInput):
    id: EntryId
    name: Name
    reference_url: Photo
    reference_type: Literal["photo", "swatch"] = "photo"
    reference_region: Instruction = ""
    note: Instruction = ""
    slot_photos: dict[EntryId, Photo] = Field(default_factory=dict, max_length=MAX_SLOTS)


class RecolorSlot(RecolorInput):
    id: EntryId
    name: Name
    source_asset_id: UUID
    aspect_ratio: Literal[
        "1:1", "3:4", "4:3", "2:3", "3:2", "9:16", "16:9", "4:5", "4:1", "1:4"
    ] = "1:1"
    note: Instruction = ""


class RecolorCreate(RecolorInput):
    name: Name
    source_job_id: UUID | None = None
    confirm_same_product: StrictBool = False
    colors: list[RecolorColor] = Field(min_length=1, max_length=MAX_COLORS)
    slots: list[RecolorSlot] = Field(min_length=1, max_length=MAX_SLOTS)
    trial_slot_id: EntryId
    image_model: Literal["base", "fast", "pro"] = "pro"
    image_size: Literal["1K", "2K", "4K"] = "2K"
    must_preserve: Instruction = ""

    @model_validator(mode="after")
    def validate_plan(self):
        colors = {color.id for color in self.colors}
        slots = {slot.id for slot in self.slots}
        if len(colors) != len(self.colors) or len(slots) != len(self.slots):
            raise ValueError("颜色和图位标识不得重复")
        if self.trial_slot_id not in slots:
            raise ValueError("试色图位必须属于本次计划")
        if any(set(color.slot_photos) - slots for color in self.colors):
            raise ValueError("目标色实拍必须对应本次计划中的图位")
        if any(
            self.trial_slot_id in color.slot_photos and len(color.slot_photos) < len(slots)
            for color in self.colors
        ):
            raise ValueError("仍缺图的目标色不能在实拍图位上试色")
        if len({color.name.strip().casefold() for color in self.colors}) != len(self.colors):
            raise ValueError("目标色名称不得重复")
        if any(
            color.reference_type == "swatch" and not color.reference_region.strip()
            for color in self.colors
        ):
            raise ValueError("色卡参考必须说明使用哪一块色样")
        if len(colors) * len(slots) > MAX_IMAGES:
            raise ValueError(f"每个任务最多 {MAX_IMAGES} 个颜色 × 图位组合")
        return self


class RecolorSelection(RecolorInput):
    color_ids: list[EntryId] = Field(default_factory=list, max_length=MAX_COLORS)
    slot_ids: list[EntryId] = Field(default_factory=list, max_length=MAX_SLOTS)

    @model_validator(mode="after")
    def unique_ids(self):
        if len(set(self.color_ids)) != len(self.color_ids) or len(set(self.slot_ids)) != len(
            self.slot_ids
        ):
            raise ValueError("颜色和图位选择不得重复")
        return self


class RecolorRedo(RecolorInput):
    instruction: Instruction = ""


class RecolorReview(RecolorInput):
    decision: Literal["approved", "revise", "discard"]
    reasons: list[
        Literal["color", "design", "text", "pattern", "texture", "details", "platform", "other"]
    ] = Field(
        default_factory=list,
        max_length=8,
    )
    note: Instruction = ""
    final: bool = False

    @model_validator(mode="after")
    def valid_decision(self):
        if self.decision == "approved" and self.reasons:
            raise ValueError("存在缺陷的图片不能批准")
        if self.decision != "approved" and (self.final or not (self.reasons or self.note)):
            raise ValueError("退回需要原因，且不能设为定稿")
        return self


class RecolorDelivery(RecolorInput):
    expected_version_ids: list[UUID] | None = Field(
        default=None, max_length=MAX_IMAGES, description="所选图位的定稿版本集合，含空集合"
    )

    @field_validator("expected_version_ids")
    @classmethod
    def normalize_version_ids(cls, value: list[UUID] | None) -> list[UUID] | None:
        if value is None:
            return None
        if len(set(value)) != len(value):
            raise ValueError("定稿版本标识不得重复")
        return sorted(value)


class RecolorExport(RecolorSelection, RecolorDelivery):
    allow_partial: bool = False


class RecolorLibraryImport(RecolorDelivery):
    color_id: EntryId
    target_product_id: Annotated[str, StringConstraints(min_length=1, max_length=160)]
    slot_ids: list[EntryId] = Field(min_length=1, max_length=MAX_SLOTS)
