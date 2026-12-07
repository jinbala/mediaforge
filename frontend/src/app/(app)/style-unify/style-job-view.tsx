import { useCallback, useEffect, useId, useRef, useState } from 'react'

import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import { assetApiPath } from '@/lib/asset-file'
import {
  buildStyleApproval, buildStyleRetry, canRetryStyleItem, getStyleJobActions, STYLE_TEXT_LIMIT, styleTextLength,
  type ApproveStyleTrial, type RetryStyleItem, type StyleItem, type StyleJob,
} from '@/lib/style-unify'
import { styleError, styleUnifyApi } from '@/lib/style-unify-api'

import { statusLabel, StyleAlert, styleDate, StylePhoto } from './presentation'

export function StyleJobView({ jobId, initial }: { jobId: string; initial?: StyleJob }) {
  const [job, setJob] = useState(initial)
  const [loading, setLoading] = useState(!initial)
  const [busy, setBusy] = useState(false)
  const [readError, setReadError] = useState('')
  const [actionError, setActionError] = useState('')
  const mutating = useRef(false)
  const read = useRef<AbortController | null>(null)
  const actions = job && getStyleJobActions(job)
  const shouldPoll = actions?.shouldPoll

  const refresh = useCallback(async (manual = false) => {
    if (mutating.current || read.current) return
    const controller = new AbortController()
    read.current = controller
    if (manual) setLoading(true)
    try {
      const current = await styleUnifyApi.detail(jobId, controller.signal)
      if (!controller.signal.aborted) { setJob(current); setReadError('') }
    } catch (cause) {
      if (!controller.signal.aborted) setReadError(styleError(cause))
    } finally {
      if (read.current === controller) {
        read.current = null
        setLoading(false)
      }
    }
  }, [jobId])

  useEffect(() => {
    if (!initial) void refresh(true)
    return () => { read.current?.abort(); read.current = null }
  }, [initial, refresh])

  useEffect(() => {
    if (!shouldPoll || busy) return
    const timer = window.setInterval(() => { void refresh() }, 3000)
    return () => window.clearInterval(timer)
  }, [busy, refresh, shouldPoll])

  async function mutate(operation: () => Promise<StyleJob>) {
    if (mutating.current) return
    mutating.current = true
    read.current?.abort()
    read.current = null
    setLoading(false)
    setBusy(true)
    setReadError('')
    setActionError('')
    try { setJob(await operation()) }
    catch (cause) { setActionError(styleError(cause)) }
    finally { mutating.current = false; setBusy(false) }
  }

  function retry(assetId: string, payload: RetryStyleItem) {
    void mutate(() => styleUnifyApi.retry(jobId, assetId, payload))
  }

  return <section className="space-y-5" aria-label="风格统一任务详情">
    <header className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0 space-y-1">
        <h2 className="text-lg font-semibold">{job ? `SKU ${job.sku_id} · 修图任务` : '任务详情'}</h2>
        <p className="break-all text-xs text-muted-foreground">任务 {jobId}{job ? ` · ${styleDate(job.created_at)}` : ''}</p>
      </div>
      <Button type="button" variant="outline" disabled={loading || busy} onClick={() => { void refresh(true) }}>{loading ? '正在刷新…' : '刷新状态'}</Button>
    </header>
    {readError && <StyleAlert>{readError}</StyleAlert>}
    {actionError && <StyleAlert>{actionError}</StyleAlert>}
    {busy && <p role="status" className="text-sm text-muted-foreground">正在提交操作…</p>}
    {job && actions?.trial && <>
      <p className="whitespace-pre-wrap break-words rounded-md border p-3 text-sm">{job.requirements}</p>
      <section className="space-y-3 rounded-lg border p-4" aria-labelledby="style-trial-title">
        <h3 id="style-trial-title" className="font-semibold">3. 核对试修</h3>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <StylePhoto url={job.reference_url} label="标准图" />
          <StylePhoto url={actions.trial.source_url} label="试修原图" />
          <StylePhoto url={actions.trial.result_url} label="试修结果" empty="试修结果尚未生成" />
        </div>
        <ItemStatus item={actions.trial} />
        {actions.trialApproved && <div className="space-y-1 rounded-md border p-3 text-sm">
          <p className="font-medium" role="status">试修已人工确认合格。</p>
          {job.trial_review && <>
            <p className="break-all text-xs text-muted-foreground">第 {job.trial_review.attempt} 次 · {styleDate(job.trial_review.reviewed_at)}{job.trial_review.reviewer_id && ` · 确认人：${job.trial_review.reviewer_id}`}</p>
            {job.trial_review.note && <p className="whitespace-pre-wrap break-words">人工备注：{job.trial_review.note}</p>}
          </>}
        </div>}
        {(actions.trial.status === 'ready' || actions.trial.status === 'review_required') && !actions.trial.result_url && <StyleAlert>没有返回试修结果的预览地址，暂不能确认。请刷新状态。</StyleAlert>}
        <ItemHistory item={actions.trial} />
        <ItemActions key={actions.trial.attempt} item={actions.trial} isTrial busy={busy} onRetry={retry} />
        {actions.canApprove && <TrialApproval key={`${actions.trial.attempt}:${actions.trial.status}:${actions.trial.result_url}`} trial={actions.trial} busy={busy} approve={(payload) => {
          void mutate(() => styleUnifyApi.approve(jobId, payload))
        }} />}
      </section>

      <section className="space-y-3 rounded-lg border p-4" aria-labelledby="style-batch-title">
        <h3 id="style-batch-title" className="font-semibold">4. 处理其余图片（{actions.remaining.length} 张）</h3>
        {actions.remaining.length === 0 ? <p className="text-sm text-muted-foreground">本任务只选择了一张试修图，没有其余图片。</p> : <>
          {!actions.trialApproved && actions.remaining.some(({ status }) => status === 'waiting') && <p className="text-sm text-muted-foreground">试修明确确认合格后，才能提交尚未提交的图片。</p>}
          {actions.pendingBatch > 0 && <Button type="button" disabled={busy} onClick={() => {
            if (actions.pendingBatch > 0) void mutate(() => styleUnifyApi.run(jobId))
          }}>批量修图：提交其余 {actions.pendingBatch} 张</Button>}
          <p className="text-sm text-muted-foreground">批量不会重复处理已试修的图片。每张结果单独生成，原图不会被覆盖。</p>
          <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
            {actions.remaining.map((item, index) => <li key={item.asset_id} className="min-w-0 space-y-2 rounded-md border p-3">
              <h4 className="text-sm font-medium">其余目标 {index + 1}</h4>
              <div className="grid grid-cols-2 gap-2">
                <StylePhoto url={item.source_url} label={`目标 ${index + 1} 原图`} />
                <StylePhoto url={item.result_url} label={`目标 ${index + 1} 结果`} />
              </div>
              <ItemStatus item={item} />
              <ItemHistory item={item} />
              <ItemActions key={item.attempt} item={item} busy={busy} onRetry={retry} />
            </li>)}
          </ul>
        </>}
      </section>
    </>}
  </section>
}

function TrialApproval({ trial, busy, approve }: { trial: StyleItem; busy: boolean; approve: (payload: ApproveStyleTrial) => void }) {
  const [checked, setChecked] = useState(false)
  const [note, setNote] = useState('')
  const needsNote = trial.status === 'review_required'
  const payload = buildStyleApproval(trial, note)
  return <form className="space-y-2 rounded-md border bg-muted/50 p-3" onSubmit={(event) => {
    event.preventDefault()
    if (checked && payload && !busy) approve(payload)
  }}>
    {needsNote && <p className="text-sm text-muted-foreground">此图仍为待核查。请查看机器质检意见，并注明人工确认理由；机器意见会保留。</p>}
    <StyleTextField label={needsNote ? '人工确认备注（必填）' : '人工确认备注（选填）'} value={note} onChange={setNote} disabled={busy} required={needsNote} />
    <label className="flex items-start gap-2 text-sm">
      <input type="checkbox" className="mt-0.5" checked={checked} disabled={busy} onChange={(event) => setChecked(event.target.checked)} />
      <span>我已对比标准图、试修原图和结果，确认款式细节合格，且原图内容得到保留。</span>
    </label>
    <Button type="submit" disabled={!checked || !payload || busy}>人工确认试修合格</Button>
  </form>
}

function StyleTextField({ label, value, onChange, disabled, required }: { label: string; value: string; onChange: (value: string) => void; disabled: boolean; required?: boolean }) {
  const id = useId()
  const length = styleTextLength(value)
  return <div className="space-y-1 text-sm">
    <label htmlFor={id} className="block font-medium">{label}</label>
    <textarea id={id} rows={3} value={value} onChange={(event) => onChange(event.target.value)} disabled={disabled} required={required}
      aria-describedby={`${id}-limit`}
      aria-invalid={length > STYLE_TEXT_LIMIT || undefined}
      className="block w-full rounded-md border border-input bg-background p-2 text-sm focus-visible:outline focus-visible:outline-primary" />
    <p id={`${id}-limit`} className={length > STYLE_TEXT_LIMIT ? 'text-xs text-destructive' : 'text-xs text-muted-foreground'}>{length} / {STYLE_TEXT_LIMIT} 字{length > STYLE_TEXT_LIMIT ? '，请缩短后提交。' : ''}</p>
  </div>
}

function ItemStatus({ item }: { item: StyleItem }) {
  const checkLabel = (value: boolean | null) => value === null ? '未判定' : value ? '通过' : '不符'
  return <div className="space-y-1 text-sm">
    <p role="status" className="font-medium">{statusLabel[item.status]}{item.attempt > 0 && ` · 第 ${item.attempt} 次处理`}</p>
    {item.attempt === 0 && ['ready', 'review_required', 'failed'].includes(item.status) && <p className="text-xs text-muted-foreground">未返回处理版本，请刷新后再尝试人工确认或重试。</p>}
    {item.instruction && <p className="whitespace-pre-wrap break-words text-muted-foreground">本次修改要求：{item.instruction}</p>}
    {item.error && <p className="break-words text-destructive">{item.error}</p>}
    {item.checks && <div className="text-xs text-muted-foreground">
      <p>机器质检 · 款式细节：{checkLabel(item.checks.details_match)} · 原场景保留：{checkLabel(item.checks.original_scene_preserved)}</p>
      {item.checks.issues.length > 0 && <ul className="list-inside list-disc break-words">{item.checks.issues.map((issue, index) => <li key={index}>{issue}</li>)}</ul>}
    </div>}
  </div>
}

function ItemHistory({ item }: { item: StyleItem }) {
  if (!item.history?.length) return null
  return <details className="space-y-2 rounded-md border p-3 text-sm">
    <summary className="cursor-pointer font-medium">查看处理历史（{item.history.length} 次）</summary>
    <ul className="grid gap-2 sm:grid-cols-2">
      {[...item.history].sort((a, b) => b.attempt - a.attempt).map((entry) => <li key={entry.attempt} className="min-w-0 space-y-1 rounded-md bg-muted/50 p-2">
        <p>第 {entry.attempt} 次处理 · {statusLabel[entry.status]}</p>
        <p className="whitespace-pre-wrap break-words text-xs text-muted-foreground">{entry.instruction ? `修改要求：${entry.instruction}` : '无补充修改要求'}</p>
        {entry.result_url ? <StylePhoto url={entry.result_url} label={`第 ${entry.attempt} 次处理结果`} /> : <p className="text-xs text-muted-foreground">没有生成结果</p>}
      </li>)}
    </ul>
  </details>
}

function ItemActions({ item, isTrial, busy, onRetry }: { item: StyleItem; isTrial?: boolean; busy: boolean; onRetry: (assetId: string, payload: RetryStyleItem) => void }) {
  const [downloadBusy, setDownloadBusy] = useState(false)
  const [downloadError, setDownloadError] = useState('')
  const [editing, setEditing] = useState(false)
  const [instruction, setInstruction] = useState('')
  const canRetry = canRetryStyleItem(item)
  const payload = buildStyleRetry(item, instruction)
  const result = item.status === 'ready' || item.status === 'review_required' ? item.result_url : undefined
  if (!result && !canRetry) return null

  async function download(url: string) {
    setDownloadBusy(true)
    setDownloadError('')
    try {
      const apiPath = url.startsWith('/api/v1/files/') && !new URL(url, window.location.origin).search ? assetApiPath(url) : null
      const blob = apiPath ? await api.getFile(apiPath) : await fetch(url, { signal: AbortSignal.timeout(30000) }).then((response) => {
        if (!response.ok) throw new Error(`下载失败（${response.status}）`)
        return response.blob()
      })
      if (!blob.size || !blob.type.startsWith('image/')) throw new Error('结果地址没有返回可下载的图片。')
      const extension = blob.type.split(';')[0].split('/')[1].replace('jpeg', 'jpg').replace(/[^a-z0-9]/gi, '')
      const href = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = href
      link.download = `style-unify-${item.asset_id.replace(/[^\w-]/g, '_')}.${extension}`
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(href), 1000)
    } catch {
      setDownloadError('无法直接下载结果。请打开结果大图后另存为。')
    } finally { setDownloadBusy(false) }
  }

  return <div className="space-y-2">
    <div className="flex flex-wrap gap-2">
      {canRetry && !editing && <Button type="button" variant="outline" size="sm" disabled={busy} onClick={() => setEditing(true)}>{isTrial ? '重新试修' : '重试此图'}</Button>}
      {result && <Button type="button" variant="outline" size="sm" disabled={downloadBusy} onClick={() => { void download(result) }}>{downloadBusy ? '下载中…' : '下载结果'}</Button>}
    </div>
    {canRetry && editing && <form className="space-y-2 rounded-md border bg-muted/50 p-3" onSubmit={(event) => {
      event.preventDefault()
      if (payload && !busy) onRetry(item.asset_id, payload)
    }}>
      <p className="text-sm text-muted-foreground">有当前结果时，会在当前图基础上微调。请说明具体要改的细节，以及哪些内容应保留。</p>
      {isTrial && <p className="text-sm text-muted-foreground">重新试修会撤销已有批准，但不会改变已提交的批次。</p>}
      <StyleTextField label="补充修改要求（选填）" value={instruction} onChange={setInstruction} disabled={busy} />
      <div className="flex flex-wrap gap-2">
        <Button type="submit" size="sm" disabled={!payload || busy}>{isTrial ? '提交重新试修' : '提交单图重试'}</Button>
        <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={() => setEditing(false)}>取消</Button>
      </div>
    </form>}
    {downloadError && <StyleAlert>{downloadError}</StyleAlert>}
  </div>
}
