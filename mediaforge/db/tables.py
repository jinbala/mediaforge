import uuid
from datetime import datetime, timezone
from enum import StrEnum

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Enum,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import declarative_base, relationship


class JobStatus(StrEnum):
    pending = "pending"
    running = "running"
    done = "done"
    failed = "failed"
    partial_fail = "partial_fail"


class AssetStatus(StrEnum):
    pending = "pending"
    success = "success"
    failed = "failed"
    retrying = "retrying"


Base = declarative_base()


def now_utc() -> datetime:
    return datetime.now(timezone.utc)


class TenantTable(Base):
    __tablename__ = "tenants"

    tenant_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    api_key_hash = Column(String(255), nullable=False)
    plan = Column(String(20), nullable=False, default="starter")
    quotas = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), default=now_utc)


class TenantImageProviderTable(Base):
    __tablename__ = "tenant_image_providers"

    provider_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(
        UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    name = Column(String(80), nullable=False)
    is_active = Column(Boolean, nullable=False, default=False, server_default=text("false"))
    base_url = Column(Text, nullable=False)
    api_format = Column(String(20), nullable=False)
    model_alias = Column(String(20), nullable=False)
    model_id = Column(String(200), nullable=False)
    encrypted_api_key = Column(Text, nullable=False)
    effective_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("idx_tenant_image_providers_tenant", "tenant_id"),
        Index(
            "uq_tenant_image_providers_active",
            "tenant_id",
            unique=True,
            postgresql_where=text("is_active"),
            sqlite_where=text("is_active"),
        ),
    )


class UserTable(Base):
    __tablename__ = "users"

    user_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id"), nullable=False)
    email = Column(String(320), unique=True, nullable=False)
    password_hash = Column(String(128), nullable=False)
    display_name = Column(String(100), nullable=True)
    email_verified_at = Column(DateTime(timezone=True), nullable=True)
    status = Column(String(20), nullable=False, default="active")
    role = Column(String(20), nullable=False, default="admin", server_default="admin")
    failed_login_attempts = Column(Integer, nullable=False, default=0)
    locked_until = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc)
    updated_at = Column(DateTime(timezone=True), default=now_utc, onupdate=now_utc)

    __table_args__ = (
        Index("idx_users_email", "email"),
        Index("idx_users_tenant", "tenant_id"),
    )


class RefreshTokenTable(Base):
    __tablename__ = "refresh_tokens"

    token_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id = Column(UUID(as_uuid=True), ForeignKey("users.user_id"), nullable=False)
    jti = Column(String(64), nullable=False)
    token_hash = Column(String(64), unique=True, nullable=False)
    user_agent = Column(String(256), nullable=True)
    ip_address = Column(String(45), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=False)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc)

    __table_args__ = (
        Index("idx_refresh_tokens_user", "user_id"),
        Index("idx_refresh_tokens_jti", "jti"),
    )


class ApiKeyTable(Base):
    __tablename__ = "api_keys"

    key_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id"), nullable=False)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.user_id"), nullable=True)
    name = Column(String(100), nullable=False)
    key_prefix = Column(String(12), nullable=False)
    key_hash = Column(String(64), unique=True, nullable=False)
    last_used_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    revoked_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc)

    __table_args__ = (
        Index("idx_api_keys_prefix", "key_prefix"),
        Index("idx_api_keys_tenant", "tenant_id"),
    )


class JobTable(Base):
    __tablename__ = "jobs"

    job_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id"), nullable=False)
    created_by = Column(UUID(as_uuid=True), ForeignKey("users.user_id"), nullable=True)
    source = Column(String(20), nullable=False, default="batch")
    idempotency_key = Column(String(128), nullable=True)
    status = Column(Enum(JobStatus), nullable=False, default=JobStatus.pending)
    control_state = Column(String(16), nullable=False, server_default="active")
    total_skus = Column(Integer, nullable=False)
    done_skus = Column(Integer, nullable=False, default=0)
    input_data = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), default=now_utc)
    started_at = Column(DateTime(timezone=True), nullable=True)
    finished_at = Column(DateTime(timezone=True), nullable=True)

    assets = relationship("AssetTable", back_populates="job", cascade="all, delete-orphan")
    items = relationship("JobItemTable", back_populates="job", cascade="all, delete-orphan")

    __table_args__ = (
        Index("idx_jobs_tenant", "tenant_id", "created_at"),
        Index(
            "uq_jobs_tenant_idempotency",
            "tenant_id",
            "idempotency_key",
            unique=True,
            postgresql_where=idempotency_key.isnot(None),
        ),
    )


class JobItemTable(Base):
    __tablename__ = "job_items"

    job_id = Column(UUID(as_uuid=True), ForeignKey("jobs.job_id"), primary_key=True)
    sku_id = Column(String(255), primary_key=True)
    status = Column(String(20), nullable=False, default="pending")
    completed_assets = Column(Integer, nullable=False, default=0)
    failed_assets = Column(Integer, nullable=False, default=0)
    error_msg = Column(Text, nullable=True)
    generation_context = Column(JSON, nullable=False, default=dict)
    updated_at = Column(DateTime(timezone=True), default=now_utc, onupdate=now_utc)

    job = relationship("JobTable", back_populates="items")

    __table_args__ = (Index("idx_job_items_status", "job_id", "status"),)


class AssetTable(Base):
    __tablename__ = "assets"

    asset_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    job_id = Column(UUID(as_uuid=True), ForeignKey("jobs.job_id"), nullable=False)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id"), nullable=False)
    sku_id = Column(String(255), nullable=False)
    output_type = Column(String(30), nullable=False)
    platform = Column(String(50), nullable=True)
    model_used = Column(String(100), nullable=False)
    file_path = Column(Text, nullable=True)
    status = Column(Enum(AssetStatus), nullable=False, default=AssetStatus.pending)
    error_msg = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc)

    job = relationship("JobTable", back_populates="assets")

    __table_args__ = (
        Index("idx_assets_job", "job_id"),
        Index("idx_assets_tenant", "tenant_id", "created_at"),
    )


class AssetReviewTable(Base):
    __tablename__ = "asset_reviews"

    asset_id = Column(UUID(as_uuid=True), ForeignKey("assets.asset_id", ondelete="CASCADE"), primary_key=True)
    decision = Column(String(20), nullable=False)
    reasons = Column(JSON, nullable=False, default=list)
    note = Column(Text, nullable=False, default="")
    final = Column(Boolean, nullable=False, default=False)
    reviewer_id = Column(UUID(as_uuid=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)


class ProductTable(Base):
    __tablename__ = "products"

    document_id = Column(String(160), primary_key=True)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id"), nullable=True)
    sku_code = Column(String(64), nullable=False)
    display_title = Column(String(160), nullable=True)
    product_note = Column(String(500), nullable=True)
    visibility = Column(String(16), nullable=False)
    source_type = Column(String(32), nullable=False)
    category = Column(String(64), nullable=False, default="")
    style = Column(String(64), nullable=False, default="")
    color = Column(String(64), nullable=False, default="")
    material = Column(String(64), nullable=False, default="")
    season = Column(String(64), nullable=False, default="")
    description = Column(Text, nullable=False, default="")
    sales_count = Column(Integer, nullable=False, default=0)
    price = Column(Numeric(12, 2), nullable=True)
    image_url = Column(Text, nullable=False, default="")
    gallery_image_urls = Column(JSON, nullable=False, default=list, server_default="[]")
    gallery_image_sources = Column(JSON, nullable=False, default=list, server_default="[]")
    search_text = Column(Text, nullable=False, default="")
    index_status = Column(String(20), nullable=False, default="pending")
    index_error = Column(Text, nullable=True)
    indexed_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc)
    updated_at = Column(DateTime(timezone=True), default=now_utc, onupdate=now_utc)

    __table_args__ = (
        Index("idx_products_tenant", "tenant_id"),
        Index("idx_products_sku", "sku_code"),
        Index("idx_products_scope", "visibility", "tenant_id"),
        Index("idx_products_index_status", "index_status"),
    )


class HiddenPublicProductTable(Base):
    __tablename__ = "hidden_public_products"

    tenant_id = Column(
        UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), primary_key=True
    )
    document_id = Column(
        String(160), ForeignKey("products.document_id", ondelete="CASCADE"), primary_key=True
    )


class MemoryTable(Base):
    __tablename__ = "memories"

    memory_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), nullable=False)
    key = Column(String(255), nullable=False)
    value = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), default=now_utc)

    __table_args__ = (
        Index("idx_memories_tenant_key", "tenant_id", "key"),
    )


class AgentSessionTable(Base):
    __tablename__ = "agent_sessions"

    user_id = Column(UUID(as_uuid=True), ForeignKey("users.user_id"), primary_key=True)
    session_id = Column(String(64), primary_key=True)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id"), nullable=False)
    title = Column(String(100), nullable=False, default="新对话")
    context_ = Column("context", JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), default=now_utc)
    updated_at = Column(DateTime(timezone=True), default=now_utc, onupdate=now_utc)

    __table_args__ = (
        Index("idx_agent_sessions_tenant_user", "tenant_id", "user_id", "updated_at"),
    )


class AuditLogTable(Base):
    __tablename__ = "audit_logs"

    log_id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id"), nullable=True)
    user_id = Column(UUID(as_uuid=True), nullable=True)
    action = Column(String(64), nullable=False)   # e.g. "login", "logout", "api_key_create"
    success = Column(Integer, nullable=False, default=1)
    ip_address = Column(String(45), nullable=True)
    user_agent = Column(String(256), nullable=True)
    metadata_ = Column("metadata", JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), default=now_utc)

    __table_args__ = (
        Index("idx_audit_tenant_ts", "tenant_id", "created_at"),
        Index("idx_audit_user_ts", "user_id", "created_at"),
    )


class AmazonResearchRunTable(Base):
    __tablename__ = "amazon_research_runs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False)
    user_id = Column(UUID(as_uuid=True), nullable=False)
    mode = Column(String(20), nullable=False)
    source = Column(Text, nullable=False)
    canonical_source = Column(Text, nullable=False)
    active_key = Column(String(64), nullable=True)
    submission_id = Column(UUID(as_uuid=True), nullable=True)
    title = Column(Text, nullable=True)
    status = Column(String(20), nullable=False)
    stage = Column(String(20), nullable=False)
    attempt = Column(Integer, nullable=False, default=1)
    lease_token = Column(UUID(as_uuid=True), nullable=True)
    lease_until = Column(DateTime(timezone=True), nullable=False)
    error = Column(Text, nullable=True)
    inputs = Column(JSON, nullable=False)
    snapshot = Column(JSON, nullable=False)
    report = Column(JSON, nullable=True)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)
    completed_at = Column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        Index("ix_amazon_run_owner_time", "tenant_id", "user_id", "created_at"),
        Index("uq_amazon_run_active", "tenant_id", "user_id", "active_key", unique=True),
        Index("uq_amazon_run_submission", "tenant_id", "user_id", "submission_id", unique=True),
    )


class ResearchImageBriefTable(Base):
    __tablename__ = "research_image_briefs"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    run_id = Column(UUID(as_uuid=True), ForeignKey("amazon_research_runs.id", ondelete="CASCADE"), nullable=False)
    version = Column(Integer, nullable=False)
    source_attempt = Column(Integer, nullable=False)
    source = Column(Text, nullable=False)
    target_sku = Column(String(255), nullable=False)
    brief = Column(Text, nullable=False)
    image_references = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)

    __table_args__ = (Index("uq_research_image_brief_version", "run_id", "version", unique=True),)


class ResearchWorkspaceEntryTable(Base):
    __tablename__ = "research_workspace_entries"

    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), primary_key=True)
    user_id = Column(UUID(as_uuid=True), primary_key=True)
    kind = Column(String(20), primary_key=True)
    key = Column(String(180), primary_key=True)
    data = Column(JSON, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)

    __table_args__ = (Index("ix_research_workspace_recent", "tenant_id", "user_id", "kind", "updated_at"),)


class ProductImportBatchTable(Base):
    __tablename__ = "product_import_batches"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)

    __table_args__ = (Index("ix_product_import_tenant_created", "tenant_id", "created_at"),)


class ProductImportRowTable(Base):
    __tablename__ = "product_import_rows"

    batch_id = Column(UUID(as_uuid=True), ForeignKey("product_import_batches.id", ondelete="CASCADE"), primary_key=True)
    sku = Column(String(255), primary_key=True)
    row_number = Column(Integer, nullable=False)
    inputs = Column(JSON, nullable=False)
    stored_images = Column(JSON, nullable=False)
    status = Column(String(24), nullable=False)
    issue = Column(Text, nullable=True)
    lease_token = Column(UUID(as_uuid=True), nullable=True)
    lease_until = Column(DateTime(timezone=True), nullable=True)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)

    __table_args__ = (Index("ix_product_import_row_status", "status", "lease_until"),)


class AmazonMonitorTable(Base):
    __tablename__ = "amazon_monitors"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    tenant_id = Column(
        UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False,
    )
    user_id = Column(
        UUID(as_uuid=True), ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False,
    )
    asin = Column(String(10), nullable=False)
    keyword = Column(String(100), nullable=False)
    keyword_key = Column(String(300), nullable=False)
    thresholds = Column(JSON, nullable=False, default=dict, server_default="{}")
    enabled = Column(Boolean, nullable=False)
    next_at = Column(DateTime(timezone=True), nullable=False)
    lease_token = Column(UUID(as_uuid=True))
    lease_until = Column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "user_id", "asin", "keyword_key", name="uq_amazon_monitor_target",
        ),
        Index("ix_amazon_monitor_due", "enabled", "next_at"),
    )


class AmazonMonitorSampleTable(Base):
    __tablename__ = "amazon_monitor_samples"

    monitor_id = Column(
        UUID(as_uuid=True), ForeignKey("amazon_monitors.id", ondelete="CASCADE"), primary_key=True,
    )
    scheduled_at = Column(DateTime(timezone=True), primary_key=True)
    observation = Column(JSON, nullable=False)


class RecolorJobTable(Base):
    __tablename__ = "recolor_jobs"

    id = Column(UUID(as_uuid=True), primary_key=True)
    tenant_id = Column(
        UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False,
    )
    created_by = Column(UUID(as_uuid=True), nullable=False)
    submission_key = Column(String(128), nullable=False)
    request_hash = Column(String(64), nullable=False)
    snapshot = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)

    __table_args__ = (
        UniqueConstraint("tenant_id", "submission_key", name="uq_recolor_submission"),
        Index("ix_recolor_workspace_created", "tenant_id", "created_at"),
    )


class RecolorVersionTable(Base):
    __tablename__ = "recolor_versions"

    id = Column(UUID(as_uuid=True), primary_key=True)
    job_id = Column(
        UUID(as_uuid=True), ForeignKey("recolor_jobs.id", ondelete="CASCADE"), nullable=False
    )
    kind = Column(String(12), nullable=False)
    color_id = Column(String(48), nullable=False)
    slot_id = Column(String(48), nullable=False)
    version = Column(Integer, nullable=False)
    trial_version_id = Column(UUID(as_uuid=True), nullable=True)
    previous_version_id = Column(UUID(as_uuid=True), nullable=True)
    requested_by = Column(UUID(as_uuid=True), nullable=False)
    instruction = Column(Text, nullable=False, default="")
    status = Column(String(12), nullable=False)
    model_used = Column(String(255), nullable=True)
    file_key = Column(Text, nullable=True)
    error = Column(Text, nullable=True)
    lease_until = Column(DateTime(timezone=True), nullable=True)
    review = Column(JSON, nullable=True)
    is_final = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)
    updated_at = Column(DateTime(timezone=True), nullable=False, default=now_utc)

    __table_args__ = (
        UniqueConstraint(
            "job_id", "kind", "color_id", "slot_id", "version", name="uq_recolor_version"
        ),
        Index("ix_recolor_version_queue", "status", "created_at"),
    )


class RecolorOperationTable(Base):
    __tablename__ = "recolor_operations"

    job_id = Column(
        UUID(as_uuid=True), ForeignKey("recolor_jobs.id", ondelete="CASCADE"), primary_key=True
    )
    key = Column(String(128), primary_key=True)
    request_hash = Column(String(64), nullable=False)
    result = Column(JSON, nullable=False)


class StyleUnifyJobTable(Base):
    __tablename__ = "style_unify_jobs"

    id = Column(UUID(as_uuid=True), primary_key=True)
    tenant_id = Column(
        UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    created_by = Column(UUID(as_uuid=True), nullable=False)
    idempotency_key = Column(String(36), nullable=False)
    request_digest = Column(String(64), nullable=False)
    snapshot = Column(JSON, nullable=False)
    state = Column(JSON, nullable=False)
    active = Column(Boolean, nullable=False)
    gallery_folder_id = Column(
        UUID(as_uuid=True), ForeignKey("gallery_folders.id", ondelete="SET NULL", name="fk_style_unify_gallery_folder"),
        nullable=True,
    )
    created_at = Column(DateTime(timezone=True), nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_style_unify_submission"),
        Index("ix_style_unify_workspace_created", "tenant_id", "created_at"),
        Index("ix_style_unify_workspace_folder", "tenant_id", "gallery_folder_id", "created_at"),
        Index("ix_style_unify_active", "active", "created_at", postgresql_where=text("active")),
    )


class GalleryUploadTable(Base):
    __tablename__ = "gallery_uploads"

    id = Column(UUID(as_uuid=True), primary_key=True)
    tenant_id = Column(
        UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    object_key = Column(Text, nullable=False, unique=True)
    original_name = Column(String(255), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = (Index("ix_gallery_upload_tenant_created", "tenant_id", "created_at"),)


class GalleryFolderTable(Base):
    __tablename__ = "gallery_folders"

    id = Column(UUID(as_uuid=True), primary_key=True)
    tenant_id = Column(
        UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), nullable=False
    )
    name = Column(String(80), nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)

    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_gallery_folder_name"),
        UniqueConstraint("tenant_id", "id", name="uq_gallery_folder_workspace_id"),
    )


class GalleryFolderItemTable(Base):
    __tablename__ = "gallery_folder_items"

    tenant_id = Column(UUID(as_uuid=True), primary_key=True)
    kind = Column(String(12), primary_key=True)
    image_id = Column(UUID(as_uuid=True), primary_key=True)
    folder_id = Column(UUID(as_uuid=True), nullable=False)

    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "folder_id"], ["gallery_folders.tenant_id", "gallery_folders.id"],
            ondelete="CASCADE", name="fk_gallery_item_workspace_folder",
        ),
        Index("ix_gallery_folder_items", "tenant_id", "folder_id"),
    )


class GalleryTemplateBatchTable(Base):
    __tablename__ = "gallery_template_batches"

    tenant_id = Column(
        UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), primary_key=True
    )
    created_by = Column(UUID(as_uuid=True), primary_key=True)
    idempotency_key = Column(UUID(as_uuid=True), primary_key=True)
    request_digest = Column(String(64), nullable=False)
    result = Column(JSON, nullable=False)
    created_at = Column(DateTime(timezone=True), nullable=False)


class GalleryTrashItemTable(Base):
    __tablename__ = "gallery_trash_items"

    tenant_id = Column(
        UUID(as_uuid=True), ForeignKey("tenants.tenant_id", ondelete="CASCADE"), primary_key=True
    )
    kind = Column(String(12), primary_key=True)
    image_id = Column(UUID(as_uuid=True), primary_key=True)
    deleted_at = Column(DateTime(timezone=True), nullable=False)
