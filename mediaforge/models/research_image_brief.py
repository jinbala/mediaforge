from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from mediaforge.models.amazon_image_reference import AmazonImageReference, AmazonImageRole


class ResearchImageBriefInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    brief: str = Field(default="", max_length=2000)
    target_sku: str = Field(default="", max_length=255)
    image_references: dict[AmazonImageRole, AmazonImageReference] = Field(default_factory=dict)

    @model_validator(mode="after")
    def require_content(self):
        if not (self.brief or self.image_references):
            raise ValueError("请填写图片需求或选择参考图片")
        return self


class ResearchImageBrief(ResearchImageBriefInput):
    id: UUID
    run_id: UUID
    source: str
    version: int
    source_attempt: int
    created_at: datetime
