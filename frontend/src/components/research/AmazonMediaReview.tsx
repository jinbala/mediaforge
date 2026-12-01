'use client'

import { useState, type FormEvent } from 'react'
import Image from 'next/image'
import { Button } from '@/components/ui/button'
import { Textarea } from '@/components/ui/textarea'
import { api } from '@/lib/api'
import { safeProductAssetUrl, type ProductDepth, type ProductMediaReview } from '@/lib/amazon-product'
import { amazonTime, type AmazonRun } from '@/lib/amazon-research'

type ReviewWriter = { run: AmazonRun; depth: ProductDepth; onRunChange: (run: AmazonRun) => void }
type MediaTarget = Pick<ProductMediaReview, 'kind' | 'position' | 'media_url' | 'collected_at'>

export function AmazonMediaReview({ run, depth, onRunChange }: ReviewWriter) {
  const [selected, setSelected] = useState(0)
  const page = depth.overview
  if (!page) return null
  const items = [
    ...page.images.map((media, index) => ({ media, kind: 'image' as const, position: index + 1 })),
    ...page.videos.map((media, index) => ({ media, kind: 'video' as const, position: index + 1 })),
  ]
  const index = selected < items.length ? selected : 0
  const entry = items[index]
  if (!entry) return null
  const target = { kind: entry.kind, position: entry.position, media_url: entry.media.url, collected_at: page.collected_at }
  const reviews = depth.media_reviews?.filter((review) => review.asin === page.product.asin
    && review.collected_at === target.collected_at) ?? []
  const saved = reviews.find((review) =>
    review.kind === target.kind && review.position === target.position && review.media_url === target.media_url)
  const label = (kind: MediaTarget['kind'], position: number) => `${kind === 'image' ? '图片' : '视频'} ${position}`

  return <div className="space-y-3 rounded-md border p-3" aria-label="逐项人工审阅">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h4 className="font-medium">逐项人工审阅 · 已评分 {reviews.filter((review) => review.status === 'reviewed').length}/{items.length}</h4>
      <span className="text-xs text-muted-foreground">{page.product.asin} · 采集于 {amazonTime(page.collected_at)}</span>
    </div>
    <label className="block text-sm">媒体图位
      <select className="ml-2 rounded-md border bg-background px-2 py-1" value={index} onChange={(e) => setSelected(Number(e.target.value))}>
        {items.map((item, index) => <option key={index} value={index}>{label(item.kind, item.position)}</option>)}
      </select>
    </label>
    <MediaReviewForm key={`${target.collected_at}-${target.kind}-${target.position}`} target={target}
      label={label(target.kind, target.position)} poster={entry.media.poster} saved={saved} run={run} onRunChange={onRunChange} />
  </div>
}

function MediaReviewForm({ target, label, poster, saved, run, onRunChange }: {
  target: MediaTarget
  label: string
  poster: string | null
  saved?: ProductMediaReview
  run: AmazonRun
  onRunChange: (run: AmazonRun) => void
}) {
  const [status, setStatus] = useState(saved?.status ?? '')
  const [notes, setNotes] = useState(saved?.notes ?? '')
  const [score, setScore] = useState(saved?.score?.toString() ?? '')
  const [confirmed, setConfirmed] = useState(false)
  const [previewFailed, setPreviewFailed] = useState(false)
  const [observed, setObserved] = useState<{ width: number; height: number } | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const src = safeProductAssetUrl(target.media_url, target.kind)
  const width = observed?.width ?? saved?.observed_width
  const height = observed?.height ?? saved?.observed_height
  const canEdit = ['done', 'partial_fail', 'failed', 'queue_failed'].includes(run.status)
  const canSave = canEdit && !saving && notes.trim() && (
    status === 'unreadable' || (status === 'reviewed' && src && score && confirmed)
  )

  async function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (!canSave) return
    setSaving(true)
    setError('')
    try {
      const updated = await api.put<AmazonRun>(`/v1/research/amazon/runs/${run.id}/media-review`, {
        ...target, status, notes: notes.trim(), score: status === 'reviewed' ? Number(score) : null,
        observed_width: status === 'reviewed' ? width ?? null : null,
        observed_height: status === 'reviewed' ? height ?? null : null,
      })
      onRunChange(updated)
      setConfirmed(false)
    } catch (error) {
      setError(error instanceof Error ? error.message : '审阅保存失败。')
    } finally {
      setSaving(false)
    }
  }

  function recordDimensions(width: number, height: number) {
    // 只有浏览器解码媒体后给出的尺寸才是实测值。
    if (width > 0 && height > 0) setObserved({ width, height })
  }

  return <div className="grid gap-3 md:grid-cols-[minmax(0,14rem)_1fr]">
    <div className="space-y-2 text-sm">
      {src && target.kind === 'image' && !previewFailed && <Image src={src} alt={label}
        width={224} height={224} className="h-auto max-h-64 w-full rounded border object-contain"
        unoptimized referrerPolicy="no-referrer" onError={() => setPreviewFailed(true)}
        onLoad={(event) => recordDimensions(event.currentTarget.naturalWidth, event.currentTarget.naturalHeight)} />}
      {src && target.kind === 'video' && !previewFailed && <video src={src} controls playsInline preload="none"
        poster={safeProductAssetUrl(poster, 'image') ?? undefined} aria-label={label}
        className="max-h-64 w-full rounded border"
        onError={() => setPreviewFailed(true)}
        onLoadedMetadata={(event) => recordDimensions(event.currentTarget.videoWidth, event.currentTarget.videoHeight)} />}
      {previewFailed && <p className="text-muted-foreground">预览加载失败，可打开原始媒体核对。</p>}
      {src && <a href={src} target="_blank" rel="noopener noreferrer" className="text-primary underline">打开原始媒体</a>}
      {!src && <p className="text-muted-foreground">媒体地址不可用。</p>}
      {width != null && height != null && <p className="text-xs text-muted-foreground">实测尺寸 {width} × {height}</p>}
      {saved && <p className="text-xs text-muted-foreground">
        {saved.score == null ? '已记录无法查看' : `人工质量 ${saved.score}/5`} · {amazonTime(saved.reviewed_at)}
      </p>}
    </div>
    <form className="space-y-2 text-sm" onSubmit={save}>
      <fieldset className="space-y-2" disabled={!canEdit || saving}>
        <label className="block">查看结果
          <select className="ml-2 rounded-md border bg-background px-2 py-1" value={status} onChange={(e) => {
            setStatus(e.target.value)
            setConfirmed(false)
          }}>
            <option value="">内容未知</option><option value="reviewed" disabled={!src}>已实际查看</option><option value="unreadable">无法查看</option>
          </select>
        </label>
        {status && <label className="block space-y-1">
          {status === 'unreadable' ? '无法查看的原因' : '可见内容与评分依据'}
          <Textarea value={notes} maxLength={500} onChange={(e) => setNotes(e.target.value)} />
        </label>}
        {status === 'reviewed' && <>
          <label className="block">人工质量分
            <select className="ml-2 rounded-md border bg-background px-2 py-1" value={score} onChange={(e) => setScore(e.target.value)}>
              <option value="">请选择</option>
              {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>{n} / 5</option>)}
            </select>
          </label>
          <p className="text-xs text-muted-foreground">综合清晰度、构图和商品展示评分，1 最差，5 最好。</p>
          <label className="flex items-center gap-2">
            <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
            我已查看实际画面并核对上述观察。
          </label>
        </>}
        <Button size="sm" variant="outline" disabled={!canSave}>{saving ? '正在保存' : '保存审阅'}</Button>
      </fieldset>
      {error && <p role="alert" className="text-destructive">{error}</p>}
    </form>
  </div>
}
