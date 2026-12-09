'use client'

import { useEffect, useRef, useState } from 'react'
import { Check, Download, ImageIcon, RefreshCw, Search, UploadCloud } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { api } from '@/lib/api'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { RecolorWorkflow } from '@/components/RecolorWorkflow'
import { galleryApi, galleryItemKey, GALLERY_MOVE_LIMIT, GALLERY_TRASH_FOLDER, type GalleryFolder } from '@/lib/gallery-api'
import { RECOLOR_MAX_SLOTS, recolorError, type GalleryItem, type GalleryKind } from '@/lib/recolor-api'
import { FolderActionDialog, type FolderAction, type FolderChange } from './folder-action-dialog'
import { TemplateBatchAction } from './template-batch-action'
import { TrashActionDialog, type TrashAction } from './trash-action-dialog'
import { FolderImportDialog } from './folder-import-dialog'

const PAGE_SIZE = 24
const FOLDER_VIEW_KEY = 'mediaforge.gallery.folder'
const kinds: [GalleryKind, string][] = [['all', '全部图片'], ['generated', '普通生成'], ['recolor', '复色图片'], ['uploaded', '本地导入']]
const reviewLabels = { approved: '已通过', revise: '已退回', discard: '已弃用' }
type View = { folder: string | null; kind: GalleryKind; search: string; offset: number; jobId?: string }
type Listing = { key: string; offset: number; items: GalleryItem[]; hasMore: boolean; error: string }

type RecolorSourceImage = GalleryItem & { kind: 'generated'; job_id: string }
function isRecolorSource(image: GalleryItem): image is RecolorSourceImage {
  return image.kind === 'generated' && image.job_id !== null
}

function readFolderView() {
  try { return window.localStorage.getItem(FOLDER_VIEW_KEY) } catch { return null }
}

function validFolderView(id: string | null, folders: GalleryFolder[]): string {
  if (id && (id === 'unfiled' || id === GALLERY_TRASH_FOLDER || folders.some((folder) => folder.id === id))) return id
  return 'all'
}

export default function GalleryPage() {
  const [query, setQuery] = useState('')
  const [{ folder, kind, search, offset, jobId }, setView] = useState<View>({ folder: null, kind: 'all', search: '', offset: 0 })
  const [listing, setListing] = useState<Listing>()
  const [revision, setRevision] = useState(0)
  const [folderRevision, setFolderRevision] = useState(0)
  const [folderData, setFolderData] = useState<{ folders: GalleryFolder[]; revision: number; error: string }>({ folders: [], revision: -1, error: '' })
  const [folderAction, setFolderAction] = useState<FolderAction>()
  const [trashAction, setTrashAction] = useState<TrashAction>()
  const [folderNotice, setFolderNotice] = useState('')
  const [folderImportOpen, setFolderImportOpen] = useState(false)
  const [batchSelection, setBatchSelection] = useState<GalleryItem[]>([])
  const [trashSelection, setTrashSelection] = useState<GalleryItem[]>([])
  const [trashedTemplateIds, setTrashedTemplateIds] = useState<Set<string>>(() => new Set())
  const [recolorSelection, setRecolorSelection] = useState<GalleryItem[]>([])
  const [selected, setSelected] = useState<GalleryItem>()
  const filters = useRef<HTMLElement>(null)
  const recolorSku = recolorSelection[0]?.sku_id
  const recolorJobCount = new Set(recolorSelection.map((item) => item.job_id)).size
  const key = JSON.stringify([folder, kind, search, jobId, revision])
  const matching = listing?.key === key ? listing : undefined
  const items = matching?.items ?? []
  const loading = matching?.offset !== offset
  const error = loading ? '' : matching?.error ?? ''
  const activeFolder = folderData.folders.find((entry) => entry.id === folder)
  const folderLoading = folderData.revision !== folderRevision
  const inTrash = folder === GALLERY_TRASH_FOLDER
  const activeSelection = inTrash ? trashSelection : batchSelection
  const setActiveSelection = inTrash ? setTrashSelection : setBatchSelection
  const batchKeys = new Set(activeSelection.map(galleryItemKey))
  const reusableRecolorSelection = batchSelection.length > 0 && batchSelection.length <= RECOLOR_MAX_SLOTS
    && batchSelection.every((item) => item.kind === 'generated' && item.sku_id === batchSelection[0]?.sku_id)

  useEffect(() => {
    const search = query.trim()
    const timer = window.setTimeout(() => setView((current) => current.search === search ? current : { ...current, search, offset: 0 }), 250)
    return () => window.clearTimeout(timer)
  }, [query])

  useEffect(() => {
    const controller = new AbortController()
    const stored = readFolderView()
    galleryApi.folders(controller.signal).then((folders) => {
      if (controller.signal.aborted) return
      setFolderData({ folders, revision: folderRevision, error: '' })
      setView((current) => {
        const next = validFolderView(current.folder ?? stored, folders)
        return current.folder === next ? current : { ...current, folder: next, offset: 0 }
      })
    }).catch((cause) => {
      if (controller.signal.aborted) return
      setFolderData((current) => ({ ...current, revision: folderRevision, error: recolorError(cause) }))
      setView((current) => current.folder === null ? { ...current, folder: validFolderView(stored, []) } : current)
    })
    return () => controller.abort()
  }, [folderRevision])

  useEffect(() => {
    if (folder === null) return
    const controller = new AbortController()
    galleryApi.list(offset, PAGE_SIZE, search, kind, controller.signal, folder, jobId).then((page) => {
      if (controller.signal.aborted) return
      setListing((current) => ({ key, offset, error: '', hasMore: page.has_more,
        items: offset && current?.key === key ? [...current.items, ...page.items] : page.items,
      }))
    }).catch((cause) => {
      if (controller.signal.aborted) return
      setListing((current) => ({ key, offset, items: current?.key === key ? current.items : [], hasMore: false, error: recolorError(cause) }))
    })
    return () => controller.abort()
  }, [offset, search, kind, key, folder, jobId])

  function navigateFolder(folder: string) {
    setView((current) => current.folder === folder ? current : { ...current, folder, offset: 0 })
    if (readFolderView() === folder) return
    try { window.localStorage.setItem(FOLDER_VIEW_KEY, folder) } catch { return }
  }

  function refreshImages() {
    setView((current) => ({ ...current, offset: 0 }))
    setRevision((current) => current + 1)
  }

  async function uploadFolderImage(file: File, folderName: string) {
    const uploaded = await api.uploadGalleryImage(file, folderName)
    navigateFolder(uploaded.folder_id)
  }

  function viewRecolorJob(id: string) {
    setQuery('')
    setView({ folder: 'all', kind: 'recolor', search: '', offset: 0, jobId: id })
    setRevision((current) => current + 1)
    filters.current?.focus()
  }

  function changeFolder(change: FolderChange) {
    if (change.type === 'move') {
      const keys = new Set(change.items.map(galleryItemKey))
      setBatchSelection((current) => current.filter((item) => !keys.has(galleryItemKey(item))))
      setFolderNotice(change.moved ? `已更新 ${change.moved} 张图片的归档位置。` : '所选图片已在目标位置，无需移动。')
      refreshImages()
      return
    }
    if (change.type === 'delete') {
      setFolderData((current) => ({ ...current, folders: current.folders.filter((entry) => entry.id !== change.folder.id) }))
      if (folder === change.folder.id) navigateFolder('unfiled')
      setFolderNotice('已删除文件夹，图片已保留在「未归档」。')
      refreshImages()
      return
    }
    setFolderData((current) => ({ ...current, folders: [
      ...current.folders.filter((entry) => entry.id !== change.folder.id), change.folder,
    ].sort((first, second) => first.name.localeCompare(second.name, 'zh-CN')) }))
    if (change.type === 'create') navigateFolder(change.folder.id)
    setFolderNotice(change.type === 'create' ? '已新建文件夹。' : '已重命名文件夹。')
  }

  function changeTrash(action: TrashAction, changed: number) {
    const keys = new Set(action.items.map(galleryItemKey))
    const keep = (item: GalleryItem) => !keys.has(galleryItemKey(item))
    setBatchSelection((current) => current.filter(keep))
    setTrashSelection((current) => current.filter(keep))
    setRecolorSelection((current) => current.filter(keep))
    setSelected((current) => current && !keep(current) ? undefined : current)
    const generated = action.items.filter((item) => item.kind === 'generated')
    if (generated.length) setTrashedTemplateIds((current) => {
      const next = new Set(current)
      for (const item of generated) {
        if (action.type === 'trash') next.add(item.id)
        else next.delete(item.id)
      }
      return next
    })
    setFolderNotice(action.type === 'trash'
      ? (changed ? `已将 ${changed} 张图片移入回收站。` : '没有新增图片移入回收站。')
      : (changed ? `已还原 ${changed} 张图片。` : '没有图片需要还原。'))
    refreshImages()
  }

  function toggleBatchAsset(item: GalleryItem) {
    setActiveSelection((current) => {
      const key = galleryItemKey(item)
      if (current.some((entry) => galleryItemKey(entry) === key)) return current.filter((entry) => galleryItemKey(entry) !== key)
      return current.length < GALLERY_MOVE_LIMIT ? [...current, item] : current
    })
  }

  function clearQueuedTemplates(assetIds: string[]) {
    const queued = new Set(assetIds)
    setBatchSelection((current) => current.filter((item) => item.kind !== 'generated' || !queued.has(item.id)))
  }

  function toggleRecolorAsset(item: GalleryItem) {
    setRecolorSelection((current) => {
      if (current.some((asset) => asset.id === item.id)) return current.filter((asset) => asset.id !== item.id)
      if (item.kind !== 'generated' || current.length >= RECOLOR_MAX_SLOTS || (current[0] && current[0].sku_id !== item.sku_id)) return current
      return [...current, item]
    })
  }

  function reuseBatchSelectionForRecolor() {
    if (!reusableRecolorSelection) return
    setRecolorSelection(batchSelection)
  }

  function date(value: string | null) {
    if (!value) return '时间未知'
    const parsed = new Date(value)
    return Number.isNaN(parsed.valueOf()) ? '时间未知' : parsed.toLocaleString('zh-CN')
  }

  return <main className="mx-auto max-w-[1480px] space-y-5">
    <header className="flex flex-col gap-3 border-b pb-4 sm:flex-row sm:items-end sm:justify-between">
      <div><p className="text-xs font-semibold uppercase tracking-[0.22em] text-primary">Image gallery</p><h1 className="mt-1 text-2xl font-semibold tracking-tight">图库</h1><p className="mt-1 text-sm text-muted-foreground">{inTrash ? '在回收站中查看和还原已移除的图片。原图文件和关联任务仍保留。' : '查看、归档生成图、复色图和导入图片；本地图片只作为风格参考，不作为商品底图或复色底图。'}</p></div>
      <div className="flex flex-wrap items-center gap-2">{!inTrash && <><RecolorWorkflow onImported={() => {}} onViewGallery={viewRecolorJob} /><Button variant="outline" onClick={() => setFolderImportOpen(true)}><UploadCloud className="mr-2 h-4 w-4" />导入文件夹</Button></>}<Button variant="outline" onClick={() => { refreshImages(); setFolderRevision((current) => current + 1) }}><RefreshCw className="mr-2 h-4 w-4" />刷新</Button></div>
    </header>
    <section className="space-y-3 rounded-lg border p-3" aria-labelledby="gallery-folder-navigation">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 id="gallery-folder-navigation" tabIndex={-1} className="text-sm font-medium">图库文件夹</h2>
        {!inTrash && <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="outline" disabled={folderLoading} onClick={() => setFolderAction({ type: 'create' })}>新建文件夹</Button>
          {activeFolder && <>
            <Button size="sm" variant="outline" disabled={folderLoading} onClick={() => setFolderAction({ type: 'rename', folder: activeFolder })}>重命名文件夹</Button>
            <Button size="sm" variant="outline" className="text-destructive" disabled={folderLoading} onClick={() => setFolderAction({ type: 'delete', folder: activeFolder })}>删除文件夹</Button>
          </>}
        </div>}
      </div>
      <nav className="flex flex-wrap gap-2" aria-label="选择文件夹">
        {[{ id: 'all', name: '全部图库' }, { id: 'unfiled', name: '未归档' }, ...folderData.folders, { id: GALLERY_TRASH_FOLDER, name: '回收站' }].map((entry) => <Button key={entry.id} size="sm" title={entry.name}
          variant={folder === entry.id ? 'default' : 'outline'} aria-pressed={folder === entry.id} className="max-w-full"
          onClick={() => navigateFolder(entry.id)}><span className="truncate">{entry.name}</span></Button>)}
      </nav>
      {!folderLoading && folderData.error && <p role="alert" className="break-words text-sm text-destructive">无法加载文件夹：{folderData.error}</p>}
      {folderNotice && <p role="status" className="text-sm text-muted-foreground">{folderNotice}</p>}
    </section>
    {jobId && <div className="flex flex-wrap items-center gap-2 rounded-md border p-3 text-sm">
      <p role="status" className="break-all">正在查看复色任务：<span className="font-mono">{jobId}</span></p>
      <Button size="sm" variant="ghost" onClick={() => setView((current) => ({ ...current, jobId: undefined, offset: 0 }))}>清除任务筛选</Button>
    </div>}
    <section ref={filters} tabIndex={-1} className="flex flex-col gap-3 sm:flex-row sm:items-center" aria-label="图库筛选">
      <form className="relative min-w-0 flex-1" onSubmit={(event) => { event.preventDefault(); setView((current) => current.search === query.trim() ? current : { ...current, search: query.trim(), offset: 0 }) }}><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><Input value={query} maxLength={120} onChange={(event) => setQuery(event.target.value)} className="pl-9" placeholder="搜索 SKU、任务或图片类型" aria-label="搜索图库" /></form>
      <div className="flex flex-wrap gap-2" role="group" aria-label="图片类型">{kinds.map(([value, label]) => <Button key={value} size="sm" variant={kind === value ? 'default' : 'outline'} aria-pressed={kind === value} onClick={() => setView((current) => current.kind === value ? current : { ...current, kind: value, jobId: value === 'generated' ? undefined : current.jobId, offset: 0 })}>{label}</Button>)}</div>
    </section>
    <section className="space-y-3 rounded-lg border p-3" aria-labelledby="gallery-batch-selection">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-1">
          <h2 id="gallery-batch-selection" tabIndex={-1} className="text-sm font-medium">{inTrash ? '批量还原' : '批量归档 / 生成相似图 / 移入回收站'}</h2>
          <p role="status" className="text-sm text-muted-foreground">批量选中 {activeSelection.length} / {GALLERY_MOVE_LIMIT} 张。点击图片卡片中的整行选择区即可选中；{inTrash ? '回收站与普通图库的选择互不影响。' : '切换筛选不会清空选择，符合条件的选择可直接复用为复色底图。'}</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {!inTrash && <Button size="sm" variant="outline" disabled={!batchSelection.length || folderLoading} onClick={() => setFolderAction({ type: 'move', items: batchSelection })}>移动 / 取消归档</Button>}
          <Button size="sm" variant="outline" className={inTrash ? undefined : 'text-destructive'} disabled={!activeSelection.length}
            onClick={() => setTrashAction({ type: inTrash ? 'restore' : 'trash', items: activeSelection })}>{inTrash ? '批量还原' : '批量移入回收站'}</Button>
          <Button size="sm" variant="ghost" disabled={!activeSelection.length} onClick={() => setActiveSelection([])}>清空批量选择</Button>
        </div>
      </div>
      <TemplateBatchAction visible={!inTrash} selection={batchSelection} trashedTemplateIds={trashedTemplateIds} onQueued={clearQueuedTemplates} />
    </section>
    {!inTrash && <section className="space-y-3 rounded-lg border p-3" aria-label="批量复色选图">
      <h2 className="text-sm font-medium">复色底图</h2>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p role="status" className="min-w-0 break-words text-sm text-muted-foreground">
          {recolorSelection.length ? `已选 SKU ${recolorSku} 的 ${recolorSelection.length} 张底图（来自 ${recolorJobCount} 个任务）。筛选不会清除已选图片。` : `请手动选择同一 SKU 的普通生成图作为复色底图，最多 ${RECOLOR_MAX_SLOTS} 张。`}
          {recolorJobCount > 1 && ' 跨任务时须在方案中确认是同一实际商品。'}
          {recolorSelection.length === RECOLOR_MAX_SLOTS && ` 已达 ${RECOLOR_MAX_SLOTS} 张上限。`}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="outline" disabled={!reusableRecolorSelection} onClick={reuseBatchSelectionForRecolor}>
            复用批量选择{reusableRecolorSelection ? `（${batchSelection.length} 张）` : ''}
          </Button>
          <Button size="sm" variant="ghost" disabled={!recolorSelection.length} onClick={() => setRecolorSelection([])}>清空复色选择</Button>
          <RecolorWorkflow key={recolorSelection.map((asset) => asset.id).join(',')} source={{ sku: recolorSku ?? '', assets: recolorSelection.filter(isRecolorSource) }} onImported={() => {}} onViewGallery={viewRecolorJob} />
        </div>
      </div>
      {recolorSelection.length > 0 && <ul className="flex flex-wrap gap-2" aria-label="已选复色底图">
        {recolorSelection.map((asset, index) => <li key={asset.id} className="flex items-center gap-2 rounded-md border p-1.5">
          <img src={asset.file_url} alt="" className="h-9 w-9 rounded object-contain" />
          <span className="text-xs">图 {index + 1} · {asset.output_type}</span>
          <Button type="button" size="sm" variant="ghost" aria-label={`移除底图 ${index + 1}，${asset.output_type}`} onClick={() => toggleRecolorAsset(asset)}>移除</Button>
        </li>)}
      </ul>}
    </section>}
    {error && <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{error}</p>}
    {loading && !items.length && <p role="status" className="py-16 text-center text-sm text-muted-foreground">正在加载图库…</p>}
    {!loading && !error && !items.length && <div className="rounded-xl border border-dashed p-16 text-center"><ImageIcon className="mx-auto h-7 w-7 text-muted-foreground" /><p className="mt-3 font-medium">{inTrash && kind === 'all' && !search && !jobId ? '回收站为空' : '暂无匹配图片'}</p>{jobId && <p className="mt-2 text-sm text-muted-foreground">复色图出图成功后会自动进入图库。如仍在生成，可稍后点击「刷新」。</p>}</div>}
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6">
      {items.map((item) => {
        const batchSelected = batchKeys.has(galleryItemKey(item))
        const folderLabel = item.folder_id ? folderData.folders.find((entry) => entry.id === item.folder_id)?.name ?? '已归档' : '未归档'
        const isSource = !inTrash && item.kind === 'generated' && recolorSelection.some((asset) => asset.id === item.id)
        const selectionBlock = isSource ? undefined : recolorSku !== undefined && recolorSku !== item.sku_id
          ? '仅可选择同一 SKU' : recolorSelection.length >= RECOLOR_MAX_SLOTS ? '已达选图上限' : undefined
        return <article key={galleryItemKey(item)} className={`min-w-0 overflow-hidden rounded-lg border bg-card ${isSource ? 'border-primary ring-2 ring-primary' : ''}`}>
        <button type="button" className="block aspect-square w-full bg-muted focus-visible:outline focus-visible:outline-primary" onClick={() => setSelected(item)} aria-label={`查看图片，${item.original_name ?? item.sku_id}`}><img src={item.file_url} alt={`${item.kind === 'generated' ? '生成图' : item.kind === 'uploaded' ? '导入图片' : '复色图'} · ${item.output_type}`} loading="lazy" className="h-full w-full object-contain" /></button>
        <div className="space-y-2 p-3"><div className="flex flex-wrap gap-1"><span className="rounded border px-1.5 py-0.5 text-xs">{item.kind === 'generated' ? '普通生成' : item.kind === 'uploaded' ? '本地导入' : '复色'}</span>{item.manual_approved ? <span className="rounded border border-amber-500/50 px-1.5 py-0.5 text-xs text-amber-600">人工通过</span> : item.review_status && <span className="rounded border px-1.5 py-0.5 text-xs">{reviewLabels[item.review_status]}</span>}{item.is_final && <span className="rounded border px-1.5 py-0.5 text-xs">定稿</span>}</div>
          <p className="truncate text-sm font-medium" title={item.original_name ?? item.sku_id}>{item.kind === 'uploaded' ? item.original_name ?? item.sku_id : `SKU：${item.sku_id}`}</p>{item.color_name && <p className="truncate text-xs font-medium" title={item.color_name}>{item.color_name}</p>}<p className="truncate text-xs text-muted-foreground" title={item.output_type}>{item.output_type}{item.platform ? ` · ${item.platform}` : ''}</p><p className="text-xs text-muted-foreground">{date(item.created_at)}</p>
          <p className="truncate text-xs text-muted-foreground" title={folderLabel}>{inTrash ? '原文件夹' : '文件夹'}：{folderLabel}</p>
          <button type="button" className={`flex min-h-11 w-full items-center gap-3 rounded-md border px-3 py-2 text-left text-sm transition-colors hover:bg-accent focus-visible:outline focus-visible:outline-primary ${batchSelected ? 'border-primary bg-primary/10' : ''}`}
            disabled={!batchSelected && activeSelection.length >= GALLERY_MOVE_LIMIT} aria-pressed={batchSelected} onClick={() => toggleBatchAsset(item)}>
            <span aria-hidden="true" className={`flex h-5 w-5 shrink-0 items-center justify-center rounded border ${batchSelected ? 'border-primary bg-primary text-primary-foreground' : 'bg-background'}`}>
              {batchSelected && <Check className="h-3.5 w-3.5" />}
            </span>
            <span>批量选择</span>
          </button>
          <div className="flex flex-wrap gap-2">
            <a className="inline-flex h-8 items-center rounded-md border px-2 text-xs hover:bg-accent" href={item.file_url} target="_blank" rel="noreferrer" download><Download className="mr-1 h-3.5 w-3.5" />查看 / 下载</a>
            {!inTrash && item.kind === 'generated' && <Button size="sm" variant={isSource ? 'default' : 'outline'} className="min-h-11 w-full justify-start" aria-pressed={isSource} disabled={Boolean(selectionBlock)} onClick={() => toggleRecolorAsset(item)}>{isSource ? <><Check aria-hidden="true" />已选作复色底图</> : selectionBlock || '选作复色底图'}</Button>}
            <Button size="sm" variant="outline" className={inTrash ? undefined : 'text-destructive'}
              aria-label={`${inTrash ? '还原' : '移入回收站'}，SKU ${item.sku_id}，${item.output_type}`}
              onClick={() => setTrashAction({ type: inTrash ? 'restore' : 'trash', items: [item] })}>{inTrash ? '还原' : '移入回收站'}</Button>
          </div>
        </div>
      </article>
      })}
    </div>
    {matching?.hasMore && <div className="flex justify-center"><Button variant="outline" disabled={loading} onClick={() => setView((current) => ({ ...current, offset: current.offset + PAGE_SIZE }))}>{loading ? '加载中…' : '加载更多历史图片'}</Button></div>}
    {!inTrash && folderImportOpen && <FolderImportDialog onUpload={uploadFolderImage} onClose={() => {
      setFolderImportOpen(false)
      setFolderRevision((current) => current + 1)
      refreshImages()
    }} />}
    {!inTrash && folderAction && <FolderActionDialog action={folderAction} folders={folderData.folders} onClose={() => setFolderAction(undefined)} onChange={changeFolder} />}
    {trashAction && <TrashActionDialog action={trashAction} onClose={() => setTrashAction(undefined)} onChange={changeTrash} />}
    <Dialog open={Boolean(selected)} onOpenChange={(open) => { if (!open) setSelected(undefined) }}><DialogContent className="max-w-3xl"><DialogHeader><DialogTitle>图库图片</DialogTitle><DialogDescription>{selected?.kind === 'uploaded' ? `本地导入 · ${selected.original_name ?? selected.sku_id}` : `任务 ${selected?.job_id ?? '—'} · SKU ${selected?.sku_id ?? '—'} · ${selected?.output_type ?? ''}`}</DialogDescription></DialogHeader>{selected && <div className="space-y-3"><img src={selected.file_url} alt={selected.output_type} className="mx-auto max-h-[65dvh] w-full object-contain" /><div className="flex justify-end"><a className="inline-flex h-9 items-center rounded-md border px-3 text-sm" href={selected.file_url} target="_blank" rel="noreferrer" download><Download className="mr-2 h-4 w-4" />下载原图</a></div></div>}</DialogContent></Dialog>
  </main>
}
