'use client'

import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '@/lib/api'
import { GENERATION_OUTPUT_LABELS, PHOTO_ROLES, PLATFORM_OPTIONS, generationPlan } from '@/lib/sku-options'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Textarea } from '@/components/ui/textarea'
import { TaskModelComparison } from '@/components/TaskModelComparison'
import { TaskRepairHistory } from '@/components/TaskRepairHistory'
import { resolveTaskAssets } from '@/lib/task-assets'
import { getSlotRepairHistory } from '@/lib/task-repair-history'
import type { Asset, JobDetail, JobItem } from '@/types/job'

const PHOTO_LABELS: Record<string, string> = { ...PHOTO_ROLES, cover: '封面' }

const REASONS = {
  design: '款式或版型改变', color: '颜色错误', text: '文字或标识错误', pattern: '图案改变',
  texture: '材质或纹理错误', details: '纽扣、领口或走线错误', platform: '平台要求', other: '其他',
}
const DECISIONS = { approved: '可上架', revise: '需修图', discard: '弃用' } as const
type Decision = keyof typeof DECISIONS
type Review = {
  asset_id: string
  decision: Decision
  reasons: string[]
  note: string
  final: boolean
  reviewer_id: string
  updated_at: string
}
type ReviewResponse = {
  reviews: Review[]
  exports: Array<{ user_id: string; created_at: string; metadata: { export_id: string; files: number; missing: number } }>
}

export function TaskImageReview({ job, canReview, canRepair, onRepair }: {
  job: JobDetail; canReview: boolean; canRepair: boolean; onRepair: (message?: string) => Promise<void>
}) {
  const endpoint = `/v1/tasks/${job.job_id}`
  const [reviewData, setReviewData] = useState<ReviewResponse>()
  const [activeSlot, setActiveSlot] = useState<string | null>(null)
  const [skuFilter, setSkuFilter] = useState('')
  const [platformFilter, setPlatformFilter] = useState('')
  const [allowPartial, setAllowPartial] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const opener = useRef<HTMLButtonElement | null>(null)
  const skus = job.input_data?.skus ?? []
  const slots = useMemo(() => {
    const grouped = new Map<string, Asset[]>()
    for (const asset of job.assets) {
      if (!asset.file_path) continue
      const key = JSON.stringify([asset.sku_id, asset.output_type, asset.platform])
      const versions = grouped.get(key) ?? []
      versions.push(asset)
      grouped.set(key, versions)
    }
    return grouped
  }, [job.assets])
  const reviews = new Map(reviewData?.reviews.map((review) => [review.asset_id, review]))
  const versions = activeSlot ? slots.get(activeSlot) ?? [] : []
  const original = skus.find((sku) => sku.sku_id === versions[0]?.sku_id)
  const currentVersion = activeSlot && resolveTaskAssets(job.assets.filter(asset =>
    JSON.stringify([asset.sku_id, asset.output_type, asset.platform]) === activeSlot,
  ).map(asset => ({ ...asset, review_decision: reviews.get(asset.asset_id)?.decision }))).results[0]
  const options = [...new Set(skus.flatMap((sku) => sku.target_platforms))]

  useEffect(() => {
    const controller = new AbortController()
    void api.get<ReviewResponse>(`${endpoint}/reviews`, { signal: controller.signal }).then(setReviewData).catch((caught: Error) => {
      if (!controller.signal.aborted) setError(caught.message || '审图记录加载失败')
    })
    return () => controller.abort()
  }, [endpoint])

  const reload = async () => setReviewData(await api.get<ReviewResponse>(`${endpoint}/reviews`))
  const exportFiles = async () => {
    setBusy(true)
    setError('')
    try {
      const result = await api.download(`${endpoint}/export`, {
        sku_ids: skuFilter ? [skuFilter] : [],
        platforms: platformFilter ? [platformFilter] : [],
        allow_partial: allowPartial,
      })
      const url = URL.createObjectURL(result.blob)
      const link = document.createElement('a')
      link.href = url
      link.download = result.fileName ?? `mediaforge-${job.job_id}.zip`
      link.click()
      window.setTimeout(() => URL.revokeObjectURL(url), 1000)
      await reload()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '导出失败')
    } finally {
      setBusy(false)
    }
  }

  const visibleSkus = skus.filter((sku) => !skuFilter || sku.sku_id === skuFilter)
  return (
    <section className="space-y-3 rounded-xl border bg-card p-4">
      <h2 className="text-base font-semibold">人工审图与交付</h2>
      <div className="flex flex-wrap items-end gap-3">
        <label className="grid gap-1 text-sm">SKU<select className="h-9 rounded-md border bg-background px-2" value={skuFilter} onChange={(event) => setSkuFilter(event.target.value)}><option value="">全部商品</option>{skus.map((sku) => <option key={sku.sku_id}>{sku.sku_id}</option>)}</select></label>
        <label className="grid gap-1 text-sm">平台<select className="h-9 rounded-md border bg-background px-2" value={platformFilter} onChange={(event) => setPlatformFilter(event.target.value)}><option value="">全部平台</option>{options.map((platform) => <option key={platform} value={platform}>{PLATFORM_OPTIONS.find((item) => item.value === platform)?.label ?? platform}</option>)}</select></label>
        <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={allowPartial} onChange={(event) => setAllowPartial(event.target.checked)} />允许缺项，附缺项清单</label>
        <Button type="button" size="sm" disabled={busy || !reviewData || !skus.length} onClick={exportFiles}>{busy ? '正在打包' : '导出定稿 ZIP'}</Button>
      </div>
      {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
      <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">
        {visibleSkus.flatMap((sku) => generationPlan(sku.target_platforms, sku.output_types, sku.skipped_image_slots)
          .filter((row) => !platformFilter || row.platform === platformFilter)
          .flatMap((row) => row.slots.map((slot) => {
            const detail = ['scene', 'feature', 'closeup'].includes(slot)
            const filePlatform = detail ? `${row.platform}:${slot}` : row.platform
            const output = detail ? 'detail_page' : slot
            const key = JSON.stringify([sku.sku_id, output, filePlatform])
            const candidates = slots.get(key) ?? []
            const final = candidates.some((asset) => reviews.get(asset.asset_id)?.final)
            const inspected = candidates.some((asset) => reviews.has(asset.asset_id))
            return (
              <button type="button" key={key} disabled={!candidates.length} onClick={(event) => { opener.current = event.currentTarget; setActiveSlot(key) }} className="flex items-center justify-between gap-2 rounded-md border p-2 text-left text-sm hover:bg-muted disabled:opacity-70">
                <span className="min-w-0 break-words">{sku.sku_id} · {row.label} · {GENERATION_OUTPUT_LABELS[slot]}</span>
                <Badge variant="secondary" className="shrink-0">{final ? '已定稿' : !candidates.length ? '缺图' : inspected ? '待定稿' : '待审'}</Badge>
              </button>
            )
          })))}
      </div>
      {!!reviewData?.exports.length && <details className="text-sm"><summary className="cursor-pointer">最近导出记录</summary><ul className="mt-2 space-y-1">{reviewData.exports.map((record) =>
        <li key={record.metadata.export_id} className="break-all text-muted-foreground">{new Date(record.created_at).toLocaleString()} · {record.metadata.files} 张 · 缺 {record.metadata.missing} 张 · 操作人 {record.user_id}</li>,
      )}</ul></details>}
      {!job.is_demo && job.finished_at && !!skus.length && reviewData && <TaskModelComparison job={job} reviews={reviewData.reviews} />}
      <Dialog open={!!activeSlot} onOpenChange={(open) => { if (!open) setActiveSlot(null) }}>
        <DialogContent className="max-h-[90dvh] max-w-5xl overflow-y-auto" onCloseAutoFocus={(event) => { event.preventDefault(); opener.current?.focus() }}>
          <DialogHeader><DialogTitle>对照原图审图 · {original?.sku_id}</DialogTitle></DialogHeader>
          {activeSlot && <CompareVersions key={activeSlot} endpoint={endpoint} versions={versions} reviews={reviews}
            original={original?.product_image_url} preserve={original?.must_preserve} colorVariant={original?.color_variant}
            items={job.job_items ?? []}
            repairableId={canRepair && currentVersion && !job.is_demo && job.control_state === 'active' &&
              ['done', 'failed', 'partial_fail'].includes(job.status) && reviews.get(currentVersion.asset_id)?.decision === 'revise'
              ? currentVersion.asset_id : undefined}
            onRepair={async () => { setActiveSlot(null); await onRepair('已提交此图位补生成，完成后可对照新旧版本。') }}
            onSaved={reload} canReview={canReview} />}
        </DialogContent>
      </Dialog>
    </section>
  )
}

function CompareVersions({ versions, reviews, original, preserve, colorVariant, endpoint, items, onSaved, canReview, repairableId, onRepair }: {
  versions: Asset[]; reviews: Map<string, Review>; original?: string; preserve?: string; colorVariant?: string;
  endpoint: string; onSaved: () => Promise<void>
  canReview: boolean
  repairableId?: string; onRepair: () => Promise<void>
  items: JobItem[]
}) {
  const [chosenId, setChosenId] = useState(versions.find((asset) => reviews.get(asset.asset_id)?.final)?.asset_id ?? versions[versions.length - 1]?.asset_id)
  const [compareId, setCompareId] = useState('')
  const [magnification, setMagnification] = useState(100)
  const asset = versions.find((version) => version.asset_id === chosenId)
  const compare = versions.find((version) => version.asset_id === compareId)
  if (!asset) return <p>图片版本已不可用，请关闭后刷新任务。</p>
  const attempts = items.find(item => item.sku_id === asset.sku_id)?.generation_context?.image_attempts
  function attemptFor(row: Asset) {
    return attempts?.find((attempt) => row.file_path && attempt.file_path === row.file_path)
  }
  function sourcesFor(attempt?: Record<string, unknown>): Array<{ role: string; src?: string }> {
    const photos = Array.isArray(attempt?.product_input_photos) ? attempt.product_input_photos.flatMap((photo) =>
      photo && typeof photo.role === 'string' && typeof photo.url === 'string'
        ? [{ role: photo.role, src: photo.url }]
        : [],
    ) : []
    return photos.length ? photos : [{
      role: typeof attempt?.product_photo_role === 'string' ? attempt.product_photo_role : 'cover',
      src: typeof attempt?.product_image_url === 'string' ? attempt.product_image_url : original,
    }]
  }
  function sourceFigures(photos: Array<{ role: string; src?: string }>, version: string) {
    return photos.map(({ role, src }, index) => ({
      label: `${version}使用的商品照片 · ${index + 1} ${PHOTO_LABELS[role] ?? role}${index === 0 && role !== 'cover' ? '（主视角）' : ''}`,
      src,
    }))
  }
  const attempt = attemptFor(asset)
  const mainSources = sourcesFor(attempt)
  const mainFigures = sourceFigures(mainSources, '审图版本')
  const compareSources = compare ? sourcesFor(attemptFor(compare)) : []
  const photos = [
    mainFigures[0],
    { label: '审图版本', src: asset.file_path },
    ...mainFigures.slice(1),
    ...(compare ? [{ label: '比较版本', src: compare.file_path }] : []),
    ...(compare && JSON.stringify(compareSources) !== JSON.stringify(mainSources) ? sourceFigures(compareSources, '比较版本') : []),
  ]
  return (
    <div className="space-y-3">
      {colorVariant && <p className="text-sm">SKU 颜色 · {colorVariant}</p>}
      <p className="whitespace-pre-wrap text-sm">必保细节 · {preserve || '提交时未填写，审图时请逐项核对原图。'}</p>
      <div className="flex flex-wrap gap-3 text-sm">
        <label>审图版本 <select aria-label="审图版本" value={chosenId} onChange={(event) => setChosenId(event.target.value)} className="max-w-full rounded-md border bg-background p-1">{versions.map((row, index) => <option key={row.asset_id} value={row.asset_id}>版本 {index + 1} · {row.model_used} · {reviews.get(row.asset_id)?.final ? '定稿' : reviews.get(row.asset_id) ? DECISIONS[reviews.get(row.asset_id)!.decision] : '待审'}</option>)}</select></label>
        <label>比较版本 <select value={compareId} onChange={(event) => setCompareId(event.target.value)} className="rounded-md border bg-background p-1"><option value="">关闭对比</option>{versions.map((row, index) => <option key={row.asset_id} value={row.asset_id}>版本 {index + 1}</option>)}</select></label>
        <label>放大 <select value={magnification} onChange={(event) => setMagnification(Number(event.target.value))} className="rounded-md border bg-background p-1"><option value={100}>100%</option><option value={200}>200%</option><option value={400}>400%</option></select></label>
      </div>
      <div className="grid gap-2 sm:grid-cols-2">
        {photos.map(({ label, src }) => (
          <figure key={label} className="min-w-0 space-y-1 text-sm">
            <figcaption>{label}</figcaption>
            <div className="h-56 overflow-auto rounded-md border bg-muted/25" tabIndex={0} aria-label={`${label} 可滚动查看局部`}>
              {src ? <img src={src} alt={label} style={{ width: `${magnification}%`, maxWidth: 'none' }} /> : <p className="p-3 text-muted-foreground">原图不可用</p>}
            </div>
          </figure>
        ))}
      </div>
      <GenerationSettings key={`settings-${asset.asset_id}`} endpoint={endpoint} asset={asset} attempt={attempt} />
      {canReview && <ReviewForm key={`review-${asset.asset_id}`} asset={asset} review={reviews.get(asset.asset_id)} endpoint={endpoint} onSaved={onSaved} />}
      {repairableId === asset.asset_id && <ReviewRepair key={`${asset.asset_id}-${reviews.get(asset.asset_id)?.updated_at}`}
        review={reviews.get(asset.asset_id)!} endpoint={endpoint} onRepair={onRepair} history={getSlotRepairHistory(items, asset)} />}
    </div>
  )
}

function ReviewRepair({ review, endpoint, onRepair, history }: {
  review: Review; endpoint: string; onRepair: () => Promise<void>; history: ReturnType<typeof getSlotRepairHistory>
}) {
  const [instruction, setInstruction] = useState(
    [...review.reasons.map(reason => REASONS[reason as keyof typeof REASONS] ?? reason), review.note].filter(Boolean).join('。').slice(0, 500),
  )
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  return <form className="space-y-2 border-t pt-3" onSubmit={async event => {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      await api.post(`${endpoint}/repair-images`, { asset_ids: [review.asset_id], instruction })
      await onRepair()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '补生成提交失败')
    } finally {
      setBusy(false)
    }
  }}>
    <TaskRepairHistory history={history} editor={{ value: instruction, onChange: setInstruction, disabled: busy }} />
    <label className="grid gap-1 text-sm">本次补生成要求<Textarea value={instruction} maxLength={500} disabled={busy} onChange={event => setInstruction(event.target.value)} /></label>
    <Button type="submit" size="sm" disabled={busy}>{busy ? '提交中' : '仅补生成这个图位'}</Button>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
  </form>
}

function GenerationSettings({ endpoint, asset, attempt }: {
  endpoint: string; asset: Asset; attempt?: Record<string, unknown>
}) {
  const [current, setCurrent] = useState<{ model_id: string; rules: Record<string, string> }>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const compareSettings = async () => {
    setBusy(true)
    setError('')
    try {
      setCurrent(await api.get(endpoint + '/generation-settings'))
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '读取当前配置失败')
    } finally {
      setBusy(false)
    }
  }
  const display = (key: string) => typeof attempt?.[key] === 'string' ? String(attempt[key]) : '未知'
  const currentRule = current?.rules[asset.platform?.split(':')[0] ?? '']
  return <details className="space-y-2 rounded-md border p-2 text-sm">
    <summary className="cursor-pointer">查看此版本的生成依据</summary>
    <dl className="grid gap-1 break-all sm:grid-cols-2">
      <div><dt>实际模型</dt><dd>{display('model_id')}</dd></div>
      <div><dt>尺寸和比例</dt><dd>{display('image_size')} · {display('aspect_ratio')}</dd></div>
      <div><dt>原图角色和版本</dt><dd>{display('product_photo_role')} · {display('product_id')}</dd></div>
      <div><dt>风格参考和版本</dt><dd>{display('reference_id')} · {display('reference_version')}</dd></div>
      <div><dt>图位规则版本</dt><dd>{display('rules_version').slice(0, 12)}</dd></div>
      <div><dt>请求路由</dt><dd>{display('router')}</dd></div>
    </dl>
    {typeof attempt?.prompt === 'string' && <details><summary className="cursor-pointer">查看实际提示词</summary><p className="whitespace-pre-wrap break-words">{attempt.prompt}</p></details>}
    <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void compareSettings()}>{busy ? '读取中' : '核对当前模型和规则'}</Button>
    {current && <p role="status" className="break-words">当前模型 {current.model_id}，{attempt?.model_id ? (current.model_id === attempt.model_id ? '与此版本一致' : '已变化') : '历史模型未知'}。当前规则 {currentRule?.slice(0, 12) || '未知'}，{attempt?.rules_version && currentRule ? (currentRule === attempt.rules_version ? '与此版本一致' : '已变化') : '缺少可对照版本'}。</p>}
    {error && <p role="alert" className="text-destructive">{error}</p>}
  </details>
}

function ReviewForm({ asset, review, endpoint, onSaved }: {
  asset: Asset; review?: Review; endpoint: string; onSaved: () => Promise<void>
}) {
  const [decision, setDecision] = useState<Decision | ''>(review?.decision ?? '')
  const [reasons, setReasons] = useState(review?.reasons ?? [])
  const [note, setNote] = useState(review?.note ?? '')
  const [final, setFinal] = useState(review?.final ?? false)
  const [busy, setBusy] = useState(false)
  const [result, setResult] = useState('')
  return (
    <form className="space-y-2 border-t pt-3" onSubmit={async (event) => {
      event.preventDefault()
      if (!decision) return
      setBusy(true)
      setResult('')
      try {
        await api.put(`${endpoint}/reviews/${asset.asset_id}`, { decision, note, reasons: decision === 'approved' ? [] : reasons, final: decision === 'approved' && final })
        await onSaved()
        setResult('审图结论已保存。')
      } catch (caught) {
        setResult(caught instanceof Error ? caught.message : '保存失败')
      } finally {
        setBusy(false)
      }
    }}>
      <p className="text-xs text-muted-foreground">机器结果 · {asset.status === 'success' ? '通过生成检查' : asset.error_msg || '生成检查失败'}</p>
      <label className="flex items-center gap-2 text-sm">人工结论
        <select required value={decision} onChange={(event) => setDecision(event.target.value as Decision | '')} className="h-8 rounded-md border bg-background px-2"><option value="">选择人工结论</option>{Object.entries(DECISIONS).map(([value, label]) => <option key={value} value={value} disabled={value === 'approved' && asset.status !== 'success'}>{label}</option>)}</select>
      </label>
      {decision && decision !== 'approved' && <fieldset className="flex flex-wrap gap-2 text-sm"><legend className="mb-1">退回原因</legend>{Object.entries(REASONS).map(([key, label]) => (
        <label key={key} className="flex items-center gap-1"><input type="checkbox" checked={reasons.includes(key)} onChange={(event) => setReasons(event.target.checked ? [...reasons, key] : reasons.filter((item) => item !== key))} />{label}</label>
      ))}</fieldset>}
      <Textarea aria-label="审图说明" placeholder="说明需要检查的区域或问题" maxLength={1000} value={note} onChange={(event) => setNote(event.target.value)} />
      {decision === 'approved' && <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={final} onChange={(event) => setFinal(event.target.checked)} />选为此图位的交付版本</label>}
      <Button type="submit" size="sm" disabled={busy || !decision || (decision !== 'approved' && !reasons.length && !note.trim())}>保存审图</Button>
      {result && <p role="status" className="text-sm">{result}</p>}
      {review && <p className="break-all text-xs text-muted-foreground">上次审核 · {new Date(review.updated_at).toLocaleString()} · {review.reviewer_id}</p>}
    </form>
  )
}
