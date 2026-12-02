'use client'

import { useCallback, useEffect, useRef, useState } from 'react'
import Link from 'next/link'
import {
  AlertTriangle,
  CheckCircle2,
  ChevronRight,
  ImageIcon,
  ListChecks,
  Loader2,
  PackagePlus,
  Pencil,
  Copy,
  Trash2,
} from 'lucide-react'

import { api, ApiError } from '@/lib/api'
import { AMAZON_BRIEF_PARAM, type ResearchImageBrief } from '@/lib/amazon-research'
import { AMAZON_IMAGE_ROLES, amazonImageRoles, cleanAmazonImageReferences } from '@/lib/amazon-image-references'
import { GENERATION_OUTPUT_LABELS, PHOTO_ROLES, PLATFORM_OPTIONS, generationPlan, generationSlotKey, inferMarketFromPlatforms, plannedImageCount, productPhotoRoles, sourceProductFields } from '@/lib/sku-options'
import { agentDraftStorage, draftStorage, newDraftId, readDrafts, stampDraft, type GenerationDraft, type Priority, type SubmissionReceipt } from '@/lib/generation-drafts'
import { captureCreativeDefaults, captureImageDefaults, generationDefaultsStorage, readGenerationDefaults, resolveDefaultImageModel, writeGenerationDefaults, type GenerationDefaults } from '@/lib/generation-defaults'
import { useAuth } from '@/store/auth'
import { useModels } from '@/hooks/useModels'
import { BrandImageTemplates } from '@/components/BrandImageTemplates'
import { SkuForm, type Sku } from '@/components/SkuForm'
import { ReferenceProductPicker, referenceProductImages, type ReferenceProduct } from '@/components/ReferenceProductPicker'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import type {
  AspectRatio,
  BatchSubmitPayload as JobBatchSubmitPayload,
  ImageSize,
  ImageQuote,
  JobDetail,
  SkuInput as JobSkuInput,
} from '@/types/job'

type SkuInput = JobSkuInput & Pick<Sku, 'ref_image_url'>
type BatchSubmitPayload = Omit<JobBatchSubmitPayload, 'skus'> & { skus: SkuInput[] }

const DEFAULT_PLATFORM = 'pinduoduo'

const createSku = (defaults?: GenerationDefaults['creative']): Sku => ({
  sku_id: '',
  product_image_url: '',
  product_name: '',
  category: '服装',
  target_platforms: DEFAULT_PLATFORM,
  output_types: ['main_image'],
  style_hint: '',
  presentation_mode: 'auto',
  model_preference: 'auto',
  model_body_type: 'auto',
  market: inferMarketFromPlatforms([DEFAULT_PLATFORM]),
  reference_mode: 'auto',
  ref_sku_id: '',
  inherits_batch_rules: false,
  ...(defaults ? { ...defaults, market: inferMarketFromPlatforms(defaults.target_platforms.split(',')) } : {}),
})

function getSkuIssues(sku: Sku): string[] {
  const issues: string[] = []
  if (!sku.product_image_url.trim()) issues.push('缺少商品图')
  if (!sku.sku_id.trim()) issues.push('缺少 SKU 编码')
  if (!sku.product_name.trim()) issues.push('缺少商品名称')
  if (!sku.category.trim()) issues.push('缺少类目')
  if (!sku.target_platforms.trim()) issues.push('缺少平台')
  if (sku.output_types.length === 0) issues.push('缺少输出类型')
  if (sku.output_types.includes('pdd_white_background') && !sku.target_platforms.split(',').some((platform) => platform.trim() === 'pinduoduo')) issues.push('白底图需要选择拼多多')
  if (sku.reference_mode === 'specified' && !sku.ref_product_id && !sku.ref_sku_id.trim()) issues.push('未选择爆款参考')
  if (sku.skipped_image_slots?.length && !plannedImageCount(sku.target_platforms, sku.output_types, sku.skipped_image_slots)) {
    issues.push('至少保留一个生成图位')
  }
  const activeRoles = Object.entries(selectedProductPhotos(sku))
    .filter(([slot]) => !sku.skipped_image_slots?.includes(slot))
    .flatMap(([, selection]) => productPhotoRoles(selection))
  for (const role of new Set(activeRoles)) {
    if (!sku.product_photos?.[role]) issues.push(`缺少${PHOTO_ROLES[role]}照片`)
  }
  return issues
}

function configuredSlotKeys(sku: Sku) {
  return new Set(generationPlan(sku.target_platforms, sku.output_types)
    .flatMap((row) => row.slots.map((slot) => generationSlotKey(row.platform, slot))))
}

function selectedProductPhotos(sku: Sku) {
  const keys = configuredSlotKeys(sku)
  return Object.fromEntries(Object.entries(sku.slot_product_photos ?? {}).filter(([slot]) => keys.has(slot)))
}

function toSkuInput(draft: GenerationDraft): SkuInput {
  const { sku } = draft
  const targetPlatforms = sku.target_platforms.split(',').map((value) => value.trim()).filter(Boolean)
  const references = targetPlatforms.includes('amazon') ? cleanAmazonImageReferences(sku.amazon_image_references) : {}
  for (const role of amazonImageRoles) {
    if (!sku.output_types.includes(AMAZON_IMAGE_ROLES[role].output)) delete references[role]
  }
  return {
    sku_id: sku.sku_id.trim(),
    product_image_url: sku.product_image_url.trim(),
    product_name: sku.product_name.trim(),
    category: sku.category.trim(),
    target_platforms: targetPlatforms,
    output_types: sku.output_types,
    style_hint: [sku.style_hint.trim(), ...(sku.style_presets ?? [])].filter(Boolean).join('、') || null,
    must_preserve: sku.must_preserve,
    product_photos: sku.product_photos,
    slot_product_photos: selectedProductPhotos(sku),
    skipped_image_slots: sku.skipped_image_slots?.filter((slot) => configuredSlotKeys(sku).has(slot)),
    color_variant: sku.color_variant,
    quality_retries: draft.qualityRetries ?? 1,
    amazon_image_references: references,
    presentation_mode: sku.presentation_mode,
    model_preference: sku.model_preference,
    model_body_type: sku.model_body_type ?? 'auto',
    market: inferMarketFromPlatforms(targetPlatforms),
    aspect_ratio: draft.aspectRatio,
    image_size: draft.imageSize,
    reference_mode: sku.reference_mode,
    reference_fallback: sku.reference_fallback,
    source_product_id: sku.source_product_id,
    research_brief_id: sku.research_brief_id,
    ref_product_id: sku.ref_product_id,
    ref_image_url: sku.reference_mode === 'specified' ? sku.ref_image_url ?? undefined : undefined,
    ref_sku_id: sku.ref_sku_id.trim() || null,
  }
}

function draftPayload(draft: GenerationDraft): BatchSubmitPayload {
  return {
    skus: [toSkuInput(draft)], image_model: draft.imageModel as BatchSubmitPayload['image_model'],
    video_model: 'veo', priority: draft.priority, max_cost_usd: draft.maxCostUsd ? Number(draft.maxCostUsd) : null,
  }
}

function draftFromInput(input: SkuInput, batch: BatchSubmitPayload): GenerationDraft {
  const id = newDraftId()
  const references = cleanAmazonImageReferences(input.amazon_image_references)
  return {
    id,
    submissionKey: id,
    updatedAt: Date.now(),
    imageModel: batch.image_model || 'pro',
    priority: batch.priority || 'normal',
    maxCostUsd: batch.max_cost_usd ? String(batch.max_cost_usd) : '',
    qualityRetries: input.quality_retries ?? 1,
    aspectRatio: input.aspect_ratio || 'auto',
    imageSize: input.image_size || '2K',
    sku: {
      ...createSku(),
      sku_id: input.sku_id,
      product_image_url: input.product_image_url,
      product_name: input.product_name,
      category: input.category,
      target_platforms: input.target_platforms.join(', '),
      output_types: input.output_types,
      style_hint: input.style_hint || '',
      must_preserve: input.must_preserve,
      product_photos: input.product_photos,
      slot_product_photos: input.slot_product_photos,
      skipped_image_slots: input.skipped_image_slots,
      color_variant: input.color_variant,
      amazon_image_references: Object.keys(references).length ? references : undefined,
      presentation_mode: input.presentation_mode || 'auto',
      model_preference: input.model_preference || 'auto',
      model_body_type: input.model_body_type || 'auto',
      market: input.market || inferMarketFromPlatforms(input.target_platforms),
      reference_mode: input.reference_mode || 'auto',
      reference_fallback: input.reference_fallback,
      source_product_id: input.source_product_id,
      research_brief_id: input.research_brief_id,
      ref_product_id: input.ref_product_id,
      ref_image_url: input.reference_mode === 'specified' && typeof input.ref_image_url === 'string' ? input.ref_image_url : undefined,
      ref_sku_id: input.ref_sku_id || '',
    },
  }
}

export default function BatchPage() {
  const user = useAuth((state) => state.user)
  if (!user) return null
  if (user.role === 'reviewer') return <p className="p-6 text-sm">审图账号可以在「全部任务」审阅和交付素材。</p>
  const storageKey = draftStorage(user.tenant_id, user.user_id)
  return <BatchWorkspace key={storageKey} storageKey={storageKey} userId={user.user_id} tenantId={user.tenant_id} />
}

function BatchWorkspace({ storageKey, userId, tenantId }: { storageKey: string; userId: string; tenantId: string }) {
  const { imageModels, defaultImageModel, loading: modelsLoading } = useModels()
  const defaultsKey = generationDefaultsStorage(tenantId, userId)
  const [editorId, setEditorId] = useState(newDraftId)
  const [sku, setSku] = useState<Sku>(createSku)
  const [selectedImageModel, setImageModel] = useState<string | null>(null)
  const [editorDefaultModel, setEditorDefaultModel] = useState<string>()
  const imageModel = selectedImageModel ?? resolveDefaultImageModel(editorDefaultModel, imageModels, defaultImageModel)
  const [aspectRatio, setAspectRatio] = useState<AspectRatio>('auto')
  const [imageSize, setImageSize] = useState<ImageSize>('2K')
  const [priority, setPriority] = useState<Priority>('normal')
  const [maxCostUsd, setMaxCostUsd] = useState('')
  const [qualityRetries, setQualityRetries] = useState<0 | 1>(1)
  const [quote, setQuote] = useState<{ key: string; value: ImageQuote }>()
  const [quoteBusy, setQuoteBusy] = useState(false)
  const [bulkBudget, setBulkBudget] = useState('')
  const [bulkQuote, setBulkQuote] = useState<{ key: string; quotes: ImageQuote[] }>()
  const [bulkQuoteBusy, setBulkQuoteBusy] = useState(false)
  const [draftRecords, setDraftRecords] = useState<GenerationDraft[]>([])
  const [editingDraftId, setEditingDraftId] = useState<string | null>(null)
  const [selectedDraftIds, setSelectedDraftIds] = useState<string[]>([])
  const [draftManagerOpen, setDraftManagerOpen] = useState(false)
  const [bulkPlatforms, setBulkPlatforms] = useState<string[]>([])
  const [bulkTemplate, setBulkTemplate] = useState('')
  const [showBulkDiff, setShowBulkDiff] = useState(false)
  const [hydrated, setHydrated] = useState(false)
  const [submitting, setSubmitting] = useState(false)
  const submissionLock = useRef(false)
  const [error, setError] = useState<string | null>(null)
  const [success, setSuccess] = useState<string | null>(null)
  const [storageError, setStorageError] = useState<string | null>(null)
  const [reuseDrafts, setReuseDrafts] = useState<GenerationDraft[] | null>(null)
  const [reuseSelected, setReuseSelected] = useState<string[]>([])
  const [unavailableImages, setUnavailableImages] = useState<string[]>([])
  const drafts = draftRecords.filter((draft) => draft.receipt?.state !== 'accepted')
  const acceptedDrafts = draftRecords.filter((draft) => draft.receipt?.state === 'accepted')

  const loadDefaults = useCallback((): GenerationDefaults => {
    try {
      return readGenerationDefaults(window.localStorage, defaultsKey)
    } catch {
      return {}
    }
  }, [defaultsKey])

  useEffect(() => {
    const params = new URLSearchParams(window.location.search)
    const amazonBriefId = params.get(AMAZON_BRIEF_PARAM)
    const reuseJobId = params.get('reuseJobId')
    const sourceSku = params.get('sourceSku')
    const refSku = params.get('refSku')
    const sourceProduct = params.get('sourceProduct')
    const refProduct = params.get('refProduct')
    const refImageUrl = params.get('ref_image_url')
    const agentDraftId = params.get('agentDraftId')
    if (agentDraftId) {
      try {
        const input = JSON.parse(sessionStorage.getItem(agentDraftStorage(tenantId, userId, agentDraftId)) || 'null') as BatchSubmitPayload | null
        if (!input?.skus.length) throw new Error()
        const rows = input.skus.map((item) => draftFromInput(item, input))
        setReuseDrafts(rows)
        setReuseSelected(rows.map((item) => item.id))
      } catch {
        setError('找不到助手草稿，请在原对话重新打开创作表单。')
      }
      return
    }
    if (amazonBriefId) {
      const controller = new AbortController()
      void api.get<ResearchImageBrief>(
        `/v1/research/amazon/image-briefs/${encodeURIComponent(amazonBriefId)}`, { signal: controller.signal },
      ).then((saved) => {
          const references = cleanAmazonImageReferences(saved.image_references)
          setSku({
            ...createSku(),
            sku_id: saved.target_sku,
            target_platforms: 'amazon',
            market: inferMarketFromPlatforms(['amazon']),
            output_types: ['main_image', 'detail_page'],
            style_hint: saved.brief,
            amazon_image_references: references,
            research_brief_id: saved.id,
          })
          setSuccess(`已打开第 ${saved.version} 版图片需求，含 ${Object.keys(references).length} 张参考图。请补齐自有商品照片和资料。`)
      }).catch(() => {
        if (!controller.signal.aborted) setError('图片需求无法读取，可前往调研页面查看当前账号的交接记录。')
      })
      return () => controller.abort()
    }
    if (reuseJobId) {
      void api.get<Omit<JobDetail, 'input_data'> & { input_data: BatchSubmitPayload | null }>(`/v1/tasks/${encodeURIComponent(reuseJobId)}`).then((job) => {
        const input = job.input_data
        if (!input?.skus?.length) {
          setError('原任务缺少可复用配置。')
          return
        }
        const rows = input.skus.map((item) => draftFromInput(item, input))
        setReuseDrafts(rows)
        setReuseSelected(rows.map((item) => item.id))
      }).catch(() => setError('原任务配置读取失败。'))
      return
    }
    const defaults = loadDefaults()
    setSku(createSku(defaults.creative))
    setEditorDefaultModel(defaults.image?.imageModel)
    setAspectRatio(defaults.image?.aspectRatio ?? 'auto')
    setImageSize(defaults.image?.imageSize ?? '2K')
    const lookup = (documentId: string | null, skuCode: string | null) => {
      const params = new URLSearchParams(documentId ? { document_id: documentId } : { sku_code: skuCode ?? '' })
      return api.get<ReferenceProduct>(`/v1/products/lookup?${params}`)
    }
    if (sourceSku || sourceProduct) {
      void lookup(sourceProduct, sourceSku).then((source) => setSku((current) => ({
        ...current,
        ...sourceProductFields(source),
      }))).catch(() => setError('商品原图对应的记录已不可用，请重新选择商品。'))
    }
    if (refSku || refProduct) {
      void lookup(refProduct, refSku).then((reference) => setSku((current) => ({
        ...current,
        reference_mode: 'specified',
        ref_sku_id: reference.sku_code,
        ref_product_id: reference.document_id,
        ref_image_url: refImageUrl && referenceProductImages(reference).includes(refImageUrl) ? refImageUrl : undefined,
      }))).catch(() => setError('指定参考已不可用，请重新选择参考商品。'))
    }
  }, [loadDefaults, tenantId, userId])

  useEffect(() => {
    const loadDrafts = () => {
      try {
        setDraftRecords(readDrafts(window.localStorage, storageKey))
        if (window.localStorage.getItem('mediaforge:generation-drafts')) {
          setStorageError('发现无法确认账号归属的旧草稿，已与当前清单隔离。')
        }
      } catch {
        setStorageError('浏览器存储不可读，本次编辑内容仍保留在当前页面。')
      } finally {
        setHydrated(true)
      }
    }
    const onStorage = (event: StorageEvent) => {
      if (!event.key || event.key.startsWith(storageKey)) loadDrafts()
    }
    loadDrafts()
    window.addEventListener('storage', onStorage)
    return () => window.removeEventListener('storage', onStorage)
  }, [storageKey])

  const persistDraft = (record: GenerationDraft) => {
    const draft = stampDraft(record)
    try {
      const key = storageKey + draft.id
      const existing = JSON.parse(window.localStorage.getItem(key) ?? 'null') as GenerationDraft | null
      if (existing?.receipt?.state === 'accepted') {
        setDraftRecords(readDrafts(window.localStorage, storageKey))
        return false
      }
      if (existing?.receipt?.state === 'unknown' && existing.submissionKey !== draft.submissionKey) {
        setError('此草稿在另一标签页提交中，请先核对回执。')
        return false
      }
      window.localStorage.setItem(key, JSON.stringify(draft))
    } catch {
      setStorageError('浏览器存储写入失败，请释放空间后重试。编辑内容仍保留在当前页面。')
      return false
    }
    setDraftRecords((current) => [draft, ...current.filter((item) => item.id !== draft.id)])
    return true
  }

  const editingDraft = drafts.find((draft) => draft.id === (editingDraftId ?? editorId))
  const editorFrozen = !hydrated || submitting || editingDraft?.receipt?.state === 'unknown'

  const currentDraft: GenerationDraft = {
    id: editingDraftId ?? editorId,
    sku,
    imageModel,
    aspectRatio,
    imageSize,
    priority,
    maxCostUsd,
    qualityRetries,
    updatedAt: 0,
    submissionKey: editingDraft?.submissionKey ?? editorId,
    receipt: editingDraft?.receipt,
  }

  const currentIssues = getSkuIssues(sku)
  const saveDefaults = (group: 'creative' | 'image') => {
    if (editorFrozen) return
    setError(null)
    setSuccess(null)
    const creative = group === 'creative' ? captureCreativeDefaults(sku) : null
    if (group === 'creative' && !creative) {
      setError('请至少选择一个目标电商平台，再保存创作默认。')
      return
    }
    try {
      writeGenerationDefaults(window.localStorage, defaultsKey, creative
        ? { creative }
        : { image: captureImageDefaults({ imageModel, aspectRatio, imageSize }) })
      setSuccess(group === 'image' ? '已保存出图默认：下次新建自动带入模型、比例和画质。'
        : sku.reference_mode === 'specified' ? '已保存创作默认；指定的参考商品和图片不保存，下次默认自动匹配。'
          : '已保存创作默认，下次新建自动带入。')
    } catch {
      setError('无法保存默认设置，请检查浏览器存储后重试。')
    }
  }
  const quoteKey = JSON.stringify([imageModel, sku.target_platforms, sku.output_types, sku.skipped_image_slots, qualityRetries])
  const requestQuote = async () => {
    setQuoteBusy(true)
    setError(null)
    try {
      const value = await api.post<ImageQuote>('/v1/batch/quote', { ...draftPayload(currentDraft), max_cost_usd: null })
      setQuote({ key: quoteKey, value })
    } catch (err) {
      setError(err instanceof Error ? err.message : '费用预估暂不可用')
    } finally {
      setQuoteBusy(false)
    }
  }
  const selectedDrafts = drafts.filter((draft) => selectedDraftIds.includes(draft.id))
  const quotableDrafts = selectedDrafts.filter((draft) => draft.receipt?.state !== 'unknown' && !getSkuIssues(draft.sku).length)
  const selectionKey = JSON.stringify(quotableDrafts.map((draft) => [draft.id, draft.updatedAt]))
  const selectionQuotes = bulkQuote?.key === selectionKey ? bulkQuote.quotes : []
  const knownQuotes = selectionQuotes.filter((quote) => quote.maximum_usd !== null)
  const selectionMaximum = Math.round(knownQuotes.reduce((total, quote) => total + (quote.maximum_usd ?? 0), 0) * 1e6) / 1e6
  const selectionMinimum = Math.round(knownQuotes.reduce((total, quote) => total + (quote.minimum_usd ?? 0), 0) * 1e6) / 1e6
  const unknownQuotes = selectionQuotes.length - knownQuotes.length
  const requestSelectionQuote = async () => {
    if (!quotableDrafts.length) return
    setBulkQuoteBusy(true)
    setError(null)
    try {
      const quotes = await api.post<ImageQuote[]>('/v1/batch/quotes', quotableDrafts.map((draft) => ({
        ...draftPayload(draft), max_cost_usd: null,
      })))
      setBulkQuote({ key: selectionKey, quotes })
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '所选草稿的费用预估暂不可用')
    } finally {
      setBulkQuoteBusy(false)
    }
  }
  const bulkDrafts = selectedDrafts.filter((draft) => draft.receipt?.state !== 'unknown').map((before) => {
    const sku = { ...before.sku }
    if (bulkPlatforms.length) sku.target_platforms = bulkPlatforms.join(', ')
    if (bulkTemplate === 'main') sku.output_types = ['main_image']
    if (bulkTemplate === 'main_detail') sku.output_types = ['main_image', 'detail_page']
    return { before, sku }
  })

  const addProducts = (products: ReferenceProduct[]) => {
    const existing = new Set(drafts.map((draft) => draft.sku.source_product_id))
    const defaults = loadDefaults()
    const model = resolveDefaultImageModel(defaults.image?.imageModel, imageModels, defaultImageModel)
    let added = 0
    for (const product of products) {
      if (!product.document_id || existing.has(product.document_id)) continue
      const id = newDraftId()
      if (persistDraft({
        id, submissionKey: id, updatedAt: 0, imageModel: model,
        priority: 'normal', aspectRatio: defaults.image?.aspectRatio ?? 'auto', imageSize: defaults.image?.imageSize ?? '2K',
        sku: { ...createSku(defaults.creative), ...sourceProductFields(product) },
      })) added += 1
    }
    setSuccess(`已加入 ${added} 款商品，${products.length - added} 款已在清单中或保存失败。`)
    setDraftManagerOpen(true)
  }

  const applyBulk = () => {
    let saved = 0
    for (const { before, sku } of bulkDrafts) {
      if (persistDraft({ ...before, sku, receipt: undefined,
        submissionKey: before.receipt ? newDraftId() : before.submissionKey })) {
        if (before.id === editingDraftId) setSku(sku)
        saved += 1
      }
    }
    setShowBulkDiff(false)
    setBulkPlatforms([])
    setBulkTemplate('')
    setSuccess(`批量设置已保存 ${saved}/${bulkDrafts.length} 款。`)
  }

  const currentPlan = generationPlan(sku.target_platforms, sku.output_types, sku.skipped_image_slots)
  const currentEstimate = currentPlan.reduce((total, row) => total + row.slots.length, 0)

  const resetEditor = () => {
    const defaults = loadDefaults()
    setEditorId(newDraftId())
    setSku(createSku(defaults.creative))
    setImageModel(null)
    setEditorDefaultModel(defaults.image?.imageModel)
    setAspectRatio(defaults.image?.aspectRatio ?? 'auto')
    setImageSize(defaults.image?.imageSize ?? '2K')
    setPriority('normal')
    setMaxCostUsd('')
    setQualityRetries(1)
    setEditingDraftId(null)
    setError(null)
  }

  const saveDraft = () => {
    const draft = {
      ...currentDraft,
      submissionKey: editingDraft?.receipt ? newDraftId() : currentDraft.submissionKey,
      receipt: undefined,
    }
    if (!persistDraft(draft)) return
    setSuccess(editingDraftId ? '草稿修改已保存' : '已加入待生成清单')
    resetEditor()
  }

  const editDraft = (draft: GenerationDraft) => {
    if (draft.receipt?.state === 'unknown') return
    setSku(draft.sku)
    setImageModel(draft.imageModel)
    setAspectRatio(draft.aspectRatio)
    setImageSize(draft.imageSize)
    setPriority(draft.priority)
    setMaxCostUsd(draft.maxCostUsd ?? '')
    setQualityRetries(draft.qualityRetries ?? 1)
    setEditingDraftId(draft.id)
    setError(null)
    setSuccess(null)
    setDraftManagerOpen(false)
    window.scrollTo({ top: 0, behavior: 'smooth' })
  }

  const removeDraft = (id: string) => {
    try {
      const key = storageKey + id
      const saved = JSON.parse(window.localStorage.getItem(key) ?? 'null') as GenerationDraft | null
      if (saved?.receipt?.state === 'unknown') return
      window.localStorage.removeItem(key)
    } catch {
      setStorageError('删除草稿失败，请检查浏览器存储后重试。')
      return
    }
    setDraftRecords((current) => current.filter((draft) => draft.id !== id))
    setSelectedDraftIds((current) => current.filter((draftId) => draftId !== id))
    if (editingDraftId === id) resetEditor()
  }

  const duplicateDraft = (draft: GenerationDraft) => {
    const id = newDraftId()
    persistDraft({ ...draft, id, submissionKey: id, receipt: undefined, sku: { ...draft.sku, sku_id: `${draft.sku.sku_id}-copy` } })
  }

  const toggleDraft = (id: string) => {
    setSelectedDraftIds((current) => current.includes(id)
      ? current.filter((draftId) => draftId !== id)
      : [...current, id])
  }

  const submitDrafts = async (items: GenerationDraft[], resetAfterSubmit = false) => {
    if (submissionLock.current || !hydrated) return
    setError(null)
    setSuccess(null)

    if (items.length === 0) {
      setError('请先选择要提交的商品')
      return
    }

    submissionLock.current = true
    setSubmitting(true)
    try {
      const outcome = await Promise.all(items.map(async (input) => {
        let saved: GenerationDraft | undefined
        try {
          saved = readDrafts(window.localStorage, storageKey).find((record) => record.id === input.id)
        } catch {
          setStorageError('浏览器存储不可读，已保留编辑内容。')
          return null
        }
        if (saved?.receipt?.state === 'accepted') return saved.receipt
        const draft = saved?.receipt?.state === 'unknown' ? saved : input
        const previouslyUnknown = draft.receipt?.state === 'unknown'
        const record = (receipt: SubmissionReceipt) => {
          const update = { ...draft, receipt }
          if (!persistDraft(update)) {
            setDraftRecords((current) => current.some((item) => item.id === draft.id && item.receipt?.state === 'accepted')
              ? current
              : [update, ...current.filter((item) => item.id !== draft.id)])
          }
          return receipt
        }
        const issues = getSkuIssues(draft.sku)
        if (draft.maxCostUsd && !(Number(draft.maxCostUsd) > 0 && Number(draft.maxCostUsd) <= 100000)) issues.push('填写 0 到 100,000 美元之间的图片预算')
        if (issues.length && !previouslyUnknown) return record({ state: 'rejected', message: issues.join('、') })
        if (!persistDraft({ ...draft, receipt: { state: 'unknown', message: '提交回执待核实' } })) return null
        if (previouslyUnknown) {
          try {
            const result = await api.get<{ job_id: string }>(`/v1/batch/submissions/${draft.submissionKey}`)
            return record({ state: 'accepted', jobId: result.job_id })
          } catch (caught) {
            if (!(caught instanceof ApiError && caught.status === 404)) {
              return record({ state: 'unknown', message: '暂时无法查询回执，请稍后核实。' })
            }
          }
        }
        const payload = draftPayload(draft)
        try {
          const result = await api.post<{ job_id: string }>('/v1/batch/submit', payload, {
            headers: { 'Idempotency-Key': draft.submissionKey, 'X-Submission-User': userId },
          })
          return record({ state: 'accepted', jobId: result.job_id })
        } catch (caught) {
          const rejected = caught instanceof ApiError && caught.status >= 400 && caught.status < 500 && caught.status !== 409
          if (rejected && !previouslyUnknown) {
            return record({ state: 'rejected', message: caught.status === 429 ? '请求频率已达上限，请稍后单独补交。' : caught.message })
          }
          try {
            const result = await api.get<{ job_id: string }>(`/v1/batch/submissions/${draft.submissionKey}`)
            return record({ state: 'accepted', jobId: result.job_id })
          } catch {
            return record({ state: 'unknown', message: '提交结果待核实，再次提交时会先查原回执。' })
          }
        }
      }))

      const submittedIds = new Set(items.filter((_, index) => outcome[index]?.state === 'accepted').map((draft) => draft.id))
      setSelectedDraftIds((selected) => selected.filter((id) => !submittedIds.has(id)))
      if (submittedIds.has(currentDraft.id) && (resetAfterSubmit || editingDraftId)) resetEditor()
      if (submittedIds.size) setSuccess(`本次已受理 ${submittedIds.size} 个任务。`)
      setDraftManagerOpen(true)
    } finally {
      submissionLock.current = false
      setSubmitting(false)
    }
  }

  const submitSelection = () => {
    if (!bulkBudget) {
      void submitDrafts(selectedDrafts)
      return
    }
    const cap = Number(bulkBudget)
    if (!(cap > 0 && cap <= 100000) || selectionMaximum > cap || unknownQuotes || selectionQuotes.length !== quotableDrafts.length || !selectionQuotes.length) {
      setError('请先预估所选草稿，确认图片费用均有报价且合计上限在所填预算内。')
      return
    }
    const limits = new Map(quotableDrafts.map((draft, index) => [draft.id, selectionQuotes[index].maximum_usd]))
    void submitDrafts(selectedDrafts.map((draft) => {
      const estimate = limits.get(draft.id)
      if (estimate == null) return draft
      return { ...draft, maxCostUsd: String(draft.maxCostUsd ? Math.min(Number(draft.maxCostUsd), estimate) : estimate) }
    }))
  }

  const submitCurrent = () => {
    const existing = drafts.find((draft) => draft.id === currentDraft.id)
    const draft = existing?.receipt?.state === 'rejected'
      ? { ...currentDraft, submissionKey: newDraftId(), receipt: undefined }
      : currentDraft
    return submitDrafts([draft], true)
  }

  const draftCard = (draft: GenerationDraft, compact = true) => {
    const issues = getSkuIssues(draft.sku)
    const checked = selectedDraftIds.includes(draft.id)
    return (
      <div key={draft.id} className={`group rounded-lg border p-2.5 transition-colors ${editingDraftId === draft.id ? 'border-primary bg-primary/[0.04]' : 'bg-background hover:bg-muted/25'}`}>
        <div className="flex items-start gap-2.5">
          <input type="checkbox" checked={checked} onChange={() => toggleDraft(draft.id)} className="mt-1 h-4 w-4 shrink-0 rounded border-input accent-primary" aria-label={`选择 ${draft.sku.sku_id || '未命名商品'}`} />
          <button type="button" onClick={() => editDraft(draft)} disabled={submitting || draft.receipt?.state === 'unknown'} className="flex min-w-0 flex-1 items-start gap-2.5 text-left">
            <div className="flex h-12 w-12 shrink-0 items-center justify-center overflow-hidden rounded-md border bg-muted/40">
              {draft.sku.product_image_url
                ? <img src={draft.sku.product_image_url} alt={draft.sku.product_name || draft.sku.sku_id} className="h-full w-full object-cover" />
                : <ImageIcon className="h-4 w-4 text-muted-foreground/50" />}
            </div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-sm font-medium">{draft.sku.product_name || '未命名商品'}</p>
              <p className="mt-0.5 truncate font-mono text-[11px] text-muted-foreground">{draft.sku.sku_id || '未填写 SKU'}</p>
              <div className={`mt-1 flex items-center gap-1 text-[11px] ${issues.length ? 'text-amber-600' : 'text-emerald-600'}`}>
                {issues.length ? <AlertTriangle className="h-3 w-3" /> : <CheckCircle2 className="h-3 w-3" />}
                <span className="truncate">{issues[0] || '可提交'}</span>
              </div>
            </div>
          </button>
          {!compact && <Button type="button" variant="ghost" size="icon" className="h-7 w-7 shrink-0 text-muted-foreground" disabled={submitting || draft.receipt?.state === 'unknown'} onClick={() => duplicateDraft(draft)} title="复制配置"><Copy className="h-3.5 w-3.5" /></Button>}
          <Button type="button" variant="ghost" size="icon" className="h-7 w-7 shrink-0 text-muted-foreground hover:text-destructive" disabled={submitting || draft.receipt?.state === 'unknown'} onClick={() => removeDraft(draft.id)}>
            <Trash2 className="h-3.5 w-3.5" />
            <span className="sr-only">移除草稿</span>
          </Button>
        </div>
        {draft.receipt && draft.receipt.state !== 'accepted' && (
          <p className="mt-2 text-xs text-amber-700" role="status">
            {draft.receipt.state === 'unknown' ? '待核实' : '未受理'} · {draft.receipt.message}
          </p>
        )}
        {!compact && (
          <div className="mt-2 flex items-center justify-between border-t pt-2 text-[11px] text-muted-foreground">
            <span>{draft.sku.target_platforms || '未选平台'} · {plannedImageCount(draft.sku.target_platforms, draft.sku.output_types, draft.sku.skipped_image_slots)} 张 · {draft.imageModel} · {draft.aspectRatio} · {draft.imageSize}</span>
            <Button type="button" variant="ghost" size="sm" className="h-7 px-2" disabled={submitting || draft.receipt?.state === 'unknown'} onClick={() => editDraft(draft)}><Pencil className="mr-1 h-3 w-3" />编辑</Button>
          </div>
        )}
      </div>
    )
  }

  const amazonReferenceCount = Object.keys(cleanAmazonImageReferences(sku.amazon_image_references)).length
  const referenceSummary = amazonReferenceCount
    ? `Amazon 参考图 ${amazonReferenceCount} 张`
    : sku.amazon_image_references !== undefined ? 'Amazon 参考图 0 张'
      : sku.reference_mode === 'specified' ? sku.ref_sku_id || '等待选择' : sku.reference_mode === 'none' ? '不使用参考' : '自动匹配'

  return (
    <div className="mx-auto flex h-full max-w-[1480px] flex-col gap-2 overflow-hidden">
      <header className="flex shrink-0 flex-wrap items-center gap-2 border-b pb-2">
        <div className="mr-auto min-w-0">
          <p className="text-[10px] font-semibold uppercase tracking-[0.2em] text-primary">Product → Reference → Assets</p>
          <h1 className="text-xl font-semibold tracking-tight">图片创作</h1>
          <p className="truncate text-xs text-muted-foreground">一次完成一个商品；多个商品放入待生成清单统一提交。</p>
        </div>
        <Button type="button" variant="outline" size="sm" onClick={() => setDraftManagerOpen(true)}><ListChecks className="mr-1.5 h-4 w-4" />待生成 {drafts.length}</Button>
        {hydrated && !submitting && !modelsLoading && <div><ReferenceProductPicker value="" purpose="source" onSelect={() => undefined} onSelectMany={addProducts} /></div>}
        <Button type="button" variant="outline" size="sm" disabled={!hydrated} onClick={resetEditor}><PackagePlus className="mr-1.5 h-4 w-4" />新建商品</Button>
      </header>

      {error && <div role="alert" className="shrink-0 rounded-md border border-destructive/40 px-3 py-2 text-sm text-destructive">{error}</div>}
      {storageError && <div role="alert" className="shrink-0 rounded-md border px-3 py-2 text-sm text-muted-foreground">{storageError}</div>}
      {success && (
        <div role="status" className="pointer-events-none fixed right-4 top-20 z-50 flex max-w-md flex-wrap items-center gap-3 rounded-md border border-emerald-500/30 bg-background px-4 py-3 text-sm shadow-lg">
          <CheckCircle2 className="h-4 w-4 text-emerald-600" />
          <span>{success}</span>
        </div>
      )}

      <div className="min-h-0 flex-1">
        <main className="h-full min-h-0 min-w-0">
          <section className="flex h-full flex-col overflow-hidden rounded-xl border bg-card">
            <div className="flex shrink-0 flex-wrap items-center gap-3 border-b bg-muted/20 px-3 py-2">
              <div className="mr-auto min-w-0">
                <h2 className="truncate text-sm font-semibold">{editingDraftId ? '编辑待生成商品' : '商品与生成要求'}</h2>
                <p className="text-xs text-muted-foreground">每个商品保留自己的模型、比例、风格与参考图配置</p>
              </div>
              {editingDraftId && <Badge variant="secondary">正在修改草稿</Badge>}
            </div>

            <div className="grid shrink-0 grid-cols-[1fr_auto_1fr_auto_1fr] items-center gap-2 border-b bg-muted/10 px-3 py-2 text-xs">
              <div className="min-w-0"><p className="font-medium">新品原图</p><p className="truncate text-muted-foreground">{sku.sku_id || '等待上传或选择'}</p></div><ChevronRight className="h-4 w-4 text-muted-foreground" /><div className="min-w-0"><p className="font-medium">生成参考</p><p className="truncate text-muted-foreground">{referenceSummary}</p></div><ChevronRight className="h-4 w-4 text-muted-foreground" /><div className="min-w-0"><p className="font-medium">生成结果</p><p className="truncate text-muted-foreground">{currentEstimate} 张 · {sku.target_platforms || '未选平台'}</p></div>
            </div>

            <fieldset disabled={editorFrozen} className="grid shrink-0 gap-2 border-b bg-muted/[0.06] p-2 sm:grid-cols-2 xl:grid-cols-4">
              <div className="space-y-1"><div className="flex items-center justify-between gap-2"><Label>图片模型</Label><Button type="button" variant="outline" size="sm" className="h-6 px-2 text-xs" disabled={modelsLoading} aria-label="将模型、比例和画质设为默认" title="保存当前模型、比例和画质，下次新建时自动带入" onClick={() => saveDefaults('image')}>设为默认</Button></div><Select value={imageModel} onValueChange={setImageModel}><SelectTrigger className="h-9"><SelectValue /></SelectTrigger><SelectContent>{imageModels.map((model) => <SelectItem key={model.alias} value={model.alias}>{model.label}</SelectItem>)}</SelectContent></Select></div>
              <div className="space-y-1"><Label>图片比例</Label><Select value={aspectRatio} onValueChange={(value) => setAspectRatio(value as AspectRatio)}><SelectTrigger className="h-9"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="auto">跟随平台规则</SelectItem><SelectItem value="1:1">1:1 方图</SelectItem><SelectItem value="3:4">3:4 竖版</SelectItem><SelectItem value="4:5">4:5 竖版</SelectItem><SelectItem value="9:16">9:16 长竖版</SelectItem><SelectItem value="16:9">16:9 横版</SelectItem><SelectItem value="4:1">4:1 横幅</SelectItem><SelectItem value="1:4">1:4 长竖幅</SelectItem></SelectContent></Select></div>
              <div className="space-y-1"><Label>生成质量</Label><Select value={imageSize} onValueChange={(value) => setImageSize(value as ImageSize)}><SelectTrigger className="h-9"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="1K">1K 预览</SelectItem><SelectItem value="2K">2K 标准</SelectItem><SelectItem value="4K">4K 高清</SelectItem></SelectContent></Select></div>
              <div className="space-y-1"><Label>任务优先级</Label><Select value={priority} onValueChange={(value) => setPriority(value as Priority)}><SelectTrigger className="h-9"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="low">低</SelectItem><SelectItem value="normal">普通</SelectItem><SelectItem value="high">高</SelectItem></SelectContent></Select></div>
            </fieldset>

            <fieldset disabled={editorFrozen} className="min-h-0 min-w-0 flex-1 overflow-y-auto p-2">
              <SkuForm key={editingDraftId ?? editorId} sku={sku} index={0} canRemove={false} onChange={(next) => { if (!editorFrozen) setSku(next) }} onRemove={() => undefined} onSaveCreativeDefaults={() => saveDefaults('creative')} embedded showGenerationSettings singleScreen />
              <BrandImageTemplates scope={`${tenantId}:${userId}`} settings={{
                model: imageModel ?? defaultImageModel, aspectRatio, size: imageSize,
                target_platforms: sku.target_platforms, output_types: sku.output_types,
                style_hint: sku.style_hint, style_presets: sku.style_presets, presentation_mode: sku.presentation_mode,
              }} onApply={({ model, aspectRatio: ratio, size, ...template }) => {
                if (editorFrozen) return '请先核实当前提交回执。'
                if (!imageModels.some((item) => item.alias === model)) return '此模板的图片模型目前不可用。'
                setImageModel(model)
                setAspectRatio(ratio)
                setImageSize(size)
                setSku((current) => ({ ...current, ...template, market: inferMarketFromPlatforms(template.target_platforms.split(',').map((platform) => platform.trim())) }))
              }} />
              <details className="mt-2 rounded-md border p-3 text-sm">
                <summary className="cursor-pointer font-medium">费用与自动重试</summary>
                <div className="mt-2 flex flex-wrap items-end gap-3">
                  <label className="grid gap-1">图片预算（USD，可留空）<input className="h-9 rounded-md border bg-background px-2" type="number" min="0.01" max="100000" step="0.01" value={maxCostUsd} onChange={(event) => setMaxCostUsd(event.target.value)} /></label>
                  <label className="grid gap-1">每图位质检重试上限<select className="h-9 rounded-md border bg-background px-2" value={qualityRetries} onChange={(event) => setQualityRetries(event.target.value === '0' ? 0 : 1)}><option value={1}>1 次</option><option value={0}>0 次</option></select></label>
                  <Button type="button" size="sm" variant="outline" disabled={quoteBusy || currentIssues.length > 0} onClick={requestQuote}>{quoteBusy ? '正在估算' : '预估费用'}</Button>
                </div>
                {quote?.key === quoteKey && <p role="status" className="mt-2">图片{quote.value.maximum_usd === null ? '费用未知' : `预估 USD ${quote.value.minimum_usd}–${quote.value.maximum_usd}`} · 最多 {quote.value.maximum_image_calls} 次图片调用、{quote.value.maximum_output_audits} 次单图质检。</p>}
                <p className="mt-2 text-xs text-muted-foreground">预算按提交时的图片报价拦截。质检、商品分析、检索及后续人工补图费用另计，实际费用以服务商账单为准。</p>
              </details>
            </fieldset>

          <div className="flex shrink-0 flex-col gap-2 border-t bg-background/95 px-3 py-2 sm:flex-row sm:items-center">
            <div className="flex min-w-0 flex-1 items-center gap-3">
              <div className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-full ${currentIssues.length ? 'bg-amber-500/10 text-amber-600' : 'bg-emerald-500/10 text-emerald-600'}`}>
                {currentIssues.length ? <AlertTriangle className="h-4 w-4" /> : <CheckCircle2 className="h-4 w-4" />}
              </div>
              <div className="min-w-0 text-sm">
                <details>
                  <summary className="cursor-pointer font-medium">预计生成 {currentEstimate} 张 · 查看图位</summary>
                  {currentPlan.map((row) => <p key={row.platform} className="text-xs">{row.label} · {row.slots.map((slot) => GENERATION_OUTPUT_LABELS[slot]).join('、') || '无图位'}</p>)}
                </details>
                <p className="truncate text-xs text-muted-foreground">{currentIssues[0] || `${imageModel} · ${aspectRatio === 'auto' ? '跟随平台比例' : aspectRatio} · ${imageSize}`}</p>
              </div>
            </div>
            <div className="flex gap-2">
              <Button type="button" variant="outline" disabled={!hydrated || submitting || editingDraft?.receipt?.state === 'unknown'} onClick={saveDraft}>{editingDraftId ? '保存修改' : '加入待生成清单'}</Button>
              <Button type="button" disabled={!hydrated || submitting} onClick={submitCurrent}>{submitting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}{editingDraft?.receipt?.state === 'unknown' ? '查回执并继续' : '立即生成'}</Button>
            </div>
          </div>
          </section>
        </main>
      </div>

      <Dialog open={draftManagerOpen} onOpenChange={setDraftManagerOpen}>
        <DialogContent className="max-h-[92dvh] max-w-2xl overflow-y-auto">
          <DialogHeader><DialogTitle>待生成清单 · {drafts.length} 个商品</DialogTitle></DialogHeader>
          {selectedDrafts.length > 0 && <details className="rounded-md border p-2 text-sm">
            <summary className="cursor-pointer">批量应用平台或模板 · {bulkDrafts.length} 款可编辑</summary>
            <fieldset className="mt-2 flex flex-wrap gap-2" disabled={submitting || !bulkDrafts.length}>
              <legend className="text-muted-foreground">选中的平台将替换各款原平台。留空则保留原配置。</legend>
              {PLATFORM_OPTIONS.map(({ value, label }) => <label key={value} className="flex gap-1"><input type="checkbox" checked={bulkPlatforms.includes(value)} onChange={(event) => { setShowBulkDiff(false); setBulkPlatforms((current) => event.target.checked ? [...current, value] : current.filter((item) => item !== value)) }} />{label}</label>)}
            </fieldset>
            <div className="mt-2 flex flex-wrap items-end gap-2">
              <label className="grid gap-1">输出模板<select className="h-8 rounded-md border bg-background px-2" value={bulkTemplate} onChange={(event) => { setShowBulkDiff(false); setBulkTemplate(event.target.value) }}><option value="">保留原图型</option><option value="main">主图</option><option value="main_detail">主图与详情</option></select></label>
              <Button type="button" size="sm" variant="outline" disabled={submitting || !bulkDrafts.length || (!bulkPlatforms.length && !bulkTemplate)} onClick={() => setShowBulkDiff(true)}>预览差异</Button>
            </div>
            {showBulkDiff && <div className="mt-2 space-y-2">
              <ul className="max-h-28 space-y-1 overflow-y-auto text-xs">{bulkDrafts.map(({ before, sku }) => <li key={before.id}>{sku.sku_id || '未填编码'} · {before.sku.target_platforms} → {sku.target_platforms} · {before.sku.output_types.join('、')} → {sku.output_types.join('、')} · 模型 {before.imageModel}{getSkuIssues(sku).length ? ` · ${getSkuIssues(sku).join('、')}` : ''}</li>)}</ul>
              <div className="flex gap-2"><Button type="button" size="sm" onClick={applyBulk}>应用到所选草稿</Button><Button type="button" size="sm" variant="outline" onClick={() => setShowBulkDiff(false)}>取消</Button></div>
            </div>}
          </details>}
          {selectedDrafts.length > 0 && <details className="rounded-md border p-2 text-sm">
            <summary className="cursor-pointer">所选草稿的费用与预算</summary>
            <div className="mt-2 flex flex-wrap items-end gap-2">
              <label className="grid gap-1">全批图片预算 USD <input type="number" min="0.01" max="100000" step="0.01" value={bulkBudget} onChange={(event) => setBulkBudget(event.target.value)} className="w-40 rounded border bg-background p-1" /></label>
              <Button size="sm" variant="outline" disabled={bulkQuoteBusy || !quotableDrafts.length || submitting} onClick={() => void requestSelectionQuote()}>{bulkQuoteBusy ? '估算中' : '估算所选草稿'}</Button>
            </div>
            {!!selectionQuotes.length && <p role="status" className="mt-2">有报价 {knownQuotes.length} 款，预估 USD {selectionMinimum}–{selectionMaximum}。费用未知 {unknownQuotes} 款。待核实或缺少内容的草稿 {selectedDrafts.length - quotableDrafts.length} 款。质检费用未计入，最多 {selectionQuotes.reduce((total, quote) => total + quote.maximum_output_audits, 0)} 次单图质检。</p>}
          </details>}
          {success && <p role="status" className="text-sm">{success}</p>}
          <div className="grid max-h-[52dvh] gap-2 overflow-y-auto py-1 sm:grid-cols-2" aria-label="待生成商品">
            {drafts.map((draft) => draftCard(draft, false))}
            {drafts.length === 0 && <p className="col-span-full p-4 text-sm text-muted-foreground">当前没有待生成商品。已受理的任务已移到下方历史记录，不会再次提交。</p>}
          </div>
          {acceptedDrafts.length > 0 && <details className="rounded-md border p-2 text-sm">
            <summary className="cursor-pointer select-none font-medium">历史记录（{acceptedDrafts.length}）· 已受理任务</summary>
            <p className="mt-2 text-xs text-muted-foreground">默认收起。展开可查看本地保留的已受理任务，并进入任务详情；历史任务不会加入当前待生成清单。</p>
            <ul className="mt-2 max-h-48 space-y-2 overflow-y-auto">
              {acceptedDrafts.map((draft) => draft.receipt?.state === 'accepted' && (
                <li key={draft.id} className="flex items-center justify-between gap-2 rounded-lg border p-2.5">
                  <span className="min-w-0 truncate">{draft.sku.sku_id || '未命名 SKU'} · {draft.sku.product_name || '未命名商品'} · 已受理</span>
                  <Link href={`/tasks?jobId=${draft.receipt.jobId}`} className="shrink-0 text-primary underline">查看任务</Link>
                </li>
              ))}
            </ul>
          </details>}
          <div className="flex items-center justify-between border-t pt-3">
            <label className="flex cursor-pointer items-center gap-2 text-sm text-muted-foreground"><input type="checkbox" checked={drafts.length > 0 && selectedDrafts.length === drafts.length} onChange={(event) => setSelectedDraftIds(event.target.checked ? drafts.map((draft) => draft.id) : [])} className="h-4 w-4 rounded border-input accent-primary" />已选 {selectedDrafts.length} 个，共生成 {selectedDrafts.reduce((sum, draft) => sum + plannedImageCount(draft.sku.target_platforms, draft.sku.output_types, draft.sku.skipped_image_slots), 0)} 张</label>
            <Button type="button" disabled={submitting || bulkQuoteBusy || selectedDrafts.length === 0} onClick={submitSelection}>{submitting ? <Loader2 className="mr-2 h-4 w-4 animate-spin" /> : null}提交生成</Button>
          </div>
        </DialogContent>
      </Dialog>
      <Dialog open={reuseDrafts !== null} onOpenChange={(open) => { if (!open) setReuseDrafts(null) }}>
        <DialogContent className="max-w-xl">
          <DialogHeader><DialogTitle>选择要沿用的商品</DialogTitle></DialogHeader>
          <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={reuseSelected.length === reuseDrafts?.length} onChange={(event) => setReuseSelected(event.target.checked ? (reuseDrafts ?? []).map((item) => item.id) : [])} />全选</label>
          <div className="max-h-[52vh] space-y-2 overflow-y-auto">
            {reuseDrafts?.map((draft) => {
              const missingImage = !draft.sku.product_image_url || unavailableImages.includes(draft.id)
              const unavailableModel = !imageModels.some((model) => model.alias === draft.imageModel)
              return (
                <label key={draft.id} className="flex items-center gap-3 rounded-md border p-2 text-sm">
                  <input type="checkbox" checked={reuseSelected.includes(draft.id)} onChange={(event) => setReuseSelected((current) => event.target.checked ? [...current, draft.id] : current.filter((id) => id !== draft.id))} />
                  {!missingImage && <img src={draft.sku.product_image_url} alt="" className="h-10 w-10 rounded object-cover" onError={() => setUnavailableImages((current) => [...current, draft.id])} />}
                  <span className="min-w-0 break-words">{draft.sku.sku_id} · {draft.sku.product_name}<br /><span className="text-xs text-muted-foreground">{draft.imageModel}{unavailableModel ? '（当前不可选，请修改）' : ''} · {draft.aspectRatio} · {draft.imageSize} · {draft.priority}{missingImage ? ' · 原图需要补传' : ''}</span></span>
                </label>
              )
            })}
          </div>
          <Button type="button" disabled={!hydrated || !reuseSelected.length} onClick={() => {
            const selected = (reuseDrafts ?? []).filter((draft) => reuseSelected.includes(draft.id))
            const added = selected.filter((draft) => persistDraft(unavailableImages.includes(draft.id)
              ? { ...draft, sku: { ...draft.sku, product_image_url: '', source_product_id: null } }
              : draft))
            if (added.length === selected.length) {
              setReuseDrafts(null)
              setDraftManagerOpen(true)
            }
          }}>加入待生成清单</Button>
        </DialogContent>
      </Dialog>
    </div>
  )
}
