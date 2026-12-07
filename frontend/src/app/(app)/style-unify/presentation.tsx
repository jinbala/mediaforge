import Image from 'next/image'

import type { StyleItem } from '@/lib/style-unify'

export const statusLabel: Record<StyleItem['status'], string> = {
  waiting: '等待提交', queued: '排队中', running: '处理中', ready: '结果就绪', review_required: '待核查', failed: '失败',
}

export function styleDate(value: string | null) {
  const date = value ? new Date(value) : null
  return date && !Number.isNaN(date.valueOf()) ? date.toLocaleString('zh-CN') : '时间未知'
}

export function StylePhoto({ url, label, empty = '暂无图片' }: { url?: string; label: string; empty?: string }) {
  return <figure className="min-w-0 overflow-hidden rounded-md border bg-card">
    {url ? <a href={url} target="_blank" rel="noreferrer" aria-label={`查看${label}大图（新窗口）`} className="relative block aspect-square bg-muted focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-primary">
      <Image src={url} alt={label} fill unoptimized className="object-contain" />
    </a> : <div className="grid aspect-square place-items-center bg-muted p-3 text-center text-sm text-muted-foreground">{empty}</div>}
    <figcaption className="px-2 py-1.5 text-center text-xs text-muted-foreground">{label}</figcaption>
  </figure>
}

export function StyleAlert({ children }: { children: string }) {
  return <p role="alert" className="break-words rounded-md border border-destructive/40 p-3 text-sm text-destructive">{children}</p>
}
