'use client'

import { useCallback, useRef, useState, type FormEvent } from 'react'
import { ImageIcon, Loader2, UploadCloud } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'

const MAX_BYTES = 15 * 1024 * 1024
const DEFAULT_CATEGORY = '服装'
const ACCEPT = 'image/jpeg,image/png,image/webp,.jpg,.jpeg,.png,.webp'
const FILE_ERROR = '请选择一张 15 MB 以内的 JPG、PNG 或 WebP 图片。'
const INPUT_CLASS = 'mt-1 block h-9 w-full rounded-md border bg-background px-3 text-sm'

function imageMime(file: File) {
  if (['image/jpeg', 'image/png', 'image/webp'].includes(file.type)) return file.type
  if (file.type && file.type !== 'application/octet-stream') return null
  if (/\.jpe?g$/i.test(file.name)) return 'image/jpeg'
  if (/\.png$/i.test(file.name)) return 'image/png'
  if (/\.webp$/i.test(file.name)) return 'image/webp'
  return null
}

function isSupported(file: File) {
  return file.size > 0 && file.size <= MAX_BYTES && Boolean(imageMime(file))
}

export function ProductSingleImageImport({ initialPhoto, importing, onImportingChange, onAccepted }: {
  initialPhoto: File | null
  importing: boolean
  onImportingChange: (importing: boolean) => void
  onAccepted: (count: number, batchId: string) => void
}) {
  const input = useRef<HTMLInputElement>(null)
  const submitting = useRef(false)
  const [photo, setPhoto] = useState(() => initialPhoto && isSupported(initialPhoto) ? initialPhoto : null)
  const [decoded, setDecoded] = useState<File | null>(null)
  const [sku, setSku] = useState('')
  const [name, setName] = useState('')
  const [category, setCategory] = useState(DEFAULT_CATEGORY)
  const [error, setError] = useState(() => initialPhoto && !isSupported(initialPhoto) ? FILE_ERROR : '')
  const canSubmit = Boolean(photo && photo === decoded && sku.trim() && name.trim() && !importing)

  const attachPreview = useCallback((element: HTMLImageElement | null) => {
    if (!element || !photo) return
    const url = URL.createObjectURL(photo.slice(0, photo.size, imageMime(photo) ?? ''))
    element.src = url
    return () => URL.revokeObjectURL(url)
  }, [photo])

  function selectPhoto(files: FileList) {
    if (importing || !files.length) return
    if (files.length !== 1 || !isSupported(files[0])) {
      setError(FILE_ERROR)
      return
    }
    if (files[0] !== photo) {
      setDecoded(null)
      setPhoto(files[0])
    }
    setError('')
  }

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSubmit || !photo || submitting.current) return
    submitting.current = true
    onImportingChange(true)
    setError('')
    try {
      const form = new FormData()
      form.set('sku', sku.trim())
      form.set('name', name.trim())
      form.set('category', category.trim() || DEFAULT_CATEGORY)
      form.set('image', photo.slice(0, photo.size, imageMime(photo) ?? ''), photo.name)
      const result = await api.importSingleProduct(form)
      onAccepted(result.accepted, result.batch_id)
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '商品导入失败，请重试。')
    } finally {
      submitting.current = false
      onImportingChange(false)
    }
  }

  return (
    <form className="min-h-0 space-y-4 overflow-y-auto px-5 py-4 sm:px-6" onSubmit={(event) => void submit(event)}>
      <div className="flex flex-wrap items-center gap-3 rounded-lg border border-dashed bg-muted/20 p-3"
        onDragOver={(event) => event.preventDefault()} onDrop={(event) => {
          event.preventDefault()
          selectPhoto(event.dataTransfer.files)
        }}>
        {photo && <img ref={attachPreview} alt="商品主图预览" className="h-24 w-24 shrink-0 rounded bg-muted object-contain"
          onLoad={() => setDecoded(photo)} onError={() => {
            setPhoto(null)
            setDecoded(null)
            setError('无法打开这张图片，请更换图片。')
          }} />}
        <div className="min-w-0 flex-1 basis-40">
          <p className="truncate text-sm font-medium" title={photo?.name}>{photo?.name ?? '选择或拖入一张商品图片'}</p>
          <p className="mt-1 text-xs text-muted-foreground">JPG、PNG 或 WebP，最大 15 MB</p>
        </div>
        <input ref={input} type="file" className="hidden" accept={ACCEPT} aria-label="商品主图文件" onChange={(event) => {
          if (event.currentTarget.files) selectPhoto(event.currentTarget.files)
          event.currentTarget.value = ''
        }} />
        <div className="flex flex-wrap gap-2">
          <Button type="button" size="sm" variant="outline" disabled={importing} onClick={() => input.current?.click()}>
            <ImageIcon aria-hidden="true" />{photo ? '更换图片' : '选择图片'}
          </Button>
          {photo && <Button type="button" size="sm" variant="ghost" disabled={importing} onClick={() => {
            setPhoto(null)
            setDecoded(null)
            setError('')
          }}>移除图片</Button>}
        </div>
      </div>
      <div className="grid gap-3 sm:grid-cols-3">
        <label className="text-sm font-medium">SKU（必填）
          <input type="text" required maxLength={64} disabled={importing} value={sku} className={INPUT_CLASS}
            onChange={(event) => { setSku(event.currentTarget.value); setError('') }} />
        </label>
        <label className="text-sm font-medium">商品名称（必填）
          <input type="text" required maxLength={160} disabled={importing} value={name} className={INPUT_CLASS}
            onChange={(event) => { setName(event.currentTarget.value); setError('') }} />
        </label>
        <label className="text-sm font-medium">品类
          <input type="text" maxLength={64} disabled={importing} value={category} placeholder={DEFAULT_CATEGORY} className={INPUT_CLASS}
            onChange={(event) => { setCategory(event.currentTarget.value); setError('') }} />
        </label>
      </div>
      {error && <p className="text-sm text-destructive" role="alert">{error}</p>}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-xs text-muted-foreground">仅本企业可见。不会覆盖已有 SKU。</p>
        <Button type="submit" disabled={!canSubmit}>
          {importing ? <Loader2 className="animate-spin" aria-hidden="true" /> : <UploadCloud aria-hidden="true" />}
          {importing ? '提交中…' : '添加到商品库'}
        </Button>
      </div>
    </form>
  )
}
