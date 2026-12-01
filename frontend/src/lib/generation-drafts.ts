import type { Sku } from '@/components/SkuForm'
import type { AspectRatio, ImageSize } from '@/types/job'

export type Priority = 'low' | 'normal' | 'high'
export type SubmissionReceipt =
  | { state: 'unknown' | 'rejected'; message: string }
  | { state: 'accepted'; jobId: string }

export type GenerationDraft = {
  id: string
  sku: Sku
  imageModel: string
  aspectRatio: AspectRatio
  imageSize: ImageSize
  priority: Priority
  maxCostUsd?: string
  qualityRetries?: 0 | 1
  updatedAt: number
  submissionKey: string
  receipt?: SubmissionReceipt
}

export function newDraftId() {
  const bytes = crypto.getRandomValues(new Uint8Array(16))
  bytes[6] = (bytes[6] & 15) | 64
  bytes[8] = (bytes[8] & 63) | 128
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join('-')
}

export function stampDraft(draft: GenerationDraft): GenerationDraft {
  return { ...draft, updatedAt: Date.now() }
}

export function draftStorage(tenantId: string, userId: string) {
  return `mediaforge:generation-drafts:v2:${tenantId}:${userId}:`
}

export function agentDraftStorage(tenantId: string, userId: string, id: string) {
  return `mediaforge:agent-draft:${tenantId}:${userId}:${id}`
}

export function readDrafts(storage: Storage, prefix: string): GenerationDraft[] {
  const drafts: GenerationDraft[] = []
  for (let index = 0; index < storage.length; index++) {
    const key = storage.key(index)
    if (!key?.startsWith(prefix)) continue
    const raw = storage.getItem(key)
    try {
      const draft = JSON.parse(raw ?? 'null') as GenerationDraft | null
      if (draft?.sku && draft.submissionKey && key === prefix + draft.id) drafts.push(draft)
    } catch {
      // Other drafts remain available when one record is unreadable.
    }
  }
  return drafts.sort((left, right) => right.updatedAt - left.updatedAt)
}
