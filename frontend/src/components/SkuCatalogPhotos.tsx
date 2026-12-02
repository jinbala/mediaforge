'use client'

import { useEffect, useRef, useState } from 'react'

import { ProductPhotoGallery } from '@/components/ProductPhotoGallery'
import type { ReferenceProduct } from '@/components/ReferenceProductPicker'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import { PHOTO_ROLES } from '@/lib/sku-options'
import type { ProductPhotoRole } from '@/types/job'

export function SkuCatalogPhotos({ documentId, assignedPhotos, onAssign }: {
  documentId: string
  assignedPhotos?: Partial<Record<ProductPhotoRole, string>>
  onAssign: (role: ProductPhotoRole, url: string) => void
}) {
  const [photos, setPhotos] = useState<string[] | null>(null)
  const [recolorPhotos, setRecolorPhotos] = useState<Set<string>>(new Set())
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState(false)
  const request = useRef<AbortController | null>(null)
  useEffect(() => () => request.current?.abort(), [])

  async function loadPhotos() {
    if (request.current) return
    const controller = new AbortController()
    request.current = controller
    setLoading(true)
    setError(false)
    try {
      const product = await api.get<ReferenceProduct>(`/v1/products/lookup?${new URLSearchParams({ document_id: documentId })}`, {
        signal: controller.signal,
      })
      if (!controller.signal.aborted) {
        setPhotos([product.image_url, ...(product.gallery_image_urls ?? [])].filter(Boolean))
        setRecolorPhotos(new Set((product.gallery_image_sources ?? []).filter((source) => source.source === 'recolor').map((source) => source.url)))
      }
    } catch {
      if (!controller.signal.aborted) setError(true)
    } finally {
      if (!controller.signal.aborted) {
        request.current = null
        setLoading(false)
      }
    }
  }

  return <div className="mt-3 space-y-2">
    {photos === null && <Button type="button" size="sm" variant="outline" disabled={loading} onClick={() => void loadPhotos()}>
      {loading ? '正在读取相册…' : '从商品相册选图'}
    </Button>}
    {error && <p role="alert" className="text-xs text-destructive">商品相册读取失败，可重试或上传本地照片。</p>}
    {photos?.length === 0 && <p role="status" className="text-xs text-muted-foreground">该商品还没有相册照片，可上传本地照片。</p>}
    {!!photos?.length && <ProductPhotoGallery images={photos} imageClassName="h-40 aspect-auto" renderActions={(active) => (
      <div className="space-y-2">
      {recolorPhotos.has(active) && <p className="text-xs text-muted-foreground">复色生成图 · 使用前请核对来源和商品颜色。</p>}
      <div className="flex flex-wrap gap-2" role="group" aria-label="将当前相册照片用于">
        {(Object.keys(PHOTO_ROLES) as ProductPhotoRole[]).map((role) => {
          const assigned = assignedPhotos?.[role] === active
          return <Button key={role} type="button" size="sm" aria-pressed={assigned} variant={assigned ? 'secondary' : 'outline'} onClick={() => onAssign(role, active)}>用作{PHOTO_ROLES[role]}图</Button>
        })}
      </div>
      </div>
    )} />}
  </div>
}
