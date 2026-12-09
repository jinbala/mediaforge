import { useEffect, useRef, useState, type FormEvent } from 'react'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import {
  buildStyleRequest, countSourceJobs, emptyStyleDraft, getDraftSku, isReferenceImage, referenceUrl,
  setStyleReference, SKU_540_REQUIREMENT, SOURCE_PRIORITY, styleTaskDestination, toggleStyleTarget,
  type SourceImage, type StyleDraft, type StyleJob,
} from '@/lib/style-unify'
import { newStyleIdempotencyKey, STYLE_GALLERY_PAGE_SIZE, styleError, styleUnifyApi } from '@/lib/style-unify-api'

import { StyleAlert, styleDate, StylePhoto } from './presentation'
import { StyleFolderBar, StyleFolderOptions, styleFolderSelectClass, type StyleFolderControls } from './style-folders'

export function StyleForm({ active, controls, folder, onFolder, revision, onCreated }: {
  active: boolean; controls: StyleFolderControls; folder: string; onFolder: (folder: string) => void; revision: number
  onCreated: (job: StyleJob) => void
}) {
  const [draft, setDraft] = useState(emptyStyleDraft)
  const [destinationOverride, setDestinationOverride] = useState('')
  const [operation, setOperation] = useState<'upload' | 'create' | null>(null)
  const [error, setError] = useState<{ kind: 'upload' | 'create'; message: string }>()
  const locked = useRef(false)
  const createKeys = useRef(new Map<string, string>())
  const sku = getDraftSku(draft)
  const sourceJobCount = countSourceJobs(draft)
  const destination = styleTaskDestination(folder, destinationOverride, controls.folders)
  const payload = buildStyleRequest(draft, destination)

  async function perform(kind: NonNullable<typeof operation>, action: () => Promise<void>) {
    if (locked.current) return
    locked.current = true
    setOperation(kind)
    setError(undefined)
    try { await action() }
    catch (cause) { setError({ kind, message: styleError(cause) }) }
    finally { locked.current = false; setOperation(null) }
  }

  function create() {
    if (!payload) return
    void perform('create', async () => {
      const signature = JSON.stringify(payload)
      const key = createKeys.current.get(signature) ?? newStyleIdempotencyKey()
      createKeys.current.set(signature, key)
      onCreated(await styleUnifyApi.create(payload, key))
    })
  }

  return <fieldset disabled={Boolean(operation)} className="min-w-0 space-y-5">
    <section className="space-y-3 rounded-xl border bg-card p-3 sm:p-4" aria-labelledby="style-setup-title">
      <h2 id="style-setup-title" className="font-semibold">1. 确定标准图和修图目标</h2>
      <p className="text-sm text-muted-foreground">从下方图库直接指定一张同 SKU 标准图，或上传同款标准图。标准图不会进入修图目标。切换文件夹、搜索和翻页都不会清除已选图片。</p>
      <div className="grid gap-4 lg:grid-cols-[minmax(12rem,1fr)_2fr]">
        <div className="space-y-2">
          {draft.reference ? <div className="max-w-40"><StylePhoto url={referenceUrl(draft.reference)} label="已选标准图" /></div> : null}
          <div className="space-y-2">
            <label htmlFor="style-reference-upload" className="block text-sm font-medium">上传同款标准图（选填）</label>
            <Input id="style-reference-upload" type="file" accept="image/*" onChange={(event) => {
              const file = event.currentTarget.files?.[0]
              event.currentTarget.value = ''
              if (!file) return
              void perform('upload', async () => {
                const url = await styleUnifyApi.upload(file)
                setDraft((current) => setStyleReference(current, { kind: 'upload', url }))
              })
            }} />
            {operation === 'upload' && <p role="status" className="text-sm">正在上传标准图…</p>}
            {error?.kind === 'upload' && <StyleAlert>{error.message}</StyleAlert>}
            {draft.reference && <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span className="break-all">{draft.reference.kind === 'gallery'
                ? draft.reference.image.kind === 'uploaded'
                  ? `本地导入图片 · ${draft.reference.image.original_name ?? draft.reference.image.sku_id}`
                  : `图库 · 任务 ${draft.reference.image.job_id}`
                : draft.reference.originalName ? `本地导入图片 · ${draft.reference.originalName}` : '已上传的标准图'}</span>
              <Button type="button" size="sm" variant="ghost" onClick={() => setDraft((current) => setStyleReference(current, null))}>移除标准图</Button>
            </div>}
          </div>
        </div>
        <div className="space-y-3">
          <p role="status" className="break-words text-sm">{sku ? `SKU ${sku} · 已选 ${draft.targets.length} 张修图目标，涉及 ${sourceJobCount} 个来源任务` : '请在图库手动选取同一 SKU 的修图目标。'}</p>
          {draft.targets.length > 0 && <fieldset className="space-y-2">
            <legend className="text-sm font-medium">指定一张作为试修图</legend>
            <ul className="grid gap-2 sm:grid-cols-2">
              {draft.targets.map((image, index) => <li key={image.id} className="grid min-w-0 grid-cols-[3.25rem_minmax(0,1fr)_auto] items-center gap-2 rounded-md border p-2">
                <StylePhoto url={image.file_url} label={`目标 ${index + 1}`} />
                <label className="flex min-w-0 items-center gap-2 text-sm">
                  <input type="radio" name="style-trial" checked={draft.trialId === image.id} onChange={() => setDraft((current) => ({ ...current, trialId: image.id }))} />
                  <span className="min-w-0">试修图 {index + 1}<span className="block truncate text-xs text-muted-foreground" title={image.job_id ?? ''}>任务 {image.job_id}</span></span>
                </label>
                <Button type="button" size="sm" variant="ghost" aria-label={`移除目标 ${index + 1}`} onClick={() => setDraft((current) => toggleStyleTarget(current, image))}>移除</Button>
              </li>)}
            </ul>
          </fieldset>}
          {sourceJobCount > 1 && <label className="flex items-start gap-2 rounded-md border p-3 text-sm">
            <input type="checkbox" className="mt-0.5" checked={draft.confirmed} onChange={(event) => setDraft({ ...draft, confirmed: event.target.checked })} />
            <span>我已核对：跨任务选择的图片（含图库标准图）为同一 SKU 的同一实际商品。</span>
          </label>}
        </div>
      </div>
    </section>

    <SourceGallery active={active} sku={sku} draft={draft} controls={controls} folder={folder} revision={revision} onFolder={onFolder}
      onTarget={(image) => setDraft((current) => toggleStyleTarget(current, image))}
      onReference={(image) => setDraft((current) => setStyleReference(current, image.kind === 'uploaded'
        ? { kind: 'upload', url: image.file_url, originalName: image.original_name ?? image.sku_id }
        : { kind: 'gallery', image }))} />

    <section className="space-y-3 rounded-xl border bg-card p-3 sm:p-4" aria-labelledby="style-requirements-title">
      <h2 id="style-requirements-title" className="font-semibold">2. 补充要求并提交试修</h2>
      <p className="text-sm text-muted-foreground">{SOURCE_PRIORITY}</p>
      {sku === '540' && <div className="flex flex-wrap items-center gap-2 rounded-md border bg-muted/50 p-3 text-sm">
        <span>{SKU_540_REQUIREMENT}</span>
        <Button type="button" size="sm" variant="outline" disabled={draft.requirements.includes(SKU_540_REQUIREMENT)} onClick={() => setDraft((current) => ({
          ...current, requirements: [current.requirements.trim(), SKU_540_REQUIREMENT].filter(Boolean).join('\n'),
        }))}>填入圆形抽绳要求</Button>
      </div>}
      <label htmlFor="style-requirements" className="block text-sm font-medium">补充修图要求（选填）</label>
      <textarea id="style-requirements" rows={3} value={draft.requirements} onChange={(event) => setDraft({ ...draft, requirements: event.target.value })}
        className="block w-full rounded-md border border-input bg-background p-2 text-sm focus-visible:outline focus-visible:outline-primary" placeholder="例如：只修正扣具形状，保留原图镜头与背景。" />
      <div className="max-w-md space-y-1.5">
        <label htmlFor="style-task-destination" className="block text-sm font-medium">任务保存到</label>
        <select id="style-task-destination" className={styleFolderSelectClass} value={destinationOverride ? destination ?? 'unfiled' : ''}
          onChange={(event) => setDestinationOverride(event.target.value)} aria-describedby="style-task-destination-help">
          <option value="">随来源文件夹（{controls.folders?.find(({ id }) => id === folder)?.name ?? '未归档'}）</option>
          <StyleFolderOptions folders={controls.folders} />
        </select>
        <p id="style-task-destination-help" className="text-xs text-muted-foreground">可以手动更改任务归档位置，不会移动已选的原图。</p>
      </div>
      <p className="text-sm text-muted-foreground">本次只处理指定的一张试修图；其余已选图片在你确认试修合格前不会处理。结果单独保存，不覆盖原图。</p>
      {error?.kind === 'create' && <StyleAlert>{error.message}</StyleAlert>}
      {operation === 'create' && <p role="status" className="text-sm">正在提交试修…</p>}
      <Button type="button" disabled={!payload || Boolean(operation) || Boolean(controls.loading && destination)} onClick={create}>仅提交一张试修</Button>
    </section>
  </fieldset>
}

type GalleryProps = {
  active: boolean
  sku: string
  draft: StyleDraft
  controls: StyleFolderControls
  folder: string
  revision: number
  onFolder: (folder: string) => void
  onTarget: (image: SourceImage) => void
  onReference: (image: SourceImage) => void
}

function SourceGallery({ active, sku, draft, controls, folder, revision, onFolder, onTarget, onReference }: GalleryProps) {
  const [query, setQuery] = useState('')
  const [request, setRequest] = useState({ query: '', offset: 0, folder, revision })
  const [reload, setReload] = useState(0)
  const [result, setResult] = useState<{ key: string; page?: Awaited<ReturnType<typeof styleUnifyApi.gallery>>; error: string }>()
  const offset = request.folder === folder && request.revision === revision ? request.offset : 0
  const searchQuery = request.query
  const key = JSON.stringify([folder, searchQuery, offset, revision, reload])
  const current = result?.key === key ? result : undefined
  const page = current?.page
  const error = current?.error
  const loading = !current

  useEffect(() => {
    if (!active) return
    const controller = new AbortController()
    void styleUnifyApi.gallery(searchQuery, offset, controller.signal, folder).then((page) => {
      if (!controller.signal.aborted) setResult({ key, page, error: '' })
    }).catch((cause) => {
      if (!controller.signal.aborted) setResult({ key, error: styleError(cause) })
    })
    return () => controller.abort()
  }, [active, folder, key, offset, searchQuery])

  function search(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setRequest({ query: query.trim(), offset: 0, folder, revision })
    setReload((value) => value + 1)
  }

  return <section className="min-w-0 space-y-3" aria-labelledby="style-gallery-title">
    <h3 id="style-gallery-title" className="font-semibold">图库</h3>
    <StyleFolderBar controls={controls} filter={folder} allLabel="全部图片" onFilter={(value) => {
      if (value !== folder) { onFolder(value); setRequest({ ...request, folder: value, revision, offset: 0 }) }
    }} />
    <form onSubmit={search} className="flex flex-wrap gap-2">
      <Input type="search" value={query} onChange={(event) => setQuery(event.target.value)} maxLength={120} className="max-w-md" placeholder="搜索 SKU、任务或图片类型" aria-label="搜索图库" />
      <Button type="submit" variant="outline">搜索</Button>
      {sku && <Button type="button" variant="ghost" onClick={() => { setQuery(sku.slice(0, 120)); setRequest({ query: sku.slice(0, 120), offset: 0, folder, revision }) }}>搜索当前 SKU</Button>}
    </form>
    {loading && <p role="status" className="text-sm text-muted-foreground">正在加载图库…</p>}
    {error && <div className="space-y-2"><StyleAlert>{error}</StyleAlert><Button type="button" variant="outline" onClick={() => setReload((value) => value + 1)}>重试加载</Button></div>}
    {!loading && !error && !page?.items.length && <p className="rounded-md border border-dashed p-6 text-center text-sm text-muted-foreground">本页没有匹配的图库图片。</p>}
    {!loading && !error && page && <div className="grid grid-cols-2 gap-3 md:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6">
      {page.items.map((image) => {
        const uploaded = image.kind === 'uploaded'
        const sameSku = uploaded || !sku || image.sku_id === sku
        const standardImage = isReferenceImage(image, draft.reference)
        const selectedReference = draft.reference?.kind === 'gallery'
          ? draft.reference.image.id === image.id
          : uploaded && draft.reference?.kind === 'upload' && draft.reference.url === image.file_url && Boolean(draft.reference.originalName)
        const target = draft.targets.some(({ id }) => image.id === id)
        return <article key={image.id} className="min-w-0 space-y-2 rounded-md border p-2">
          <StylePhoto url={image.file_url} label={uploaded ? `本地导入图片 · ${image.original_name ?? image.sku_id}` : `SKU ${image.sku_id} · ${image.output_type}`} />
          {uploaded
            ? <p className="truncate text-xs text-muted-foreground" title={image.original_name}>本地导入图片 · {image.original_name ?? image.sku_id}</p>
            : <p className="truncate text-xs text-muted-foreground" title={image.job_id ?? ''}>任务 {image.job_id}</p>}
          <p className="text-xs text-muted-foreground">{[image.platform, styleDate(image.created_at)].filter(Boolean).join(' · ')}</p>
          {!uploaded && !sameSku && <p className="text-xs text-muted-foreground">仅可选择同 SKU</p>}
          <div className="flex flex-wrap gap-1">
            {uploaded
              ? <Button type="button" size="sm" variant={selectedReference ? 'secondary' : 'outline'} aria-pressed={selectedReference} disabled={selectedReference} onClick={() => onReference(image)}>{selectedReference ? '已设标准图' : '设为标准图'}</Button>
              : <>
                <Button type="button" size="sm" variant={selectedReference ? 'secondary' : 'outline'} aria-pressed={selectedReference} disabled={!sameSku || selectedReference} onClick={() => onReference(image)}>{selectedReference ? '已设标准图' : '设为标准图'}</Button>
                <Button type="button" size="sm" variant={target ? 'default' : 'outline'} aria-pressed={target} disabled={!sameSku || standardImage} onClick={() => onTarget(image)}>{target ? '已选为目标' : standardImage ? '标准图不可修' : '选作目标'}</Button>
              </>}
          </div>
        </article>
      })}
    </div>}
    {(offset > 0 || page?.hasMore) && <nav aria-label="普通生成图库分页" className="flex flex-wrap items-center justify-center gap-2">
      <Button type="button" size="sm" variant="outline" disabled={loading || offset === 0} onClick={() => setRequest({ ...request, folder, revision, offset: Math.max(0, offset - STYLE_GALLERY_PAGE_SIZE) })}>上一页</Button>
      <span className="text-sm text-muted-foreground">第 {Math.floor(offset / STYLE_GALLERY_PAGE_SIZE) + 1} 页</span>
      <Button type="button" size="sm" variant="outline" disabled={!page?.hasMore} onClick={() => setRequest({ ...request, folder, revision, offset: offset + STYLE_GALLERY_PAGE_SIZE })}>下一页</Button>
    </nav>}
  </section>
}
