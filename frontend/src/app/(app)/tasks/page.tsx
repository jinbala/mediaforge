'use client'

import { useCallback, useEffect, useMemo, useRef, useState, Suspense } from 'react'
import Link from 'next/link'
import { useRouter, useSearchParams } from 'next/navigation'
import { Loader2, RefreshCw, RotateCcw, Trash2 } from 'lucide-react'

import { api, ApiError } from '@/lib/api'
import { useAuth } from '@/store/auth'
import { resolveTaskDetailAssets } from '@/lib/task-assets'
import { Loading } from '@/components/Loading'
import { JobTable } from '@/components/JobTable'
import { AssetGallery } from '@/components/AssetGallery'
import { SkuInputList } from '@/components/SkuInputList'
import { TaskFailureSummary } from '@/components/TaskFailureSummary'
import { TaskImageReview } from '@/components/TaskImageReview'
import { Button } from '@/components/ui/button'
import { PLATFORM_OPTIONS } from '@/lib/sku-options'
import { Badge } from '@/components/ui/badge'
import { Progress } from '@/components/ui/progress'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import type { Job, JobDetail, JobStatus } from '@/types/job'

const STATUS_LABELS: Record<JobStatus, string> = {
  pending: '等待中',
  running: '运行中',
  done: '已完成',
  partial_fail: '部分失败',
  failed: '失败',
}

const TERMINAL_STATUSES: JobStatus[] = ['done', 'failed', 'partial_fail']
const ITEM_LABELS: Record<string, string> = {
  pending: '待入队', dispatching: '投递中', dispatch_unknown: '回执待核实', queued: '排队中',
  running: '执行中', retrying: '等待重试', paused: '已暂停', cancelled: '已取消', done: '已完成',
  partial_fail: '部分失败', failed: '需处理', repair_pending: '补图排队中',
  repair_running: '补图执行中', repair_retrying: '等待补图重试',
}
const CONTROL_LABELS = { pause: '暂停', resume: '继续', cancel: '取消排队项' }
const EXCEPTION_LABELS: Record<string, string> = {
  dispatch_unknown: '队列回执待核实', queue_delayed: '排队超过 15 分钟', execution_stalled: '执行超过 1 小时未更新',
  original_missing: '缺少原图', provider: '服务配置或能力错误', platform_rule: '平台规则校验失败',
  timed_out: '调用超时', generation_failed: '生成失败',
}
type TaskException = { id: string; job_id: string; sku_id: string; code: string; updated_at: string }
const HISTORY_LABELS = {
  task_pause: '暂停排队', task_resume: '继续排队', task_cancel: '取消排队',
  task_repair_requested: '提交补图', task_repair_completed: '补图完成',
  task_repair_remaining: '补图结束，仍有失败图位', task_repair_queue_failed: '补图入队失败',
  task_retry: '提交 SKU 重试任务',
}
type ExceptionHistory = {
  items: Array<{
    id: string; action: keyof typeof HISTORY_LABELS; actor_id: string | null; at: string
    sku_ids: string[]; requested_assets: number | null; completed_assets: number | null; failed_assets: number | null
    retry_job_id: string | null
  }>
  has_more: boolean
}

function TaskExceptionHistory({ job }: { job: JobDetail }) {
  const [open, setOpen] = useState(false)
  const [history, setHistory] = useState<ExceptionHistory | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!open) return
    const controller = new AbortController()
    api.get<ExceptionHistory>(`/v1/tasks/${job.job_id}/exception-history`, { signal: controller.signal })
      .then((result) => {
        if (controller.signal.aborted) return
        setHistory(result)
        setError('')
      })
      .catch((failure) => {
        if (!controller.signal.aborted) setError(failure instanceof Error ? failure.message : '读取异常处理记录失败')
      })
    return () => controller.abort()
  }, [open, job])

  return (
    <details className="rounded-md border p-3" onToggle={(event) => setOpen(event.currentTarget.open)}>
      <summary className="cursor-pointer text-sm font-medium">异常处理记录</summary>
      {error && <p role="alert" className="mt-2 text-sm text-destructive">{error}</p>}
      {!history && !error && <p className="mt-2 text-sm text-muted-foreground">正在读取…</p>}
      {history && !history.items.length && <p className="mt-2 text-sm text-muted-foreground">暂无处理记录。</p>}
      {history?.has_more && <p className="mt-2 text-sm text-muted-foreground">显示最近 50 条记录。</p>}
      <ul className="divide-y">
        {history?.items.map((entry) => (
          <li key={entry.id} className="flex flex-wrap items-baseline gap-x-3 gap-y-1 py-2 text-sm">
            <span className="font-medium">{HISTORY_LABELS[entry.action]}</span>
            <span className="text-muted-foreground">{fmtTime(entry.at)}</span>
            {!!entry.sku_ids.length && <span className="break-all">{entry.sku_ids.join('、')}</span>}
            {entry.requested_assets !== null && <span>{entry.requested_assets} 张</span>}
            {entry.completed_assets !== null && <span>SKU 当前结果 · {entry.completed_assets} 张成功 · {entry.failed_assets} 张失败</span>}
            {entry.retry_job_id && <Link className="underline" href={`/tasks?jobId=${entry.retry_job_id}`}>查看重试任务</Link>}
            {entry.actor_id && <span className="break-all text-muted-foreground">操作人 {entry.actor_id}</span>}
          </li>
        ))}
      </ul>
    </details>
  )
}

function TaskDetail({ jobId, skuFocus, onBack }: { jobId: string; skuFocus: string | null; onBack: () => void }) {
  const role = useAuth((state) => state.user?.role)
  const [job, setJob] = useState<JobDetail | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const detailRequest = useRef<AbortController | null>(null)
  const [sseConnected, setSseConnected] = useState(false)
  const [repairNotice, setRepairNotice] = useState('')
  const [awaitingRepair, setAwaitingRepair] = useState(false)
  const [controlBusy, setControlBusy] = useState(false)
  const [controlNotice, setControlNotice] = useState('')
  const [confirmCancel, setConfirmCancel] = useState(false)
  const [diagnosticBusy, setDiagnosticBusy] = useState(false)

  async function downloadDiagnostics() {
    setDiagnosticBusy(true)
    setControlNotice('')
    try {
      const report = await api.get<unknown>(`/v1/tasks/${jobId}/diagnostics`)
      const url = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], { type: 'application/json' }))
      const link = document.createElement('a')
      link.href = url
      link.download = `mediaforge-task-${jobId}.json`
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
    } catch (caught) {
      setControlNotice(caught instanceof Error ? caught.message : '下载诊断失败')
    } finally {
      setDiagnosticBusy(false)
    }
  }

  const fetchJob = useCallback(async (mode: 'manual' | 'mutation' | 'background' = 'manual') => {
    if (mode === 'background' && detailRequest.current) return
    detailRequest.current?.abort()
    const controller = new AbortController()
    detailRequest.current = controller
    const quiet = mode !== 'manual'
    if (!quiet) setError(null)
    try {
      const data = await api.get<JobDetail>(`/v1/tasks/${jobId}`, { cache: 'no-store', signal: controller.signal })
      if (controller.signal.aborted) return
      setError(null)
      setJob(data)
      setAwaitingRepair(false)
    } catch (err) {
      if (controller.signal.aborted) return
      if (err instanceof ApiError && err.status === 401) return
      if (!quiet) setError(err instanceof Error ? err.message : '加载任务失败')
    } finally {
      if (detailRequest.current === controller) {
        detailRequest.current = null
        setIsLoading(false)
      }
    }
  }, [jobId])

  useEffect(() => {
    void fetchJob()
    return () => {
      detailRequest.current?.abort()
      detailRequest.current = null
    }
  }, [fetchJob])

  const jobActive = job?.status === 'running' || job?.status === 'pending'
  const legacyRetryRunning = job?.legacy_retry?.status === 'running' || job?.legacy_retry?.status === 'pending'
  const repairRunning = job?.job_items?.some((item) => item.status.startsWith('repair_')) ?? false
  const shouldPoll = awaitingRepair || legacyRetryRunning || repairRunning || jobActive

  useEffect(() => {
    if (!shouldPoll) return
    const timer = window.setInterval(() => void fetchJob('background'), 5000)
    return () => window.clearInterval(timer)
  }, [fetchJob, shouldPoll])

  useEffect(() => {
    if (!jobActive) return

    let active = true
    const onStreamEnd = () => {
      if (!active) return
      setSseConnected(false)
      void fetchJob('background')
    }
    const cleanup = api.streamSse(
      `/v1/tasks/${jobId}/stream`,
      (data) => {
        if (!active) return
        try {
          const parsed = JSON.parse(data)
          if (parsed?.event === 'progress' || parsed?.event === 'done') {
            setSseConnected(true)
            void fetchJob('background')
          }
        } catch {
          // Ignore malformed SSE payloads
        }
      },
      onStreamEnd,
      onStreamEnd,
    )

    return () => {
      active = false
      cleanup()
      setSseConnected(false)
    }
  }, [fetchJob, jobId, jobActive])

  if (isLoading) return <Loading />

  if (error || !job) {
    return (
      <div className="space-y-4">
        <div className="rounded-md border border-destructive/50 bg-destructive/10 p-4 text-destructive">
          {error || '未找到任务'}
        </div>
        <Button variant="outline" onClick={onBack}>
          返回任务列表
        </Button>
      </div>
    )
  }

  const progress = job.total_skus > 0 ? Math.round((job.done_skus / job.total_skus) * 100) : 0
  const hasFailures = job.status === 'failed' || job.status === 'partial_fail'
  const itemCounts = new Map<string, number>()
  for (const item of job.job_items ?? []) {
    const label = ITEM_LABELS[item.status] ?? item.status
    itemCounts.set(label, (itemCounts.get(label) ?? 0) + 1)
  }
  const canOperate = role !== 'reviewer'
  const canControl = canOperate && !TERMINAL_STATUSES.includes(job.status) && job.control_state !== 'cancelled'
  const updateControl = async (action: keyof typeof CONTROL_LABELS) => {
    setControlBusy(true)
    setControlNotice('')
    try {
      const result = await api.post<{ affected_skus: number }>(`/v1/tasks/${jobId}/control`, { action })
      setControlNotice(`${CONTROL_LABELS[action]}已生效，处理 ${result.affected_skus} 个 SKU。`)
      setConfirmCancel(false)
      await fetchJob('mutation')
    } catch (error) {
      setControlNotice(error instanceof Error ? error.message : '操作失败')
    } finally {
      setControlBusy(false)
    }
  }
  const { results, attempts, activeFailures } = resolveTaskDetailAssets(job)
  const handleRepairUpdate = async (message?: string) => {
    if (message) {
      setAwaitingRepair(true)
      setRepairNotice(message)
    }
    await fetchJob('mutation')
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
        <div>
          <h2 className="text-2xl font-bold tracking-tight">任务详情</h2>
          <p className="font-mono text-sm text-muted-foreground">{job.job_id}</p>
          {skuFocus && <p className="break-all text-sm">待处理 SKU · {skuFocus}</p>}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {sseConnected && (
            <span className="flex items-center gap-1 text-xs text-muted-foreground">
              <Loader2 className="h-3 w-3 animate-spin" />
              实时
            </span>
          )}
          <Button variant="outline" size="sm" onClick={() => void fetchJob()}>
            <RefreshCw className="mr-2 h-4 w-4" />
            刷新
          </Button>
          {role === 'admin' && <Button variant="outline" size="sm" onClick={downloadDiagnostics} disabled={diagnosticBusy}>下载任务诊断</Button>}
          {canOperate && !job.is_demo && TERMINAL_STATUSES.includes(job.status) && !legacyRetryRunning && (
            <Button asChild variant="outline" size="sm">
              <Link href={`/batch?reuseJobId=${job.job_id}`}><RotateCcw className="mr-2 h-4 w-4" />沿用配置再次生成</Link>
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={onBack}>
            返回任务列表
          </Button>
        </div>
      </div>

      {job.is_demo && <p className="rounded-md border p-3 text-sm">免计费示例 · 打开主图的两个版本，对照合成原图。退回错色版本，把保持深蓝色的版本设为定稿，再下载交付包。</p>}

      {job.legacy_retry && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border bg-muted/20 p-3 text-sm">
          <p>{legacyRetryRunning ? '此前提交的重试正在运行，结束后可继续处理原任务中的失败图。' : `此前提交的重试 · ${STATUS_LABELS[job.legacy_retry.status]}`}</p>
          <Button asChild variant="outline" size="sm">
            <Link href={`/tasks?jobId=${job.legacy_retry.job_id}`}>{legacyRetryRunning ? '查看重试进度' : '查看此前重试结果'}</Link>
          </Button>
        </div>
      )}
      {(repairRunning || repairNotice) && (
        <div role="status" className="flex items-center gap-2 rounded-md border bg-muted/20 p-3 text-sm">
          {(repairRunning || awaitingRepair) && <Loader2 className="h-4 w-4 animate-spin" />}
          <p>{repairRunning || awaitingRepair ? repairNotice || '正在补生成，完成后将更新此任务。' : '本轮补生成已结束，请查看当前结果。'}</p>
        </div>
      )}
      {(hasFailures || repairRunning) && <TaskFailureSummary
        jobId={jobId}
        assets={skuFocus ? results.filter((asset) => asset.sku_id === skuFocus) : results}
        items={(job.job_items ?? []).filter((item) => !skuFocus || item.sku_id === skuFocus)}
        disabled={legacyRetryRunning || repairRunning || awaitingRepair}
        canRepair={canOperate}
        onUpdate={handleRepairUpdate}
      />}
      {!job.is_demo && <TaskExceptionHistory job={job} />}

      <Card>
        <CardHeader>
          <CardTitle className="flex items-center gap-2">
            状态
            <Badge variant={hasFailures ? 'destructive' : job.status === 'done' ? 'outline' : 'default'}>
              {repairRunning ? '补生成中' : job.control_state === 'paused' ? '排队项已暂停' : job.control_state === 'cancelled' ? '排队项已取消' : STATUS_LABELS[job.status]}
            </Badge>
          </CardTitle>
        </CardHeader>
        <CardContent className="space-y-3">
          <div className="flex justify-between text-sm">
            <span className="text-muted-foreground">已处理 SKU</span>
            <span className="font-medium">
              {job.done_skus}/{job.total_skus}
            </span>
          </div>
          <Progress value={progress} className="h-2" />
          <div className="flex flex-wrap gap-2 text-sm">{[...itemCounts].map(([label, count]) => <Badge key={label} variant="outline">{label} {count}</Badge>)}</div>
          {activeFailures.length > 0 && <p role="status" className="text-sm text-muted-foreground">
            尚未结束的 SKU 已有 {activeFailures.length} 次生成尝试失败，不计入最终失败。生成或重试结束后将更新结果。
          </p>}
          {canControl && <div className="space-y-2 border-t pt-2 text-sm">
            <p className="text-muted-foreground">操作影响等待投递和排队中的 SKU。已经执行的 SKU 会继续并保存结果。</p>
            <div className="flex flex-wrap gap-2">
              <Button type="button" size="sm" variant="outline" disabled={controlBusy} onClick={() => updateControl(job.control_state === 'paused' ? 'resume' : 'pause')}>{job.control_state === 'paused' ? '继续' : '暂停'}</Button>
              {confirmCancel ? <>
                <Button type="button" size="sm" variant="destructive" disabled={controlBusy} onClick={() => updateControl('cancel')}>确认取消排队项</Button>
                <Button type="button" size="sm" variant="outline" disabled={controlBusy} onClick={() => setConfirmCancel(false)}>返回</Button>
              </> : <Button type="button" size="sm" variant="outline" disabled={controlBusy} onClick={() => setConfirmCancel(true)}>取消排队项</Button>}
            </div>
          </div>}
          {controlNotice && <p role="status" className="text-sm">{controlNotice}</p>}
          <div className="grid grid-cols-1 gap-2 pt-2 text-xs text-muted-foreground sm:grid-cols-3">
            <div>
              <div className="text-[11px] uppercase tracking-wide">创建时间</div>
              <div className="text-foreground">{fmtTime(job.created_at)}</div>
            </div>
            <div>
              <div className="text-[11px] uppercase tracking-wide">开始时间</div>
              <div className="text-foreground">{fmtTime(job.started_at)}</div>
            </div>
            <div>
              <div className="text-[11px] uppercase tracking-wide">结束时间</div>
              <div className="text-foreground">{fmtTime(job.finished_at)}</div>
            </div>
          </div>
        </CardContent>
      </Card>

      <TaskImageReview job={job} canReview={role !== 'operator'} canRepair={canOperate && !legacyRetryRunning} onRepair={handleRepairUpdate} />
      <Card>
        <CardHeader>
          <CardTitle>提交内容</CardTitle>
        </CardHeader>
        <CardContent>
          <SkuInputList
            payload={job.input_data}
            assets={results}
            referenceProducts={job.reference_products ?? {}}
            jobItems={job.job_items ?? []}
          />
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>素材结果</CardTitle>
        </CardHeader>
        <CardContent className="space-y-4">
          {!results.length && activeFailures.length > 0
            ? <p className="text-sm text-muted-foreground">暂无已确认的素材结果。</p>
            : <AssetGallery assets={results} jobId={job.job_id} canManualApprove={role === 'admin' || role === 'reviewer'} />}
          {activeFailures.length > 0 && (
            <section aria-label="进行中的 SKU · 失败尝试" className="space-y-2 rounded-md border p-3">
              <h3 className="text-sm font-medium">进行中的 SKU · 失败尝试</h3>
              <AssetGallery assets={activeFailures} showAttempts />
            </section>
          )}
          {attempts.length > 0 && (
            <details className="rounded-md border p-3">
              <summary className="cursor-pointer text-sm font-medium">历史生成尝试 ({attempts.length})</summary>
              <div className="pt-3"><AssetGallery assets={attempts} showAttempts /></div>
            </details>
          )}
        </CardContent>
      </Card>
    </div>
  )
}

function fmtTime(iso: string | null): string {
  if (!iso) return '—'
  try {
    return new Date(iso).toLocaleString()
  } catch {
    return iso
  }
}

function TaskList() {
  const role = useAuth((state) => state.user?.role)
  const router = useRouter()
  const searchParams = useSearchParams()
  const search = searchParams.toString()
  const page = Math.max(1, Number(searchParams.get('page')) || 1)
  const [jobs, setJobs] = useState<Job[]>([])
  const [hasNext, setHasNext] = useState(false)
  const [isLoading, setIsLoading] = useState(true)
  const [isBulkDeleting, setIsBulkDeleting] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const failedIds = useMemo(() => jobs.filter((j) => j.status === 'failed').map((j) => j.job_id), [jobs])
  const [cleanupSummary, setCleanupSummary] = useState<string | null>(null)
  const [exceptions, setExceptions] = useState<{ items: TaskException[]; has_more: boolean }>()
  const [exceptionsError, setExceptionsError] = useState('')

  async function loadExceptions() {
    setExceptionsError('')
    try {
      setExceptions(await api.get<{ items: TaskException[]; has_more: boolean }>('/v1/tasks/exceptions'))
    } catch (caught) {
      setExceptionsError(caught instanceof Error ? caught.message : '加载待处理任务失败')
    }
  }

  useEffect(() => { void loadExceptions() }, [])

  const fetchJobs = async (signal?: AbortSignal) => {
    setIsLoading(true)
    setError(null)
    try {
      const params = new URLSearchParams(search)
      params.set('limit', '50')
      const data = await api.get<{ jobs: Job[]; has_next: boolean }>(`/v1/tasks?${params}`, { signal })
      if (signal?.aborted) return
      setJobs(data.jobs)
      setHasNext(data.has_next)
    } catch (err) {
      if (signal?.aborted) return
      setJobs([])
      setHasNext(false)
      if (err instanceof ApiError && err.status === 401) return
      setError(err instanceof Error ? err.message : '加载任务列表失败')
    } finally {
      if (!signal?.aborted) setIsLoading(false)
    }
  }

  const deleteJob = async (jobId: string) => {
    try {
      await api.delete(`/v1/tasks/${jobId}`)
      setJobs((prev) => prev.filter((j) => j.job_id !== jobId))
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return
      setError(err instanceof Error ? err.message : '删除任务失败')
    }
  }

  const deleteAllFailed = async () => {
    const jobIds = failedIds
    if (!jobIds.length || !window.confirm(`删除当前列表中的 ${jobIds.length} 个失败任务？任务及关联素材记录将从任务中心移除。`)) return
    setIsBulkDeleting(true)
    setError(null)
    try {
      const result = await api.delete<{ deleted_ids: string[]; skipped_ids: string[] }>('/v1/tasks/failed', { job_ids: jobIds })
      const deleted = new Set(result.deleted_ids)
      setJobs((current) => current.filter((job) => !deleted.has(job.job_id)))
      setCleanupSummary(`已删除 ${deleted.size} 个失败任务${result.skipped_ids.length ? `，${result.skipped_ids.length} 个已处理或状态已变化` : ''}。`)
    } catch (err) {
      if (err instanceof ApiError && err.status === 401) return
      setError(err instanceof Error ? err.message : '批量删除失败')
    } finally {
      setIsBulkDeleting(false)
    }
  }

  useEffect(() => {
    const controller = new AbortController()
    void fetchJobs(controller.signal)
    return () => controller.abort()
  }, [search])

  const goToPage = (next: number) => {
    const params = new URLSearchParams(search)
    params.set('page', String(next))
    router.push(`/tasks?${params}`)
  }

  return (
    <div className="space-y-6">
      <div className="flex items-center justify-between">
        <div>
          <h2 className="text-2xl font-bold tracking-tight">任务列表</h2>
          <p className="text-muted-foreground">当前租户的所有生成任务。</p>
        </div>
        <div className="flex items-center gap-2">
          {role === 'admin' && failedIds.length > 0 && (
            <Button
              variant="outline"
              size="sm"
              onClick={deleteAllFailed}
              disabled={isBulkDeleting}
              className="text-destructive hover:text-destructive"
            >
              <Trash2 className={`mr-2 h-4 w-4 ${isBulkDeleting ? 'animate-pulse' : ''}`} />
              清理本页失败任务 ({failedIds.length})
            </Button>
          )}
          <Button variant="outline" size="sm" onClick={() => { void fetchJobs(); void loadExceptions() }} disabled={isLoading}>
            <RefreshCw className={`mr-2 h-4 w-4 ${isLoading ? 'animate-spin' : ''}`} />
            刷新
          </Button>
        </div>
      </div>

      {error && (
        <div className="rounded-md border border-destructive/50 bg-destructive/10 p-4 text-destructive">
          {error}
        </div>
      )}

      {cleanupSummary && <p role="status" className="text-sm text-muted-foreground">{cleanupSummary}</p>}

      <details className="rounded-md border p-3">
        <summary className="cursor-pointer text-sm font-medium">待处理任务 {exceptions ? `(${exceptions.items.length}${exceptions.has_more ? '+' : ''})` : ''}</summary>
        {exceptionsError && <p role="alert" className="mt-2 text-sm text-destructive">{exceptionsError}</p>}
        {exceptions && !exceptions.items.length && <p className="mt-2 text-sm text-muted-foreground">暂无待处理任务。</p>}
        <ul className="mt-2 divide-y">
          {exceptions?.items.map((item) => {
            const params = new URLSearchParams(search)
            params.set('jobId', item.job_id)
            params.set('skuFocus', item.sku_id)
            return <li key={item.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 py-2 text-sm">
              <Link className="break-all font-medium underline" href={`/tasks?${params}`}>{item.sku_id}</Link>
              <span>{EXCEPTION_LABELS[item.code] ?? '待核对'}</span>
              <span className="text-muted-foreground">{fmtTime(item.updated_at)}</span>
            </li>
          })}
        </ul>
      </details>

      <form key={search} className="flex flex-wrap items-end gap-3" onSubmit={(event) => {
        event.preventDefault()
        const query = new URLSearchParams()
        new FormData(event.currentTarget).forEach((value, name) => {
          if (typeof value === 'string' && value.trim()) query.set(name, value.trim())
        })
        router.push(query.size ? `/tasks?${query}` : '/tasks')
      }}>
        <label className="grid gap-1 text-sm">SKU<input name="sku" defaultValue={searchParams.get('sku') ?? ''} maxLength={255} className="h-9 rounded-md border bg-background px-2" /></label>
        <label className="grid gap-1 text-sm">状态<select name="status" defaultValue={searchParams.get('status') ?? ''} className="h-9 rounded-md border bg-background px-2"><option value="">全部</option>{Object.entries(STATUS_LABELS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
        <label className="grid gap-1 text-sm">平台<select name="platform" defaultValue={searchParams.get('platform') ?? ''} className="h-9 rounded-md border bg-background px-2"><option value="">全部</option>{PLATFORM_OPTIONS.map(({ value, label }) => <option key={value} value={value}>{label}</option>)}</select></label>
        <label className="grid gap-1 text-sm">起始日期（UTC）<input type="date" name="start_date" defaultValue={searchParams.get('start_date') ?? ''} className="h-9 rounded-md border bg-background px-2" /></label>
        <label className="grid gap-1 text-sm">截止日期（UTC）<input type="date" name="end_date" defaultValue={searchParams.get('end_date') ?? ''} className="h-9 rounded-md border bg-background px-2" /></label>
        <Button type="submit" size="sm">查询</Button>
        <Button asChild variant="ghost" size="sm"><Link href="/tasks">清空筛选</Link></Button>
      </form>

      <Card>
        <CardHeader>
          <CardTitle>任务记录</CardTitle>
        </CardHeader>
        <CardContent>
          {isLoading ? (
            <Loading />
          ) : jobs.length === 0 ? (
            <p className="text-sm text-muted-foreground">暂无任务。</p>
          ) : (
            <JobTable jobs={jobs} onDelete={role === 'admin' ? deleteJob : undefined} search={search} />
          )}
        </CardContent>
      </Card>
      <nav aria-label="任务列表分页" className="flex items-center gap-3">
        <Button type="button" variant="outline" size="sm" disabled={isLoading || page <= 1} onClick={() => goToPage(page - 1)}>上一页</Button>
        <span className="text-sm">第 {page} 页</span>
        <Button type="button" variant="outline" size="sm" disabled={isLoading || !hasNext} onClick={() => goToPage(page + 1)}>下一页</Button>
      </nav>
    </div>
  )
}

function TasksView() {
  const router = useRouter()
  const searchParams = useSearchParams()
  const jobId = searchParams.get('jobId')

  const clearJob = () => {
    const params = new URLSearchParams(searchParams.toString())
    params.delete('jobId')
    params.delete('skuFocus')
    router.push(params.size ? `/tasks?${params}` : '/tasks')
  }

  return jobId ? <TaskDetail key={jobId} jobId={jobId} skuFocus={searchParams.get('skuFocus')} onBack={clearJob} /> : <TaskList />
}

export default function TasksPage() {
  return (
    <Suspense fallback={<Loading />}>
      <TasksView />
    </Suspense>
  )
}
