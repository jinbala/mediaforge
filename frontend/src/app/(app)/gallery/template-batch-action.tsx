'use client'

import { useRef, useState } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { api } from '@/lib/api'
import { galleryApi, isGalleryTemplate, newTemplateBatchRequest, templateResultStatus, TEMPLATE_BATCH_LIMIT, TEMPLATE_DIRECTION_LIMIT, TEMPLATE_PRODUCT_LIMITS, type TemplateBatchProduct, type TemplateBatchRequest, type TemplateBatchResult, type TemplateModelPreference } from '@/lib/gallery-api'
import { recolorError, type GalleryItem } from '@/lib/recolor-api'

const PRODUCT_PHOTO_TYPES = ['image/jpeg', 'image/png', 'image/webp']
const PRODUCT_PHOTO_MAX_BYTES = 16 * 1024 * 1024
const DEFAULT_CATEGORY = '服装'
const MODEL_CHOICES = [
  { value: 'female', label: '女模特' },
  { value: 'male', label: '男模特' },
  { value: 'auto', label: '自动' },
] satisfies { value: TemplateModelPreference; label: string }[]

type ProductDraft = Omit<TemplateBatchProduct, 'model_preference'> & { model_preference: TemplateModelPreference | null }

type Batch = {
  templates: GalleryItem[]
  direction: string
  product: ProductDraft
  results: Map<string, TemplateBatchResult>
  request?: TemplateBatchRequest
}

export function TemplateBatchAction({ visible, selection, trashedTemplateIds, onQueued }: {
  visible: boolean; selection: GalleryItem[]; trashedTemplateIds: ReadonlySet<string>; onQueued: (assetIds: string[]) => void
}) {
  const [open, setOpen] = useState(false)
  const [batch, setBatch] = useState<Batch>()
  const [alreadyTracked, setAlreadyTracked] = useState<Set<string>>(() => new Set())
  const [operation, setOperation] = useState<'submit' | 'lookup' | null>(null)
  const [receiptMissing, setReceiptMissing] = useState(false)
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState('')
  const uploadAttempt = useRef(0)
  const uploadInput = useRef<HTMLInputElement>(null)
  const [error, setError] = useState('')
  const busy = operation !== null
  const templates = selection.filter((item) => isGalleryTemplate(item) && !alreadyTracked.has(item.id) && !trashedTemplateIds.has(item.id))
  const isReceipt = Boolean(batch?.results.size)
  const requestBlocked = batch?.request?.assetIds.some((id) => trashedTemplateIds.has(id)) ?? false
  const retryTemplates = batch?.templates.filter((item) => {
    const result = batch.results.get(item.id)
    return !trashedTemplateIds.has(item.id) && (!result || templateResultStatus(result) === 'failed')
  }) ?? []
  const fieldsLocked = busy || Boolean(batch?.request) || isReceipt
  const modelPreference = batch?.product.model_preference
  const product: TemplateBatchProduct | undefined = batch && modelPreference ? {
    image_url: batch.product.image_url,
    sku_id: batch.product.sku_id.trim(),
    product_name: batch.product.product_name.trim(),
    category: batch.product.category.trim() || DEFAULT_CATEGORY,
    model_preference: modelPreference,
    hide_model_face: batch.product.hide_model_face,
  } : undefined
  const canSubmit = visible && !requestBlocked && !busy && !uploading && retryTemplates.length > 0 && Boolean(
    batch?.request || (product?.image_url && product.sku_id && product.product_name),
  )

  function start() {
    setBatch({
      templates, direction: '', results: new Map(),
      product: { image_url: '', sku_id: '', product_name: '', category: DEFAULT_CATEGORY, model_preference: null, hide_model_face: false },
    })
    setError('')
    setReceiptMissing(false)
    setUploadError('')
    setOpen(true)
  }

  function close() {
    if (busy) return
    uploadAttempt.current++
    setUploading(false)
    setOpen(false)
  }

  function updateProduct(updates: Partial<ProductDraft>) {
    setBatch((current) => current && { ...current, product: { ...current.product, ...updates } })
  }

  async function uploadProductPhoto(file?: File) {
    if (!file || fieldsLocked || uploading) return
    updateProduct({ image_url: '' })
    setUploadError('')
    if (!PRODUCT_PHOTO_TYPES.includes(file.type)) {
      setUploadError('请选择 JPEG、PNG 或 WebP 格式的图片。')
      return
    }
    if (file.size === 0 || file.size > PRODUCT_PHOTO_MAX_BYTES) {
      setUploadError('请选择非空且不超过 16 MiB 的图片。')
      return
    }
    const attempt = ++uploadAttempt.current
    setUploading(true)
    try {
      const { url } = await api.upload(file)
      if (typeof url !== 'string' || !url.trim()) throw new Error('未收到图片地址，请重新上传。')
      if (attempt === uploadAttempt.current) updateProduct({ image_url: url })
    } catch (cause) {
      if (attempt === uploadAttempt.current) {
        setUploadError(cause instanceof DOMException && cause.name === 'TimeoutError'
          ? '上传超时，请重新选择图片。'
          : recolorError(cause))
      }
    } finally {
      if (attempt === uploadAttempt.current) setUploading(false)
    }
  }

  function applyReceipt(current: Batch, results: TemplateBatchResult[]) {
    const merged = new Map(current.results)
    for (const result of results) merged.set(result.asset_id, result)
    setBatch({ ...current, request: undefined, results: merged })
    const tracked = results.filter((item) => templateResultStatus(item) === 'tracked')
    if (tracked.length) setAlreadyTracked((current) => new Set([...current, ...tracked.map((item) => item.asset_id)]))
    onQueued(results.filter((item) => templateResultStatus(item) === 'queued').map((item) => item.asset_id))
  }

  async function submit() {
    if (!batch || !canSubmit || !product) return
    const request = batch.request ?? newTemplateBatchRequest(retryTemplates.map((item) => item.id), batch.direction.trim(), product)
    const lockedBatch = { ...batch, product: request.product, direction: request.direction }
    setOperation('submit')
    setError('')
    setReceiptMissing(false)
    setBatch({ ...lockedBatch, request })
    let results: TemplateBatchResult[]
    try {
      results = await galleryApi.generate(request)
    } catch (cause) {
      setError(`提交结果尚未确认：${recolorError(cause)}`)
      return
    } finally {
      setOperation(null)
    }
    applyReceipt(lockedBatch, results)
  }

  async function lookupReceipt() {
    if (!batch?.request || !visible || busy) return
    setOperation('lookup')
    setError('')
    setReceiptMissing(false)
    let results: TemplateBatchResult[] | null
    try {
      results = await galleryApi.lookupTemplateReceipt(batch.request)
    } catch (cause) {
      setError(`查询回执失败：${recolorError(cause)}`)
      return
    } finally {
      setOperation(null)
    }
    if (results === null) setReceiptMissing(true)
    else applyReceipt(batch, results)
  }

  if (!visible) return null

  const receiptLabel = batch?.request ? '查看待确认的提交' : '查看上次提交结果'
  return <>
    <div className="flex flex-wrap items-center gap-2">
      <Button size="sm" disabled={!templates.length || templates.length > TEMPLATE_BATCH_LIMIT || Boolean(batch?.request)} onClick={start}>
        批量生成相似图{templates.length > 0 && `（${templates.length} 张）`}
      </Button>
      {(isReceipt || batch?.request) && <Button size="sm" variant="outline" onClick={() => setOpen(true)}>{receiptLabel}</Button>}
      <p className="text-xs text-muted-foreground">
        {templates.length > TEMPLATE_BATCH_LIMIT ? `请减少所选模板，每次最多 ${TEMPLATE_BATCH_LIMIT} 张。` : `每次最多 ${TEMPLATE_BATCH_LIMIT} 张模板。`}
        {selection.length > templates.length && ` 另有 ${selection.length - templates.length} 张不支持用作模板或已有待处理任务，将跳过。`}
      </p>
    </div>
    <Dialog open={open} onOpenChange={(next) => {
      if (next) setOpen(true)
      else close()
    }}>
      {batch && <DialogContent className="max-h-[90dvh] w-11/12 max-w-2xl overflow-y-auto rounded-lg p-4 sm:p-6" onCloseAutoFocus={(event) => {
        event.preventDefault()
        document.getElementById('gallery-batch-selection')?.focus()
      }}>
        <DialogHeader>
          <DialogTitle>{isReceipt ? '相似图任务提交结果' : '确认批量生成相似图'}</DialogTitle>
          <DialogDescription>上传 1 张自己的商品底图，供本批 {batch.templates.length} 张样式参考图共用。每张参考图分别生成 1 张新图。</DialogDescription>
        </DialogHeader>
        <section className="space-y-3 rounded-lg border p-3" aria-labelledby="gallery-template-product">
          <h2 id="gallery-template-product" className="text-sm font-semibold">我的商品底图（必需）</h2>
          <div className="grid gap-3 sm:grid-cols-[auto_minmax(0,1fr)] sm:items-start">
            {batch.product.image_url
              ? <img src={batch.product.image_url} alt="已上传的商品底图" className="aspect-square w-28 rounded-md border bg-muted object-contain" />
              : <div className="flex aspect-square w-28 items-center justify-center rounded-md border border-dashed bg-muted/40 text-xs text-muted-foreground">暂无商品底图</div>}
            <div className="min-w-0 space-y-1">
              {!fieldsLocked && <>
                <Button type="button" variant="outline" size="sm" disabled={uploading} aria-describedby="gallery-template-photo-hint" onClick={() => uploadInput.current?.click()}>
                  {batch.product.image_url ? '更换商品底图' : '上传商品底图'}
                </Button>
                <input ref={uploadInput} type="file" accept={PRODUCT_PHOTO_TYPES.join(',')} className="hidden" onChange={(event) => {
                  const file = event.currentTarget.files?.[0]
                  event.currentTarget.value = ''
                  void uploadProductPhoto(file)
                }} />
                <p id="gallery-template-photo-hint" className="text-xs text-muted-foreground">仅限 1 张 JPEG、PNG 或 WebP，最大 16 MiB。</p>
              </>}
              <p role="status" className="text-xs text-muted-foreground">
                {uploading ? '正在上传商品底图…' : batch.product.image_url ? '已上传，所有样式参考图都将使用这张商品底图。' : null}
              </p>
              {uploadError && <p role="alert" className="break-words text-sm text-destructive">上传失败：{uploadError}</p>}
            </div>
          </div>
          <div className="grid gap-3 sm:grid-cols-3">
            <div className="min-w-0 space-y-1">
              <label htmlFor="gallery-template-sku" className="text-sm font-medium">目标商品 SKU（必填）</label>
              <Input id="gallery-template-sku" value={batch.product.sku_id} maxLength={TEMPLATE_PRODUCT_LIMITS.sku_id} required readOnly={fieldsLocked} onChange={(event) => updateProduct({ sku_id: event.target.value })} />
            </div>
            <div className="min-w-0 space-y-1">
              <label htmlFor="gallery-template-name" className="text-sm font-medium">商品名称（必填）</label>
              <Input id="gallery-template-name" value={batch.product.product_name} maxLength={TEMPLATE_PRODUCT_LIMITS.product_name} required readOnly={fieldsLocked} onChange={(event) => updateProduct({ product_name: event.target.value })} />
            </div>
            <div className="min-w-0 space-y-1">
              <label htmlFor="gallery-template-category" className="text-sm font-medium">商品类别</label>
              <Input id="gallery-template-category" value={batch.product.category} maxLength={TEMPLATE_PRODUCT_LIMITS.category} placeholder={`默认：${DEFAULT_CATEGORY}`} readOnly={fieldsLocked} onChange={(event) => updateProduct({ category: event.target.value })} />
            </div>
          </div>
        </section>
        <fieldset disabled={fieldsLocked} aria-describedby="gallery-template-model-hint" className="space-y-2 rounded-lg border px-3 pb-3">
          <legend className="px-1 text-sm font-semibold">本批模特偏好（必选）</legend>
          <p id="gallery-template-model-hint" className="text-xs text-muted-foreground">
            此设置适用于本批全部 {batch.templates.length} 张新图中需要模特的画面，参考图不会覆盖你的选择。{fieldsLocked && '重试沿用本批设置。'}
          </p>
          <div className="flex flex-wrap gap-x-4 gap-y-1">
            {MODEL_CHOICES.map(({ value, label }) => <label key={value} className="flex min-h-8 items-center gap-2 text-sm">
              <input type="radio" name="gallery-template-model" value={value} required checked={batch.product.model_preference === value}
                onChange={() => updateProduct({ model_preference: value })} className="h-4 w-4 accent-primary" />
              {label}
            </label>)}
          </div>
          <label className="flex min-h-8 items-center gap-2 text-sm">
            <input type="checkbox" checked={batch.product.hide_model_face} aria-describedby="gallery-template-face-hint"
              onChange={(event) => updateProduct({ hide_model_face: event.currentTarget.checked })} className="h-4 w-4 accent-primary" />
            不露脸
          </label>
          <p id="gallery-template-face-hint" className="text-xs text-muted-foreground">可与任一模特选项同时使用。</p>
        </fieldset>
        <section className="space-y-2" aria-labelledby="gallery-template-references">
          <h2 id="gallery-template-references" className="text-sm font-semibold">样式参考图（{batch.templates.length} 张）</h2>
          <p className="text-xs text-muted-foreground">以下图库图片仅供样式参考，不作为商品底图。</p>
          <ul className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {batch.templates.map((item, index) => {
              const result = batch.results.get(item.id)
              return <li key={item.id} className="min-w-0 space-y-1 rounded-md border p-2 text-xs">
                <img src={item.file_url} alt={`样式参考图 ${index + 1}`} className="aspect-square w-full rounded bg-muted object-contain" />
                <p className="font-medium">参考图 {index + 1}</p>
                <p className="truncate text-muted-foreground" title={item.output_type}>{item.output_type}</p>
                {trashedTemplateIds.has(item.id) && <p className="text-muted-foreground">已移入回收站，不可用于生成。</p>}
                {result?.job_id && <Link className="inline-block text-primary underline underline-offset-2" href={`/tasks?jobId=${encodeURIComponent(result.job_id)}`} target="_blank" rel="noreferrer">
                  已创建 · 查看任务<span className="sr-only">（参考图 {index + 1}，在新标签页打开）</span>
                </Link>}
                {result && (result.error !== null || !result.job_id) && <p className="break-words text-destructive">
                  {result.error || '未创建任务'}{result.job_id ? '。请打开上方任务链接，在原任务中对该图位补生成。' : ''}
                </p>}
              </li>
            })}
          </ul>
        </section>
        {(!isReceipt || batch.direction) && <div className="space-y-1">
          <label htmlFor="gallery-template-direction" className="text-sm font-medium">统一调整要求（可选）</label>
          <textarea id="gallery-template-direction" value={batch.direction} maxLength={TEMPLATE_DIRECTION_LIMIT} rows={3} readOnly={fieldsLocked}
            onChange={(event) => {
              const direction = event.target.value
              setBatch((current) => current && { ...current, direction })
            }} aria-describedby="gallery-template-direction-hint"
            className="w-full rounded-md border bg-background p-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            placeholder="例如：提亮画面，背景改为浅灰色" />
          <p id="gallery-template-direction-hint" className="text-xs text-muted-foreground">应用于本批生成的每张新图。{batch.direction.length} / {TEMPLATE_DIRECTION_LIMIT}</p>
        </div>}
        {requestBlocked && <p role="alert" className="text-sm text-destructive">上次提交中有参考图已移入回收站。还原前不能原样重试，但可以查询旧回执，不会创建任务。</p>}
        {error && <p role="alert" className="break-words text-sm text-destructive">{error}</p>}
        {receiptMissing && <p role="status" className="text-sm text-muted-foreground">
          暂未找到回执，上次请求可能仍在处理。请稍后再查，或{requestBlocked ? '还原参考图后' : ''}原样重试。若放弃上次请求并开始新批次，可能创建重复任务。
        </p>}
        {isReceipt && <p role="status" className="text-sm text-muted-foreground">
          已确认创建 {[...batch.results.values()].filter((result) => result.job_id !== null).length} 个任务。{retryTemplates.length > 0 && !batch.request && ` 还有 ${retryTemplates.length} 张可沿用本批商品底图与模特设置重试。`}
        </p>}
        <DialogFooter className="gap-2 sm:space-x-0">
          <Button variant="outline" disabled={busy} onClick={close}>{isReceipt || batch.request ? '关闭' : '取消'}</Button>
          {batch.request && receiptMissing && <Button variant="outline" disabled={busy} onClick={() => { close(); setBatch(undefined) }}>放弃上次请求并重新选择</Button>}
          {batch.request && <Button variant={requestBlocked ? 'default' : 'outline'} disabled={busy} onClick={() => void lookupReceipt()}>
            {operation === 'lookup' ? '正在查询…' : '查询旧回执（不创建任务）'}
          </Button>}
          {!requestBlocked && retryTemplates.length > 0 && <Button disabled={!canSubmit} onClick={() => void submit()}>
            {operation === 'submit' ? '正在提交…' : batch.request ? '原样重试提交' : isReceipt ? `仅重试失败的 ${retryTemplates.length} 张` : `确认提交 ${retryTemplates.length} 张`}
          </Button>}
        </DialogFooter>
      </DialogContent>}
    </Dialog>
  </>
}
