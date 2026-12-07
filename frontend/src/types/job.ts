export type JobStatus = 'pending' | 'running' | 'done' | 'failed' | 'partial_fail'

export type OutputType = 'main_image' | 'detail_page' | 'pdd_white_background'
export type ImageModelAlias = 'pro' | 'fast' | 'base'
export type VideoModelAlias = 'veo' | 'seedance'
export type Priority = 'low' | 'normal' | 'high'
export type AspectRatio = 'auto' | '1:1' | '3:4' | '4:5' | '9:16' | '16:9' | '4:1' | '1:4'
export type ImageSize = '1K' | '2K' | '4K'
export type ReferenceMode = 'auto' | 'specified' | 'none'
export type PresentationMode = 'auto' | 'model_wear' | 'product_only'
export type ModelPreference = 'auto' | 'female' | 'male' | 'no_face'
export type ModelBodyType = 'auto' | 'standard' | 'plus_size'
export type AmazonImageRole = 'main' | 'scene' | 'feature' | 'closeup'
export type AmazonImageReferences = Partial<Record<AmazonImageRole, { image_url: string; direction: string }>>

export type Job = {
  control_state?: 'active' | 'paused' | 'cancelled'
  job_id: string
  status: JobStatus
  total_skus: number
  done_skus: number
  platforms: string[]
  created_at: string | null
}

export type ImageQuote = {
  maximum_image_calls: number
  maximum_output_audits: number
  minimum_usd: number | null
  maximum_usd: number | null
}

export type ProductPhotoRole = 'front' | 'back' | 'detail'
export type ProductPhotoSelection = ProductPhotoRole | ProductPhotoRole[]

export type SkuInput = {
  sku_id: string
  product_image_url: string
  product_name: string
  category: string
  target_platforms: string[]
  output_types: OutputType[]
  style_hint: string | null
  must_preserve?: string
  product_photos?: Partial<Record<ProductPhotoRole, string>>
  slot_product_photos?: Record<string, ProductPhotoSelection>
  skipped_image_slots?: string[]
  color_variant?: string
  quality_retries?: 0 | 1
  amazon_image_references?: AmazonImageReferences
  presentation_mode: PresentationMode
  model_preference: ModelPreference
  readonly gallery_reference_asset_id?: string | null
  readonly gallery_hide_model_face?: boolean
  model_body_type?: ModelBodyType
  market: string
  aspect_ratio: AspectRatio
  image_size: ImageSize
  reference_mode: ReferenceMode
  reference_fallback?: 'auto' | 'strict'
  source_product_id?: string | null
  research_brief_id?: string | null
  ref_product_id?: string | null
  ref_image_url?: string | null
  ref_sku_id: string | null
}

export type AssetStatus = 'pending' | 'success' | 'failed' | 'retrying'

export type Asset = {
  asset_id: string
  job_id: string
  tenant_id: string
  sku_id: string
  output_type: string
  platform: string | null
  model_used: string
  file_path: string | null
  status: AssetStatus
  review_decision?: 'revise' | 'approved' | 'discard' | null
  error_msg: string | null
  created_at: string
}

export type ReferenceProductSummary = {
  sku_code: string
  image_url: string
  description: string
  category: string
}

export type JobDetail = {
  job_id: string
  is_demo?: boolean
  status: JobStatus
  control_state?: 'active' | 'paused' | 'cancelled'
  total_skus: number
  done_skus: number
  input_data: BatchSubmitPayload | null
  reference_products: Record<string, ReferenceProductSummary>
  created_at: string | null
  started_at: string | null
  finished_at: string | null
  assets: Asset[]
  job_items: JobItem[]
  legacy_retry?: { job_id: string; status: JobStatus } | null
}

export type ReferenceCandidate = {
  product_id: string
  image_url: string
  score: number
  metadata: Record<string, unknown>
}

export type ImageRepairRequest = {
  id: string
  outputs: Record<string, string[]>
  instruction: string
  requested_at?: string
}

export type GenerationContext = {
  input_matches: boolean
  input_reason: string
  retrieval_mode: 'none' | 'specified' | 'hybrid'
  retrieval_query: string
  retrieval_routes: string[]
  reference_warning?: string | null
  reference_candidates: ReferenceCandidate[]
  selected_reference_id: string | null
  ref_image_path: string | null
  style_prompt: string | null
  presentation_mode: 'model_wear' | 'product_only'
  model_preference: ModelPreference
  model_body_type?: ModelBodyType
  product_attributes: Record<string, unknown>
  prompts: Record<string, string>
  quality_results: Array<Record<string, unknown>>
  image_attempts?: Array<Record<string, unknown>>
  repair_history?: ImageRepairRequest[]
  repair_request?: ImageRepairRequest | null
  retry_count: number
  retry_mode: 'none' | 'strict' | 'staged'
}

export type JobItem = {
  job_id: string
  sku_id: string
  status: string
  completed_assets: number
  failed_assets: number
  error_msg: string | null
  generation_context: GenerationContext | null
  updated_at: string
}

export type BatchSubmitPayload = {
  skus: SkuInput[]
  image_model: ImageModelAlias
  video_model: VideoModelAlias
  priority: Priority
  max_cost_usd?: number | null
}
