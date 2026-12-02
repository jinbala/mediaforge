'use client'

import { useEffect, useRef, useState } from 'react'
import { Check, ChevronLeft, ChevronRight, ImageIcon, Loader2, Search } from 'lucide-react'

import { api } from '@/lib/api'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'

export type ReferenceProduct = {
  document_id?: string
  sku_code: string
  category: string
  description: string
  image_url: string
  color?: string
  gallery_image_urls?: string[]
  gallery_image_sources?: { url: string; source: string; job_id?: string; version_id?: string }[]
  sales_count: number
  visibility?: 'global' | 'private'
}

type ProductPage = {
  products: ReferenceProduct[]
  total: number
  page: number
  page_size: number
}

const PAGE_SIZE = 12

export function referenceProductImages(product: ReferenceProduct): string[] {
  return [...new Set([product.image_url, ...(product.gallery_image_urls ?? [])].filter(Boolean))]
}

function ReferenceThumbnails({ photos, active, onSelect }: {
  photos: string[]
  active?: string
  onSelect: (image: string) => void
}) {
  if (photos.length < 2) return null
  return (
    <div className="flex gap-2 overflow-x-auto px-1 pb-1" role="group" aria-label="选择爆款参考图">
      {photos.map((photo, index) => (
        <button key={photo} type="button" aria-pressed={photo === active} aria-label={`使用第 ${index + 1} 张参考图`}
          className={`size-10 shrink-0 overflow-hidden rounded border-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary ${photo === active ? 'border-primary' : 'border-transparent hover:border-muted-foreground'}`}
          onClick={() => onSelect(photo)}>
          <img src={photo} alt="" className="h-full w-full object-cover" />
        </button>
      ))}
    </div>
  )
}

export function ReferenceProductPicker({
  value,
  documentId,
  imageUrl,
  onSelect,
  compact = false,
  purpose = 'reference',
  onSelectMany,
}: {
  value: string
  documentId?: string
  imageUrl?: string | null
  onSelect: (product: ReferenceProduct, imageUrl?: string) => void
  compact?: boolean
  purpose?: 'reference' | 'source'
  onSelectMany?: (products: ReferenceProduct[]) => void
}) {
  const [open, setOpen] = useState(false)
  const [queryInput, setQueryInput] = useState('')
  const [query, setQuery] = useState('')
  const [scope, setScope] = useState<'all' | 'global' | 'private'>('all')
  const [category, setCategory] = useState('all')
  const [sort, setSort] = useState<'sales_desc' | 'updated_desc'>('sales_desc')
  const [page, setPage] = useState(1)
  const [products, setProducts] = useState<ReferenceProduct[]>([])
  const [categories, setCategories] = useState<string[]>([])
  const [total, setTotal] = useState(0)
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [selectedProduct, setSelectedProduct] = useState<ReferenceProduct | null>(null)
  const [pendingProduct, setPendingProduct] = useState<ReferenceProduct | null>(null)
  const [pendingImage, setPendingImage] = useState<string>()
  const [pendingProducts, setPendingProducts] = useState<Record<string, ReferenceProduct>>({})
  const opener = useRef<HTMLButtonElement | null>(null)

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setQuery(queryInput.trim())
      setPage(1)
    }, 300)
    return () => window.clearTimeout(timer)
  }, [queryInput])

  useEffect(() => {
    const controller = new AbortController()
    if (documentId || value) {
      const params = new URLSearchParams(documentId ? { document_id: documentId } : { sku_code: value })
      api.get<ReferenceProduct>(`/v1/products/lookup?${params}`, { signal: controller.signal })
        .then((product) => { if (!controller.signal.aborted) setSelectedProduct(product) })
        .catch(() => { if (!controller.signal.aborted) setSelectedProduct(null) })
    }
    return () => controller.abort()
  }, [documentId, value])

  useEffect(() => {
    if (!open) return
    api.get<{ categories: string[] }>(`/v1/products/categories?scope=${scope}`)
      .then((data) => setCategories(data.categories))
      .catch(() => setCategories([]))
  }, [open, scope])

  useEffect(() => {
    if (!open) return
    const params = new URLSearchParams({
      scope,
      sort,
      page: String(page),
      page_size: String(PAGE_SIZE),
    })
    if (query) params.set('q', query)
    if (category !== 'all') params.set('category', category)

    setLoading(true)
    setError(null)
    api.get<ProductPage>(`/v1/products?${params.toString()}`)
      .then((data) => {
        setProducts(data.products)
        setTotal(data.total)
      })
      .catch((err) => {
        setProducts([])
        setTotal(0)
        setError(err instanceof Error ? err.message : '加载爆款商品失败')
      })
      .finally(() => setLoading(false))
  }, [open, query, scope, category, sort, page])

  const pageCount = Math.max(1, Math.ceil(total / PAGE_SIZE))
  const selected = selectedProduct && (documentId ? selectedProduct.document_id === documentId : selectedProduct.sku_code === value) ? selectedProduct : null
  const chooseReferenceImage = purpose === 'reference' && !onSelectMany
  const selectedPhotos = chooseReferenceImage && selected ? referenceProductImages(selected) : []
  const selectedImage = imageUrl && selectedPhotos.includes(imageUrl) ? imageUrl : selectedPhotos[0]
  const pendingPhotos = chooseReferenceImage && pendingProduct ? referenceProductImages(pendingProduct) : []
  const pendingImageUrl = pendingImage && pendingPhotos.includes(pendingImage) ? pendingImage : pendingPhotos[0]

  const openPicker = (event: React.MouseEvent<HTMLButtonElement>) => {
    opener.current = event.currentTarget
    setPendingProduct(selected)
    setPendingImage(selectedImage)
    setPendingProducts({})
    setPage(1)
    setOpen(true)
  }

  const confirm = () => {
    if (onSelectMany) {
      onSelectMany(Object.values(pendingProducts))
      setOpen(false)
      return
    }
    if (!pendingProduct) return
    setSelectedProduct(pendingProduct)
    if (chooseReferenceImage) onSelect(pendingProduct, pendingImageUrl)
    else onSelect(pendingProduct)
    setOpen(false)
  }

  const toggleProduct = (product: ReferenceProduct) => {
    const id = product.document_id || product.sku_code
    if (!onSelectMany) {
      if (id !== (pendingProduct?.document_id || pendingProduct?.sku_code)) setPendingImage(undefined)
      setPendingProduct(product)
      return
    }
    setPendingProducts((current) => {
      const next = { ...current }
      if (Object.hasOwn(next, id)) delete next[id]
      else next[id] = product
      return next
    })
  }

  return (
    <>
      {selected ? (
        <div className={`min-w-0 space-y-2 rounded-md border border-primary/40 bg-primary/5 ${compact ? 'p-2' : 'p-3'}`}>
          <div className={`flex items-center ${compact ? 'gap-2' : 'gap-3'}`}>
            <img
              src={selectedImage ?? selected.image_url}
              alt={selected.sku_code}
              className={`${compact ? 'h-11 w-11' : 'h-16 w-16'} rounded-md border object-cover`}
            />
            <div className="min-w-0 flex-1">
              <p className="font-mono text-sm font-medium">{selected.sku_code}</p>
              <p className="truncate text-xs text-muted-foreground">
                {selected.description || selected.category}
              </p>
              <p className={`mt-1 text-xs text-muted-foreground ${compact ? 'hidden' : ''}`}>
                销量 {selected.sales_count.toLocaleString()}
              </p>
            </div>
            <Button type="button" variant="outline" size="sm" onClick={openPicker}>更换</Button>
          </div>
          <ReferenceThumbnails photos={selectedPhotos} active={selectedImage} onSelect={(image) => onSelect(selected, image)} />
        </div>
      ) : (
        <Button type="button" variant="outline" className="w-full" onClick={openPicker}>
          <Search className="mr-2 h-4 w-4" />
          {value
            ? `重新选择商品（当前 ${value}）`
            : onSelectMany ? '从商品库批量加入' : purpose === 'source' ? '从商品库选择' : '选择爆款商品'}
        </Button>
      )}

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent className="flex max-h-[88dvh] max-w-5xl flex-col overflow-y-auto" onCloseAutoFocus={(event) => { event.preventDefault(); opener.current?.focus() }}>
          <DialogHeader>
            <DialogTitle>{purpose === 'source' ? '选择要处理的商品' : '选择爆款参考'}</DialogTitle>
            <DialogDescription>
              {onSelectMany ? '可跨页选择商品。确认后每件商品各建立一条待生成草稿。' : purpose === 'source'
                ? '将商品编码、类目、描述和图片带入当前流程。'
                : '参考图用于学习构图、灯光和场景。'}
            </DialogDescription>
          </DialogHeader>

          <div className="grid gap-3 md:grid-cols-[minmax(0,1fr)_150px_150px_150px]">
            <div className="relative">
              <Search className="absolute left-3 top-1/2 h-4 w-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                value={queryInput}
                onChange={(event) => setQueryInput(event.target.value)}
                placeholder="搜索 SKU、描述、类目、风格或颜色"
                className="pl-9"
              />
            </div>
            <Select value={scope} onValueChange={(next) => { setScope(next as typeof scope); setCategory('all'); setPage(1) }}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="all">全部商品</SelectItem>
                <SelectItem value="global">公共爆款</SelectItem>
                <SelectItem value="private">我的商品</SelectItem>
              </SelectContent>
            </Select>
            <Select value={category} onValueChange={(next) => { setCategory(next); setPage(1) }}>
              <SelectTrigger><SelectValue placeholder="全部类目" /></SelectTrigger>
              <SelectContent>
                <SelectItem value="all">全部类目</SelectItem>
                {categories.map((item) => <SelectItem key={item} value={item}>{item}</SelectItem>)}
              </SelectContent>
            </Select>
            <Select value={sort} onValueChange={(next) => { setSort(next as typeof sort); setPage(1) }}>
              <SelectTrigger><SelectValue /></SelectTrigger>
              <SelectContent>
                <SelectItem value="sales_desc">销量优先</SelectItem>
                <SelectItem value="updated_desc">最近更新</SelectItem>
              </SelectContent>
            </Select>
          </div>

          <div className="min-h-32 flex-1 overflow-y-auto rounded-md border bg-muted/10 p-3">
            {loading ? (
              <div className="flex h-72 items-center justify-center gap-2 text-sm text-muted-foreground">
                <Loader2 className="h-5 w-5 animate-spin" />加载商品中
              </div>
            ) : error ? (
              <div className="flex h-72 items-center justify-center text-sm text-destructive">{error}</div>
            ) : products.length === 0 ? (
              <div className="flex h-72 flex-col items-center justify-center gap-2 text-sm text-muted-foreground">
                <ImageIcon className="h-8 w-8" />
                没有找到匹配的爆款商品
              </div>
            ) : (
              <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
                {products.map((product) => {
                  const id = product.document_id || product.sku_code
                  const selected = onSelectMany ? Object.hasOwn(pendingProducts, id) : (pendingProduct?.document_id || pendingProduct?.sku_code) === id
                  const image = (selected ? pendingImageUrl : undefined) ?? product.image_url
                  return (
                    <button
                      key={id}
                      type="button"
                      aria-pressed={selected}
                      onClick={() => toggleProduct(product)}
                      className={`group overflow-hidden rounded-md border bg-card text-left transition-all hover:border-primary/60 ${selected ? 'border-primary ring-2 ring-primary/20' : ''}`}
                    >
                      <div className="relative aspect-[4/3] overflow-hidden bg-muted">
                        {image ? (
                          <img src={image} alt="" className="h-full w-full object-cover transition-transform group-hover:scale-[1.03]" />
                        ) : (
                          <div className="flex h-full items-center justify-center"><ImageIcon className="h-6 w-6 text-muted-foreground" /></div>
                        )}
                        {selected && (
                          <span className="absolute right-2 top-2 flex h-7 w-7 items-center justify-center rounded-full bg-primary text-primary-foreground">
                            <Check className="h-4 w-4" />
                          </span>
                        )}
                      </div>
                      <div className="space-y-1 p-3">
                        <div className="flex items-center justify-between gap-2">
                          <span className="truncate font-mono text-xs font-semibold">{product.sku_code}</span>
                          <Badge variant="secondary" className="shrink-0 text-[10px]">{product.category}</Badge>
                        </div>
                        <p className="line-clamp-2 h-8 text-xs text-muted-foreground">{product.description || '暂无商品描述'}</p>
                        <p className="text-xs font-medium text-primary">销量 {product.sales_count.toLocaleString()}</p>
                      </div>
                    </button>
                  )
                })}
              </div>
            )}
          </div>

          {pendingPhotos.length > 1 && <div className="min-w-0 space-y-1">
            <p className="text-xs text-muted-foreground">选择 {pendingProduct?.sku_code} 的参考图片</p>
            <ReferenceThumbnails photos={pendingPhotos} active={pendingImageUrl} onSelect={setPendingImage} />
          </div>}

          <div className="flex items-center justify-between text-sm">
            <span className="text-muted-foreground">共 {total} 个商品</span>
            <div className="flex items-center gap-2">
              <Button type="button" variant="outline" size="sm" disabled={page <= 1 || loading} onClick={() => setPage((current) => current - 1)}>
                <ChevronLeft className="mr-1 h-4 w-4" />上一页
              </Button>
              <span className="min-w-20 text-center text-xs">{page} / {pageCount}</span>
              <Button type="button" variant="outline" size="sm" disabled={page >= pageCount || loading} onClick={() => setPage((current) => current + 1)}>
                下一页<ChevronRight className="ml-1 h-4 w-4" />
              </Button>
            </div>
          </div>

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>取消</Button>
            <Button type="button" disabled={onSelectMany ? !Object.keys(pendingProducts).length : !pendingProduct} onClick={confirm}>{onSelectMany ? `加入 ${Object.keys(pendingProducts).length} 款` : purpose === 'source' ? '使用这个商品' : '使用这个爆款'}</Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  )
}
