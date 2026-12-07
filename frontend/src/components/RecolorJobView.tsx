import { useCallback, useEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { RecolorError, RecolorPhoto, RecolorStatus, recolorSelectClass } from '@/components/RecolorShared'
import { RECOLOR_PRODUCT_PAGE_SIZE, RECOLOR_REASONS, recolorApi, recolorError, requestRecolorDownload, type Idempotent, type RecolorJob, type RecolorReview, type RecolorVersion } from '@/lib/recolor-api'
import { getRecolorCompletion } from '@/lib/recolor-progress'

const statusLabels = { queued: '排队中', running: '生成中', ready: '待审核', failed: '生成失败' }
const reviewLabels = { approved: '已通过', revise: '已退回', discard: '已弃用' }
const reasonLabels = { color: '颜色', design: '版型', text: '文字', pattern: '图案', texture: '材质纹理', details: '细节', platform: '平台规范', other: '其他' }
const originalPhoto = (row: RecolorVersion) => row.kind === 'photo' && row.previous_version_id === null
const active = (row: RecolorVersion) => row.kind !== 'photo' && (row.status === 'queued' || row.status === 'running')
const legacyFinal = (row: RecolorVersion) => row.is_final && row.status === 'ready' && row.review?.decision === 'approved' && Boolean(row.file_url)
const approved = (final: boolean): RecolorReview => ({ decision: 'approved', final })
const label = 'block space-y-1 text-sm font-medium'
type Capabilities = { generate: boolean; review: boolean; deliver: boolean }
type Notice = { kind: 'error' | 'success'; message: string }
type Run = (action: () => Promise<string>) => Promise<void>
export type ImportResult = { product_id: string; urls: string[] }

function latest(rows: RecolorVersion[]) {
  return rows.at(-1)
}

export function RecolorJobView({ id, capabilities, transact, onImported, onBusy, onViewGallery }: {
  id: string; capabilities: Capabilities; transact: Idempotent; onImported: (result: ImportResult) => void; onBusy: (busy: boolean) => void; onViewGallery?: (jobId: string) => void
}) {
  const [detail, setDetail] = useState<RecolorJob>()
  const [loadError, setLoadError] = useState('')
  const [notice, setNotice] = useState<Notice>()
  const [busy, setBusy] = useState(false)
  const [colorId, setColorId] = useState('')
  const operation = useRef(false)
  const request = useRef<AbortController | null>(null)
  const refresh = useCallback(async () => {
    request.current?.abort()
    const controller = new AbortController()
    request.current = controller
    try {
      const job = await recolorApi.detail(id, controller.signal)
      if (!controller.signal.aborted) { setDetail(job); setLoadError('') }
    } catch (error) {
      if (!controller.signal.aborted) setLoadError(recolorError(error))
    } finally { if (request.current === controller) request.current = null }
  }, [id])
  useEffect(() => {
    void refresh()
    return () => request.current?.abort()
  }, [refresh])
  const polling = detail?.versions.some(active) ?? false
  useEffect(() => {
    if (!polling) return
    const timer = window.setInterval(() => { if (!request.current && !operation.current) void refresh() }, 3500)
    return () => window.clearInterval(timer)
  }, [polling, refresh])

  const run: Run = async (action) => {
    if (operation.current) return
    operation.current = true
    request.current?.abort()
    setBusy(true); onBusy(true); setNotice(undefined)
    try { setNotice({ kind: 'success', message: await action() }) }
    catch (error) { setNotice({ kind: 'error', message: recolorError(error) }) }
    finally {
      await refresh()
      operation.current = false; setBusy(false); onBusy(false)
    }
  }
  const color = detail?.snapshot.colors.find((c) => c.id === colorId) ?? detail?.snapshot.colors[0]
  const completion = detail ? getRecolorCompletion(detail) : undefined
  const pendingColors = completion?.pending ?? []

  return <section className="space-y-4" aria-label="复色任务详情">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div className="min-w-0"><h3 className="break-words font-semibold">{detail?.snapshot.name || '任务详情'}</h3><p className="break-all font-mono text-xs text-muted-foreground">任务 ID：{id}</p></div>
      <div className="flex flex-wrap gap-2">
        {onViewGallery && <Button size="sm" variant="outline" disabled={busy || !completion?.viewable} onClick={() => onViewGallery(id)}>在图库查看本任务</Button>}
        <Button size="sm" variant="outline" disabled={busy} onClick={() => void refresh()}>刷新状态</Button>
      </div>
    </div>
    {detail && !completion?.viewable && <p className="text-xs text-muted-foreground">尚无可查看的生成图片；复色生成图会自动收录到图库，不代表已入库商品库。</p>}
    {detail && completion?.viewable && <p className="text-xs text-muted-foreground">已生成图片会自动收录到图库；商品库入库需另行选择目标商品。</p>}
    {loadError && <RecolorError message={detail ? `状态可能已过时，操作已暂停：${loadError}` : loadError} />}
    {!detail && !loadError && <p role="status" className="text-sm text-muted-foreground">正在加载任务…</p>}
    {busy && <p role="status" className="text-sm text-muted-foreground">正在处理操作并刷新任务…</p>}
    {notice && (notice.kind === 'error' ? <RecolorError message={notice.message} /> : <p role="status" className="text-sm text-primary">{notice.message}</p>)}
    {detail && color && <>
      <div className="flex flex-wrap gap-2" role="group" aria-label="按颜色查看进度">
        {detail.snapshot.colors.map((c) => <Button key={c.id} size="sm" variant={c.id === color.id ? 'default' : 'outline'} aria-pressed={c.id === color.id} disabled={busy} onClick={() => setColorId(c.id)}>{c.name}{detail.approved_trials[c.id] ? ' · 试色通过' : ' · 待试色通过'}</Button>)}
      </div>
      <section className="space-y-2 rounded-md border p-3" aria-label="批量补齐颜色图位">
        <div className="flex flex-wrap items-center gap-2">
          {capabilities.generate && <Button size="sm" disabled={busy || Boolean(loadError) || !pendingColors.length} onClick={() => void run(async () => {
            const color_ids = pendingColors.map(({ color_id }) => color_id)
            if (!color_ids.length) return '没有待补的已通过颜色。'
            const queued = await transact(`generate:${id}:${color_ids.join(',')}:all-missing`, (key) => recolorApi.generate(id, { color_ids, slot_ids: [] }, key))
            return queued.length ? `已提交 ${queued.length} 个交付图位。` : '没有新增图位；已有失败图请单图重做。'
          })}>一键补齐已通过的颜色</Button>}
          <p className="text-xs text-muted-foreground">试色用于逐色人工审核；通过后才补交付图，本操作不会重生已定稿试色。已有失败图不会自动重试。</p>
        </div>
        <p className="text-xs text-muted-foreground">{pendingColors.length ? `待补：${pendingColors.map(({ color_name, slot_ids }) => `${color_name}（${slot_ids.length} 张）`).join('、')}` : '当前没有已通过试色且仍有缺图的颜色。未通过颜色不阻塞补图。'}</p>
      </section>
      <ColorView key={color.id} job={detail} color={color} capabilities={capabilities} blocked={busy || Boolean(loadError)} transact={transact} run={run} onImported={onImported} />
    </>}
  </section>
}

function ColorView({ job, color, capabilities, blocked, transact, run, onImported }: {
  job: RecolorJob; color: RecolorJob['snapshot']['colors'][number]; capabilities: Capabilities; blocked: boolean; transact: Idempotent; run: Run; onImported: (result: ImportResult) => void
}) {
  const [showImport, setShowImport] = useState(false)
  const trialId = job.approved_trials[color.id]
  const rows = job.versions.filter((row) => row.color_id === color.id)
  const trial = latest(rows.filter((row) => row.kind === 'trial' && row.slot_id === job.snapshot.trial_slot_id))
  const deliveryIds = job.delivery_version_ids === undefined ? undefined : new Set(job.delivery_version_ids)
  const deliveryBySlot = deliveryIds && new Map(rows.filter((row) => deliveryIds.has(row.id)).map((row) => [row.slot_id, row] as const))
  const slots = job.snapshot.slots.map((slot) => {
    const versions = rows.filter((row) => row.slot_id === slot.id && (row.kind === 'image' || originalPhoto(row)))
    const final = deliveryBySlot === undefined
      ? (slot.id === job.snapshot.trial_slot_id && trial && trial.id === trialId && legacyFinal(trial) ? trial : undefined)
        ?? versions.find((row) => (originalPhoto(row) || (trialId && row.trial_version_id === trialId)) && legacyFinal(row))
      : deliveryBySlot.get(slot.id)
    const current = versions.find(originalPhoto) ?? latest(versions) ?? (final?.kind === 'trial' ? final : undefined)
    const candidate = current?.kind === 'image' && trialId && current.trial_version_id === trialId && current.status === 'ready' && current.file_url
      && (!current.review || current.review.decision === 'approved') ? current : undefined
    return { slot, current, final, candidate }
  })
  const missing = slots.filter(({ current, final }) => !current && !final)
  const finalIds = slots.flatMap(({ final }) => final ? [final.id] : [])
  const finalized = finalIds.length
  const allFinal = slots.length > 0 && finalized === slots.length
  const allPhotos = slots.length > 0 && slots.every(({ current }) => current && originalPhoto(current))
  const canApproveSuite = slots.every(({ final, candidate }) => final || candidate)
  const slotIds = slots.map(({ slot }) => slot.id)
  const submitted = rows.filter(active).length

  const applyReview = (row: RecolorVersion, payload: RecolorReview) => transact(`review:${job.id}:${row.id}:${JSON.stringify(payload)}`, (key) => recolorApi.review(job.id, row.id, payload, key))
  async function approveSuite() {
    let completed = 0
    try {
      for (const { final, candidate } of slots) {
        if (!final && candidate) { await applyReview(candidate, approved(true)); completed++ }
      }
    } catch (error) {
      throw new Error(`本次已确认 ${completed} 个图位定稿，未全部完成。${recolorError(error)} 刷新后可继续审核剩余图位。`)
    }
    return `「${color.name}」整套 ${slots.length} 个图位已定稿。`
  }
  async function download(allowPartial = false) {
    const selection = { color_ids: [color.id], slot_ids: slotIds, expected_version_ids: finalIds }
    const blob = await requestRecolorDownload(job.id, selection, allowPartial, (missing) => window.confirm(
      `${missing ? `${missing}\n\n` : ''}仅下载目前可用的已定稿图片，并在清单中列出缺项？`,
    ))
    if (!blob) return '已取消部分下载。'
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url; link.download = `recolor-${color.name.replace(/[^\p{L}\p{N}_-]/gu, '_')}-${color.id}.zip`
    document.body.append(link); link.click(); link.remove()
    window.setTimeout(() => URL.revokeObjectURL(url), 30000)
    return '已请求浏览器保存当前颜色的 ZIP。'
  }

  const card = (row: RecolorVersion, canReview: boolean) => <VersionCard key={row.id} row={row} blocked={blocked} canReview={canReview}
    canRedo={capabilities.generate && !active(row) && (row.kind === 'trial' || (row.kind === 'image' && Boolean(trialId)))}
    onReview={(payload) => run(async () => { await applyReview(row, payload); return payload.decision === 'approved' ? (payload.final ? '已定稿。' : '试色已通过，可生成此颜色的交付套图。') : '已记录退回，可单图重做。' })}
    onRedo={(instruction) => run(async () => { await transact(`redo:${job.id}:${row.id}:${instruction}`, (key) => recolorApi.redo(job.id, row.id, instruction, key)); return '单图重做已提交。' })} />

  return <div className="space-y-4">
    <section className="space-y-3 rounded-lg border p-4">
      <div className="flex flex-wrap items-center justify-between gap-2"><h4 className="break-words font-semibold">{color.name} · 试色审核</h4><RecolorStatus>{allPhotos ? '全套已有实拍，无需试色' : trialId ? '试色门禁已通过' : '试色门禁未通过'}</RecolorStatus></div>
      <p className="whitespace-pre-wrap break-words text-sm text-muted-foreground">{color.note || '按参考色和原图改色；试色未通过前不会补图。'}</p>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3">
        <div className="space-y-1 text-xs text-muted-foreground"><span>目标色参考 · {color.reference_type === 'swatch' ? `色卡：${color.reference_region}` : '目标色实拍'}</span><RecolorPhoto url={color.reference_url} alt={`${color.name}色卡或实拍`} /></div>
        {job.snapshot.slots.find((slot) => slot.id === job.snapshot.trial_slot_id) && job.snapshot.slots.filter((slot) => slot.id === job.snapshot.trial_slot_id).map((slot) => <div key={slot.id} className="space-y-1 text-xs text-muted-foreground"><span>试色原图 · {slot.name}</span><RecolorPhoto url={slot.source_url} alt={`${slot.name}原图`} /></div>)}
        {allPhotos ? <p className="self-center text-sm text-muted-foreground">所有图位均为用户指定的目标色实拍，直接保留，不生成试色。</p> : trial ? card(trial, capabilities.review && trial.status === 'ready' && !!trial.file_url) : <div className="self-center text-sm text-muted-foreground">
          {capabilities.generate ? <Button variant="outline" disabled={blocked} onClick={() => void run(async () => { await transact(`trial:${job.id}:${color.id}`, (key) => recolorApi.trial(job.id, color.id, key)); return '试色已提交。' })}>生成此色试色</Button> : '等待生成试色'}
        </div>}
      </div>
      {!allPhotos && trial?.status === 'ready' && !trial.is_final && (!trial.review || trial.review.decision === 'approved') && <p className="text-xs text-muted-foreground">想保留试色图作为交付图，请{trial.review ? '选择「设为试色图位定稿」' : '选择「试色通过并定稿本图」'}后再补齐。该图位不会重新生成，补齐只会生成其余缺图图位。</p>}
      {!allPhotos && trialId && capabilities.generate && <p className="text-xs text-muted-foreground">重做已通过的试色会暂停当前颜色交付；旧套图需基于新的通过版本逐图重做，才能重新定稿。</p>}
    </section>
    <section className="space-y-3 rounded-lg border p-4">
      <div className="flex flex-wrap items-center justify-between gap-2"><h4 className="font-semibold">交付套图 · {finalized}/{slots.length} 已定稿</h4><RecolorStatus>{submitted ? `${submitted} 张排队或生成中` : allFinal ? '可交付' : '未定稿'}</RecolorStatus></div>
      {!allPhotos && !trialId && <p className="text-sm text-muted-foreground">先通过此色试色审核，再生成交付图。</p>}
      <div className="flex flex-wrap gap-2">
        {capabilities.generate && <Button variant="outline" disabled={blocked || !trialId || !missing.length} onClick={() => void run(async () => {
          const slot_ids = missing.map(({ slot }) => slot.id)
          const queued = await transact(`generate:${job.id}:${color.id}:${slot_ids.join(',')}`, (key) => recolorApi.generate(job.id, { color_ids: [color.id], slot_ids }, key))
          return queued.length ? `已提交 ${queued.length} 个交付图位。` : '没有新增图位。已有失败图可单图重做。'
        })}>补齐此色图位</Button>}
        {capabilities.review && <Button disabled={blocked || !trialId || !canApproveSuite || allFinal} onClick={() => void run(approveSuite)}>整套通过并定稿</Button>}
        {capabilities.deliver && <>{allFinal ? <Button variant="outline" disabled={blocked} onClick={() => void run(() => download(false))}>下载此色 ZIP</Button> : finalized > 0 && <Button variant="outline" disabled={blocked} onClick={() => void run(() => download(true))}>仅下载已定稿图（含缺项清单）</Button>}<Button variant="outline" aria-expanded={showImport} disabled={blocked || (!allFinal && !showImport)} onClick={() => setShowImport(!showImport)}>选择已有 SKU 入库</Button></>}
      </div>
      {capabilities.review && !allFinal && <p className="text-xs text-muted-foreground">逐张核验后可整套通过。已定稿图保留；其他图位取基于当前试色且未被退回的最新成图。</p>}
      {showImport && allFinal && <TargetPicker key={finalIds.join(',')} color={color.name} blocked={blocked} onSave={(target) => run(async () => {
        const body = { color_id: color.id, target_product_id: target, slot_ids: slotIds, expected_version_ids: finalIds }
        const result = await transact(`import:${job.id}:${JSON.stringify(body)}`, (key) => recolorApi.importColor(job.id, body, key))
        onImported(result); setShowImport(false)
        return `已确认 ${result.urls.length} 张定稿图入库。`
      })} />}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">{slots.map(({ slot, current, final }) => <article key={slot.id} className="min-w-0 space-y-2 rounded-md border p-3">
        <h5 className="break-words text-sm font-medium">{slot.name}{slot.id === job.snapshot.trial_slot_id ? ' · 试色同角度' : ''}</h5>
        <RecolorPhoto url={slot.source_url} alt={`${slot.name}原图`} />
        {current ? <>
          {originalPhoto(current) && <RecolorStatus>用户指定的目标色实拍 · 保留原图</RecolorStatus>}
          {current.kind === 'image' && current.trial_version_id !== trialId && <p className="text-xs text-muted-foreground">此图不基于当前通过的试色，不能定稿。</p>}
          {card(current, capabilities.review && current.kind === 'image' && Boolean(trialId && current.trial_version_id === trialId && current.status === 'ready' && current.file_url))}
        </> : !final && <RecolorStatus>未生成</RecolorStatus>}
        {final && (final.id === current?.id ? <RecolorStatus>当前版本为定稿</RecolorStatus> : final.file_url && <div className="space-y-1"><RecolorStatus>{`仍保留定稿 v${final.version}`}</RecolorStatus><RecolorPhoto url={final.file_url} alt={`${slot.name}已定稿图`} /></div>)}
      </article>)}</div>
    </section>
  </div>
}

function VersionCard({ row, blocked, canReview, canRedo, onReview, onRedo }: {
  row: RecolorVersion; blocked: boolean; canReview: boolean; canRedo: boolean; onReview: (payload: RecolorReview) => Promise<void>; onRedo: (instruction: string) => Promise<void>
}) {
  const [editor, setEditor] = useState<'review' | 'redo' | null>(null)
  const [reason, setReason] = useState<typeof RECOLOR_REASONS[number] | ''>('')
  const [note, setNote] = useState('')
  function openEditor(next: 'review' | 'redo') { setEditor(next); setReason(''); setNote(next === 'redo' && row.review?.decision === 'revise' ? row.review.note : '') }
  return <div className="min-w-0 space-y-2">
    <div className="flex flex-wrap gap-1"><RecolorStatus>{`v${row.version} · ${row.review ? reviewLabels[row.review.decision] : statusLabels[row.status]}`}</RecolorStatus></div>
    {row.file_url && <RecolorPhoto url={row.file_url} alt={`${row.kind === 'trial' ? '试色图' : '交付图'} v${row.version}`} />}
    {row.error && <p className="break-words text-xs text-destructive">{row.error}</p>}
    {row.review && (row.review.reasons.length > 0 || row.review.note) && <p className="whitespace-pre-wrap break-words text-xs text-muted-foreground">{[...row.review.reasons.map((r) => reasonLabels[r]), row.review.note].filter(Boolean).join(' · ')}</p>}
    <div className="flex flex-wrap gap-1">
      {canReview && !row.is_final && !row.review && <Button size="sm" disabled={blocked} onClick={() => void onReview(approved(row.kind === 'image'))}>{row.kind === 'trial' ? '试色通过' : '通过并定稿'}</Button>}
      {canReview && row.kind !== 'photo' && row.review?.decision === 'approved' && !row.is_final && <Button size="sm" disabled={blocked} onClick={() => void onReview(approved(true))}>{row.kind === 'trial' ? '设为试色图位定稿' : '设为定稿'}</Button>}
      {canReview && row.kind === 'trial' && !row.is_final && !row.review && <Button size="sm" variant="outline" disabled={blocked} onClick={() => void onReview(approved(true))}>试色通过并定稿本图</Button>}
      {canReview && row.review?.decision !== 'revise' && row.review?.decision !== 'discard' && <Button size="sm" variant="outline" disabled={blocked} onClick={() => openEditor('review')}>退回</Button>}
      {canRedo && <Button size="sm" variant="outline" disabled={blocked} onClick={() => openEditor('redo')}>单图重做</Button>}
    </div>
    {editor && (editor === 'review' ? canReview && row.review?.decision !== 'revise' : canRedo) && <div className="space-y-2 rounded-md border p-2">
      {editor === 'review' && <label className={label}>退回原因<select className={recolorSelectClass} value={reason} disabled={blocked} onChange={(e) => setReason(RECOLOR_REASONS.find((r) => r === e.target.value) ?? '')}><option value="">选择原因或填写说明</option>{RECOLOR_REASONS.map((r) => <option value={r} key={r}>{reasonLabels[r]}</option>)}</select></label>}
      <label className={label}>{editor === 'review' ? '退回说明' : '修正指令'}<Textarea rows={2} maxLength={1000} value={note} disabled={blocked} onChange={(e) => setNote(e.target.value)} /></label>
      <div className="flex flex-wrap gap-1"><Button size="sm" variant="ghost" disabled={blocked} onClick={() => setEditor(null)}>取消</Button>
        {editor === 'review' ? <Button size="sm" disabled={blocked || (!reason && !note.trim())} onClick={() => void onReview({ decision: 'revise', reasons: reason ? [reason] : [], note: note.trim(), final: false })}>确认退回</Button> : <Button size="sm" disabled={blocked} onClick={() => void onRedo(note.trim())}>提交重做</Button>}
      </div>
    </div>}
  </div>
}

function TargetPicker({ color, blocked, onSave }: { color: string; blocked: boolean; onSave: (id: string) => Promise<void> }) {
  const [input, setInput] = useState('')
  const [request, setRequest] = useState({ query: '', page: 1 })
  const [result, setResult] = useState<{ request: typeof request; data?: Awaited<ReturnType<typeof recolorApi.targets>>; error?: string }>()
  const [targetId, setTargetId] = useState('')
  useEffect(() => {
    const controller = new AbortController()
    recolorApi.targets(request.query, request.page, controller.signal).then((data) => {
      if (!controller.signal.aborted) setResult({ request, data })
    }).catch((error) => {
      if (!controller.signal.aborted) setResult({ request, error: recolorError(error) })
    })
    return () => controller.abort()
  }, [request])
  function query(page: number, q = request.query) { setTargetId(''); setRequest({ page, query: q }) }
  const current = result?.request === request ? result : undefined
  const target = current?.data?.products.find((p) => p.document_id === targetId)
  const mismatch = target && target.color.trim().toLowerCase() !== color.trim().toLowerCase()
  return <div className="space-y-2 rounded-md border p-3">
    <p className="text-sm">入库至当前工作区的私有商品，目标商品的颜色须与「{color}」一致。仅追加相册图，不覆盖封面。</p>
    <form className="flex flex-wrap gap-2" onSubmit={(event) => { event.preventDefault(); query(1, input.trim()) }}>
      <Input className="min-w-36 flex-1" value={input} disabled={blocked} maxLength={100} onChange={(event) => setInput(event.target.value)} aria-label="搜索已有 SKU 或商品标题" placeholder="搜索 SKU 或商品标题" />
      <Button type="submit" variant="outline" disabled={blocked}>搜索</Button>
    </form>
    {!current && <p role="status" className="text-sm text-muted-foreground">正在加载 SKU…</p>}
    {current?.error && <RecolorError message={current.error} />}
    {current?.data && (current.data.products.length ? <label className={label}>目标商品<select className={recolorSelectClass} value={targetId} disabled={blocked} onChange={(event) => setTargetId(event.target.value)}>
      <option value="">请选择目标商品</option>{current.data.products.map((p) => <option key={p.document_id} value={p.document_id}>{p.sku_code} · {p.display_title || '无标题'} · {p.color || '未标颜色'} · ID {p.document_id}</option>)}
    </select></label> : <p className="text-sm text-muted-foreground">此页没有符合搜索条件的私有商品。</p>)}
    {mismatch && <p className="text-xs text-muted-foreground">目标商品的颜色看起来不同，提交时将由服务端校验。</p>}
    <div className="flex flex-wrap gap-2">
      <Button size="sm" variant="outline" disabled={blocked || request.page <= 1} onClick={() => query(request.page - 1)}>上一页</Button>
      <Button size="sm" variant="outline" disabled={blocked || !current?.data || current.data.total <= request.page * RECOLOR_PRODUCT_PAGE_SIZE} onClick={() => query(request.page + 1)}>下一页</Button>
      <Button size="sm" disabled={blocked || !target} onClick={() => { if (target) void onSave(target.document_id) }}>确认追加定稿图</Button>
    </div>
  </div>
}
