'use client'

import { useEffect, useId, useLayoutEffect, useRef, useState } from 'react'
import { ClipboardPaste, Loader2, RefreshCw, UploadCloud } from 'lucide-react'
import { AmazonImportThumbnail } from '@/components/AmazonImportThumbnail'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import { cn } from '@/lib/utils'

const MAX_PRODUCTS = 100
const MAX_PHOTOS = 10
const AMAZON_US = 'https://www.amazon.com'

type ImportProps = {
  importing: boolean
  onImportingChange: (importing: boolean) => void
  onAccepted: (count: number, batchId?: string) => void
}
type Photo = { key: string; url: string }
type PreviewProduct = Awaited<ReturnType<typeof api.previewAmazonImport>>['products'][number]
type Row = PreviewProduct & {
  photos: Photo[]
  chosen: string[] | null
  selected: boolean
  expanded: boolean
  gallery: { status: 'idle' | 'loading' | 'ready' } | { status: 'error'; message: string }
}
type Preview = { title: string; notice: string | null; rows: Row[] }

function amazonUrl(text: string): string | null {
  for (const candidate of text.match(/https?:\/\/[^\s<>"[\]()「」【】（）。，！]+/gi) ?? []) {
    try {
      const url = new URL(candidate)
      if (!['amazon.com', 'www.amazon.com'].includes(url.hostname) || url.port || url.username || url.password) continue
      const path = decodeURIComponent(url.pathname)
      const asin = /\/(?:dp|gp\/product)\/([a-z0-9]{10})(?:\/|$)/i.exec(path)?.[1]
      if (asin) return `${AMAZON_US}/dp/${asin.toUpperCase()}`
      const board = path.split(/\/ref=/i)[0].replace(/\/+$/, '')
      if (/^\/(?:gp\/bestsellers|(?:Best-Sellers[\w-]*\/)?zgbs)(?:\/[\w-]+){0,3}$/i.test(board)) {
        return `${AMAZON_US}${board}${url.searchParams.get('pg') === '2' ? '?pg=2' : ''}`
      }
    } catch {
      continue
    }
  }
  return null
}

function photoFromUrl(value: string | null): Photo | null {
  if (!value?.trim()) return null
  try {
    const url = new URL(value)
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) return null
    url.hash = ''
    const amazonCdn = /(?:^|\.)(?:media-amazon\.com|ssl-images-amazon\.com|images-amazon\.com)$/.test(url.hostname)
    const asset = amazonCdn && /^\/images\/I\/([^/]+)\.(?:jpe?g|png|webp|gif|avif)$/i.exec(decodeURIComponent(url.pathname))
    const key = asset ? `amazon:${asset[1].replace(/\._[^/]+_$/, '')}` : url.href
    return { key, url: url.href }
  } catch {
    return null
  }
}

function selectedPhotos(row: Row): Photo[] {
  if (row.chosen === null) return row.selected ? row.photos.slice(0, 1) : []
  const available = new Map(row.photos.map((photo) => [photo.key, photo]))
  return row.chosen.flatMap((key) => {
    const photo = available.get(key)
    return photo ? [photo] : []
  })
}

function withSelection(row: Row, selected: boolean): Row {
  if (row.selected === selected) return row
  const cover = row.photos[0]
  return { ...row, selected, chosen: !selected && row.chosen === null && cover ? [cover.key] : row.chosen }
}

function errorMessage(cause: unknown, fallback: string) {
  return cause instanceof Error && cause.message.trim() ? cause.message : fallback
}

export function AmazonProductImport({ importing, onImportingChange, onAccepted }: ImportProps) {
  const [text, setText] = useState('')
  const [clipboardNotice, setClipboardNotice] = useState('')
  const field = useRef<HTMLTextAreaElement>(null)
  const fieldId = useId()
  const url = amazonUrl(text)

  function updateText(value: string) {
    setText(value)
    setClipboardNotice('')
  }

  async function pasteLink() {
    const input = field.current
    const previous = input?.value
    let value: string
    try {
      value = await navigator.clipboard.readText()
    } catch {
      value = ''
    }
    if (!input || input !== field.current || input.disabled || input.value !== previous) return
    input.focus()
    if (value.trim()) updateText(value.slice(0, input.maxLength))
    else setClipboardNotice('无法读取剪贴板，请复制链接后按 Ctrl+V 粘贴。')
  }

  return (
    <section className="min-h-0 space-y-4 overflow-y-auto px-5 py-4 sm:px-6">
      <div className="space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <label htmlFor={fieldId} className="text-sm font-medium">亚马逊美国站链接</label>
          <Button type="button" size="sm" variant="outline" disabled={importing} onClick={() => void pasteLink()}>
            <ClipboardPaste aria-hidden="true" />粘贴链接
          </Button>
        </div>
        <textarea ref={field} id={fieldId} rows={2} maxLength={16000} autoFocus
          placeholder="粘贴 Best Sellers 榜单链接或商品详情链接"
          className="block w-full resize-y rounded-md border bg-background px-3 py-2 text-sm placeholder:text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          value={text} disabled={importing} onChange={(event) => updateText(event.currentTarget.value)} />
        {clipboardNotice && <p className="text-sm text-muted-foreground" role="status">{clipboardNotice}</p>}
        {!!text.trim() && !url && <p className="text-sm text-muted-foreground" role="status">请输入亚马逊美国站的 Best Sellers 榜单链接或商品详情链接。</p>}
      </div>
      {url && (
        <AmazonPreview key={url} url={url} importing={importing} onImportingChange={onImportingChange} onAccepted={(count, batchId) => {
          updateText('')
          onAccepted(count, batchId)
        }} />
      )}
    </section>
  )
}

function AmazonPreview({ url, importing, onImportingChange, onAccepted }: ImportProps & { url: string }) {
  const [preview, setPreview] = useState<Preview | null>(null)
  const [readError, setReadError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const [submitError, setSubmitError] = useState('')
  const [top, setTop] = useState('')
  const galleryRequests = useRef(new Map<string, AbortController>())
  const submitting = useRef(false)
  const mounted = useRef(false)
  const id = useId()
  const singleProduct = url.startsWith(`${AMAZON_US}/dp/`)

  useEffect(() => {
    const request = new AbortController()
    const timer = window.setTimeout(async () => {
      try {
        const result = await api.previewAmazonImport(url, request.signal)
        if (!mounted.current || request.signal.aborted) return
        const seen = new Set<string>()
        const rows: Row[] = [...result.products]
          .sort((a, b) => (a.rank ?? Infinity) - (b.rank ?? Infinity))
          .flatMap((product): Row[] => {
            const asin = product.asin.toUpperCase()
            if (seen.has(asin)) return []
            seen.add(asin)
            const photo = photoFromUrl(product.image_url)
            const selected = singleProduct && url === `${AMAZON_US}/dp/${asin}`
            return [{ ...product, photos: photo ? [photo] : [], chosen: null, selected, expanded: false, gallery: { status: 'idle' } }]
          })
        if (!rows.length) {
          setReadError(result.notice || '未读取到商品，请重试或更换链接。')
          return
        }
        setTop(String(Math.min(10, rows.length)))
        setPreview({ title: result.title, notice: result.notice, rows })
      } catch (cause) {
        if (mounted.current && !request.signal.aborted) setReadError(errorMessage(cause, '读取亚马逊预览失败，请重试。'))
      }
    }, 450)
    return () => {
      window.clearTimeout(timer)
      request.abort()
    }
  }, [url, singleProduct, attempt])

  useLayoutEffect(() => {
    mounted.current = true
    const requests = galleryRequests.current
    return () => {
      mounted.current = false
      for (const request of requests.values()) request.abort()
      requests.clear()
    }
  }, [])

  function updateRow(asin: string, update: (row: Row) => Row) {
    setPreview((current) => current && ({ ...current, rows: current.rows.map((row) => row.asin === asin ? update(row) : row) }))
  }

  async function loadGallery(row: Row) {
    if (importing || submitting.current || galleryRequests.current.has(row.asin)) return
    const request = new AbortController()
    galleryRequests.current.set(row.asin, request)
    updateRow(row.asin, (current) => ({ ...current, gallery: { status: 'loading' } }))
    try {
      const result = await api.previewAmazonImportGallery(row.url, request.signal)
      if (request.signal.aborted) return
      if (result.asin.toUpperCase() !== row.asin.toUpperCase()) throw new Error('详情页返回了其他商品，未应用这些图片。')
      const gallery = new Map<string, Photo>()
      for (const value of result.images) {
        const photo = photoFromUrl(value)
        if (photo && !gallery.has(photo.key)) gallery.set(photo.key, photo)
      }
      if (!gallery.size) throw new Error('详情页没有可用图片。')
      updateRow(row.asin, (current) => {
        const photos = new Map(current.photos.map((photo) => [photo.key, photo]))
        for (const [key, photo] of gallery) photos.set(key, photo)
        return { ...current, photos: [...photos.values()], gallery: { status: 'ready' } }
      })
    } catch (cause) {
      if (!request.signal.aborted) {
        updateRow(row.asin, (current) => ({ ...current, gallery: { status: 'error', message: errorMessage(cause, '读取详情图片失败。') } }))
      }
    } finally {
      if (galleryRequests.current.get(row.asin) === request) galleryRequests.current.delete(row.asin)
    }
  }

  function checkProduct(asin: string, selected: boolean) {
    if (importing || submitting.current) return
    setSubmitError('')
    setPreview((current) => {
      if (!current || (selected && current.rows.filter((row) => row.selected).length >= MAX_PRODUCTS)) return current
      return { ...current, rows: current.rows.map((row) => row.asin === asin ? withSelection(row, selected) : row) }
    })
  }

  function checkPhoto(asin: string, key: string, checked: boolean) {
    if (importing || submitting.current) return
    setSubmitError('')
    setPreview((current) => current && ({
      ...current,
      rows: current.rows.map((row) => {
        if (row.asin !== asin) return row
        if (checked && !row.selected && current.rows.filter((item) => item.selected).length >= MAX_PRODUCTS) return row
        const keys = selectedPhotos(row).map((photo) => photo.key)
        if (!checked) return { ...row, chosen: keys.filter((item) => item !== key) }
        if (keys.includes(key) || keys.length >= MAX_PHOTOS) return row
        return { ...row, selected: true, chosen: [...keys, key] }
      }),
    }))
  }

  function checkAllPhotos(asin: string, checked: boolean) {
    if (importing || submitting.current) return
    setSubmitError('')
    setPreview((current) => current && ({
      ...current,
      rows: current.rows.map((row) => {
        if (row.asin !== asin || (checked && !row.selected && current.rows.filter((item) => item.selected).length >= MAX_PRODUCTS)) return row
        return {
          ...row,
          selected: checked || row.selected,
          chosen: checked ? row.photos.slice(0, MAX_PHOTOS).map((photo) => photo.key) : [],
        }
      }),
    }))
  }

  function setCover(asin: string, key: string) {
    if (importing || submitting.current) return
    setSubmitError('')
    updateRow(asin, (row) => {
      const keys = selectedPhotos(row).map((photo) => photo.key)
      return keys.includes(key) ? { ...row, chosen: [key, ...keys.filter((item) => item !== key)] } : row
    })
  }

  const maxTop = Math.min(MAX_PRODUCTS, preview?.rows.length ?? 0)
  const topCount = Number(top)
  const validTop = Number.isInteger(topCount) && topCount >= 1 && topCount <= maxTop
  const selected = (preview?.rows ?? []).filter((row) => row.selected)
  const missingCount = selected.filter((row) => !selectedPhotos(row).length).length
  const canSubmit = selected.length > 0 && selected.length <= MAX_PRODUCTS && missingCount === 0 && !importing

  function selectTop() {
    if (!validTop || importing || submitting.current) return
    setSubmitError('')
    setPreview((current) => current && ({ ...current, rows: current.rows.map((row, index) => withSelection(row, index < topCount)) }))
  }

  async function submit() {
    if (!canSubmit || submitting.current) return
    const products = selected.map((row) => ({ asin: row.asin, title: row.title, images: selectedPhotos(row).map((photo) => photo.url) }))
    if (products.some(({ images }) => !images.length || images.length > MAX_PHOTOS)) return
    submitting.current = true
    onImportingChange(true)
    setSubmitError('')
    try {
      const result = await api.ingestAmazonProducts(products)
      if (!mounted.current) return
      if (result.accepted > 0) onAccepted(result.accepted, result.batch_id)
      else setSubmitError('未受理任何商品，请核对后重试。')
    } catch (cause) {
      if (mounted.current) setSubmitError(errorMessage(cause, '商品提交失败，请重试。'))
    } finally {
      submitting.current = false
      onImportingChange(false)
    }
  }

  if (readError) return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/40 p-3">
      <p className="min-w-0 flex-1 break-words text-sm text-destructive" role="alert">{readError}</p>
      <Button type="button" size="sm" variant="outline" disabled={importing} onClick={() => {
        setReadError('')
        setAttempt((value) => value + 1)
      }}><RefreshCw aria-hidden="true" />重新读取</Button>
    </div>
  )

  if (!preview) return (
    <p className="flex items-center gap-2 rounded-md border bg-muted/30 p-3 text-sm text-muted-foreground" role="status">
      <Loader2 className="h-4 w-4 shrink-0 animate-spin text-primary" aria-hidden="true" />正在读取亚马逊{singleProduct ? '商品' : '榜单'}…
    </p>
  )

  return (
    <div className="space-y-3">
      <div className="space-y-2">
        <h3 className="break-words text-sm font-medium">{preview.title || (singleProduct ? '商品预览' : 'Best Sellers 榜单预览')}</h3>
        {preview.notice && <p className="break-words text-sm text-muted-foreground" role="status">{preview.notice}</p>}
        {!singleProduct && (
          <div className="flex flex-wrap items-center gap-2 text-sm">
            <label htmlFor={`${id}-top`}>按排名选</label>
            <input id={`${id}-top`} type="number" min={1} max={maxTop} step={1} value={top} disabled={importing}
              className="h-9 w-20 rounded-md border bg-background px-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              onChange={(event) => setTop(event.currentTarget.value)} onKeyDown={(event) => {
                if (event.key === 'Enter') { event.preventDefault(); selectTop() }
              }} />
            <Button type="button" size="sm" variant="outline" disabled={!validTop || importing} onClick={selectTop}>勾选前 {validTop ? topCount : 'N'} 件</Button>
            <span className="text-xs text-muted-foreground">从已读取的排名中选择，保留各商品已选图片。</span>
          </div>
        )}
      </div>
      <ul className="divide-y rounded-lg border" aria-label="亚马逊商品预览">
        {preview.rows.map((row) => {
          const chosen = selectedPhotos(row)
          const cover = chosen[0]
          const picked = new Set(chosen.map((photo) => photo.key))
          const main = row.photos[0]
          const galleryId = `${id}-gallery-${row.asin}`
          return (
            <li key={row.asin} className="space-y-3 p-3">
              <div className="flex flex-wrap items-center gap-2 sm:gap-3">
                <label className="flex min-w-0 flex-1 basis-44 cursor-pointer items-center gap-2 sm:gap-3">
                  <input type="checkbox" className="h-4 w-4 shrink-0 accent-primary" checked={row.selected}
                    disabled={importing || (!row.selected && selected.length >= MAX_PRODUCTS)}
                    onChange={(event) => checkProduct(row.asin, event.currentTarget.checked)} />
                  <AmazonImportThumbnail url={(cover ?? main)?.url} className="h-12 w-12" />
                  <span className="min-w-0 space-y-1">
                    <span className="block text-xs text-muted-foreground">{row.rank !== null && `第 ${row.rank} 名 · `}{row.asin}</span>
                    <span className="block break-words text-sm font-medium">{row.title || row.asin}</span>
                    <span className={cn('block text-xs', row.selected && !chosen.length ? 'text-destructive' : 'text-muted-foreground')}>
                      {chosen.length ? `已选 ${chosen.length} 张图` : '未选图片'}
                    </span>
                  </span>
                </label>
                <Button type="button" variant="outline" size="sm" disabled={importing}
                  aria-expanded={row.expanded} aria-controls={row.expanded ? galleryId : undefined}
                  aria-label={`${row.expanded ? '收起图片' : '选择图片'}：${row.title || row.asin}`}
                  onClick={() => {
                    updateRow(row.asin, (current) => ({ ...current, expanded: !current.expanded }))
                    if (!row.expanded && row.gallery.status === 'idle') void loadGallery(row)
                  }}>{row.expanded ? '收起图片' : '选择图片'}</Button>
              </div>
              {row.expanded && (
                <div id={galleryId} className="space-y-2 rounded-md border bg-muted/20 p-3">
                  {row.gallery.status === 'loading' && <p className="flex items-center gap-2 text-xs text-muted-foreground" role="status">
                    <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />正在读取此商品的详情图片…
                  </p>}
                  {row.gallery.status === 'error' && (
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <p className="min-w-0 flex-1 break-words text-xs text-destructive" role="alert">{row.gallery.message}{row.photos.length > 0 && ' 仍可使用下方已有图片。'}</p>
                      <Button type="button" variant="outline" size="sm" disabled={importing} onClick={() => void loadGallery(row)}>
                        <RefreshCw aria-hidden="true" />重试图片
                      </Button>
                    </div>
                  )}
                  {row.photos.length > 0 && (
                    <fieldset className="min-w-0 space-y-2">
                      <legend className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
                        <span>已选 {chosen.length}/{MAX_PHOTOS} 张 · 第一张已选图片为封面</span>
                        <button type="button" disabled={importing || row.photos.length === 0}
                          aria-label={`全选图片：${row.title || row.asin}`}
                          className="rounded px-1 text-primary hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary disabled:opacity-50"
                          onClick={() => checkAllPhotos(row.asin, true)}>全选</button>
                        {chosen.length > 0 && <button type="button" disabled={importing}
                          aria-label={`清空图片选择：${row.title || row.asin}`}
                          className="rounded px-1 text-primary hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary disabled:opacity-50"
                          onClick={() => checkAllPhotos(row.asin, false)}>清空</button>}
                      </legend>
                      <div className="grid grid-cols-[repeat(auto-fill,minmax(5.5rem,1fr))] gap-2">
                        {row.photos.map((photo, index) => {
                          const checked = picked.has(photo.key)
                          const isCover = cover?.key === photo.key
                          return (
                            <div key={photo.key} className={cn('min-w-0 space-y-1 rounded-md border bg-background p-1', checked && 'border-primary')}>
                              <label className="block cursor-pointer space-y-1">
                                <AmazonImportThumbnail url={photo.url} className="aspect-square w-full" />
                                <span className="flex flex-wrap items-center gap-1 px-0.5 text-xs">
                                  <input type="checkbox" className="h-3.5 w-3.5 accent-primary" checked={checked}
                                    disabled={importing || (!checked && chosen.length >= MAX_PHOTOS)}
                                    aria-label={`选择图片 ${index + 1}${photo.key === main?.key ? '（主图）' : ''}${isCover ? '（封面）' : ''}`}
                                    onChange={(event) => checkPhoto(row.asin, photo.key, event.currentTarget.checked)} />
                                  {photo.key === main?.key && <span className="text-muted-foreground">主图</span>}
                                  {isCover && <span className="font-medium text-primary">封面</span>}
                                </span>
                              </label>
                              {checked && !isCover && (
                                <button type="button" className="rounded px-0.5 text-xs text-primary hover:underline focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary disabled:opacity-50" disabled={importing}
                                  aria-label={`将图片 ${index + 1} 设为封面`} onClick={() => setCover(row.asin, photo.key)}>设为封面</button>
                              )}
                            </div>
                          )
                        })}
                      </div>
                    </fieldset>
                  )}
                </div>
              )}
            </li>
          )
        })}
      </ul>
      <div className="sticky bottom-0 z-10 flex flex-wrap items-center justify-between gap-2 rounded-lg border bg-card p-3 shadow-sm">
        <div className="space-y-1 text-xs text-muted-foreground" role="status">
          <p>共 {preview.rows.length} 个商品 · 已选 {selected.length} 个（最多 {MAX_PRODUCTS} 个）</p>
          {missingCount > 0 && <p className="text-destructive">有 {missingCount} 个已选商品没有图片，请为其选图或取消勾选。</p>}
          {submitError && <p className="break-words text-destructive" role="alert">{submitError}</p>}
        </div>
        <Button type="button" disabled={!canSubmit} onClick={() => void submit()}>
          {importing ? <Loader2 className="animate-spin" aria-hidden="true" /> : <UploadCloud aria-hidden="true" />}
          {importing ? '提交中…' : selected.length ? `导入 ${selected.length} 个商品` : '添加到商品库'}
        </Button>
      </div>
    </div>
  )
}
