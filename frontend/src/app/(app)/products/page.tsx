'use client'

import { useCallback, useEffect, useEffectEvent, useRef, useState } from 'react'
import { useRouter } from 'next/navigation'
import {
  AlertTriangle,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  EyeOff,
  ImageIcon,
  LayoutGrid,
  Loader2,
  Pencil,
  RefreshCw,
  RotateCcw,
  Search,
  Sparkles,
  Trash2,
  UploadCloud,
  X,
} from 'lucide-react'

import { api, ApiError } from '@/lib/api'
import { manualProductLink } from '@/lib/product-share'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { ProductImportDialog } from '@/components/ProductImportDialog'
import { ProductImportHistory } from '@/components/ProductImportHistory'
import { ProductPhotoGallery } from '@/components/ProductPhotoGallery'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'

type Product = {
  document_id: string
  sku_code: string
  display_title?: string | null
  product_note?: string | null
  visibility: 'global' | 'private'
  hidden: boolean
  source_type: string
  category: string
  style: string
  color: string
  material: string
  season: string
  description: string
  sales_count: number
  price: string | null
  image_url: string
  gallery_image_urls?: string[]
  index_status: string
  index_error: string | null
  indexed_at: string | null
  updated_at: string
}

type Summary = { global_count: number; private_count: number; indexing_count: number; failed_count: number }
type Filters = { categories: string[]; styles: string[]; colors: string[] }

const SCOPES = [['all', '全部'], ['global', '公共参考'], ['private', '企业私有'], ['hidden', '已隐藏']] as const
const ACTIONS = {
  delete: { label: '删除商品', verb: '删除', icon: Trash2, description: '该商品将从商品库和参考搜索中移除。' },
  hide: { label: '隐藏商品', verb: '隐藏', icon: EyeOff, description: '该商品将从当前企业的商品库中移除，可以在「已隐藏」中恢复。' },
  restore: { label: '恢复商品', verb: '恢复', icon: RotateCcw, description: '该商品会重新显示在当前企业的公共参考中。' },
}

function productAction(product: Product) {
  if (product.visibility === 'private') return 'delete'
  return product.hidden ? 'restore' : 'hide'
}

const PAGE_SIZE = 24
const PRODUCT_TITLE_LIMIT = 160
const PRODUCT_NOTE_LIMIT = 500
const NOTE_SEGMENTER = typeof Intl.Segmenter === 'function' ? new Intl.Segmenter(undefined, { granularity: 'grapheme' }) : null
const IMPORT_ROW_PAGE_SIZE = 100
const MAX_IMPORT_ROW_OFFSET = 10000
const IMPORT_POLL_DELAY = 4000
const IMPORT_IDLE_LIMIT = 30 * 60 * 1000
const EMPTY_SUMMARY: Summary = { global_count: 0, private_count: 0, indexing_count: 0, failed_count: 0 }
const EMPTY_FILTERS: Filters = { categories: [], styles: [], colors: [] }

type WatchedImport = {
  pages: Map<number, string>
  nextOffset: number
  expiresAt: number
}

function indexLabel(status: string) {
  if (status === 'indexed') return '可检索'
  if (status === 'failed') return '索引失败'
  if (status === 'indexing') return '索引中'
  return '等待索引'
}

function productSource(product: Product) {
  const separator = product.description.lastIndexOf('\n')
  if (separator < 0) return null
  const url = product.description.slice(separator + 1).trim()
  const description = product.description.slice(0, separator).trim()
  const asin = /^https:\/\/www\.amazon\.com\/dp\/([a-z0-9]{10})\/?$/i.exec(url)?.[1]?.toUpperCase()
  if (asin && product.sku_code.toUpperCase() === `AMAZON-${asin}`) {
    return { url: `https://www.amazon.com/dp/${asin}`, platform: '亚马逊', description }
  }
  const link = manualProductLink(url)
  return link?.sku === product.sku_code ? { ...link, description } : null
}

function productTitle(product: Product) {
  return product.display_title?.trim() || productSource(product)?.description.split('\n', 1)[0]?.trim() || ''
}

function ProductDescription({ product }: { product: Product }) {
  const source = productSource(product)
  const description = source?.description ?? product.description
  return (
    <div className="mt-2 space-y-2 text-sm leading-6">
      <p className="break-words">{description || '暂无描述'}</p>
      {source && <a className="inline-block text-primary underline underline-offset-4" href={source.url} target="_blank" rel="noopener noreferrer">打开{source.platform}来源商品</a>}
    </div>
  )
}

export default function ProductsPage() {
  const router = useRouter()
  const [products, setProducts] = useState<Product[]>([])
  const [summary, setSummary] = useState<Summary>(EMPTY_SUMMARY)
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS)
  const [scope, setScope] = useState<typeof SCOPES[number][0]>('all')
  const [search, setSearch] = useState('')
  const [query, setQuery] = useState('')
  const [category, setCategory] = useState('all')
  const [style, setStyle] = useState('all')
  const [color, setColor] = useState('all')
  const [indexStatus, setIndexStatus] = useState('all')
  const [sort, setSort] = useState('created_desc')
  const [page, setPage] = useState(1)
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(true)
  const loadRequest = useRef(0)
  const [loadError, setLoadError] = useState<string | null>(null)
  const [selectedProduct, setSelectedProduct] = useState<Product | null>(null)
  const [selectedReferenceImage, setSelectedReferenceImage] = useState<{ documentId: string; url: string } | null>(null)
  const [photoUploading, setPhotoUploading] = useState(false)
  const [photoUploadError, setPhotoUploadError] = useState<string | null>(null)
  const photoInput = useRef<HTMLInputElement>(null)
  const [pendingProduct, setPendingProduct] = useState<Product | null>(null)
  const [saving, setSaving] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const [titleDraft, setTitleDraft] = useState<string | null>(null)
  const [titleSaving, setTitleSaving] = useState(false)
  const [titleError, setTitleError] = useState<string | null>(null)
  const [titleSaveRevision, setTitleSaveRevision] = useState(0)
  const titleEditTrigger = useRef<HTMLButtonElement>(null)
  const [noteDraft, setNoteDraft] = useState<string | null>(null)
  const [pendingNoteSave, setPendingNoteSave] = useState<{ documentId: string; note: string | null } | null>(null)
  const [noteError, setNoteError] = useState<string | null>(null)
  const [noteSaveRevision, setNoteSaveRevision] = useState(0)
  const noteEditTrigger = useRef<HTMLButtonElement>(null)
  const [importOpen, setImportOpen] = useState(false)
  const importTrigger = useRef<HTMLButtonElement>(null)
  const [importHistoryOpen, setImportHistoryOpen] = useState(false)
  const [lastImportBatch, setLastImportBatch] = useState<string>()
  const pendingImports = useRef(new Map<string, WatchedImport>())
  const [importWatchRevision, setImportWatchRevision] = useState(0)

  useEffect(() => {
    const timer = window.setTimeout(() => { setQuery(search.trim()); setPage(1) }, 300)
    return () => window.clearTimeout(timer)
  }, [search])

  const loadProducts = useCallback(async (quiet = false) => {
    const request = ++loadRequest.current
    if (!quiet) setLoading(true)
    setLoadError(null)
    try {
      const params = new URLSearchParams({ scope, page: String(page), page_size: String(PAGE_SIZE), sort })
      if (query) params.set('q', query)
      if (category !== 'all') params.set('category', category)
      if (style !== 'all') params.set('style', style)
      if (color !== 'all') params.set('color', color)
      if (indexStatus !== 'all') params.set('index_status', indexStatus)
      const [list, totals, available] = await Promise.all([
        api.get<{ products: Product[]; total: number }>(`/v1/products?${params.toString()}`),
        api.get<Summary>('/v1/products/summary'),
        api.get<Filters>(`/v1/products/filters?scope=${scope}`),
      ])
      if (request !== loadRequest.current) return
      const lastPage = Math.max(1, Math.ceil(list.total / PAGE_SIZE))
      if (page > lastPage) setPage(lastPage)
      setProducts(list.products); setTotal(list.total); setSummary(totals); setFilters(available)
    } catch (error) {
      if (request === loadRequest.current) setLoadError(error instanceof Error ? error.message : '商品数据加载失败')
    } finally {
      if (request === loadRequest.current) setLoading(false)
    }
  }, [scope, page, query, category, style, color, indexStatus, sort])

  useEffect(() => {
    void loadProducts()
    return () => { loadRequest.current += 1 }
  }, [loadProducts])
  useEffect(() => {
    if (summary.indexing_count === 0) return
    const timer = window.setInterval(() => void loadProducts(true), 3000)
    return () => window.clearInterval(timer)
  }, [loadProducts, summary.indexing_count])

  const refreshProductList = useEffectEvent(() => { void loadProducts(true) })

  useEffect(() => {
    if (titleSaveRevision) refreshProductList()
  }, [titleSaveRevision])

  useEffect(() => {
    if (noteSaveRevision) refreshProductList()
  }, [noteSaveRevision])

  useEffect(() => {
    const queue = pendingImports.current
    if (queue.size === 0) return
    let cancelled = false
    let timer: number

    async function poll() {
      const current = queue.entries().next().value
      if (cancelled || !current) return
      const [batchId, batch] = current
      const pageEntry = batch.pages.entries().next().value
      if (pageEntry && Date.now() < batch.expiresAt) {
        const [offset, previous] = pageEntry
        try {
          const detail = await api.productImportBatch(batchId, offset)
          if (cancelled) return
          const progress = JSON.stringify(detail.rows.map(({ status, saved_images }) => [status, saved_images]))
          const changed = previous ? previous !== progress : detail.rows.some((row) => row.status !== 'pending')
          batch.pages.delete(offset)
          if (detail.has_next && batch.nextOffset === offset + IMPORT_ROW_PAGE_SIZE && batch.nextOffset <= MAX_IMPORT_ROW_OFFSET) {
            batch.pages.set(batch.nextOffset, '')
            batch.nextOffset += IMPORT_ROW_PAGE_SIZE
          }
          if (detail.rows.some((row) => row.status === 'pending' || row.status === 'running')) {
            batch.pages.set(offset, progress)
          }
          if (changed) batch.expiresAt = Date.now() + IMPORT_IDLE_LIMIT
          if (changed || batch.pages.size === 0) refreshProductList()
        } catch (error) {
          if (cancelled) return
          if (error instanceof ApiError && [401, 403, 404].includes(error.status)) batch.pages.clear()
        }
      }

      queue.delete(batchId)
      if (batch.pages.size && Date.now() < batch.expiresAt) queue.set(batchId, batch)
      if (queue.size) timer = window.setTimeout(poll, IMPORT_POLL_DELAY)
    }

    timer = window.setTimeout(poll, IMPORT_POLL_DELAY)
    return () => { cancelled = true; window.clearTimeout(timer) }
  }, [importWatchRevision])

  function rememberImport(batchId?: string) {
    setLastImportBatch(batchId)
    const queue = pendingImports.current
    if (!batchId || queue.has(batchId)) return
    const wasIdle = queue.size === 0
    queue.set(batchId, {
      pages: new Map([[0, '']]), nextOffset: IMPORT_ROW_PAGE_SIZE, expiresAt: Date.now() + IMPORT_IDLE_LIMIT,
    })
    if (wasIdle) setImportWatchRevision((value) => value + 1)
  }

  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE))

  const createWith = (product: Product, purpose: 'source' | 'reference') => {
    const params = new URLSearchParams({ [purpose === 'source' ? 'sourceProduct' : 'refProduct']: product.document_id })
    const pickedImage = selectedReferenceImage?.documentId === product.document_id
      ? selectedReferenceImage.url
      : product.image_url
    const allowedImages = [product.image_url, ...(product.gallery_image_urls ?? [])]
    if (purpose === 'reference' && allowedImages.includes(pickedImage)) params.set('ref_image_url', pickedImage)
    router.push(`/batch?${params.toString()}`)
  }

  async function uploadProductPhoto(file: File) {
    const product = selectedProduct
    if (!product || product.visibility !== 'private') return
    if (!['image/jpeg', 'image/png', 'image/webp'].includes(file.type) || file.size === 0 || file.size > 15 * 1024 * 1024) {
      setPhotoUploadError('请选择 15 MB 以内的 JPG、PNG 或 WebP 图片。')
      return
    }
    setPhotoUploading(true)
    setPhotoUploadError(null)
    try {
      const uploaded = await api.upload(file)
      const result = await api.addProductPhoto(product.document_id, uploaded.url)
      setSelectedProduct((current) => current?.document_id === product.document_id
        ? { ...current, gallery_image_urls: result.gallery_image_urls }
        : current)
      setProducts((current) => current.map((item) => item.document_id === product.document_id
        ? { ...item, gallery_image_urls: result.gallery_image_urls }
        : item))
      setSelectedReferenceImage({ documentId: product.document_id, url: uploaded.url })
    } catch (error) {
      setPhotoUploadError(error instanceof Error ? error.message : '图片上传失败，请重试。')
    } finally {
      setPhotoUploading(false)
    }
  }

  const pendingAction = pendingProduct ? ACTIONS[productAction(pendingProduct)] : null
  const detailAction = selectedProduct ? ACTIONS[productAction(selectedProduct)] : null
  const DetailActionIcon = detailAction?.icon
  const detailTitle = selectedProduct ? productTitle(selectedProduct) : ''
  const trimmedTitle = titleDraft?.trim() ?? ''
  const titleLength = [...trimmedTitle].length
  const titleTooLong = titleLength > PRODUCT_TITLE_LIMIT

  function editTitle() {
    if (selectedProduct?.visibility !== 'private') return
    setTitleError(null)
    setTitleDraft(selectedProduct.display_title ?? detailTitle)
  }

  async function saveProductTitle(display_title: string | null) {
    if (selectedProduct?.visibility !== 'private' || titleSaving) return
    if (display_title !== null && (!titleLength || titleTooLong)) return
    const { document_id } = selectedProduct
    setTitleError(null)
    setTitleSaving(true)
    try {
      const result = await api.put<{ display_title: string | null }>('/v1/products/title', { document_id, display_title })
      const update = (product: Product) => product.document_id === document_id
        ? { ...product, display_title: result.display_title }
        : product
      loadRequest.current += 1
      setProducts((current) => current.map(update))
      setSelectedProduct((current) => current && update(current))
      setTitleDraft(null)
      setTitleSaveRevision((value) => value + 1)
    } catch (error) {
      setTitleError(error instanceof Error ? error.message : '商品标题更新失败，请重试。')
    } finally {
      setTitleSaving(false)
    }
  }

  const trimmedNote = noteDraft?.trim() ?? ''
  const noteLength = NOTE_SEGMENTER ? Array.from(NOTE_SEGMENTER.segment(trimmedNote)).length : [...trimmedNote].length
  const noteTooLong = noteLength > PRODUCT_NOTE_LIMIT
  const noteSaving = pendingNoteSave !== null

  function visibleNote(product: Product) {
    const note = pendingNoteSave?.documentId === product.document_id ? pendingNoteSave.note : product.product_note
    return note?.trim() ?? ''
  }

  function editNote() {
    if (selectedProduct?.visibility !== 'private') return
    setNoteError(null)
    setNoteDraft(selectedProduct.product_note ?? '')
  }

  async function saveProductNote() {
    if (selectedProduct?.visibility !== 'private' || noteDraft === null || noteSaving || noteTooLong) return
    const { document_id } = selectedProduct
    const product_note = trimmedNote || null
    setNoteError(null)
    setPendingNoteSave({ documentId: document_id, note: product_note })
    try {
      const result = await api.put<{ product_note: string | null }>('/v1/products/note', { document_id, product_note })
      const update = (product: Product) => product.document_id === document_id
        ? { ...product, product_note: result.product_note }
        : product
      loadRequest.current += 1
      setProducts((current) => current.map(update))
      setSelectedProduct((current) => current && update(current))
      setNoteDraft(null)
      setNoteSaveRevision((value) => value + 1)
    } catch (error) {
      setNoteError(error instanceof Error ? error.message : '商品备注更新失败，请重试。')
    } finally {
      setPendingNoteSave(null)
    }
  }

  function confirmAction(product: Product) {
    setActionError(null)
    setPendingProduct(product)
  }

  async function saveProductAction() {
    if (!pendingProduct || saving) return
    const { document_id } = pendingProduct
    const action = productAction(pendingProduct)
    const encodedId = encodeURIComponent(document_id)
    setSaving(true)
    setActionError(null)
    try {
      if (action === 'delete') {
        await api.delete<void>(`/v1/products/${encodedId}`)
      } else {
        await api.put<void>(`/v1/products/visibility/${encodedId}`, { hidden: action === 'hide' })
      }
      setSelectedProduct((current) => current?.document_id === document_id ? null : current)
      setPendingProduct(null)
      await loadProducts(true)
    } catch (error) {
      setActionError(error instanceof Error ? error.message : `商品${ACTIONS[action].verb}失败，请重试。`)
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="mx-auto max-w-[1480px] space-y-4">
      <header className="flex flex-col gap-4 border-b pb-4 lg:flex-row lg:items-end lg:justify-between">
        <div><p className="text-xs font-semibold uppercase tracking-[0.22em] text-primary">Bestseller library</p><h1 className="mt-1 text-2xl font-semibold tracking-tight">爆款商品库</h1><p className="mt-1 text-sm text-muted-foreground">先看图、再判断，用合适的爆款作为新品视觉参考。</p></div>
        <div className="flex flex-wrap gap-2"><Button variant="outline" onClick={() => void loadProducts()}><RefreshCw className={`mr-2 h-4 w-4 ${loading ? 'animate-spin' : ''}`} />刷新</Button><Button variant="outline" onClick={() => setImportHistoryOpen(true)}>导入记录</Button><Button ref={importTrigger} onClick={() => setImportOpen(true)}><UploadCloud className="mr-2 h-4 w-4" />导入商品</Button></div>
      </header>

      <div className="flex flex-wrap items-center gap-x-5 gap-y-2 rounded-lg border bg-card/60 px-4 py-3 text-sm">
        <span><b className="tabular-nums">{summary.global_count}</b> 公共参考</span><span className="text-border">/</span><span><b className="tabular-nums">{summary.private_count}</b> 企业私有</span><span className="text-border">/</span><span className={summary.indexing_count ? 'text-amber-500' : 'text-muted-foreground'}>{summary.indexing_count} 正在索引</span>{summary.failed_count > 0 && <button onClick={() => { setIndexStatus('failed'); setPage(1) }} className="ml-auto flex items-center gap-1 text-amber-500"><AlertTriangle className="h-4 w-4" />{summary.failed_count} 个索引失败</button>}
      </div>

      <section className="space-y-3">
        <div className="flex flex-col gap-3 xl:flex-row xl:items-center">
          <div className="relative min-w-0 flex-1"><Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" /><Input value={search} onChange={(event) => setSearch(event.target.value)} className="pl-9" placeholder="搜索商品名称、SKU、品类、风格或颜色" /></div>
          <div className="flex flex-wrap gap-2">
            <Select value={category} onValueChange={(value) => { setCategory(value); setPage(1) }}><SelectTrigger className="w-[130px]"><SelectValue placeholder="品类" /></SelectTrigger><SelectContent><SelectItem value="all">全部品类</SelectItem>{filters.categories.map((value) => <SelectItem key={value} value={value}>{value}</SelectItem>)}</SelectContent></Select>
            <Select value={style} onValueChange={(value) => { setStyle(value); setPage(1) }}><SelectTrigger className="w-[130px]"><SelectValue placeholder="风格" /></SelectTrigger><SelectContent><SelectItem value="all">全部风格</SelectItem>{filters.styles.map((value) => <SelectItem key={value} value={value}>{value}</SelectItem>)}</SelectContent></Select>
            <Select value={color} onValueChange={(value) => { setColor(value); setPage(1) }}><SelectTrigger className="w-[120px]"><SelectValue placeholder="颜色" /></SelectTrigger><SelectContent><SelectItem value="all">全部颜色</SelectItem>{filters.colors.map((value) => <SelectItem key={value} value={value}>{value}</SelectItem>)}</SelectContent></Select>
            <Select value={indexStatus} onValueChange={(value) => { setIndexStatus(value); setPage(1) }}><SelectTrigger className="w-[125px]"><SelectValue /></SelectTrigger><SelectContent><SelectItem value="all">全部状态</SelectItem><SelectItem value="indexed">可检索</SelectItem><SelectItem value="indexing">索引中</SelectItem><SelectItem value="failed">索引失败</SelectItem></SelectContent></Select>
            <Select value={sort} onValueChange={(value) => { setSort(value); setPage(1) }}>
              <SelectTrigger className="w-[130px]" aria-label="商品排序"><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="created_desc">最近添加</SelectItem>
                <SelectItem value="sales_desc">销量优先</SelectItem>
                <SelectItem value="updated_desc">最近更新</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
        <div className="flex flex-wrap gap-2">
          {SCOPES.map(([value, label]) => <Button key={value} size="sm" variant={scope === value ? 'default' : 'outline'} onClick={() => { setScope(value); setPage(1) }}>{label}</Button>)}
          <span className="ml-auto flex items-center gap-1 text-xs text-muted-foreground"><LayoutGrid className="h-3.5 w-3.5" />共 {total} 个商品</span>
        </div>
      </section>

      {loadError ? <div className="rounded-lg border border-destructive/40 p-10 text-center text-sm text-destructive">{loadError}</div> : loading ? <div className="flex min-h-80 items-center justify-center"><Loader2 className="h-5 w-5 animate-spin text-primary" /></div> : products.length === 0 ? (
        <div className="rounded-xl border border-dashed p-16 text-center">
          <ImageIcon className="mx-auto h-7 w-7 text-muted-foreground" />
          <p className="mt-3 font-medium">{scope === 'hidden' ? '没有找到已隐藏的商品' : '没有找到匹配的爆款商品'}</p>
          {scope !== 'hidden' && <p className="mt-1 text-sm text-muted-foreground">调整筛选条件，或导入企业自己的爆款参考。</p>}
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-6">
          {products.map((product) => {
            const action = productAction(product)
            const { label, icon: ActionIcon } = ACTIONS[action]
            const title = productTitle(product)
            const note = visibleNote(product)
            return (
              <div key={product.document_id} className="relative min-w-0 transition hover:-translate-y-0.5">
                <button onClick={() => { setSelectedProduct(product); setSelectedReferenceImage({ documentId: product.document_id, url: product.image_url }) }} className="group flex h-full w-full flex-col overflow-hidden rounded-lg border bg-card text-left hover:border-primary/50 hover:shadow-lg hover:shadow-black/10">
                  <div className="relative aspect-[4/5] w-full overflow-hidden bg-muted">{product.image_url ? <img src={product.image_url} alt={product.sku_code} className="h-full w-full object-cover transition duration-300 group-hover:scale-[1.025]" /> : <div className="flex h-full items-center justify-center"><ImageIcon className="h-6 w-6 text-muted-foreground" /></div>}<div className="absolute left-2 top-2 flex gap-1"><Badge variant={product.visibility === 'global' ? 'secondary' : 'outline'} className="bg-background/85 backdrop-blur">{product.visibility === 'global' ? '公共' : '企业'}</Badge>{product.index_status !== 'indexed' && <Badge variant="outline" className="border-amber-500/40 bg-background/85 text-amber-500">{indexLabel(product.index_status)}</Badge>}</div></div>
                  <div className="w-full p-3">
                    {title ? <><p className="line-clamp-2 break-words text-sm font-semibold" title={title}>{title}</p><p className="mt-1 truncate font-mono text-xs text-muted-foreground" title={product.sku_code}>SKU：{product.sku_code}</p></> : <p className="truncate font-mono text-xs font-semibold">{product.sku_code}</p>}
                    <p className="mt-1 truncate text-xs text-muted-foreground">{[product.category, product.style, product.color].filter(Boolean).join(' · ') || '未填写商品属性'}</p>
                    <p className="mt-2 text-xs tabular-nums"><span className="font-medium">{product.sales_count.toLocaleString()}</span><span className="ml-1 text-muted-foreground">销量</span></p>
                    {note && <p className="mt-1 line-clamp-1 break-words text-xs text-muted-foreground" title={note}>备注：{note}</p>}
                  </div>
                </button>
                <Button variant="outline" size="icon" className={`absolute right-2 top-2 h-8 w-8 bg-background/85 backdrop-blur ${action === 'delete' ? 'hover:text-destructive' : ''}`}
                  aria-label={`${label} ${product.sku_code}`} title={label} disabled={saving} onClick={() => confirmAction(product)}>
                  <ActionIcon aria-hidden="true" />
                </Button>
              </div>
            )
          })}
        </div>
      )}

      <div className="flex items-center justify-between border-t pt-3 text-sm text-muted-foreground"><span>第 {page} / {pageCount} 页</span><div className="flex gap-2"><Button variant="outline" size="sm" disabled={page <= 1 || loading} onClick={() => setPage((value) => value - 1)}><ChevronLeft className="mr-1 h-4 w-4" />上一页</Button><Button variant="outline" size="sm" disabled={page >= pageCount || loading} onClick={() => setPage((value) => value + 1)}>下一页<ChevronRight className="ml-1 h-4 w-4" /></Button></div></div>

      {selectedProduct && <div className="fixed inset-0 z-50 flex justify-end"><button aria-label="关闭详情" className="absolute inset-0 bg-black/55" onClick={() => setSelectedProduct(null)} /><aside className="relative z-10 flex h-full w-full max-w-md flex-col border-l bg-background shadow-2xl"><div className="flex items-start justify-between gap-2 border-b p-4"><div className="min-w-0"><p className="text-xs uppercase tracking-wider text-primary">商品详情</p>
        {detailTitle ? <><h2 title={detailTitle} className="mt-1 line-clamp-3 break-words font-semibold">{detailTitle}</h2><p className="mt-1 break-all font-mono text-xs text-muted-foreground">SKU：{selectedProduct.sku_code}</p></> : <h2 className="mt-1 break-all font-mono font-semibold">{selectedProduct.sku_code}</h2>}
      </div><Button variant="ghost" size="icon" className="shrink-0" aria-label="关闭商品详情" onClick={() => setSelectedProduct(null)}><X className="h-5 w-5" /></Button></div><div className="min-h-0 flex-1 overflow-y-auto">
        <ProductPhotoGallery key={selectedProduct.document_id} images={[selectedProduct.image_url, ...(selectedProduct.gallery_image_urls ?? [])]}
	          onImageSelect={(url) => setSelectedReferenceImage({ documentId: selectedProduct.document_id, url })}
          onImageError={(url) => setSelectedReferenceImage((current) => current?.documentId === selectedProduct.document_id && current.url === url ? { ...current, url: '' } : current)}
          renderActions={() => selectedProduct.visibility === 'private' ? <div className="space-y-2 px-4 pb-3">
            <input ref={photoInput} type="file" accept="image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp" className="hidden" aria-label="上传商品相册图片"
              disabled={photoUploading} onChange={(event) => {
                const file = event.currentTarget.files?.[0]
                if (file) void uploadProductPhoto(file)
                event.currentTarget.value = ''
              }} />
            <Button type="button" variant="outline" className="w-full" disabled={photoUploading} onClick={() => photoInput.current?.click()}>
              {photoUploading ? <Loader2 className="animate-spin" aria-hidden="true" /> : <UploadCloud aria-hidden="true" />}
              {photoUploading ? '正在上传图片…' : '上传我的图片'}
            </Button>
            {photoUploadError && <p role="alert" className="text-xs text-destructive">{photoUploadError}</p>}
            <p className="text-center text-xs text-muted-foreground">上传后保存到此商品相册，JPG、PNG 或 WebP，最大 15 MB</p>
          </div> : null} />
        <div className="space-y-5 p-5"><div className="flex flex-wrap gap-2"><Badge>{selectedProduct.visibility === 'global' ? '公共参考' : '企业私有'}</Badge><Badge variant="outline">{indexLabel(selectedProduct.index_status)}</Badge></div><div className="grid grid-cols-2 gap-4 text-sm">{[['品类', selectedProduct.category], ['风格', selectedProduct.style], ['颜色', selectedProduct.color], ['材料', selectedProduct.material], ['季节', selectedProduct.season], ['销量', selectedProduct.sales_count.toLocaleString()]].map(([label, value]) => <div key={label}><p className="text-xs text-muted-foreground">{label}</p><p className="mt-1">{value || '—'}</p></div>)}</div>
          <div>
            <div className="flex items-center justify-between gap-2">
              <p className="text-xs text-muted-foreground">商品备注</p>
              {selectedProduct.visibility === 'private' && <Button ref={noteEditTrigger} size="sm" variant="outline" onClick={editNote}><Pencil aria-hidden="true" />编辑备注</Button>}
            </div>
            <p className="mt-2 whitespace-pre-wrap break-words text-sm leading-6">{visibleNote(selectedProduct) || '暂无备注'}</p>
          </div>
          <div><p className="text-xs text-muted-foreground">商品描述</p><ProductDescription product={selectedProduct} /></div>{selectedProduct.index_error && <div className="rounded-md border border-destructive/30 bg-destructive/5 p-3 text-sm text-destructive"><AlertTriangle className="mb-2 h-4 w-4" />{selectedProduct.index_error}</div>}</div></div>
      <div className="space-y-2 border-t p-4">
        {selectedProduct.visibility === 'private' && <Button ref={titleEditTrigger} className="w-full" variant="outline" onClick={editTitle}><Pencil aria-hidden="true" />编辑商品标题</Button>}
        {!selectedProduct.hidden && <>
          <Button className="w-full" onClick={() => createWith(selectedProduct, 'reference')}><Sparkles className="mr-2 h-4 w-4" />以此为爆款参考生成</Button>
          <Button className="w-full" variant="outline" onClick={() => createWith(selectedProduct, 'source')}>作为新品原图生成<ArrowRight className="ml-2 h-4 w-4" /></Button>
          <p className="text-center text-[11px] text-muted-foreground">参考商品只影响构图、灯光与氛围，不会替换新品。</p>
        </>}
        {detailAction && DetailActionIcon && (
          <Button className={`w-full ${selectedProduct.visibility === 'private' ? 'text-destructive hover:text-destructive' : ''}`} variant="ghost" disabled={saving}
            onClick={() => confirmAction(selectedProduct)}>
            <DetailActionIcon aria-hidden="true" />{detailAction.label}
          </Button>
        )}
      </div></aside></div>}

      <Dialog open={selectedProduct?.visibility === 'private' && titleDraft !== null} onOpenChange={(open) => {
        if (!open && !titleSaving) setTitleDraft(null)
      }}>
        <DialogContent className="max-w-sm rounded-lg" onCloseAutoFocus={(event) => {
          event.preventDefault()
          titleEditTrigger.current?.focus()
        }}>
          <DialogHeader>
            <DialogTitle>编辑商品标题</DialogTitle>
            <DialogDescription>只修改商品库中的显示标题，不影响 SKU 或来源。恢复默认后显示来源标题；没有来源标题时显示 SKU。</DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); void saveProductTitle(trimmedTitle) }}>
            <div className="space-y-2">
              <label htmlFor="product-title" className="text-sm font-medium">自定义商品标题</label>
              <Input id="product-title" autoFocus value={titleDraft ?? ''} disabled={titleSaving} aria-invalid={titleTooLong} aria-describedby="product-title-length" placeholder="请输入商品标题" onChange={(event) => {
                setTitleDraft(event.target.value)
                setTitleError(null)
              }} />
              <p id="product-title-length" className={`text-xs ${titleTooLong ? 'text-destructive' : 'text-muted-foreground'}`}>
                {titleTooLong ? `标题不得超过 ${PRODUCT_TITLE_LIMIT} 个字符` : `${titleLength} / ${PRODUCT_TITLE_LIMIT} 字符`}
              </p>
            </div>
            {titleError && <p role="alert" className="text-sm text-destructive">{titleError}</p>}
            <DialogFooter className="gap-2">
              <Button type="button" variant="ghost" disabled={titleSaving || !selectedProduct?.display_title} onClick={() => void saveProductTitle(null)}>恢复默认</Button>
              <Button type="button" variant="outline" disabled={titleSaving} onClick={() => setTitleDraft(null)}>取消</Button>
              <Button type="submit" disabled={titleSaving || titleLength === 0 || titleTooLong}>{titleSaving ? '保存中…' : '保存标题'}</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={selectedProduct?.visibility === 'private' && noteDraft !== null} onOpenChange={(open) => {
        if (!open && !noteSaving) setNoteDraft(null)
      }}>
        <DialogContent className="max-w-sm rounded-lg" onCloseAutoFocus={(event) => {
          event.preventDefault()
          noteEditTrigger.current?.focus()
        }}>
          <DialogHeader>
            <DialogTitle>编辑备注</DialogTitle>
            <DialogDescription>备注与商品标题、描述分开保存。留空并保存可清除备注。</DialogDescription>
          </DialogHeader>
          <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); void saveProductNote() }}>
            <div className="space-y-2">
              <label htmlFor="product-note" className="text-sm font-medium">商品备注</label>
              <Textarea id="product-note" autoFocus rows={4} value={noteDraft ?? ''} disabled={noteSaving} aria-invalid={noteTooLong} aria-describedby="product-note-length" placeholder="请输入商品备注" onChange={(event) => {
                setNoteDraft(event.target.value)
                setNoteError(null)
              }} />
              <p id="product-note-length" className={`text-xs ${noteTooLong ? 'text-destructive' : 'text-muted-foreground'}`}>
                {noteTooLong ? `备注不得超过 ${PRODUCT_NOTE_LIMIT} 个字符（当前 ${noteLength} 个）` : `${noteLength} / ${PRODUCT_NOTE_LIMIT} 字符`}
              </p>
            </div>
            {noteError && <p role="alert" className="text-sm text-destructive">{noteError}</p>}
            <DialogFooter className="gap-2">
              <Button type="button" variant="outline" disabled={noteSaving} onClick={() => setNoteDraft(null)}>取消</Button>
              <Button type="submit" disabled={noteSaving || noteTooLong}>{noteSaving ? '保存中…' : '保存备注'}</Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>

      <Dialog open={Boolean(pendingProduct)} onOpenChange={(open) => {
        if (!open && !saving) setPendingProduct(null)
      }}>
        <DialogContent className="max-w-sm rounded-lg" onEscapeKeyDown={(event) => {
          if (saving) event.preventDefault()
        }}>
          <DialogHeader>
            <DialogTitle>{pendingAction?.label}</DialogTitle>
            <DialogDescription className="break-words">
              确定{pendingAction?.verb} {pendingProduct?.sku_code}？{pendingAction?.description}
            </DialogDescription>
          </DialogHeader>
          {actionError && <p role="alert" className="text-sm text-destructive">{actionError}</p>}
          <DialogFooter className="gap-2">
            <Button variant="outline" disabled={saving} onClick={() => setPendingProduct(null)} autoFocus>取消</Button>
            <Button variant={pendingAction === ACTIONS.delete ? 'destructive' : 'default'} disabled={saving} onClick={() => void saveProductAction()}>
              {saving && <Loader2 className="animate-spin" aria-hidden="true" />}
              {saving ? `${pendingAction?.verb}中…` : `确认${pendingAction?.verb}`}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>

      <ProductImportDialog
        open={importOpen}
        onOpenChange={setImportOpen}
        onCloseAutoFocus={(event) => { event.preventDefault(); importTrigger.current?.focus() }}
        onImported={rememberImport}
        onCompleted={() => {
          if (page === 1) void loadProducts()
          else setPage(1)
        }}
      />
      <ProductImportHistory key={lastImportBatch} open={importHistoryOpen} onOpenChange={setImportHistoryOpen} initialBatch={lastImportBatch} />
    </div>
  )
}
