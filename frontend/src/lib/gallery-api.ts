import { api, ApiError } from '@/lib/api'
import { recolorApi, type GalleryItem } from '@/lib/recolor-api'

const ROOT = '/v1/gallery'
const FOLDERS = `${ROOT}/folders`
const TRASH = `${ROOT}/trash`
const TEMPLATE_BATCHES = `${ROOT}/template-batches`
const UUID = /^[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}$/i
export const GALLERY_TRASH_FOLDER = 'trash'
export const GALLERY_MOVE_LIMIT = 100
export const TEMPLATE_BATCH_LIMIT = 12
export const TEMPLATE_DIRECTION_LIMIT = 500
export const TEMPLATE_PRODUCT_LIMITS = { sku_id: 255, product_name: 255, category: 100 } as const

export type GalleryFolder = { id: string; name: string; created_at: string }
export type GalleryItemRef = Pick<GalleryItem, 'id' | 'kind'>
export type TemplateBatchResult = { asset_id: string; job_id: string | null; error: string | null }
export type TemplateModelPreference = 'auto' | 'female' | 'male'
export type TemplateBatchProduct = {
  image_url: string
  sku_id: string
  product_name: string
  category: string
  model_preference: TemplateModelPreference
  hide_model_face: boolean
}
export type TemplateBatchRequest = { assetIds: string[]; direction: string; product: TemplateBatchProduct; key: string }

export function galleryItemKey(item: GalleryItemRef) {
  return `${item.kind}:${item.id}`
}

export function isGalleryTemplate(item: GalleryItem) {
  if (item.kind !== 'generated') return false
  if (item.template_eligible !== undefined) return item.template_eligible
  const isGrouped = /(?:^|[:_-])(?:detail_set|group(?:ed|s)?)(?:$|[:_-])/i
  return !isGrouped.test(item.output_type) && !isGrouped.test(item.platform ?? '')
}

export function templateResultStatus(result: TemplateBatchResult) {
  if (result.job_id === null) return 'failed'
  return result.error === null ? 'queued' : 'tracked'
}

export function newTemplateBatchRequest(assetIds: string[], direction: string, product: TemplateBatchProduct): TemplateBatchRequest {
  const { image_url, sku_id, product_name, category, model_preference, hide_model_face } = product
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  const key = `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`
  return { assetIds: [...assetIds], direction, product: { image_url, sku_id, product_name, category, model_preference, hide_model_face }, key }
}

function invalid(): never {
  throw new Error('图库服务返回的数据格式不正确，请稍后重试。')
}

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== 'object' || Array.isArray(value)) return invalid()
  return value as Record<string, unknown>
}

function text(value: unknown) {
  return typeof value === 'string' ? value : invalid()
}

function uuid(value: unknown) {
  return typeof value === 'string' && UUID.test(value) ? value : invalid()
}

function folder(value: unknown): GalleryFolder {
  const row = record(value)
  return { id: uuid(row.id), name: text(row.name), created_at: text(row.created_at) }
}

function templateReceipt(value: unknown, assetIds: string[]): TemplateBatchResult[] {
  const { items } = record(value)
  if (!Array.isArray(items)) return invalid()
  const missing = new Set(assetIds)
  const results = items.map((value) => {
    const row = record(value)
    const asset_id = uuid(row.asset_id)
    if (!missing.delete(asset_id)) return invalid()
    const job_id = row.job_id === null ? null : uuid(row.job_id)
    const error = row.error === null ? null : text(row.error)
    return { asset_id, job_id, error }
  })
  if (missing.size) return invalid()
  return results
}

async function updateTrash(path: string, items: GalleryItemRef[]) {
  const { changed } = record(await api.put<unknown>(path, { items: items.map(({ kind, id }) => ({ kind, id })) }))
  if (typeof changed !== 'number' || !Number.isInteger(changed) || changed < 0 || changed > items.length) return invalid()
  return changed
}

export const galleryApi = {
  list: recolorApi.gallery,
  async folders(signal: AbortSignal): Promise<GalleryFolder[]> {
    const { folders } = record(await api.get<unknown>(FOLDERS, { signal }))
    return Array.isArray(folders) ? folders.map(folder) : invalid()
  },
  async createFolder(name: string) {
    return folder(await api.post<unknown>(FOLDERS, { name }))
  },
  async renameFolder(id: string, name: string) {
    return folder(await api.patch<unknown>(`${FOLDERS}/${encodeURIComponent(id)}`, { name }))
  },
  deleteFolder(id: string) {
    return api.delete<void>(`${FOLDERS}/${encodeURIComponent(id)}`)
  },
  async move(folderId: string | null, items: GalleryItemRef[]) {
    const { moved } = record(await api.put<unknown>(`${FOLDERS}/items`, {
      folder_id: folderId, items: items.map(({ kind, id }) => ({ kind, id })),
    }))
    if (typeof moved !== 'number' || !Number.isInteger(moved) || moved < 0 || moved > items.length) return invalid()
    return moved
  },
  trash(items: GalleryItemRef[]) {
    return updateTrash(TRASH, items)
  },
  restore(items: GalleryItemRef[]) {
    return updateTrash(`${TRASH}/restore`, items)
  },
  async generate({ assetIds, direction, product, key }: TemplateBatchRequest): Promise<TemplateBatchResult[]> {
    const receipt = await api.post<unknown>(TEMPLATE_BATCHES, { asset_ids: assetIds, direction, product }, {
      headers: { 'Idempotency-Key': key }, timeoutMs: 120000,
    })
    return templateReceipt(receipt, assetIds)
  },
  async lookupTemplateReceipt({ key, assetIds }: Pick<TemplateBatchRequest, 'key' | 'assetIds'>): Promise<TemplateBatchResult[] | null> {
    try {
      const receipt = await api.get<unknown>(`${TEMPLATE_BATCHES}/${encodeURIComponent(key)}/receipt`, { cache: 'no-store' })
      return templateReceipt(receipt, assetIds)
    } catch (error) {
      if (error instanceof ApiError && error.status === 404 && error.code === 'template_batch_receipt_not_found') return null
      throw error
    }
  },
}
