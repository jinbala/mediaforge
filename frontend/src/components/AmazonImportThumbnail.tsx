'use client'

import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { ImageIcon } from 'lucide-react'
import { safeProductAssetUrl } from '@/lib/amazon-product'
import { cn } from '@/lib/utils'

const EDGE = 8
const GAP = 10
const PREVIEW_SIZE = 320

type Preview = {
  url: string
  src: string
  left: number
  top: number
  width: number
  height: number
}

function previewImageUrl(url: string) {
  const amazonAsset = safeProductAssetUrl(url, 'image')
  if (!amazonAsset) return url

  const image = new URL(amazonAsset)
  const path = image.pathname.replace(/\._([a-z0-9_,]+)_(?=\.(?:avif|gif|jpe?g|png|webp)$)/i, (marker, directives: string) => (
    /(?:^|_)(?:AA|SL|SX|SY|SS|SR|UL|UX|UY|US)\d+(?:,\d+)?(?:_|$)/i.test(directives) ? '' : marker
  ))
  if (path === image.pathname) return url
  image.pathname = path
  return image.href
}

function placePreview(thumb: DOMRect) {
  const viewport = window.visualViewport
  const minLeft = (viewport?.offsetLeft ?? 0) + EDGE
  const minTop = (viewport?.offsetTop ?? 0) + EDGE
  const maxRight = minLeft + (viewport?.width ?? document.documentElement.clientWidth) - 2 * EDGE
  const maxBottom = minTop + (viewport?.height ?? document.documentElement.clientHeight) - 2 * EDGE
  const width = Math.min(PREVIEW_SIZE, maxRight - minLeft)
  const height = Math.min(PREVIEW_SIZE, maxBottom - minTop)
  if (width <= 0 || height <= 0) return null

  let left = thumb.right + GAP
  let top = thumb.top + (thumb.height - height) / 2
  if (left + width > maxRight) {
    left = thumb.left - GAP - width
    if (left < minLeft) {
      left = thumb.left + (thumb.width - width) / 2
      const above = thumb.top - GAP - height
      const below = thumb.bottom + GAP
      top = above >= minTop || thumb.top - minTop >= maxBottom - thumb.bottom ? above : below
    }
  }
  return {
    left: Math.max(minLeft, Math.min(left, maxRight - width)),
    top: Math.max(minTop, Math.min(top, maxBottom - height)),
    width,
    height,
  }
}

export function AmazonImportThumbnail({ url, className }: { url?: string; className: string }) {
  const [failedUrl, setFailedUrl] = useState<string>()
  const [preview, setPreview] = useState<Preview | null>(null)
  const thumbnailUrl = url === failedUrl ? undefined : url
  const activePreview = preview && preview.url === thumbnailUrl ? preview : null
  const isPreviewing = activePreview !== null

  useEffect(() => {
    if (!isPreviewing) return
    const hide = () => setPreview(null)
    const viewport = window.visualViewport
    window.addEventListener('scroll', hide, true)
    window.addEventListener('resize', hide)
    viewport?.addEventListener('scroll', hide)
    viewport?.addEventListener('resize', hide)
    return () => {
      window.removeEventListener('scroll', hide, true)
      window.removeEventListener('resize', hide)
      viewport?.removeEventListener('scroll', hide)
      viewport?.removeEventListener('resize', hide)
    }
  }, [isPreviewing])

  return (
    <>
      <span
        className={cn('grid shrink-0 place-items-center overflow-hidden rounded bg-muted text-muted-foreground', className)}
        onPointerEnter={(event) => {
          if (event.pointerType !== 'mouse' || !thumbnailUrl) return
          const placement = placePreview(event.currentTarget.getBoundingClientRect())
          if (placement) setPreview({ ...placement, url: thumbnailUrl, src: previewImageUrl(thumbnailUrl) })
        }}
        onPointerLeave={() => setPreview(null)}
      >
        {thumbnailUrl ? (
          <img src={thumbnailUrl} alt="" loading="lazy" referrerPolicy="no-referrer" className="h-full w-full object-contain" onError={() => setFailedUrl(thumbnailUrl)} />
        ) : <ImageIcon className="h-5 w-5" aria-hidden="true" />}
      </span>
      {activePreview && createPortal(
        <span
          aria-hidden="true"
          className="pointer-events-none fixed z-[60] overflow-hidden rounded-lg border bg-background p-2 shadow-lg"
          style={{ left: activePreview.left, top: activePreview.top, width: activePreview.width, height: activePreview.height }}
        >
          <img
            key={activePreview.src}
            src={activePreview.src}
            alt=""
            referrerPolicy="no-referrer"
            className="h-full w-full object-contain"
            onError={() => setPreview((current) => {
              if (current !== activePreview) return current
              return current.src === current.url ? null : { ...current, src: current.url }
            })}
          />
        </span>,
        document.body,
      )}
    </>
  )
}
