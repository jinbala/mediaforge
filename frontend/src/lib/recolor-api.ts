import { api, ApiError, getCsrfToken } from '@/lib/api'

export const RECOLOR_RATIOS = ['1:1', '3:4', '4:3', '2:3', '3:2', '9:16', '16:9', '4:5', '4:1', '1:4'] as const
export const RECOLOR_REASONS = ['color', 'design', 'text', 'pattern', 'texture', 'details', 'platform', 'other'] as const
const MODELS = ['base', 'fast', 'pro'] as const
const SIZES = ['1K', '2K', '4K'] as const
const STATUSES = ['queued', 'running', 'ready', 'failed'] as const
const DECISIONS = ['approved', 'revise', 'discard'] as const
const ROOT = '/v1/recolor/jobs'
const GALLERY = '/v1/gallery'
export const RECOLOR_PAGE_SIZE = 25
export const RECOLOR_PRODUCT_PAGE_SIZE = 20
export const RECOLOR_MAX_SLOTS = 12

type Item = { id: string; name: string; note: string }
export type RecolorSlot = Item & { source_asset_id: string; aspect_ratio: typeof RECOLOR_RATIOS[number] }
export type RecolorSnapshotSlot = Item & {
  source_url: string; aspect_ratio: typeof RECOLOR_RATIOS[number]
  source_asset_id?: string; source_job_id?: string; source_sku_id?: string
}
export type RecolorColor = Item & { reference_url: string; reference_type: 'photo' | 'swatch'; reference_region: string; slot_photos: Record<string, string> }
export type RecolorPlan = {
  name: string
  confirm_same_product?: true
  colors: RecolorColor[]
  slots: RecolorSlot[]
  trial_slot_id: string
  image_model: typeof MODELS[number]
  image_size: typeof SIZES[number]
  must_preserve: string
}
export type RecolorReview =
  | { decision: 'approved'; final: boolean; reasons?: never; note?: never }
  | { decision: 'revise' | 'discard'; reasons: typeof RECOLOR_REASONS[number][]; note: string; final: false }
type RecordedReview = {
  decision: typeof DECISIONS[number]; reasons: typeof RECOLOR_REASONS[number][]; note: string; final: boolean
}
export type RecolorVersion = {
  id: string
  kind: 'trial' | 'image' | 'photo'
  color_id: string
  slot_id: string
  version: number
  status: typeof STATUSES[number]
  previous_version_id: string | null
  trial_version_id: string | null
  file_url: string | null
  error: string | null
  review: RecordedReview | null
  is_final: boolean
}
type JobSummary = { id: string; name: string; created_at: string }
export type RecolorJob = {
  id: string
  created_at: string
  snapshot: Omit<RecolorPlan, 'confirm_same_product' | 'slots'> & {
    source_job_id: string | null; source_product_id?: string | null; source_job_ids?: string[]; source_sku_id?: string
    slots: RecolorSnapshotSlot[]
  }
  approved_trials: Record<string, string | null>
  versions: RecolorVersion[]
  delivery_version_ids?: string[]
}
export type RecolorTarget = { document_id: string; sku_code: string; color: string; display_title: string | null }
export type GalleryKind = 'all' | 'generated' | 'recolor' | 'uploaded'
export type GalleryItem = {
  id: string; kind: 'generated' | 'recolor' | 'uploaded'; job_id: string | null; sku_id: string; output_type: string
  platform: string | null; file_url: string; created_at: string | null; original_name?: string | null
  review_status: 'approved' | 'revise' | 'discard' | null; is_final: boolean; color_name: string | null
  folder_id: string | null; template_eligible?: boolean; manual_approved?: boolean
}
function galleryItem(value: unknown): GalleryItem {
  const row = record(value)
  return {
    id: uuid(row.id), kind: oneOf(row.kind, ['generated', 'recolor', 'uploaded']), job_id: row.job_id === null ? null : uuid(row.job_id), sku_id: text(row.sku_id),
    output_type: text(row.output_type), platform: nullableText(row.platform), file_url: photo(row.file_url),
    created_at: nullableText(row.created_at), original_name: row.original_name == null ? null : text(row.original_name), review_status: row.review_status === null ? null : oneOf(row.review_status, DECISIONS),
    is_final: bool(row.is_final), color_name: nullableText(row.color_name),
    folder_id: row.folder_id == null ? null : uuid(row.folder_id),
    template_eligible: typeof row.template_eligible === 'boolean' ? row.template_eligible : undefined,
    manual_approved: typeof row.manual_approved === 'boolean' ? row.manual_approved : false,
  }
}
type Selection = { color_ids: string[]; slot_ids: string[] }
type DeliverySelection = Selection & { expected_version_ids: string[] }
export type Idempotent = <T>(signature: string, operation: (key: string) => Promise<T>) => Promise<T>

function invalid(): never {
  throw new Error('服务返回的数据格式不符合复色接口契约，请稍后刷新重试。')
}
function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return invalid()
  return value as Record<string, unknown>
}
function text(value: unknown): string {
  return typeof value === 'string' ? value : invalid()
}
function nullableText(value: unknown): string | null {
  return value === null ? null : text(value)
}
function int(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) ? value : invalid()
}
function bool(value: unknown): boolean {
  return typeof value === 'boolean' ? value : invalid()
}
function list<T>(value: unknown, decode: (item: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(decode) : invalid()
}
function oneOf<T extends string>(value: unknown, values: readonly T[]): T {
  return values.find((item) => item === value) ?? invalid()
}
function uuid(value: unknown): string {
  const id = text(value)
  return /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i.test(id) ? id : invalid()
}
export function recolorPhotoUrl(value: string) {
  if (/^\/(?![/\\])/.test(value) && !/[\x00-\x1f\\]/.test(value)) return value
  try {
    const url = new URL(value)
    if ((url.protocol === 'https:' || url.protocol === 'http:') && !url.username && !url.password) return value
  } catch { /* not an image URL */ }
  return null
}
function photo(value: unknown): string {
  return recolorPhotoUrl(text(value)) ?? invalid()
}
function item(row: Record<string, unknown>): Item {
  const id = text(row.id)
  if (!/^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$/.test(id)) return invalid()
  return { id, name: text(row.name), note: text(row.note) }
}
function review(value: unknown): RecordedReview {
  const row = record(value)
  return { decision: oneOf(row.decision, DECISIONS), reasons: list(row.reasons, (v) => oneOf(v, RECOLOR_REASONS)), note: text(row.note), final: bool(row.final) }
}
function version(value: unknown): RecolorVersion {
  const row = record(value)
  return {
    id: uuid(row.id), kind: oneOf(row.kind, ['trial', 'image', 'photo']), color_id: text(row.color_id), slot_id: text(row.slot_id),
    version: int(row.version), status: oneOf(row.status, STATUSES), trial_version_id: row.trial_version_id === null ? null : uuid(row.trial_version_id),
    previous_version_id: row.previous_version_id === null ? null : uuid(row.previous_version_id),
    file_url: row.file_url === null ? null : photo(row.file_url), error: nullableText(row.error),
    review: row.review === null ? null : review(row.review), is_final: bool(row.is_final),
  }
}
function job(value: unknown): RecolorJob {
  const row = record(value)
  const plan = record(row.snapshot)
  const gates = record(row.approved_trials)
  const colors = list(plan.colors, (value) => {
    const color = record(value)
    const slotPhotos = record(color.slot_photos)
    return {
      ...item(color), reference_url: photo(color.reference_url),
      reference_type: oneOf(color.reference_type, ['photo', 'swatch']),
      reference_region: text(color.reference_region),
      slot_photos: Object.fromEntries(Object.entries(slotPhotos).map(([id, url]) => [id, photo(url)])),
    }
  })
  const slots = list(plan.slots, (value) => {
    const slot = record(value)
    return {
      ...item(slot), source_url: photo(slot.source_url), aspect_ratio: oneOf(slot.aspect_ratio, RECOLOR_RATIOS),
      ...(slot.source_asset_id === undefined ? {} : { source_asset_id: uuid(slot.source_asset_id) }),
      ...(slot.source_job_id === undefined ? {} : { source_job_id: uuid(slot.source_job_id) }),
      ...(slot.source_sku_id === undefined ? {} : { source_sku_id: text(slot.source_sku_id) }),
    }
  })
  return {
    id: uuid(row.id), created_at: text(row.created_at),
    snapshot: {
      name: text(plan.name), source_job_id: plan.source_job_id === undefined ? null : nullableText(plan.source_job_id), source_product_id: plan.source_product_id === undefined ? null : nullableText(plan.source_product_id), colors, slots,
      ...(plan.source_job_ids === undefined ? {} : { source_job_ids: list(plan.source_job_ids, uuid) }),
      ...(plan.source_sku_id === undefined ? {} : { source_sku_id: text(plan.source_sku_id) }),
      trial_slot_id: text(plan.trial_slot_id), image_model: oneOf(plan.image_model, MODELS),
      image_size: oneOf(plan.image_size, SIZES), must_preserve: text(plan.must_preserve),
    },
    approved_trials: Object.fromEntries(colors.map(({ id }) => [id, gates[id] === null ? null : uuid(gates[id])])),
    versions: list(row.versions, version),
    ...(row.delivery_version_ids === undefined ? {} : { delivery_version_ids: list(row.delivery_version_ids, uuid) }),
  }
}

function path(jobId: string) { return `${ROOT}/${encodeURIComponent(jobId)}` }
const versionPath = (jobId: string, versionId: string) => `${path(jobId)}/versions/${encodeURIComponent(versionId)}`
const headers = (key: string) => ({ 'Idempotency-Key': key })
const queued = (value: unknown) => list(record(value).version_ids, uuid)

async function putReview(url: string, body: RecolorReview, key: string, retried = false): Promise<unknown> {
  // The shared JSON PUT helper does not accept headers; the review route requires an idempotency key.
  const csrf = document.cookie.split('; ').find((part) => part.startsWith('mf_csrf='))?.slice('mf_csrf='.length)
  const token = csrf ? decodeURIComponent(csrf) : getCsrfToken()
  const response = await fetch(`${process.env.NEXT_PUBLIC_API_URL || '/api'}${url}`, {
    method: 'PUT', credentials: 'include', signal: AbortSignal.timeout(30000),
    headers: { ...headers(key), 'Content-Type': 'application/json', ...(token ? { 'X-CSRF-Token': token } : {}) },
    body: JSON.stringify(body),
  })
  const json: unknown = await response.json().catch(() => null)
  if (response.ok) return json
  const detail = json && typeof json === 'object' && 'detail' in json ? json.detail : null
  const error = detail && typeof detail === 'object' ? detail : null
  const code = error && 'code' in error && typeof error.code === 'string' ? error.code : null
  if (!retried && response.status === 401 && (code === 'token_expired' || code === 'missing_credentials')) {
    await api.get<unknown>('/v1/auth/me')
    return putReview(url, body, key, true)
  }
  const message = typeof detail === 'string' ? detail : error && 'msg' in error && typeof error.msg === 'string' ? error.msg : `HTTP ${response.status}`
  throw new ApiError(response.status, message, code)
}

export function newRecolorKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) => byte.toString(16).padStart(2, '0')).join('')
}

export function recolorError(error: unknown) {
  if (error instanceof ApiError) {
    if (error.status === 401) return '登录已失效，请重新登录后重试。'
    if (error.status === 403) return '权限不足，或会话校验失败。请确认当前工作区角色，必要时重新登录。'
    if (error.status === 404 && ['Not Found', 'HTTP 404'].includes(error.message)) return '接口未启用或尚未部署（404）。可保留草稿，稍后再试。'
    if (error.status === 429) return '请求过于频繁，请稍后重试。'
    if (error.status >= 500) return `服务暂不可用（${error.status}），请稍后重试。`
    return error.message.startsWith('<') ? `接口请求失败（${error.status}）` : error.message
  }
  if (error instanceof DOMException && error.name === 'TimeoutError') return '请求超时，结果可能已提交。请刷新状态或原样重试。'
  if (error instanceof TypeError) return '连接服务失败，请检查网络后重试。'
  return error instanceof Error ? error.message : '操作未完成，请重试。'
}

export const recolorApi = {
  async create(plan: RecolorPlan, key: string) {
    return uuid(record(await api.post<unknown>(ROOT, plan, { headers: headers(key), timeoutMs: 120000 })).id)
  },
  async list(offset: number, signal: AbortSignal): Promise<JobSummary[]> {
    const data = record(await api.get<unknown>(`${ROOT}?offset=${offset}&limit=${RECOLOR_PAGE_SIZE}`, { signal, cache: 'no-store' }))
    return list(data.items, (value) => {
      const row = record(value)
      return { id: uuid(row.id), name: text(row.name), created_at: text(row.created_at) }
    })
  },
  async detail(jobId: string, signal?: AbortSignal) {
    return job(await api.get<unknown>(path(jobId), { signal, cache: 'no-store' }))
  },
  async trial(jobId: string, colorId: string, key: string) {
    return queued(await api.post<unknown>(`${path(jobId)}/colors/${encodeURIComponent(colorId)}/trial`, {}, { headers: headers(key) }))
  },
  async generate(jobId: string, selection: Selection, key: string) {
    return queued(await api.post<unknown>(`${path(jobId)}/generate`, selection, { headers: headers(key) }))
  },
  async redo(jobId: string, versionId: string, instruction: string, key: string) {
    return queued(await api.post<unknown>(`${versionPath(jobId, versionId)}/redo`, { instruction }, { headers: headers(key) }))
  },
  async review(jobId: string, versionId: string, payload: RecolorReview, key: string) {
    return review(record(await putReview(`${versionPath(jobId, versionId)}/review`, payload, key)).review)
  },
  async upload(file: File) {
    return photo(record(await api.upload(file)).url)
  },
  async exportColor(jobId: string, selection: DeliverySelection, allowPartial = false) {
    const { blob } = await api.download(`${path(jobId)}/export`, { ...selection, allow_partial: allowPartial })
    if (blob.type !== 'application/zip' || !blob.size) return invalid()
    return blob
  },
  async targets(query: string, page: number, signal: AbortSignal): Promise<{ products: RecolorTarget[]; total: number }> {
    const params = new URLSearchParams({ scope: 'private', page: String(page), page_size: String(RECOLOR_PRODUCT_PAGE_SIZE), sort: 'created_desc' })
    if (query) params.set('q', query)
    const data = record(await api.get<unknown>(`/v1/products?${params}`, { signal }))
    return { total: int(data.total), products: list(data.products, (value) => {
      const row = record(value)
      return { document_id: text(row.document_id), sku_code: text(row.sku_code), color: text(row.color), display_title: nullableText(row.display_title) }
    }) }
  },
  async importColor(jobId: string, body: { color_id: string; target_product_id: string; slot_ids: string[]; expected_version_ids: string[] }, key: string) {
    const data = record(await api.post<unknown>(`${path(jobId)}/library-import`, body, { headers: headers(key) }))
    return { product_id: text(data.product_id), version_ids: list(data.version_ids, uuid), urls: list(data.urls, photo) }
  },
  async gallery(offset: number, limit: number, query: string, kind: GalleryKind, signal: AbortSignal, folder = 'all', jobId?: string) {
    const params = new URLSearchParams({ offset: String(offset), limit: String(limit), q: query, kind, folder })
    if (jobId) params.set('job_id', jobId)
    const data = record(await api.get<unknown>(`${GALLERY}?${params}`, { signal, cache: 'no-store' }))
    return { items: list(data.items, galleryItem), has_more: bool(data.has_more) }
  },
}

export async function requestRecolorDownload(
  jobId: string,
  selection: DeliverySelection,
  allowPartial: boolean,
  confirmPartial: (missing?: string) => boolean,
) {
  if (allowPartial) return confirmPartial() ? recolorApi.exportColor(jobId, selection, true) : null
  try {
    return await recolorApi.exportColor(jobId, selection)
  } catch (error) {
    if (!(error instanceof ApiError) || error.status !== 409 || error.code !== 'recolor_partial_available') throw error
    return confirmPartial(error.message) ? recolorApi.exportColor(jobId, selection, true) : null
  }
}
