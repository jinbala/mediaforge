'use client'

import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { api } from '@/lib/api'
import { generationPlan, productPhotoRoles } from '@/lib/sku-options'
import type { JobDetail } from '@/types/job'

type ReviewResult = { asset_id: string; decision: string; reasons: string[]; final: boolean }
const fidelityReasons = new Set(['design', 'color', 'text', 'pattern', 'texture', 'details'])

function signature(job: JobDetail) {
  return JSON.stringify(job.input_data?.skus.map((sku) => [
    sku.sku_id, sku.product_image_url, sku.color_variant ?? '', sku.aspect_ratio ?? 'auto',
    sku.image_size ?? '2K', Object.entries(sku.product_photos ?? {}).sort(),
    Object.entries(sku.slot_product_photos ?? {}).filter(([slot]) => !sku.skipped_image_slots?.includes(slot))
      .map(([slot, selection]) => [slot, productPhotoRoles(selection)]).sort(),
    generationPlan(sku.target_platforms, sku.output_types, sku.skipped_image_slots).flatMap((group) =>
      group.slots.map((slot) => [group.platform, slot].join(':'))).sort(),
  ]).sort(([left], [right]) => String(left).localeCompare(String(right))))
}

function measure(job: JobDetail, reviews: ReviewResult[]) {
  const byAsset = new Map(job.assets.map((asset) => [asset.file_path, asset.asset_id]))
  const byReview = new Map(reviews.map((review) => [review.asset_id, review]))
  const attempts = new Map<string, Record<string, unknown>[]>()
  for (const item of job.job_items ?? []) {
    for (const attempt of item.generation_context?.image_attempts ?? []) {
      const key = JSON.stringify([item.sku_id, attempt.output_type, attempt.platform])
      const entries = attempts.get(key) ?? []
      entries.push(attempt)
      attempts.set(key, entries)
    }
  }
  const planned = (job.input_data?.skus ?? []).flatMap((sku) =>
    generationPlan(sku.target_platforms, sku.output_types, sku.skipped_image_slots).flatMap((group) => group.slots.map((slot) => {
      const detail = ['scene', 'feature', 'closeup'].includes(slot)
      return JSON.stringify([sku.sku_id, detail ? 'detail_page' : slot, detail ? group.platform + ':' + slot : group.platform])
    })))
  let firstApproved = 0
  let firstInspected = 0
  let firstFidelityFailures = 0
  let recordedAttempts = 0
  let knownEstimate = 0
  let unknownPrices = 0
  const models = new Set<string>()
  for (const key of planned) {
    const entries = attempts.get(key) ?? []
    const firstPath = entries[0]?.file_path
    const firstAsset = typeof firstPath === 'string' ? byAsset.get(firstPath) : undefined
    const firstReview = firstAsset ? byReview.get(firstAsset) : undefined
    if (firstReview) {
      firstInspected += 1
      if (firstReview.decision === 'approved') firstApproved += 1
      if (firstReview.reasons.some((reason) => fidelityReasons.has(reason))) firstFidelityFailures += 1
    }
    for (const attempt of entries) {
      recordedAttempts += 1
      if (typeof attempt.model_id === 'string') models.add(attempt.model_id)
      if (typeof attempt.image_calls === 'number' && attempt.image_calls === 0) continue
      if (typeof attempt.estimated_unit_usd === 'number' && typeof attempt.image_calls === 'number') {
        knownEstimate += attempt.estimated_unit_usd * attempt.image_calls
      } else unknownPrices += 1
    }
  }
  const finals = reviews.filter((review) => review.final && review.decision === 'approved').length
  const seconds = job.started_at && job.finished_at
    ? Math.max(0, (Date.parse(job.finished_at) - Date.parse(job.started_at)) / 1000) : null
  return {
    jobId: job.job_id, models: [...models], planned: planned.length, firstApproved, firstInspected, firstFidelityFailures,
    finals, seconds, recordedAttempts, unknownPrices, knownEstimate,
    estimatePerFinal: finals && recordedAttempts && !unknownPrices ? knownEstimate / finals : null,
  }
}

export function TaskModelComparison({ job, reviews }: { job: JobDetail; reviews: ReviewResult[] }) {
  const [otherId, setOtherId] = useState('')
  const [other, setOther] = useState<ReturnType<typeof measure>>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const loadComparison = async () => {
    setBusy(true)
    setOther(undefined)
    setError('')
    try {
      const endpoint = '/v1/tasks/' + encodeURIComponent(otherId.trim())
      const candidate = await api.get<JobDetail>(endpoint)
      if (candidate.is_demo || !candidate.finished_at || !candidate.input_data?.skus.length) {
        setError('请选择另一条已结束且有商品配置的业务任务。')
        return
      }
      if (signature(job) !== signature(candidate)) {
        setError('两次任务的 SKU、原图、尺寸、平台或图位有变化。请用同一组输入比较模型和模板。')
        return
      }
      const result = await api.get<{ reviews: ReviewResult[] }>(endpoint + '/reviews')
      setOther(measure(candidate, result.reviews))
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '无法读取对照任务')
    } finally {
      setBusy(false)
    }
  }
  const sample = measure(job, reviews)
  const cells = (row: ReturnType<typeof measure>) => [
    row.models.join('、') || '未知',
    `${row.firstApproved}/${row.planned}`,
    row.firstInspected ? `${row.firstFidelityFailures}/${row.firstInspected}` : '待审',
    `${row.finals}/${row.planned}`,
    row.seconds === null ? '未知' : `${row.seconds.toFixed(0)} 秒`,
    row.recordedAttempts || '未知',
    row.estimatePerFinal === null ? '未知' : `USD ${row.estimatePerFinal.toFixed(4)}`,
  ]
  const sampleCells = cells(sample)
  const comparisonCells = other ? cells(other) : []
  return <details className="space-y-2 border-t pt-2 text-sm">
    <summary className="cursor-pointer font-medium">用同一组商品比较模型与模板</summary>
    <p className="text-muted-foreground">输入另一条结束的任务编号。首轮可用率的分母包含缺图，关键细节错率使用已完成首轮人工审图的图位。图片成本按已记录调用估算。</p>
    <form className="flex flex-wrap items-end gap-2" onSubmit={(event) => { event.preventDefault(); void loadComparison() }}>
      <label className="min-w-0 flex-1">对照任务编号<input value={otherId} disabled={busy} onChange={(event) => { setOtherId(event.target.value); setOther(undefined) }} className="mt-1 block w-full rounded-md border bg-background p-2" /></label>
      <Button size="sm" disabled={busy || !otherId.trim() || otherId.trim() === job.job_id}>{busy ? '正在对照' : '对照'}</Button>
    </form>
    {error && <p role="alert" className="text-destructive">{error}</p>}
    {other && <div className="overflow-x-auto"><table className="w-full text-left">
      <thead><tr><th>指标</th><th>本任务</th><th>对照任务</th></tr></thead>
      <tbody>{['实际模型', '首轮可用', '关键细节错误', '已定稿', '执行耗时', '已记录尝试', '每张定稿图片估算'].map((label, index) =>
        <tr className="border-t" key={label}><th className="py-1 pr-2 font-medium">{label}</th><td className="px-2">{sampleCells[index]}</td><td className="px-2">{comparisonCells[index]}</td></tr>)}</tbody>
    </table></div>}
  </details>
}
