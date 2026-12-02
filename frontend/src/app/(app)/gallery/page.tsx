'use client'

import { useEffect, useState } from 'react'
import { Check, Download, ImageIcon, RefreshCw, Search } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { RecolorWorkflow } from '@/components/RecolorWorkflow'
import { RECOLOR_MAX_SLOTS, recolorApi, recolorError, type GalleryItem, type GalleryKind } from '@/lib/recolor-api'

const PAGE_SIZE = 24
const kinds: [GalleryKind, string][] = [['all', '全部图片'], ['generated', '普通生成'], ['recolor', '复色图片']]
const reviewLabels = { approved: '已通过', revise: '已退回', discard: '已弃用' }

export default function GalleryPage() {
  const [query, setQuery] = useState('')
  const [search, setSearch] = useState('')
  const [kind, setKind] = useState<GalleryKind>('all')
  const [offset, setOffset] = useState(0)
  const [items, setItems] = useState<GalleryItem[]>([])
  const [hasMore, setHasMore] = useState(false)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [revision, setRevision] = useState(0)
  const [recolorSelection, setRecolorSelection] = useState<GalleryItem[]>([])
  const [selected, setSelected] = useState<GalleryItem>()
  const recolorSku = recolorSelection[0]?.sku_id
  const recolorJobCount = new Set(recolorSelection.map((item) => item.job_id)).size

  useEffect(() => {
    const timer = window.setTimeout(() => { setSearch(query.trim()); setOffset(0) }, 250)
    return () => window.clearTimeout(timer)
  }, [query])
  useEffect(() => {
    const controller = new AbortController()
    setLoading(true); setError('')
    recolorApi.gallery(offset, PAGE_SIZE, search, kind, controller.signal).then((page) => {
      if (controller.signal.aborted) return
      setItems((current) => offset ? [...current, ...page.items] : page.items)
      setHasMore(page.has_more)
    }).catch((cause) => {
      if (!controller.signal.aborted) setError(recolorError(cause))
    }).finally(() => { if (!controller.signal.aborted) setLoading(false) })
    return () => controller.abort()
  }, [offset, search, kind, revision])

  function toggleRecolorAsset(item: GalleryItem) {
    setRecolorSelection((current) => {
      if (current.some((asset) => asset.id === item.id)) return current.filter((asset) => asset.id !== item.id)
      if (item.kind !== 'generated' || current.length >= RECOLOR_MAX_SLOTS || (current[0] && current[0].sku_id !== item.sku_id)) return current
      return [...current, item]
    })
  }

  function date(value: string | null) {
    if (!value) return '时间未知'
    const parsed = new Date(value)
    return Number.isNaN(parsed.valueOf()) ? '时间未知' : parsed.toLocaleString('zh-CN')
  }

  return <main className="mx-auto max-w-[1480px] space-y-5">
    <header className="flex flex-col gap-3 border-b pb-4 sm:flex-row sm:items-end sm:justify-between">
      <div><p className="text-xs font-semibold uppercase tracking-[0.22em] text-primary">Image gallery</p><h1 className="mt-1 text-2xl font-semibold tracking-tight">图库</h1><p className="mt-1 text-sm text-muted-foreground">查看所有历史成功生成图；普通生成图可作为复色底图，复色结果仅可查看或下载。</p></div>
      <div className="flex flex-wrap items-center gap-2"><RecolorWorkflow onImported={() => {}} /><Button variant="outline" onClick={() => { setOffset(0); setRevision((value) => value + 1) }}><RefreshCw className="mr-2 h-4 w-4" />刷新</Button></div>
    </header>
    <section className="flex flex-col gap-3 sm:flex-row sm:items-center" aria-label="图库筛选">
      <form className="relative min-w-0 flex-1" onSubmit={(event) => { event.preventDefault(); setSearch(query.trim()); setOffset(0) }}><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><Input value={query} onChange={(event) => setQuery(event.target.value)} className="pl-9" placeholder="搜索 SKU、任务或图片类型" aria-label="搜索图库" /></form>
      <div className="flex flex-wrap gap-2" role="group" aria-label="图片类型">{kinds.map(([value, label]) => <Button key={value} size="sm" variant={kind === value ? 'default' : 'outline'} aria-pressed={kind === value} onClick={() => { setKind(value); setOffset(0) }}>{label}</Button>)}</div>
    </section>
    <section className="space-y-3 rounded-lg border p-3" aria-label="批量复色选图">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p role="status" className="min-w-0 break-words text-sm text-muted-foreground">
          {recolorSelection.length ? `已选 SKU ${recolorSku} 的 ${recolorSelection.length} 张底图（来自 ${recolorJobCount} 个任务）。筛选不会清除已选图片。` : `请手动选择同一 SKU 的普通生成图作为复色底图，最多 ${RECOLOR_MAX_SLOTS} 张。`}
          {recolorJobCount > 1 && ' 跨任务时须在方案中确认是同一实际商品。'}
          {recolorSelection.length === RECOLOR_MAX_SLOTS && ` 已达 ${RECOLOR_MAX_SLOTS} 张上限。`}
        </p>
        <div className="flex flex-wrap items-center gap-2">
          <Button size="sm" variant="ghost" disabled={!recolorSelection.length} onClick={() => setRecolorSelection([])}>清空选择</Button>
          <RecolorWorkflow key={recolorSelection.map((asset) => asset.id).join(',')} source={{ sku: recolorSku ?? '', assets: recolorSelection }} onImported={() => {}} />
        </div>
      </div>
      {recolorSelection.length > 0 && <ul className="flex flex-wrap gap-2" aria-label="已选复色底图">
        {recolorSelection.map((asset, index) => <li key={asset.id} className="flex items-center gap-2 rounded-md border p-1.5">
          <img src={asset.file_url} alt="" className="h-9 w-9 rounded object-contain" />
          <span className="text-xs">图 {index + 1} · {asset.output_type}</span>
          <Button type="button" size="sm" variant="ghost" aria-label={`移除底图 ${index + 1}，${asset.output_type}`} onClick={() => toggleRecolorAsset(asset)}>移除</Button>
        </li>)}
      </ul>}
    </section>
    {error && <p role="alert" className="rounded-md border border-destructive/40 p-3 text-sm text-destructive">{error}</p>}
    {loading && !items.length && <p role="status" className="py-16 text-center text-sm text-muted-foreground">正在加载图库…</p>}
    {!loading && !error && !items.length && <div className="rounded-xl border border-dashed p-16 text-center"><ImageIcon className="mx-auto h-7 w-7 text-muted-foreground" /><p className="mt-3 font-medium">暂无匹配图片</p></div>}
    <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6">
      {items.map((item) => {
        const isSource = recolorSelection.some((asset) => asset.id === item.id)
        const selectionBlock = isSource ? undefined : recolorSku !== undefined && recolorSku !== item.sku_id
          ? '仅可选择同一 SKU' : recolorSelection.length >= RECOLOR_MAX_SLOTS ? '已达选图上限' : undefined
        return <article key={item.id} className={`min-w-0 overflow-hidden rounded-lg border bg-card ${isSource ? 'border-primary ring-2 ring-primary' : ''}`}>
        <button type="button" className="block aspect-square w-full bg-muted focus-visible:outline focus-visible:outline-primary" onClick={() => setSelected(item)} aria-label={`查看图片，SKU ${item.sku_id}`}><img src={item.file_url} alt={`${item.kind === 'generated' ? '生成图' : '复色图'} · ${item.output_type}`} loading="lazy" className="h-full w-full object-contain" /></button>
        <div className="space-y-2 p-3"><div className="flex flex-wrap gap-1"><span className="rounded border px-1.5 py-0.5 text-xs">{item.kind === 'generated' ? '普通生成' : '复色'}</span>{item.review_status && <span className="rounded border px-1.5 py-0.5 text-xs">{reviewLabels[item.review_status]}</span>}{item.is_final && <span className="rounded border px-1.5 py-0.5 text-xs">定稿</span>}</div>
          <p className="truncate text-sm font-medium" title={item.sku_id}>SKU：{item.sku_id}</p><p className="truncate text-xs text-muted-foreground">{item.color_name || item.output_type}{item.platform ? ` · ${item.platform}` : ''}</p><p className="text-xs text-muted-foreground">{date(item.created_at)}</p>
          <div className="flex flex-wrap gap-2"><a className="inline-flex h-8 items-center rounded-md border px-2 text-xs hover:bg-accent" href={item.file_url} target="_blank" rel="noreferrer" download><Download className="mr-1 h-3.5 w-3.5" />查看 / 下载</a>{item.kind === 'generated' && <Button size="sm" variant={isSource ? 'default' : 'outline'} aria-pressed={isSource} disabled={Boolean(selectionBlock)} onClick={() => toggleRecolorAsset(item)}>{isSource ? <><Check aria-hidden="true" />已选作复色底图</> : selectionBlock || '选作复色底图'}</Button>}</div>
        </div>
      </article>
      })}
    </div>
    {hasMore && <div className="flex justify-center"><Button variant="outline" disabled={loading} onClick={() => setOffset((value) => value + PAGE_SIZE)}>{loading ? '加载中…' : '加载更多历史图片'}</Button></div>}
    <Dialog open={Boolean(selected)} onOpenChange={(open) => { if (!open) setSelected(undefined) }}><DialogContent className="max-w-3xl"><DialogHeader><DialogTitle>图库图片</DialogTitle><DialogDescription>任务 {selected?.job_id} · SKU {selected?.sku_id} · {selected?.output_type}</DialogDescription></DialogHeader>{selected && <div className="space-y-3"><img src={selected.file_url} alt={selected.output_type} className="mx-auto max-h-[65dvh] w-full object-contain" /><div className="flex justify-end"><a className="inline-flex h-9 items-center rounded-md border px-3 text-sm" href={selected.file_url} target="_blank" rel="noreferrer" download><Download className="mr-2 h-4 w-4" />下载原图</a></div></div>}</DialogContent></Dialog>
  </main>
}
