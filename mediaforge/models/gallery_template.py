from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class TemplateBatchProduct(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    image_url: str = Field(min_length=1, max_length=2048)
    sku_id: str = Field(min_length=1, max_length=255)
    product_name: str = Field(min_length=1, max_length=255)
    category: str = Field(default="服装", min_length=1, max_length=100)
    model_preference: Literal["auto", "female", "male"] | None = None
    hide_model_face: bool = False

    @field_validator("model_preference")
    @classmethod
    def reject_null_model_preference(cls, value: str | None) -> str:
        if value is None:
            raise ValueError("模特偏好不能为 null")
        return value

    @field_validator("image_url", "sku_id", "product_name", "category")
    @classmethod
    def normalize_text(cls, value: str) -> str:
        value = value.strip()
        if not value or "\x00" in value:
            raise ValueError("商品信息不能为空或含有空字符")
        return value
