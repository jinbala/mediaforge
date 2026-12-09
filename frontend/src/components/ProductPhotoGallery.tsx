'use client'

import { useState, type ReactNode } from 'react'
import { cn } from '@/lib/utils'

export function ProductPhotoGallery({ images, imageClassName, onImageSelect, onImageError, renderActions }: {
  images: string[]
  imageClassName?: string
  onImageSelect?: (image: string) => void
  onImageError?: (image: string) => void
  renderActions?: (image: string) => ReactNode
}) {
  const [selected, setSelected] = useState<string>()
  const [failed, setFailed] = useState<Set<string>>(() => new Set())
  const photos = [...new Set(images.filter(Boolean))]
  const active = selected && photos.includes(selected) && !failed.has(selected)
    ? selected
    : photos.find((photo) => !failed.has(photo)) ?? photos[0]

  function markFailed(photo: string) {
    setFailed((current) => {
      if (current.has(photo)) return current
      const next = new Set(current)
      next.add(photo)
      return next
    })
    onImageError?.(photo)
  }

  return (
    <div className="space-y-2">
      <div className={cn('flex aspect-square items-center justify-center overflow-hidden rounded-md bg-muted', imageClassName)}>
        {active ? failed.has(active) ? <p role="status" className="px-4 text-center text-sm text-muted-foreground">图片加载失败，请重新导入商品或上传图片</p> : <img src={active} alt={active === photos[0] ? '商品主图' : `商品轮播图 ${photos.indexOf(active) + 1}`} className="h-full w-full object-contain" onError={() => markFailed(active)} /> : <p className="text-sm text-muted-foreground">暂无商品图片</p>}
      </div>
      {photos.length > 1 && (
        <div className="flex gap-2 overflow-x-auto px-1 pb-1" role="group" aria-label={`商品图片，共 ${photos.length} 张`}>
          {photos.map((photo, index) => (
            <button key={photo} type="button" aria-pressed={photo === active}
              aria-label={index === 0 ? '查看主图' : `查看第 ${index + 1} 张图`}
              className={cn('size-14 shrink-0 overflow-hidden rounded border-2 bg-muted focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary', photo === active ? 'border-primary' : 'border-transparent hover:border-muted-foreground')}
              disabled={failed.has(photo)}
              onClick={() => {
                setSelected(photo)
                onImageSelect?.(photo)
              }}>
              {failed.has(photo) ? <span className="flex h-full items-center justify-center px-1 text-center text-[9px] text-muted-foreground">图片失效</span> : <img src={photo} alt="" className="h-full w-full object-cover" onError={() => markFailed(photo)} />}
            </button>
          ))}
        </div>
      )}
      {renderActions?.(active ?? '')}
    </div>
  )
}
