export const SOURCE_PRIORITY = '优先保留同色原图的颜色、场景、构图和主体内容；仅按标准图修正款式细节，不换色、不更换原图场景。'
export const SKU_540_REQUIREMENT = 'SKU 540：抽绳应为圆形，不能改成扁形；保留原图抽绳的颜色和位置。'
export const STYLE_JOB_MOVE_LIMIT = 100

export function validStyleFolder(filter: string, folders: readonly { id: string }[] | undefined) {
  if (filter === 'all' || filter === 'unfiled' || !folders) return filter
  return folders.some(({ id }) => id === filter) ? filter : 'unfiled'
}

export function styleFolderId(filter: string) {
  return filter === 'all' || filter === 'unfiled' ? null : filter
}

export function styleTaskDestination(sourceFolder: string, override: string, folders: readonly { id: string }[] | undefined) {
  return styleFolderId(validStyleFolder(override || sourceFolder, folders))
}

export type SourceImage = {
  id: string
  kind: 'generated' | 'uploaded'
  job_id: string | null
  sku_id: string
  file_url: string
  output_type: string
  original_name?: string
  platform: string | null
  created_at: string | null
}

type Reference = { kind: 'gallery'; image: SourceImage } | { kind: 'upload'; url: string; originalName?: string }
export type StyleDraft = {
  reference: Reference | null
  targets: SourceImage[]
  trialId: string
  requirements: string
  confirmed: boolean
}
export const emptyStyleDraft: StyleDraft = {
  reference: null, targets: [], trialId: '', requirements: '', confirmed: false,
}

export type CreateStyleJob = {
  folder_id?: string
  sku_id: string
  target_asset_ids: string[]
  trial_asset_id: string
  requirements: string
  confirm_same_product: boolean
} & ({ reference_asset_id: string; reference_upload_url?: never } | {
  reference_upload_url: string; reference_asset_id?: never
})

export const styleStatuses = ['waiting', 'queued', 'running', 'ready', 'review_required', 'failed'] as const
type StyleStatus = typeof styleStatuses[number]
export type StyleAttempt = {
  attempt: number
  instruction?: string
  result_url?: string
  status: StyleStatus
}
export type StyleTrialReview = {
  attempt: number
  note: string
  reviewed_at: string
  reviewer_id: string | null
}
export type ApproveStyleTrial = { attempt: number; note: string }
export type RetryStyleItem = { attempt: number; instruction: string }
export const STYLE_TEXT_LIMIT = 1000

export type StyleItem = StyleAttempt & {
  asset_id: string
  source_url: string
  history?: StyleAttempt[]
  error?: string
  checks?: {
    details_match: boolean | null
    original_scene_preserved: boolean | null
    issues: string[]
  }
}
export type StyleJob = {
  id: string
  folder_id?: string | null
  created_at: string
  sku_id: string
  reference_url: string
  requirements: string
  trial_asset_id: string
  trial_approved: boolean
  trial_review?: StyleTrialReview
  items: StyleItem[]
}

function isUploaded(image: SourceImage) {
  return image.kind === 'uploaded'
}

export function getDraftSku(draft: StyleDraft) {
  return draft.targets[0]?.sku_id ?? (draft.reference?.kind === 'gallery' && !isUploaded(draft.reference.image) ? draft.reference.image.sku_id : '')
}

export function referenceUrl(reference: Reference) {
  return reference.kind === 'gallery' ? reference.image.file_url : reference.url
}

export function isReferenceImage(image: SourceImage, reference: StyleDraft['reference']) {
  return reference !== null && (image.file_url === referenceUrl(reference)
    || (reference.kind === 'gallery' && image.id === reference.image.id))
}

export function countSourceJobs(draft: StyleDraft) {
  const jobs = new Set(draft.targets.flatMap(({ job_id }) => job_id ? [job_id] : []))
  if (draft.reference?.kind === 'gallery' && !isUploaded(draft.reference.image) && draft.reference.image.job_id) jobs.add(draft.reference.image.job_id)
  return jobs.size
}

function updateSelection(draft: StyleDraft, targets: SourceImage[], reference = draft.reference): StyleDraft {
  return {
    ...draft, targets, reference, confirmed: false,
    trialId: targets.some(({ id }) => id === draft.trialId) ? draft.trialId : '',
  }
}

export function toggleStyleTarget(draft: StyleDraft, image: SourceImage): StyleDraft {
  if (isUploaded(image)) return draft
  if (draft.targets.some(({ id }) => id === image.id)) {
    return updateSelection(draft, draft.targets.filter(({ id }) => id !== image.id))
  }
  const sku = getDraftSku(draft)
  if ((sku && sku !== image.sku_id) || isReferenceImage(image, draft.reference)) return draft
  return updateSelection(draft, [...draft.targets, image])
}

export function setStyleReference(draft: StyleDraft, reference: StyleDraft['reference']): StyleDraft {
  const sku = getDraftSku(draft)
  if (reference?.kind === 'gallery' && !isUploaded(reference.image) && sku && reference.image.sku_id !== sku) return draft
  return updateSelection(draft, draft.targets.filter((image) => !isReferenceImage(image, reference)), reference)
}

export function buildStyleRequest(draft: StyleDraft, folderId?: string | null): CreateStyleJob | null {
  const { targets, reference, trialId } = draft
  const sku = getDraftSku(draft)
  const crossTask = countSourceJobs(draft) > 1
  if (!reference || !sku || !targets.some(({ id }) => id === trialId) || (crossTask && !draft.confirmed)) return null
  if (reference.kind === 'gallery' && (isUploaded(reference.image) || reference.image.sku_id !== sku)) return null
  if (targets.some((image) => image.sku_id !== sku || isReferenceImage(image, reference))) return null
  if (new Set(targets.map(({ id }) => id)).size !== targets.length) return null

  const request = {
    ...(folderId ? { folder_id: folderId } : {}),
    sku_id: sku,
    target_asset_ids: targets.map(({ id }) => id),
    trial_asset_id: trialId,
    requirements: [SOURCE_PRIORITY, draft.requirements.trim()].filter(Boolean).join('\n'),
    confirm_same_product: crossTask && draft.confirmed,
  }
  return reference.kind === 'gallery'
    ? { ...request, reference_asset_id: reference.image.id }
    : { ...request, reference_upload_url: reference.url }
}

export function getStyleJobActions(job: StyleJob) {
  const trial = job.items.find(({ asset_id }) => asset_id === job.trial_asset_id)
  const remaining = job.items.filter(({ asset_id }) => asset_id !== job.trial_asset_id)
  const canReviewTrial = trial !== undefined && hasReviewableStyleResult(trial)
  const trialApproved = canReviewTrial && job.trial_approved && (job.trial_review ? job.trial_review.attempt === trial.attempt : trial.status === 'ready')
  return {
    trial, remaining,
    trialApproved,
    canApprove: canReviewTrial && trial.attempt > 0 && !trialApproved,
    pendingBatch: trialApproved ? remaining.filter(({ status }) => status === 'waiting').length : 0,
    shouldPoll: trial?.status === 'waiting' || job.items.some(({ status }) => status === 'queued' || status === 'running'),
  }
}

function hasReviewableStyleResult(item: StyleItem) {
  return (item.status === 'ready' || item.status === 'review_required') && Boolean(item.result_url)
}

export function canRetryStyleItem(item: StyleItem) {
  return item.attempt > 0 && (hasReviewableStyleResult(item) || item.status === 'failed')
}

export function styleTextLength(value: string) {
  return Array.from(value).length
}

export function buildStyleApproval(trial: StyleItem, value: string): ApproveStyleTrial | null {
  const note = value.trim()
  if (trial.attempt <= 0 || !hasReviewableStyleResult(trial) || (trial.status === 'review_required' && !note) || styleTextLength(value) > STYLE_TEXT_LIMIT) return null
  return { attempt: trial.attempt, note }
}

export function buildStyleRetry(item: StyleItem, value: string): RetryStyleItem | null {
  if (!canRetryStyleItem(item) || styleTextLength(value) > STYLE_TEXT_LIMIT) return null
  return { attempt: item.attempt, instruction: value.trim() }
}
