'use client'

import { useEffect, useRef, useState } from 'react'
import { Palette } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle, DialogTrigger } from '@/components/ui/dialog'
import { RecolorPlanForm, type RecolorSource } from '@/components/RecolorPlanForm'
import { RecolorJobView, type ImportResult } from '@/components/RecolorJobView'
import { RecolorError } from '@/components/RecolorShared'
import { ApiError } from '@/lib/api'
import { newRecolorKey, RECOLOR_PAGE_SIZE, recolorApi, recolorError, type Idempotent } from '@/lib/recolor-api'
import { useAuth } from '@/store/auth'

export function RecolorWorkflow({ source, onImported, onViewGallery }: {
  source?: RecolorSource; onImported: (result: ImportResult) => void; onViewGallery?: (jobId: string) => void
}) {
  const role = useAuth((state) => state.user?.role)
  const capabilities = {
    generate: role === 'admin' || role === 'operator',
    review: role === 'admin' || role === 'reviewer',
    deliver: role === 'admin' || role === 'operator' || role === 'reviewer',
  }
  const [open, setOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [view, setView] = useState<'plan' | 'history'>('plan')
  const [jobId, setJobId] = useState<string>()
  const [draftRevision, setDraftRevision] = useState(0)
  const galleryJob = useRef<string | null>(null)
  const keys = useRef(new Map<string, string>())
  const transact: Idempotent = async (signature, operation) => {
    const key = keys.current.get(signature) ?? newRecolorKey()
    keys.current.set(signature, key)
    try {
      const value = await operation(key)
      keys.current.delete(signature)
      return value
    } catch (error) {
      if (error instanceof ApiError && error.status < 500 && error.status !== 408 && error.status !== 429) keys.current.delete(signature)
      throw error
    }
  }

  function changeOpen(next: boolean) {
    if (busy) return
    if (next && capabilities.generate && source?.assets.length) {
      setView('plan')
      setDraftRevision((revision) => revision + 1)
    } else if (next) setView('history')
    setOpen(next)
  }

  return <Dialog open={open} onOpenChange={changeOpen}>
    <DialogTrigger asChild><Button variant={source ? 'default' : 'outline'} size={source ? 'sm' : 'default'} disabled={Boolean(source && (!source.assets.length || !capabilities.generate))}><Palette aria-hidden="true" />{source ? `批量复色（${source.assets.length} 张）` : '复色任务历史'}</Button></DialogTrigger>
    <DialogContent className="flex max-h-[92dvh] w-[calc(100%-1rem)] max-w-5xl flex-col overflow-y-auto rounded-lg p-4 sm:p-6" onInteractOutside={(event) => event.preventDefault()} onEscapeKeyDown={(event) => { if (busy) event.preventDefault() }} onCloseAutoFocus={(event) => {
      const id = galleryJob.current
      galleryJob.current = null
      if (id && onViewGallery) { event.preventDefault(); onViewGallery(id) }
    }}>
      <DialogHeader className="pr-6"><DialogTitle>{source ? '批量复色' : '复色任务历史'}</DialogTitle><DialogDescription>{source ? '从手动选中的图库原图创建复色任务。关闭窗口会保留图库选图，但不会保存未提交的方案设置。' : '查看工作区内的复色任务、逐色试色审核与交付进度。'}</DialogDescription></DialogHeader>
      <nav className="flex flex-wrap gap-2" aria-label="复色工作区">
        {capabilities.generate && source && <Button variant={view === 'plan' ? 'default' : 'outline'} size="sm" aria-pressed={view === 'plan'} disabled={busy} onClick={() => setView('plan')}>新建方案</Button>}
        <Button variant={view === 'history' ? 'default' : 'outline'} size="sm" aria-pressed={view === 'history'} disabled={busy} onClick={() => setView('history')}>工作区复色任务</Button>
      </nav>
      {capabilities.generate && source && <div hidden={view !== 'plan'}><RecolorPlanForm key={draftRevision} source={source} transact={transact} onBusy={setBusy} onCreated={(id) => {
        setJobId(id); setView('history'); setDraftRevision((revision) => revision + 1)
      }} /></div>}
      {view === 'history' && (jobId ? <>
        <div><Button size="sm" variant="ghost" disabled={busy} onClick={() => setJobId(undefined)}>返回任务列表</Button></div>
        <RecolorJobView key={jobId} id={jobId} capabilities={capabilities} transact={transact} onBusy={setBusy} onImported={onImported} onViewGallery={onViewGallery && ((id) => {
          if (busy) return
          galleryJob.current = id
          setOpen(false)
        })} />
      </> : <JobHistory onSelect={setJobId} />)}
    </DialogContent>
  </Dialog>
}

function JobHistory({ onSelect }: { onSelect: (id: string) => void }) {
  const [request, setRequest] = useState({ offset: 0 })
  const [result, setResult] = useState<{ request: typeof request; items?: Awaited<ReturnType<typeof recolorApi.list>>; error?: string }>()
  useEffect(() => {
    const controller = new AbortController()
    recolorApi.list(request.offset, controller.signal).then((items) => {
      if (!controller.signal.aborted) setResult({ request, items })
    }).catch((error) => {
      if (!controller.signal.aborted) setResult({ request, error: recolorError(error) })
    })
    return () => controller.abort()
  }, [request])
  const current = result?.request === request ? result : undefined
  return <section className="space-y-3" aria-label="工作区复色任务列表">
    <div className="flex flex-wrap items-center justify-between gap-2"><p className="text-sm text-muted-foreground">显示当前工作区的复色任务，不限来源商品。</p><Button size="sm" variant="outline" onClick={() => setRequest({ ...request })}>刷新列表</Button></div>
    {!current && <p role="status" className="text-sm text-muted-foreground">正在加载复色任务…</p>}
    {current?.error && <RecolorError message={current.error} />}
    {current?.items && current.items.length === 0 && <p className="text-sm text-muted-foreground">此页暂无复色任务。</p>}
    {current?.items && current.items.length > 0 && <ul className="divide-y rounded-md border">{current.items.map((item) => <li key={item.id} className="p-3">
      <button type="button" className="w-full space-y-1 rounded text-left hover:text-primary focus-visible:outline focus-visible:outline-primary" onClick={() => onSelect(item.id)}>
        <span className="block break-words font-medium">{item.name}</span>
        <span className="block break-all text-xs text-muted-foreground">{new Date(item.created_at).toLocaleString('zh-CN')} · {item.id}</span>
      </button>
    </li>)}</ul>}
    <div className="flex items-center gap-2">
      <Button variant="outline" size="sm" disabled={request.offset === 0} onClick={() => setRequest({ offset: request.offset - RECOLOR_PAGE_SIZE })}>上一页</Button>
      <span className="text-sm text-muted-foreground">第 {request.offset / RECOLOR_PAGE_SIZE + 1} 页</span>
      <Button variant="outline" size="sm" disabled={current?.items?.length !== RECOLOR_PAGE_SIZE} onClick={() => setRequest({ offset: request.offset + RECOLOR_PAGE_SIZE })}>下一页</Button>
    </div>
  </section>
}
