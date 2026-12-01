import { useId, useRef, useState, type ComponentProps, type FormEvent } from 'react'
import { Plus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogClose, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import { fbaCategories, type Charge, type Duty, type ScriptInput, type ScriptTool } from '@/lib/amazon-script-tools'

const selectClass = 'h-9 w-full rounded-md border bg-background px-2 text-sm'
const amounts = { type: 'number', step: '0.01', min: 0 } as const

// 日期继续用浏览器原生控件，深色模式下把日历按钮固定在右侧并扩大点击区域。
const dateInputClass = [
  'relative min-w-0 pr-11 [color-scheme:dark]',
  '[&::-webkit-calendar-picker-indicator]:absolute [&::-webkit-calendar-picker-indicator]:inset-y-0',
  '[&::-webkit-calendar-picker-indicator]:right-1 [&::-webkit-calendar-picker-indicator]:my-auto',
  '[&::-webkit-calendar-picker-indicator]:box-border [&::-webkit-calendar-picker-indicator]:size-8 [&::-webkit-calendar-picker-indicator]:p-1.5',
  '[&::-webkit-calendar-picker-indicator]:cursor-pointer [&::-webkit-calendar-picker-indicator]:rounded',
  '[&::-webkit-calendar-picker-indicator]:border [&::-webkit-calendar-picker-indicator]:bg-muted',
  '[&::-webkit-calendar-picker-indicator:hover]:bg-accent',
].join(' ')

function Field({ label, type, ...props }: ComponentProps<typeof Input> & { label: string }) {
  return <label className="block min-w-0 space-y-1 text-sm"><span>{label}</span><Input type={type} className={type === 'date' ? dateInputClass : undefined} {...props} /></label>
}

function RateFields({ prefix, fee = false, values }: { prefix: string; fee?: boolean; values?: Charge['source'] }) {
  return <div className="grid gap-2 sm:grid-cols-2">
    <Field label={fee ? '报价链接（HTTPS，选填）' : '来源 HTTPS 链接'} type="url" name={`${prefix}-url`} defaultValue={values?.source_url ?? undefined} placeholder={fee ? '如有报价页或费率表链接可填写' : undefined} required={!fee} />
    <Field label={fee ? '费率版本或报价编号' : '费率／汇率版本'} name={`${prefix}-version`} defaultValue={values?.version} placeholder={fee ? '如费率表生效月份或报价单号' : undefined} required maxLength={240} />
    <Field label="有效期起" type="date" name={`${prefix}-from`} defaultValue={values?.effective_from} required />
    <Field label="有效期止（含）" type="date" name={`${prefix}-to`} defaultValue={values?.effective_to} required />
  </div>
}

function OptionalRate({ title, prefix, fee, children }: { title: string; prefix: string; fee?: boolean; children: React.ReactNode }) {
  const [enabled, setEnabled] = useState(false)
  return <div className="space-y-2 rounded-md border p-3">
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" name={`${prefix}-enabled`} checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />{title}</label>
    {enabled && <>{children}<RateFields prefix={prefix} fee={fee} /></>}
  </div>
}

function readRateSource(text: (name: string) => string, prefix: string): Duty['source'] {
  return {
    source_url: text(`${prefix}-url`), version: text(`${prefix}-version`),
    effective_from: text(`${prefix}-from`), effective_to: text(`${prefix}-to`),
  }
}

function readFbaRate(text: (name: string) => string, prefix: string): Charge['source'] {
  const { source_url, ...details } = readRateSource(text, prefix)
  return { ...details, source_url: source_url || undefined }
}

function isRateUrl(value: string) {
  try {
    const url = new URL(value)
    return url.protocol === 'https:' && !url.username && !url.password
  } catch { return false }
}

function FbaServiceFees() {
  const [fees, setFees] = useState<Charge[]>([])
  const [editor, setEditor] = useState<number | null>(null)
  const [error, setError] = useState('')
  const opener = useRef<HTMLButtonElement>(null)
  const list = useRef<HTMLElement>(null)
  const currentFee = editor === null ? undefined : fees[editor]

  function edit(index: number, button: HTMLButtonElement) {
    opener.current = button
    setError('')
    setEditor(index)
  }

  function deleteFee(index: number) {
    // 新增草稿此时还没进入清单，直接关闭即可。已保存的费用也要从计算输入中删除。
    if (index < fees.length) {
      setFees((previous) => previous.filter((_, position) => position !== index))
      if (editor === null) list.current?.focus()
      else opener.current = null
    }
    setEditor(null)
  }

  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    // 弹窗表单经 Portal 渲染，但提交事件仍会沿 React 树到计算表单。
    event.stopPropagation()
    if (editor === null) return
    const data = new FormData(event.currentTarget)
    const text = (name: string) => String(data.get(name) ?? '').trim()
    const source = readFbaRate(text, 'fee')
    const name = text('fee-name')
    if (source.source_url && !isRateUrl(source.source_url)) {
      setError('请输入不含账号凭证的 HTTPS 报价链接。')
      event.currentTarget.querySelector<HTMLInputElement>('[name="fee-url"]')?.focus()
      return
    }
    if (!name || !source.version) {
      setError('请填写费用名称和费率版本或报价编号。')
      return
    }
    if (source.effective_to < source.effective_from) {
      setError('有效期结束日期不得早于开始日期。')
      event.currentTarget.querySelector<HTMLInputElement>('[name="fee-to"]')?.focus()
      return
    }
    const item = { name, amount: text('fee-amount'), source }
    setFees((previous) => currentFee ? previous.map((fee, index) => index === editor ? item : fee) : [...previous, item])
    setEditor(null)
  }

  return <section ref={list} tabIndex={-1} className="space-y-3 rounded-md border p-3" aria-label="单件服务费">
    {/* 计算和运营技能复用这个表单字段，只提交已保存的费用。 */}
    <input type="hidden" name="service-fees" value={JSON.stringify(fees)} />
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-medium">单件服务费 <span className="font-normal text-muted-foreground">（选填）</span></h3>
      <Button type="button" size="sm" variant="outline" disabled={fees.length >= 10} onClick={(event) => edit(fees.length, event.currentTarget)}>
        <Plus className="size-4" aria-hidden="true" />添加服务费
      </Button>
    </div>
    {fees.length === 0 ? <p className="text-sm text-muted-foreground">按实际情况添加入库配置、退货处理或库龄等每件费用。</p> :
      <ul className="divide-y border-t">
        {fees.map((fee, index) => <li key={index} className="flex flex-wrap items-center justify-between gap-x-4 gap-y-1 py-2">
          <div className="min-w-0 flex-1 basis-40">
            <p className="break-words text-sm font-medium">{fee.name} <span className="ml-1 whitespace-nowrap tabular-nums">{Number(fee.amount).toFixed(2)} USD／件</span></p>
            <p className="break-words text-xs text-muted-foreground">{fee.source.version} · {fee.source.effective_from} 至 {fee.source.effective_to}</p>
          </div>
          <div className="flex shrink-0 gap-1">
            <Button type="button" size="sm" variant="ghost" aria-label={`编辑第 ${index + 1} 项费用`} onClick={(event) => edit(index, event.currentTarget)}>编辑</Button>
            <Button type="button" size="sm" variant="ghost" aria-label={`删除第 ${index + 1} 项费用`} onClick={() => deleteFee(index)}>删除</Button>
          </div>
        </li>)}
      </ul>}
    <Dialog open={editor !== null} onOpenChange={(open) => { if (!open) setEditor(null) }}>
      <DialogContent className="max-h-[90dvh] overflow-y-auto" onCloseAutoFocus={(event) => {
        event.preventDefault()
        if (opener.current && !opener.current.disabled) opener.current.focus()
        else list.current?.focus()
      }}>
        <DialogHeader>
          <DialogTitle>{currentFee ? '编辑单件服务费' : '添加单件服务费'}</DialogTitle>
          <DialogDescription>填写已核对的单件金额、报价编号或费率版本，以及覆盖预计配送日的有效期。</DialogDescription>
        </DialogHeader>
        <form className="space-y-3" onSubmit={save} onChange={() => setError('')} autoComplete="off">
          <div className="grid gap-2 sm:grid-cols-2">
            <Field label="费用名称" name="fee-name" placeholder="如入库配置费" defaultValue={currentFee?.name} maxLength={240} required />
            <Field label="单件金额（USD）" name="fee-amount" {...amounts} max={100_000_000} defaultValue={currentFee?.amount} required />
          </div>
          <RateFields prefix="fee" fee values={currentFee?.source} />
          {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
          <div className="flex flex-wrap justify-between gap-2">
            <Button type="button" variant="ghost" className="text-destructive hover:text-destructive" onClick={() => { if (editor !== null) deleteFee(editor) }}>
              {currentFee ? '删除费用' : '删除本项'}
            </Button>
            <div className="ml-auto flex gap-2">
              {currentFee && <DialogClose asChild><Button type="button" variant="outline">取消</Button></DialogClose>}
              <Button type="submit">保存费用</Button>
            </div>
          </div>
        </form>
      </DialogContent>
    </Dialog>
  </section>
}

function DutyRows() {
  const [rows, setRows] = useState<{ id: number; basis: Duty['basis'] }[]>([])
  return <div className="space-y-2">
    {rows.map(({ id, basis }) => {
      const prefix = `row-${id}`
      return <fieldset className="space-y-2 rounded-md border p-3" key={id}>
        <legend className="px-1 text-sm">税费明细</legend>
        <input type="hidden" name="rows" value={id} />
        <Field label="费用名称" name={`${prefix}-name`} maxLength={240} required />
        <label className="block text-sm">计费方式<select className={selectClass} name={`${prefix}-basis`} value={basis} onChange={(event) => setRows(rows.map((row) => row.id === id ? { ...row, basis: event.target.value as Duty['basis'] } : row))}>
          <option value="customs_value">按海关计税价格</option><option value="per_unit">按件 USD</option><option value="fixed">固定金额 USD／票</option>
        </select></label>
        {basis === 'customs_value' ? <Field key="rate" label="从价税率（百分数，例如 7.5 表示 7.5%）" type="number" min="0" max="1000" step="0.0001" name={`${prefix}-rate`} required />
          : <Field key="amount" label="金额（USD）" {...amounts} name={`${prefix}-amount`} required />}
        <RateFields prefix={prefix} />
        <Button type="button" size="sm" variant="ghost" onClick={() => setRows(rows.filter((row) => row.id !== id))}>移除本项</Button>
      </fieldset>
    })}
    <Button type="button" size="sm" variant="outline" disabled={rows.length >= 15} onClick={() => setRows([...rows, { id: (rows.at(-1)?.id ?? 0) + 1, basis: 'customs_value' }])}>添加税费（含已确认零税率）</Button>
  </div>
}

type MeasurementUnit = 'metric' | 'imperial'
const centimetresPerInch = 2.54
const kilogramsPerPound = 0.45359237

function FbaMeasurement({ label, name, units, metricUnit, imperialUnit, factor }: {
  label: string; name: string; units: MeasurementUnit; metricUnit: string; imperialUnit: string; factor: number
}) {
  const [entered, setEntered] = useState({ value: '', units })
  const previewId = useId()
  const metric = units === 'metric'
  let value = entered.value
  if (value && entered.units !== units) {
    // 由上次实际输入的值换算，反复切换单位时不会累积舍入误差。
    const converted = metric ? Number(value) * factor : Number(value) / factor
    value = String(Number(converted.toFixed(metric ? 8 : 4)))
  }
  // 费用接口统一接收英寸和磅，最多保留四位小数。
  const imperialValue = value && metric ? String(Number((Number(value) / factor).toFixed(4))) : value

  return <div className="min-w-0 space-y-1">
    <Field label={`${label}（${metric ? metricUnit : imperialUnit}）`} type="number"
      name={metric ? undefined : name} value={value}
      min={metric ? 0.0001 * factor : 0.0001} max={metric ? 1000 * factor : 1000}
      step={metric ? 'any' : '0.0001'} required aria-describedby={metric ? previewId : undefined}
      onChange={(event) => setEntered({ value: event.target.value, units })} />
    {metric && <>
      <input type="hidden" name={name} value={imperialValue} />
      <p id={previewId} className="text-xs tabular-nums text-muted-foreground">换算 {imperialValue || '—'} {imperialUnit}</p>
    </>}
  </div>
}

function FbaMeasurements() {
  const [units, setUnits] = useState<MeasurementUnit>('metric')
  return <fieldset className="space-y-3 rounded-md border p-3">
    <legend className="px-1 text-sm font-medium">包装尺寸和重量</legend>
    <div role="group" aria-label="包装尺寸和重量的录入单位" className="flex flex-wrap gap-2">
      <Button type="button" size="sm" variant={units === 'metric' ? 'default' : 'outline'} aria-pressed={units === 'metric'} onClick={() => setUnits('metric')}>国内单位（cm / kg）</Button>
      <Button type="button" size="sm" variant={units === 'imperial' ? 'default' : 'outline'} aria-pressed={units === 'imperial'} onClick={() => setUnits('imperial')}>英制单位（in / lb）</Button>
    </div>
    <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
      {['包装长度', '包装宽度', '包装高度'].map((label, index) =>
        <FbaMeasurement key={label} label={label} name={`dim${index + 1}`} units={units}
          metricUnit="cm" imperialUnit="in" factor={centimetresPerInch} />)}
      <FbaMeasurement label="实际称重" name="weight" units={units}
        metricUnit="kg" imperialUnit="lb" factor={kilogramsPerPound} />
    </div>
  </fieldset>
}

function FbaFields() {
  return <>
    <p className="text-sm text-muted-foreground">按单件测算，金额使用美元。内置配送表覆盖非服装、非危险品小号标准件（≤ 6 oz）。其他档位可填写有日期和版本的卖家后台报价。</p>
    <FbaMeasurements />
    <div className="grid gap-3 sm:grid-cols-3">
      <Field label="成交总价（USD）" name="price" {...amounts} min="0.01" required />
      <label className="block text-sm">计费类目<select className={selectClass} name="category">{Object.entries(fbaCategories).map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></label>
      <Field label="预计配送日" name="ship-date" type="date" required />
      <Field label="库存起始日" name="storage-start" type="date" required />
      <Field label="库存天数" name="storage-days" type="number" min="0" max="730" required />
      <label className="block text-sm">销售计划<select name="selling-plan" className={selectClass}><option value="professional">专业</option><option value="individual">个人</option></select></label>
      <label className="flex items-center gap-2 text-sm"><input name="dangerous" type="checkbox" />危险品（按后台分类）</label>
    </div>
    <OptionalRate title="使用卖家后台的单件配送报价（含适用附加费）" prefix="override" fee>
      <Field label="单件配送报价（USD）" name="override-amount" {...amounts} required />
    </OptionalRate>
    <FbaServiceFees />
  </>
}

function LandedFields() {
  const [currency, setCurrency] = useState('USD')
  return <>
    <p className="text-sm text-muted-foreground">目的地：美国。货值、运费和保险使用所填原币种；海关计税价格及其余费用用 USD。缺失费用显示待确认，确认不适用才填 0。</p>
    <div className="grid gap-3 sm:grid-cols-3">
      <Field label="原产地（两位国家代码）" name="origin" pattern="[A-Za-z]{2}" maxLength={2} required />
      <Field label="已确认的 HTSUS（8 或 10 位）" name="hs" maxLength={18} required />
      <Field label="预计进口日" name="as-of" type="date" required />
      <Field label="原币种（三位代码）" name="currency" pattern="[A-Z]{3}" maxLength={3} value={currency} onChange={(event) => setCurrency(event.target.value.toUpperCase())} required />
      <Field label="货值（原币种／整票）" name="goods" {...amounts} required />
      <Field label="国际运费（原币种／整票）" name="freight" {...amounts} required />
      <Field label="保险（原币种／整票）" name="insurance" {...amounts} />
      <Field label="报关与口岸费用（USD／整票）" name="brokerage" {...amounts} />
      <Field label="境内运输（USD／整票）" name="inland" {...amounts} />
      <Field label="已确认的海关计税价格（USD）" name="customs" {...amounts} />
      <Field label="数量（件）" name="quantity" type="number" min="1" max="1000000" required />
    </div>
    {currency !== 'USD' && <OptionalRate title="提供已确认的换汇依据" prefix="fx"><Field label="每单位原币种折合 USD" name="fx-amount" type="number" step="0.00000001" min="0.00000001" required /></OptionalRate>}
    <DutyRows />
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" name="confirmed" />已确认所列税费涵盖本票适用项目（含一般税、附加税与口岸费用）</label>
  </>
}

export function AmazonScriptInputs({ tool, keyword, source }: { tool: ScriptTool; keyword: string; source: string }) {
  switch (tool) {
    case 'keywords': return <Field label="种子词" name="keyword" maxLength={100} defaultValue={keyword} required />
    case 'listing': return <Field label="ASIN 或美国站商品链接" name="source" maxLength={2000} defaultValue={source} required />
    case 'ppc': return <label className="block space-y-1 text-sm"><span>竞品 ASIN 或美国站商品链接（每行一个，最多 6 个）</span><Textarea name="sources" maxLength={12005} required /></label>
    case 'fba': return <FbaFields />
    case 'landed': return <LandedFields />
    case 'hs': return <Field label="商品英文描述／关键词，或已知 HS / HTSUS 编码" name="query" maxLength={240} required />
  }
}

export function readScriptInputs(tool: ScriptTool, data: FormData): ScriptInput {
  const text = (name: string) => String(data.get(name) ?? '').trim()
  const source = (prefix: string) => readRateSource(text, prefix)
  const rows = data.getAll('rows').map((id) => `row-${id}`)
  switch (tool) {
    case 'keywords': return { tool, keyword: text('keyword') }
    case 'listing': return { tool, source: text('source') }
    case 'ppc': {
      const sources = text('sources').split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
      if (!sources.length || sources.length > 6) throw new Error('请输入 1 至 6 个竞品。')
      return { tool, sources }
    }
    case 'hs': return { tool, query: text('query') }
    case 'fba': return {
      tool, category: text('category') as keyof typeof fbaCategories,
      dimensions_in: [text('dim1'), text('dim2'), text('dim3')], weight_lb: text('weight'),
      price_usd: text('price'), ship_date: text('ship-date'), storage_start: text('storage-start'),
      storage_days: Number(text('storage-days')), dangerous_goods: data.has('dangerous'),
      selling_plan: text('selling-plan') === 'individual' ? 'individual' : 'professional',
      fulfillment_override: data.has('override-enabled') ? { name: '配送费', amount: text('override-amount'), source: readFbaRate(text, 'override') } : undefined,
      service_fees: JSON.parse(text('service-fees') || '[]') as Charge[],
    }
    case 'landed': return {
      tool, origin: text('origin'), destination: 'US', hs_code: text('hs'), as_of: text('as-of'),
      currency: text('currency'), goods_value: text('goods'), freight: text('freight'), quantity: Number(text('quantity')),
      insurance: text('insurance') || undefined, brokerage_usd: text('brokerage') || undefined,
      inland_usd: text('inland') || undefined, customs_value_usd: text('customs') || undefined,
      usd_per_currency: text('fx-amount') || undefined, exchange_source: data.has('fx-enabled') ? source('fx') : undefined,
      duties_confirmed: data.has('confirmed'),
      duties: rows.map((row): Duty => {
        const basis = text(`${row}-basis`) as Duty['basis']
        return { name: text(`${row}-name`), basis, source: source(row),
          ...(basis === 'customs_value' ? { rate: (Number(text(`${row}-rate`)) / 100).toFixed(6) } : { amount: text(`${row}-amount`) }) }
      }),
    }
  }
}
