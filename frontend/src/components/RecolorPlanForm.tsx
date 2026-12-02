import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { RecolorError, RecolorLocalPhoto, RecolorPhoto, recolorSelectClass } from '@/components/RecolorShared'
import { newRecolorKey, recolorApi, recolorError, recolorPhotoUrl, RECOLOR_MAX_SLOTS, RECOLOR_RATIOS, type Idempotent, type RecolorPlan, type RecolorSlot } from '@/lib/recolor-api'

export type RecolorSource = { sku: string; assets: { id: string; file_url: string; job_id: string }[] }
type ColorDraft = { id: string; name: string; note: string; referenceType: 'photo' | 'swatch'; referenceRegion: string; file?: File; slotFiles: Record<string, File> }
const section = 'space-y-3 rounded-lg border p-4'
const label = 'block space-y-1 text-sm font-medium'
const fileTypes = ['image/jpeg', 'image/png', 'image/webp']

function makeSlot(assetId: string, index: number): RecolorSlot {
  return { id: `slot-${index + 1}`, name: `图 ${index + 1}（请标注角度）`, note: '', source_asset_id: assetId, aspect_ratio: '1:1' }
}

export function RecolorPlanForm({ source, transact, onCreated, onBusy }: {
  source: RecolorSource; transact: Idempotent; onCreated: (id: string) => void; onBusy: (busy: boolean) => void
}) {
  const photos = source.assets.filter((asset) => recolorPhotoUrl(asset.file_url))
  const [name, setName] = useState(() => `复色 · SKU ${source.sku}`.slice(0, 64))
  const [slots, setSlots] = useState<RecolorSlot[]>(() => photos.map((asset, index) => makeSlot(asset.id, index)))
  const [trial, setTrial] = useState(() => slots[0]?.id ?? '')
  const [confirmSameProduct, setConfirmSameProduct] = useState(false)
  const [colors, setColors] = useState<ColorDraft[]>([{ id: 'color-1', name: '', note: '', referenceType: 'photo', referenceRegion: '', slotFiles: {} }])
  const [preserve, setPreserve] = useState('')
  const [preview, setPreview] = useState(false)
  const [busy, setBusy] = useState(false)
  const [progress, setProgress] = useState('')
  const [error, setError] = useState('')
  const [uploads] = useState(() => new WeakMap<File, string>())
  const chosenAssetIds = new Set(slots.map((slot) => slot.source_asset_id))
  const crossJob = new Set(photos.filter((asset) => chosenAssetIds.has(asset.id)).map((asset) => asset.job_id)).size > 1
  const count = colors.length * slots.length
  const valid = name.trim() && slots.length && slots.length <= RECOLOR_MAX_SLOTS && slots.every((s) => s.name.trim()) && slots.some((s) => s.id === trial)
    && (!crossJob || confirmSameProduct) && colors.every((c) => c.name.trim() && c.file && (c.referenceType !== 'swatch' || c.referenceRegion.trim()) && (!c.slotFiles[trial] || slots.every((slot) => c.slotFiles[slot.id]))) && count <= 100

  function togglePhoto(assetId: string, index: number, checked: boolean) {
    const next: RecolorSlot[] = checked
      ? [...slots, makeSlot(assetId, index)]
      : slots.filter((slot) => slot.source_asset_id !== assetId)
    setSlots(next)
    setConfirmSameProduct(false)
    if (!next.some((s) => s.id === trial)) setTrial(next[0]?.id ?? '')
  }
  function updateSlot(id: string, update: Partial<RecolorSlot>) {
    setSlots((current) => current.map((slot) => slot.id === id ? { ...slot, ...update } : slot))
  }
  function updateColor(id: string, update: Partial<ColorDraft>) {
    setColors((current) => current.map((color) => color.id === id ? { ...color, ...update } : color))
  }
  async function submit() {
    if (!valid || busy) return
    setBusy(true); onBusy(true); setError('')
    try {
      const references: RecolorPlan['colors'] = []
      for (const [index, color] of colors.entries()) {
        const file = color.file
        let referenceUrl = file ? uploads.get(file) : undefined
        if (file && !referenceUrl) {
          setProgress(`正在上传目标色参考 ${index + 1} / ${colors.length}…`)
          referenceUrl = await recolorApi.upload(file)
          uploads.set(file, referenceUrl)
        }
        if (!referenceUrl) throw new Error('缺少目标颜色参考图。')
        const slotPhotos: Record<string, string> = {}
        for (const [slotIndex, slot] of slots.entries()) {
          const targetPhoto = color.slotFiles[slot.id]
          if (!targetPhoto) continue
          let url = uploads.get(targetPhoto)
          if (!url) {
            setProgress(`正在上传「${color.name}」实拍 ${slotIndex + 1} / ${slots.length}…`)
            url = await recolorApi.upload(targetPhoto)
            uploads.set(targetPhoto, url)
          }
          slotPhotos[slot.id] = url
        }
        references.push({ id: color.id, name: color.name.trim(), note: color.note.trim(), reference_url: referenceUrl, reference_type: color.referenceType, reference_region: color.referenceRegion.trim(), slot_photos: slotPhotos })
      }
      const plan: RecolorPlan = {
        name: name.trim(), colors: references,
        slots: slots.map((slot) => ({ ...slot, name: slot.name.trim(), note: slot.note.trim() })), trial_slot_id: trial,
        image_model: 'pro', image_size: '2K', must_preserve: preserve.trim(),
      }
      if (crossJob && confirmSameProduct) plan.confirm_same_product = true
      setProgress('正在创建复色任务…')
      const id = await transact(`create:${JSON.stringify(plan)}`, (key) => recolorApi.create(plan, key))
      onCreated(id)
    } catch (error) {
      setError(recolorError(error))
    } finally { setBusy(false); onBusy(false); setProgress('') }
  }

  return <div className="space-y-4">
    <p className="break-words text-sm text-muted-foreground">来源：图库手动选图 · SKU {source.sku}</p>
    {!preview ? <>
      <label className={label}>任务名称<Input maxLength={64} value={name} onChange={(e) => setName(e.target.value)} /></label>
      <fieldset className={section}>
        <legend className="px-1 text-sm font-semibold">1. 核对已选底图与角度标签</legend>
        {photos.length === 0 && <p className="text-sm text-muted-foreground">没有可用生成图，请返回图库重新选图。</p>}{photos.length > 0 && !slots.length && <p className="text-sm text-muted-foreground">请选择一张或多张生成图作为底图。</p>}
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">
          {photos.map((asset, index) => {
            const chosen = chosenAssetIds.has(asset.id)
            return <div key={asset.id} className="space-y-2 rounded-md border p-2">
              <RecolorPhoto url={asset.file_url} alt={`图库原图 ${index + 1}`} />
              <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={chosen} disabled={!chosen && slots.length >= RECOLOR_MAX_SLOTS} onChange={(e) => togglePhoto(asset.id, index, e.target.checked)} />选用图 {index + 1}</label>
              <p className="truncate text-xs text-muted-foreground" title={asset.job_id}>来源任务：{asset.job_id}</p>
            </div>
          })}
        </div>
        {crossJob && <label className="flex items-start gap-2 rounded-md border p-3 text-sm">
          <input type="checkbox" required className="mt-0.5" checked={confirmSameProduct} onChange={(e) => setConfirmSameProduct(e.target.checked)} />
          <span>我已核对：不同任务的所选底图属于同一实际商品（不能只凭 SKU 相同判断）。</span>
        </label>}
        {slots.map((slot) => <div key={slot.id} className="grid gap-2 rounded-md border p-3 sm:grid-cols-[1fr_7rem_2fr]">
          <label className={label}>图 {photos.findIndex((photo) => photo.id === slot.source_asset_id) + 1} 的角度标签<Input maxLength={64} value={slot.name} onChange={(e) => updateSlot(slot.id, { name: e.target.value })} /></label>
          <label className={label}>宽高比<select className={recolorSelectClass} value={slot.aspect_ratio} onChange={(e) => { const ratio = RECOLOR_RATIOS.find((r) => r === e.target.value); if (ratio) updateSlot(slot.id, { aspect_ratio: ratio }) }}>{RECOLOR_RATIOS.map((ratio) => <option key={ratio}>{ratio}</option>)}</select></label>
          <label className={label}>图位补充要求<Input maxLength={1000} value={slot.note} placeholder="例如保留背面拉链细节" onChange={(e) => updateSlot(slot.id, { note: e.target.value })} /></label>
        </div>)}
        {slots.length > 0 && <label className={label}>试色角度<select className={recolorSelectClass} value={trial} onChange={(e) => setTrial(e.target.value)}>{slots.map((slot) => <option key={slot.id} value={slot.id}>{slot.name.trim() || `图 ${photos.findIndex((photo) => photo.id === slot.source_asset_id) + 1}`}</option>)}</select></label>}
      </fieldset>
      <fieldset className={section}>
        <legend className="px-1 text-sm font-semibold">2. 添加目标颜色与参考图</legend>
        {colors.map((color, index) => <div key={color.id} className="grid gap-3 rounded-md border p-3 sm:grid-cols-2">
          <label className={label}>颜色 {index + 1}<Input maxLength={64} value={color.name} placeholder="例如深海蓝；入库时匹配商品颜色" onChange={(e) => updateColor(color.id, { name: e.target.value })} /></label>
          <label className={label}>参考类型<select className={recolorSelectClass} value={color.referenceType} onChange={(e) => updateColor(color.id, { referenceType: e.target.value === 'swatch' ? 'swatch' : 'photo' })}><option value="photo">目标色实拍</option><option value="swatch">色卡（仅颜色方向，待人工核色）</option></select></label>
          <label className={label}>上传{color.referenceType === 'swatch' ? '色卡' : '目标色实拍'}<Input type="file" accept={fileTypes.join(',')} onChange={(event) => {
            const file = event.target.files?.[0]
            event.target.value = ''
            if (!file) return
            if (!fileTypes.includes(file.type) || !file.size || file.size > 16 * 1024 * 1024) { setError('请选择不超过 16 MB 的 JPG、PNG 或 WebP 图片。'); return }
            setError(''); updateColor(color.id, { file })
          }} /></label>
          {color.referenceType === 'swatch' && <label className={label}>色卡中使用哪一块颜色<Input required maxLength={1000} value={color.referenceRegion} placeholder="例如从左数第二块浅米色方形色样" onChange={(e) => updateColor(color.id, { referenceRegion: e.target.value })} /></label>}
          <label className={label}>改色部位与要求<Input maxLength={1000} placeholder="例如只改外层面料为深海蓝" value={color.note} onChange={(e) => updateColor(color.id, { note: e.target.value })} /></label>
          {slots.map((slot) => <label key={slot.id} className={`${label} sm:col-span-2`}>「{slot.name}」对应实拍（可选，直接保留、不生成）<Input type="file" accept={fileTypes.join(',')} disabled={slot.id === trial && slots.some((other) => other.id !== trial && !color.slotFiles[other.id])} onChange={(event) => {
            const file = event.target.files?.[0]
            event.target.value = ''
            if (!file) return
            if (!fileTypes.includes(file.type) || !file.size || file.size > 16 * 1024 * 1024) { setError('请选择不超过 16 MB 的 JPG、PNG 或 WebP 图片。'); return }
            setError(''); updateColor(color.id, { slotFiles: { ...color.slotFiles, [slot.id]: file } })
          }} />{color.slotFiles[slot.id] && <span className="flex items-center gap-2 text-xs text-muted-foreground">保留实拍：{color.slotFiles[slot.id].name}<Button type="button" variant="ghost" size="sm" onClick={() => { const slotFiles = { ...color.slotFiles }; delete slotFiles[slot.id]; updateColor(color.id, { slotFiles }) }}>移除</Button></span>}</label>)}
          <div className="flex flex-wrap items-center gap-2 sm:col-span-2">
            {color.file && <><span className="break-all text-xs text-muted-foreground">已选参考图：{color.file.name}</span><Button variant="ghost" size="sm" onClick={() => updateColor(color.id, { file: undefined })}>移除参考图</Button></>}
            {colors.length > 1 && <Button variant="ghost" size="sm" onClick={() => setColors((items) => items.filter((item) => item.id !== color.id))}>删除颜色 {index + 1}</Button>}
          </div>
        </div>)}
        <Button variant="outline" disabled={colors.length >= 12} onClick={() => setColors((items) => [...items, { id: `c-${newRecolorKey()}`, name: '', note: '', referenceType: 'photo', referenceRegion: '', slotFiles: {} }])}>添加颜色</Button>
      </fieldset>
      <fieldset className={section}>
        <legend className="px-1 text-sm font-semibold">3. 配置保留部位</legend>
        <label className={label}>所有颜色必须保留的细节<Textarea rows={3} maxLength={1000} value={preserve} placeholder="例如不改轮廓、裁剪、印花、文字、袖口、扣具与背景" onChange={(e) => setPreserve(e.target.value)} /></label>
        <p className="text-xs text-muted-foreground">改色要求对应接口的颜色说明，保留要求适用于全部图位；生成结果仍需人工核验。</p>
      </fieldset>
    </> : <section className={section} aria-label="方案预览">
      <h3 className="break-words font-semibold">方案预览：{name.trim()}</h3>
      <p className="text-sm text-muted-foreground">这是输入预览，不会出图。{crossJob && '已确认跨任务底图属于同一实际商品。'}</p>
      <p className="whitespace-pre-wrap break-words text-sm">保留：{preserve.trim() || '按默认要求保留款式、细节及构图'}</p>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">{slots.map((slot) => <div key={slot.id} className="space-y-1">
        <RecolorPhoto url={photos.find((photo) => photo.id === slot.source_asset_id)?.file_url ?? ''} alt={slot.name} /><p className="break-words text-sm font-medium">{slot.name} · {slot.aspect_ratio}{trial === slot.id ? ' · 试色角度' : ''}</p><p className="break-words text-xs text-muted-foreground">{slot.note}</p>
      </div>)}</div>
      <div className="grid grid-cols-2 gap-3 sm:grid-cols-4">{colors.map((color) => <div key={color.id} className="space-y-1">
        {color.file && <RecolorLocalPhoto file={color.file} alt={`${color.name}参考图`} />}
        <p className="break-words text-sm font-medium">{color.name} · {color.referenceType === 'swatch' ? '色卡待核色' : '目标色实拍参考'}</p><p className="break-words text-xs text-muted-foreground">{color.note}</p>
        {slots.filter((slot) => color.slotFiles[slot.id]).map((slot) => <p key={slot.id} className="text-xs text-muted-foreground">{slot.name}：保留目标色实拍</p>)}
      </div>)}</div>
    </section>}
    <p className="text-sm text-muted-foreground">{colors.length} 色 × {slots.length} 图位；已指定目标色实拍的图位直接保留，其余每色先试色再生成（最多 12 色、{RECOLOR_MAX_SLOTS} 图位、100 张组合）。</p>
    {slots.length > 0 && <p className="text-sm text-muted-foreground">审核时选择「试色通过并定稿本图」，试色图直接作为该图位的定稿，不会再生成。补齐时仅生成其余缺图图位{slots.length > 1 ? `（没有目标色实拍时，每色再生成 ${slots.length - 1} 张）` : ''}。</p>}
    {slots.length > RECOLOR_MAX_SLOTS && <RecolorError message={`当前选中的源图超过 ${RECOLOR_MAX_SLOTS} 张，请取消不需要的图位。`} />}
    {count > 100 && <RecolorError message="交付图组合超过 100 张，请减少颜色或图位。" />}
    {error && <RecolorError message={error} />}
    <div className="flex flex-wrap items-center justify-end gap-2">
      {progress && <span role="status" className="text-sm text-muted-foreground">{progress}</span>}
      {preview ? <><Button variant="outline" disabled={busy} onClick={() => { setPreview(false); setError('') }}>返回修改</Button><Button disabled={busy} onClick={() => void submit()}>创建任务</Button></> : <Button disabled={!valid} onClick={() => { setError(''); setPreview(true) }}>预览方案</Button>}
    </div>
  </div>
}
