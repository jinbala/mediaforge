from enum import StrEnum
from typing import Annotated, Literal, NotRequired, TypedDict
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

from mediaforge.models.amazon_image_reference import AmazonImageReference, AmazonImageRole


class OutputType(StrEnum):
    main_image = "main_image"
    detail_page = "detail_page"
    pdd_white_background = "pdd_white_background"


DETAIL_VARIANTS = ("scene", "feature", "closeup")
GALLERY_TEMPLATE_OUTPUTS = (OutputType.main_image, OutputType.detail_page)
ProductPhotoRole = Literal["front", "back", "detail"]
ProductPhotoSelection = ProductPhotoRole | Annotated[list[ProductPhotoRole], Field(min_length=1, max_length=3)]


def generation_slots(
    platforms: list[str], output_types: list[str], skipped_slots: list[str] | None = None,
) -> list[tuple[str, str]]:
    """Return the output type and storage platform key for every planned asset."""
    slots = []
    for platform in dict.fromkeys(platforms):
        if OutputType.main_image in output_types:
            slots.append((OutputType.main_image, platform))
        if OutputType.detail_page in output_types:
            slots.extend((OutputType.detail_page, f"{platform}:{variant}") for variant in DETAIL_VARIANTS)
        if platform == "pinduoduo" and OutputType.pdd_white_background in output_types:
            slots.append((OutputType.pdd_white_background, platform))
    skipped = set(skipped_slots or [])
    return [(output, platform) for output, platform in slots if f"{output}:{platform}" not in skipped]


class ImageModelAlias(StrEnum):
    pro = "pro"
    fast = "fast"
    base = "base"


class VideoModelAlias(StrEnum):
    veo = "veo"
    seedance = "seedance"


ImageAspectRatio = Literal["1:1", "3:4", "4:5", "9:16", "16:9", "4:1", "1:4"]


class SkuInput(BaseModel):
    sku_id: str = Field(min_length=1)
    product_image_url: str = Field(min_length=1)
    product_name: str = Field(min_length=1)
    category: str = Field(min_length=1)
    target_platforms: list[str]
    output_types: list[str]
    style_hint: str | None = None
    must_preserve: str = Field(default="", max_length=1000)
    product_photos: dict[ProductPhotoRole, str] = Field(default_factory=dict)
    slot_product_photos: dict[str, ProductPhotoSelection] = Field(default_factory=dict, max_length=50)
    skipped_image_slots: list[str] = Field(default_factory=list, max_length=50)
    color_variant: str = Field(default="", max_length=100)
    quality_retries: Literal[0, 1] = 1
    amazon_image_references: dict[AmazonImageRole, AmazonImageReference] = Field(default_factory=dict)
    presentation_mode: Literal["auto", "model_wear", "product_only"] = "auto"
    model_preference: Literal["auto", "female", "male", "no_face"] = "auto"
    model_body_type: Literal["auto", "standard", "plus_size"] = "auto"
    market: str = Field(default="US", min_length=2, max_length=3)
    aspect_ratio: Literal["auto"] | ImageAspectRatio = "auto"
    image_size: Literal["1K", "2K", "4K"] = "2K"
    reference_mode: Literal["auto", "specified", "none"] = "auto"
    reference_fallback: Literal["auto", "strict"] = "auto"
    source_product_id: str | None = Field(default=None, max_length=512)
    research_brief_id: UUID | None = None
    ref_product_id: str | None = Field(default=None, max_length=512)
    ref_image_url: str | None = Field(default=None, max_length=2048)
    ref_sku_id: str | None = Field(default=None, description="参考 SKU ID，指定后优先用该 SKU 的图片作为风格参考，未指定时自动 RAG 检索")
    gallery_reference_asset_id: UUID | None = None
    gallery_reference_direction: str = Field(default="", max_length=500)
    gallery_hide_model_face: bool = False

    @model_validator(mode="after")
    def _validate_reference(self):
        if self.reference_mode == "specified" and not (self.ref_product_id or self.ref_sku_id):
            raise ValueError("ref_sku_id is required when reference_mode is specified")
        slots = {f"{output}:{platform}" for output, platform in generation_slots(self.target_platforms, self.output_types)}
        skipped = set(self.skipped_image_slots)
        if skipped - slots:
            raise ValueError("跳过的图位不在当前生成计划中")
        if not slots - skipped:
            raise ValueError("每个 SKU 至少保留一个生成图位")
        if self.gallery_reference_asset_id is not None:
            planned = generation_slots(self.target_platforms, self.output_types, self.skipped_image_slots)
            if len(planned) != 1 or planned[0][0] not in GALLERY_TEMPLATE_OUTPUTS:
                raise ValueError("图库模板必须对应单个主图或详情图位")
            if self.reference_mode != "none" or self.amazon_image_references or any(
                (self.ref_product_id, self.ref_sku_id, self.ref_image_url)
            ):
                raise ValueError("图库模板不能与其他参考图同时使用")
        else:
            if self.gallery_hide_model_face:
                raise ValueError("gallery_hide_model_face requires gallery_reference_asset_id")
            if self.gallery_reference_direction:
                raise ValueError("请先选取图库模板再填写调整要求")
        for slot in self.slot_product_photos:
            if slot not in slots:
                raise ValueError(f"无效的商品图位 {slot}")
            if slot in skipped:
                continue
            roles = self.product_photo_roles(slot)
            if len(set(roles)) != len(roles):
                raise ValueError(f"{slot} 的商品照片角色重复")
            for role in roles:
                if role not in self.product_photos:
                    raise ValueError(f"{slot} 未提供 {role} 商品照片")
        if any(not image.strip() or len(image) > 1024 * 1024 for image in self.product_photos.values()):
            raise ValueError("商品补充照片地址无效")
        return self

    def product_photo_roles(self, slot: str) -> list[ProductPhotoRole]:
        selection = self.slot_product_photos.get(slot)
        if isinstance(selection, str):
            return [selection]
        return selection or []

    @field_validator("target_platforms")
    @classmethod
    def _validate_target_platforms(cls, value: list[str]) -> list[str]:
        from mediaforge.workers.platform_rules import SUPPORTED_PLATFORMS

        platforms = [platform.strip().lower() for platform in value if platform.strip()]
        if not platforms:
            raise ValueError("target_platforms cannot be empty")
        unsupported = sorted(set(platforms) - SUPPORTED_PLATFORMS)
        if unsupported:
            raise ValueError(f"Unsupported target_platforms: {', '.join(unsupported)}")
        return list(dict.fromkeys(platforms))

    @field_validator("output_types")
    @classmethod
    def _validate_output_types(cls, v: list[str]) -> list[str]:
        allowed = {m.value for m in OutputType}
        for item in v:
            if item not in allowed:
                raise ValueError(f"Invalid output_type: {item}")
        if not v:
            raise ValueError("output_types cannot be empty")
        return list(dict.fromkeys(v))


class AssetOutput(BaseModel):
    sku_id: str
    output_type: str
    file_path: str | None = None
    model_used: str
    platform: str | None = None
    status: Literal["success", "failed", "retrying"]
    error: str | None = None


class ReferenceCandidate(BaseModel):
    product_id: str
    image_url: str = ""
    score: float = 0.0
    metadata: dict = Field(default_factory=dict)


class RepairHistoryEntry(TypedDict):
    id: str
    outputs: dict[str, list[str]]
    instruction: str
    requested_at: NotRequired[str]


class GenerationContext(BaseModel):
    product_image_path: str | None = None
    input_matches: bool = False
    input_reason: str = ""
    retrieval_mode: Literal["none", "specified", "hybrid"] = "none"
    retrieval_query: str = ""
    retrieval_routes: list[str] = Field(default_factory=list)
    reference_warning: str | None = None
    reference_candidates: list[ReferenceCandidate] = Field(default_factory=list)
    selected_reference_id: str | None = None
    ref_image_path: str | None = None
    style_prompt: str | None = None
    presentation_mode: Literal["model_wear", "product_only"] = "product_only"
    model_preference: Literal["auto", "female", "male", "no_face"] = "auto"
    model_body_type: Literal["auto", "standard", "plus_size"] = "auto"
    product_attributes: dict = Field(default_factory=dict)
    prompts: dict[str, str] = Field(default_factory=dict)
    quality_results: list[dict] = Field(default_factory=list)
    image_attempts: list[dict] = Field(default_factory=list)
    repair_history: list[RepairHistoryEntry] = Field(default_factory=list)
    retry_count: int = 0
    retry_mode: Literal["none", "strict", "staged"] = "none"


class BatchSubmitPayload(BaseModel):
    skus: list[SkuInput] = Field(min_length=1, max_length=5000)
    image_model: ImageModelAlias = ImageModelAlias.pro
    video_model: VideoModelAlias = VideoModelAlias.veo
    priority: Literal["low", "normal", "high"] = "normal"
    max_cost_usd: float | None = Field(None, gt=0, le=100000, allow_inf_nan=False)

    @model_validator(mode="after")
    def _unique_sku_ids(self):
        sku_ids = [sku.sku_id for sku in self.skus]
        if len(sku_ids) != len(set(sku_ids)):
            raise ValueError("sku_id must be unique within a batch")
        return self

    @property
    def total_skus(self) -> int:
        return len(self.skus)
