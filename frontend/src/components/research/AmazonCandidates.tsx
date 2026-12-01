'use client'

import { useState, type FormEvent } from 'react'
import Link from 'next/link'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { api } from '@/lib/api'
import { amazonTime, downloadAmazonFile, type AmazonRun } from '@/lib/amazon-research'

type Source = {
  run_id: string; attempt: number; mode: string; site: string; collected_at: string | null
  sources_observed: number; sample_count: number | null; missing: string[]
  facts: { title?: string; price?: string; rating?: string; rating_count?: string }; assumptions: Record<string, unknown>
}
type Decision = { status: 'pending' | 'adopted' | 'declined'; evidence_needed: string; rationale: string; sku: string; assignee: string }
type Candidate = Decision & { asin: string; sources: Source[] }
const labels = { pending: '待决策', adopted: '采纳', declined: '放弃' }
const modes: Record<string, string> = { product: '单品', bestsellers: '类目', store: '店铺' }
const route = '/v1/research/amazon'

export function AmazonCandidates({ run, onOpen, onHandoff }: {
  run: AmazonRun | null; onOpen: (id: string) => Promise<void>; onHandoff: (sku: string) => void
}) {
  const [items, setItems] = useState<Candidate[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState('')
  const [more, setMore] = useState(false)
  const listed = new Map((run?.report?.listings ?? []).map((item) => [item.asin, item.title]))
  if (run?.report?.product) listed.set(run.report.product.asin, run.report.product.title)
  for (const asin of Object.keys(run?.snapshot.asin_sources ?? {})) if (!listed.has(asin)) listed.set(asin, '')

  async function request(action: () => Promise<void>) {
    setBusy(true)
    setFeedback('')
    try { await action() }
    catch (error) { setFeedback(error instanceof Error ? error.message : '操作失败，请重试') }
    finally { setBusy(false) }
  }

  async function load(offset = 0) {
    const page = await api.get<Candidate[]>(`${route}/candidates?offset=${offset}`)
    setItems((current) => offset ? [...(current ?? []), ...page] : page)
    setMore(page.length === 30)
  }

  function add(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const asin = new FormData(event.currentTarget).get('asin')
    if (!run || !asin) return
    void request(async () => {
      const candidate = await api.post<Candidate>(`${route}/runs/${run.id}/candidates/${asin}`, {})
      await load()
      setFeedback(`已保存 ${candidate.asin}，已有 ${candidate.sources.length} 份来源`)
    })
  }

  function edit(asin: string, event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const body = Object.fromEntries(new FormData(event.currentTarget))
    void request(async () => {
      const updated = await api.put<Candidate>(`${route}/candidates/${asin}`, body)
      setItems((current) => current?.map((item) => item.asin === asin ? updated : item) ?? null)
      setFeedback(`已保存 ${asin} 的决策`)
    })
  }

  return <section aria-label="选品候选" className="space-y-3 rounded-lg border bg-card p-4">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="font-semibold">选品候选</h2>
      <Button size="sm" variant="outline" disabled={busy} onClick={() => items === null ? void request(() => load()) : setItems(null)}>{items === null ? '打开候选清单' : '收起候选清单'}</Button>
    </div>
    {listed.size > 0 && <form key={run?.id} className="flex flex-wrap items-end gap-2" onSubmit={add}>
      <label className="grid min-w-0 flex-1 gap-1 text-sm">本次调研商品
        <select className="h-9 w-full rounded-md border bg-background px-2" required name="asin" defaultValue="">
          <option value="" disabled>选择 ASIN</option>
          {[...listed].map(([asin, title]) => <option key={asin} value={asin}>{asin}{title ? ` · ${title.slice(0, 90)}` : ''}</option>)}
        </select>
      </label>
      <Button type="submit" size="sm" disabled={busy}>加入候选</Button>
    </form>}
    {feedback && <p role="status" className="break-words text-sm">{feedback}</p>}
    {items?.length === 0 && <p className="text-sm text-muted-foreground">暂无候选商品。</p>}
    {items?.map((item) => <details key={item.asin} className="rounded-md border p-3">
      <summary className="cursor-pointer break-words text-sm">{item.asin} · {labels[item.status]} · {item.sources.length} 份来源 {item.sku && `· ${item.sku}`}</summary>
      <div className="space-y-3 pt-3">
        {item.sources.map((source, index) => <div key={`${source.run_id}-${source.attempt}-${index}`} className="space-y-1 rounded-md bg-muted/40 p-2 text-xs">
          <p>{source.site} · {modes[source.mode] ?? source.mode} · {source.collected_at ? amazonTime(source.collected_at) : '采集时间未知'} · 第 {source.attempt} 次</p>
          <p className="break-words">公开事实 {source.facts.title || '商品标题未知'} · {source.facts.price || '价格未知'} · {source.facts.rating || '评分未知'}</p>
          <p>观测 {source.sources_observed} 个来源 · {source.sample_count ?? '未知数量的'} ASIN</p>
          {source.missing.length > 0 && <p className="break-words">待核验 {source.missing.join('、')}</p>}
          <Button type="button" size="sm" variant="link" className="h-auto p-0" onClick={() => void onOpen(source.run_id)}>打开来源调研</Button>
        </div>)}
        <form className="grid gap-2 sm:grid-cols-2" onSubmit={(event) => edit(item.asin, event)}>
          <label className="grid gap-1 text-sm">决策<select name="status" defaultValue={item.status} className="h-9 rounded-md border bg-background px-2">{Object.entries(labels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}</select></label>
          <label className="grid gap-1 text-sm">负责人<Input name="assignee" maxLength={120} defaultValue={item.assignee} /></label>
          <label className="grid gap-1 text-sm">自有 SKU<Input name="sku" maxLength={255} defaultValue={item.sku} /></label>
          <label className="grid gap-1 text-sm">待补证据<Input name="evidence_needed" maxLength={2000} defaultValue={item.evidence_needed} /></label>
          <label className="grid gap-1 text-sm sm:col-span-2">决策理由<Textarea name="rationale" maxLength={2000} defaultValue={item.rationale} /></label>
          <div className="flex flex-wrap gap-2 sm:col-span-2">
            <Button type="submit" size="sm" disabled={busy}>保存决策</Button>
            <Button type="button" size="sm" variant="outline" onClick={() => downloadAmazonFile(JSON.stringify(item, null, 2), `${item.asin}-candidate.json`, 'application/json')}>导出候选证据</Button>
            {item.sku && <Button size="sm" variant="outline" asChild><Link href={`/batch?sourceSku=${encodeURIComponent(item.sku)}`}>打开自有商品创作</Link></Button>}
            {run?.mode === 'product' && item.sources.some((source) => source.run_id === run.id) && <Button type="button" size="sm" variant="outline" onClick={() => onHandoff(item.sku)}>填写创作交接</Button>}
          </div>
        </form>
      </div>
    </details>)}
    {items && more && <Button size="sm" variant="outline" disabled={busy} onClick={() => void request(() => load(items.length))}>加载更多候选</Button>}
  </section>
}
