import { api, ApiError } from '@/lib/api'
import {
  STYLE_JOB_MOVE_LIMIT, styleStatuses, type ApproveStyleTrial, type CreateStyleJob, type RetryStyleItem, type SourceImage,
  type StyleAttempt, type StyleItem, type StyleJob, type StyleTrialReview,
} from '@/lib/style-unify'

const JOBS = '/v1/style-unify/jobs'
const jobPath = (id: string) => `${JOBS}/${encodeURIComponent(id)}`
export const STYLE_GALLERY_PAGE_SIZE = 24
export const STYLE_HISTORY_PAGE_SIZE = 25
const UUID = /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i

function invalid(): never {
  throw new Error('服务返回的数据格式不符合风格统一接口约定，请刷新后重试。')
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return invalid()
  return value as Record<string, unknown>
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : invalid()
}

function uuid(value: unknown): string {
  return typeof value === 'string' && UUID.test(value) ? value : invalid()
}

function boolean(value: unknown): boolean {
  return typeof value === 'boolean' ? value : invalid()
}

function readAttemptNumber(value: unknown): number {
  return typeof value === 'number' && Number.isSafeInteger(value) && value >= 0 ? value : invalid()
}

function list<T>(value: unknown, read: (value: unknown) => T): T[] {
  return Array.isArray(value) ? value.map(read) : invalid()
}

function imageUrl(value: unknown): string {
  const url = text(value)
  if (!url || url.trim() !== url || url.includes('\\') || Array.from(url).some((char) => char.charCodeAt(0) < 32)) return invalid()
  if (url.startsWith('/') && !url.startsWith('//')) return url
  if (!/^https?:\/\//i.test(url)) return invalid()
  try {
    const parsed = new URL(url)
    if (parsed.hostname && !parsed.username && !parsed.password) return url
  } catch { return invalid() }
  return invalid()
}

function readSource(row: Record<string, unknown>): SourceImage {
  const kind = row.kind === 'uploaded' ? 'uploaded' : 'generated'
  const job_id = kind === 'uploaded' ? (row.job_id === null ? null : invalid()) : text(row.job_id)
  return {
    id: text(row.id), kind, job_id, sku_id: text(row.sku_id), file_url: imageUrl(row.file_url),
    output_type: text(row.output_type), platform: row.platform == null ? null : text(row.platform),
    ...(row.original_name == null ? {} : { original_name: text(row.original_name) }),
    created_at: row.created_at == null ? null : text(row.created_at),
  }
}

function readAttempt(row: Record<string, unknown>, attempt = readAttemptNumber(row.attempt)): StyleAttempt {
  return {
    attempt,
    status: styleStatuses.find((status) => status === row.status) ?? invalid(),
    instruction: row.instruction == null ? undefined : text(row.instruction),
    result_url: row.result_url == null ? undefined : imageUrl(row.result_url),
  }
}

function readItem(value: unknown): StyleItem {
  const row = record(value)
  const checks = row.checks == null ? undefined : record(row.checks)
  return {
    ...readAttempt(row, row.attempt === undefined ? 0 : readAttemptNumber(row.attempt)),
    asset_id: text(row.asset_id), source_url: imageUrl(row.source_url),
    history: row.history == null ? undefined : list(row.history, (entry) => readAttempt(record(entry))),
    error: row.error == null ? undefined : text(row.error),
    checks: checks && {
      details_match: checks.details_match === null ? null : boolean(checks.details_match),
      original_scene_preserved: checks.original_scene_preserved === null ? null : boolean(checks.original_scene_preserved),
      issues: list(checks.issues, text),
    },
  }
}

function readTrialReview(value: unknown): StyleTrialReview {
  const row = record(value)
  return {
    attempt: readAttemptNumber(row.attempt), note: text(row.note),
    reviewed_at: text(row.reviewed_at), reviewer_id: row.reviewer_id === null ? null : text(row.reviewer_id),
  }
}

function readJob(value: unknown): StyleJob {
  const row = record(value)
  const items = list(row.items, readItem)
  const trialId = text(row.trial_asset_id)
  if (!items.some(({ asset_id }) => asset_id === trialId) || new Set(items.map(({ asset_id }) => asset_id)).size !== items.length) {
    return invalid()
  }
  return {
    id: text(row.id), created_at: text(row.created_at), sku_id: text(row.sku_id), reference_url: imageUrl(row.reference_url),
    folder_id: row.folder_id === undefined || row.folder_id === null ? row.folder_id : uuid(row.folder_id),
    requirements: text(row.requirements), trial_asset_id: trialId, trial_approved: boolean(row.trial_approved), items,
    trial_review: row.trial_review == null ? undefined : readTrialReview(row.trial_review),
  }
}

export function newStyleIdempotencyKey() {
  if (typeof crypto.randomUUID === 'function') return crypto.randomUUID()
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
}

export function styleError(cause: unknown) {
  if (cause instanceof ApiError) {
    if (cause.status === 401) return '登录已失效，请重新登录后重试。'
    if (cause.status === 403) return '当前账号无权执行此操作，或会话校验失败。'
    if (cause.status >= 500) return `服务暂不可用（${cause.status}），请稍后重试。`
    return cause.message.startsWith('<') ? `接口请求失败（${cause.status}）` : cause.message
  }
  if (cause instanceof DOMException && cause.name === 'TimeoutError') return '请求超时；操作可能已提交，请刷新状态或原样重试。'
  if (cause instanceof TypeError) return '网络请求失败，请检查连接后重试。'
  return cause instanceof Error ? cause.message : '操作未完成，请重试。'
}

export const styleUnifyApi = {
  async gallery(query: string, offset: number, signal: AbortSignal, folder = 'all') {
    const params = new URLSearchParams({ kind: 'all', q: query, offset: String(offset), limit: String(STYLE_GALLERY_PAGE_SIZE), folder })
    const data = record(await api.get<unknown>(`/v1/gallery?${params}`, { signal, cache: 'no-store' }))
    const items = list(data.items, record).filter((row) => row.deleted_at == null
      && (row.kind === 'uploaded' || (row.kind === 'generated' && row.output_type !== 'video')))
    return { items: items.map(readSource), hasMore: boolean(data.has_more) }
  },
  async upload(file: File) {
    return imageUrl((await api.upload(file)).url)
  },
  async create(payload: CreateStyleJob, key: string) {
    return readJob(await api.post<unknown>(JOBS, payload, { headers: { 'Idempotency-Key': key } }))
  },
  async list(signal: AbortSignal, folder = 'all', offset = 0) {
    const params = new URLSearchParams({ folder, offset: String(offset), limit: String(STYLE_HISTORY_PAGE_SIZE) })
    const data = record(await api.get<unknown>(`${JOBS}?${params}`, { signal, cache: 'no-store' }))
    const items = list(data.items, readJob)
    return { items, hasMore: data.has_more === undefined ? items.length === STYLE_HISTORY_PAGE_SIZE : boolean(data.has_more) }
  },
  async move(folderId: string | null, jobIds: string[]) {
    if (!jobIds.length || jobIds.length > STYLE_JOB_MOVE_LIMIT) throw new Error(`请选择 1 至 ${STYLE_JOB_MOVE_LIMIT} 个任务。`)
    const { moved } = record(await api.put<unknown>(`${JOBS}/folders`, { folder_id: folderId, job_ids: jobIds }))
    if (typeof moved !== 'number' || !Number.isInteger(moved) || moved < 0 || moved > jobIds.length) return invalid()
    return moved
  },
  async detail(id: string, signal: AbortSignal) {
    return readJob(await api.get<unknown>(jobPath(id), { signal }))
  },
  async approve(id: string, payload: ApproveStyleTrial) {
    return readJob(await api.post<unknown>(`${jobPath(id)}/approve-trial`, payload))
  },
  async run(id: string) {
    return readJob(await api.post<unknown>(`${jobPath(id)}/run`, undefined))
  },
  async retry(id: string, assetId: string, payload: RetryStyleItem) {
    return readJob(await api.post<unknown>(`${jobPath(id)}/items/${encodeURIComponent(assetId)}/retry`, payload))
  },
}
