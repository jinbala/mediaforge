import { useEffect, useEffectEvent, useRef, useState, type FormEvent } from 'react'
import { CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { amazonMonitor, type MonitorHistory, type MonitorSample, type MonitorTarget, type MonitorThresholds } from '@/lib/amazon-monitor'
import { amazonTime, downloadAmazonFile } from '@/lib/amazon-research'

const statusText = { observed: '已采样', partial: '字段缺失', failed: '采样失败' }
const number = new Intl.NumberFormat('zh-CN')
const usd = new Intl.NumberFormat('zh-CN', { style: 'currency', currency: 'USD' })
const chartDate = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', month: 'numeric', day: 'numeric' })
const display = (value: number | null, formatter = number) => value === null ? '未知' : formatter.format(value)
const sampleAnchor = (sample: MonitorSample) => 'sample-' + Date.parse(sample.scheduled_at)

function MonitorAlerts({ history, busy, onSave }: {
  history: MonitorHistory
  busy: boolean
  onSave: (thresholds: MonitorThresholds) => void
}) {
  const { target, samples } = history
  const settings = target.thresholds
  const alerts = samples.flatMap((sample) => sample.alerts.map((alert) => ({ sample, alert })))
  function save(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const data = new FormData(event.currentTarget)
    const value = (key: string) => data.get(key) ? Number(data.get(key)) : null
    onSave({ price_percent: value('price'), bsr_positions: value('bsr'), search_positions: value('search'), stale_hours: value('stale') ?? 72 })
  }
  return <section className="space-y-3 rounded-md border p-3" aria-label="变化提醒">
    <form className="flex flex-wrap items-end gap-2" onSubmit={save} key={JSON.stringify(settings)}>
      {target.keyword ? <label className="w-36 space-y-1 text-sm">
        <span>关键词变动位数</span>
        <Input type="number" name="search" min="1" max="10000" defaultValue={settings.search_positions ?? ''} placeholder="关闭" />
      </label> : <>
        <label className="w-36 space-y-1 text-sm">
          <span>价格变动百分比</span>
          <Input type="number" name="price" min="0.01" max="1000" step="0.01" defaultValue={settings.price_percent ?? ''} placeholder="关闭" />
        </label>
        <label className="w-36 space-y-1 text-sm">
          <span>BSR 变动位数</span>
          <Input type="number" name="bsr" min="1" max="10000000" defaultValue={settings.bsr_positions ?? ''} placeholder="关闭" />
        </label>
      </>}
      <label className="w-36 space-y-1 text-sm">
        <span>过期小时数</span>
        <Input type="number" name="stale" min="24" max="720" defaultValue={settings.stale_hours} required />
      </label>
      <Button size="sm" variant="outline" disabled={busy}>保存阈值</Button>
    </form>
    <p className="text-xs text-muted-foreground">保存后对新采样生效。留空关闭该项变化提醒。</p>
    <p role="status" className={history.stale ? 'text-sm font-medium text-amber-600' : 'text-sm text-muted-foreground'}>
      {history.stale && '数据已过期 · '}
      {history.last_observed_at ? '最近有效观察 ' + amazonTime(history.last_observed_at) : '暂无有效观察'}
    </p>
    <ul className="space-y-1 text-sm">
      {alerts.map(({ sample, alert }) => <li key={sample.scheduled_at + alert.metric + alert.label}>
        <a className="underline underline-offset-2" href={'#' + sampleAnchor(sample)}>
          {amazonTime(sample.observed_at)} · {alert.label} · {alert.previous} → {alert.current}（{alert.change > 0 ? '+' : ''}{alert.change}{alert.metric === 'price' ? '%' : ' 位'}）
        </a>
        <span className="text-muted-foreground"> · 基准 {amazonTime(alert.baseline_at)}</span>
      </li>)}
    </ul>
    {!alerts.length && <p className="text-sm text-muted-foreground">暂无达到阈值的变化。</p>}
  </section>
}

function rankChange(rank: number | null, previous?: number | null) {
  if (rank === null || previous == null) return ''
  return rank === previous ? ' · 持平' : rank < previous ? ' · 上升 ' + (previous - rank) : ' · 下降 ' + (rank - previous)
}

function SearchPosition({ row, older }: { row: MonitorSample; older?: MonitorSample }) {
  if (row.search_sample_count === null || row.search_sample_count === 0) return <>未知</>
  if (row.search_rank === null) return <>未在 {row.search_sample_count} 个样本中观察到</>
  // 仅比较相同查询下可核实、广告标记一致的样本位置。未出现不分配虚构排名。
  const priorRank = row.sponsored !== null && older?.sponsored === row.sponsored ? older.search_rank : null
  return <>第 {row.search_rank} 位 / {row.search_sample_count} 个样本{rankChange(row.search_rank, priorRank)}<br />
    <span className="text-muted-foreground">{row.sponsored === null ? '广告标记未知' : row.sponsored ? '标为广告' : '页面未标为广告'}</span></>
}

function RankTrend({ samples }: { samples: MonitorSample[] }) {
  const [selected, setSelected] = useState('')
  const categories = new Map(samples.flatMap((row) => row.bsr.map(({ category_key, category }) => [category_key, category] as const)))
  const category = categories.has(selected) ? selected : categories.keys().next().value
  if (!category || samples.length < 2) return null

  // 按类目和采样时刻绘图，保留缺失排名的空档，避免把缺失当成排名变化。
  const points = [...samples].reverse().map((row) => ({
    time: Date.parse(row.observed_at),
    rank: row.bsr.find((entry) => entry.category_key === category)?.rank ?? null,
  }))
  return <section aria-label="BSR 趋势" className="rounded-md border p-3">
    <label className="flex flex-wrap items-center gap-2 text-sm font-medium">
      BSR 趋势
      <select className="rounded-md border bg-background px-2 py-1" value={category} onChange={(event) => setSelected(event.currentTarget.value)}>
        {[...categories].map(([key, title]) => <option key={key} value={key}>{title}</option>)}
      </select>
    </label>
    {points.filter((point) => point.rank !== null).length < 2
      ? <p className="mt-2 text-sm text-muted-foreground">此类目至少需要两次有效采样才能查看趋势。</p>
      : <div className="mt-3 h-44 min-w-0 text-xs">
        <ResponsiveContainer width="100%" height="100%">
          <LineChart data={points}>
            <CartesianGrid vertical={false} stroke="currentColor" strokeOpacity={0.12} />
            <XAxis type="number" dataKey="time" domain={['dataMin', 'dataMax']} tickFormatter={(time: number) => chartDate.format(time)} />
            <YAxis reversed allowDecimals={false} tickFormatter={(rank: number) => number.format(rank)} width={55} />
            <Tooltip labelFormatter={(time: number) => amazonTime(new Date(time).toISOString())}
              formatter={(rank: number) => [number.format(rank), 'BSR']} contentStyle={{ background: 'hsl(var(--card))', borderRadius: 6 }} />
            <Line dataKey="rank" stroke="hsl(var(--primary))" strokeWidth={2} isAnimationActive={false} />
          </LineChart>
        </ResponsiveContainer>
      </div>}
    <p className="mt-2 text-sm text-muted-foreground">如名次变化，可对照同期公开报价、促销及评分数。</p>
  </section>
}

function MonitorRows({ history }: { history: MonitorHistory }) {
  const keyword = history.target.keyword
  return <div className="overflow-x-auto rounded-md border">
    <table className="w-full text-left text-sm">
      <thead className="bg-muted"><tr>
        <th scope="col" className="p-3">采样时间</th>
        {keyword ? <th scope="col" className="p-3">搜索样本位置</th> : <>
          <th scope="col" className="p-3">公开报价</th>
          <th scope="col" className="p-3">畅销排名（BSR）</th>
          <th scope="col" className="p-3">评分数</th>
        </>}
        <th scope="col" className="p-3">状态与来源</th>
      </tr></thead>
      <tbody>{history.samples.map((row, index) => {
        const older = history.samples[index + 1]
        return <tr id={sampleAnchor(row)} className="scroll-mt-6 border-t align-top" key={row.scheduled_at}>
          <td className="p-3">{amazonTime(row.observed_at)}</td>
          {keyword ? <td className="p-3"><SearchPosition row={row} older={older} /></td> : <>
            <td className="p-3">
              <span className="font-medium">{display(row.price, usd)}</span>
              {row.price !== null && older?.price != null && older.currency === row.currency && older.price !== row.price && <span className="ml-2 text-muted-foreground">
                {row.price > older.price ? '上涨 ' : '下降 '}{usd.format(Math.abs(row.price - older.price))}
              </span>}
              <div className="text-muted-foreground">标价 {display(row.list_price, usd)} · 购买框 {display(row.featured_price, usd)}</div>
              <div className="text-muted-foreground">{row.promotion ?? '优惠信息未知'}
                {row.promotion && older?.promotion && row.promotion !== older.promotion && ' · 优惠描述已变化'}
              </div>
            </td>
            <td className="p-3">{row.bsr.length ? row.bsr.map(({ category_key, category, rank }) => {
              const previous = older?.bsr.find((item) => item.category_key === category_key)
              return <div key={category_key}>#{number.format(rank)} {category}{rankChange(rank, previous?.rank)}</div>
            }) : '未知'}</td>
            <td className="p-3 whitespace-nowrap">{display(row.rating_count)}
              {row.rating_count !== null && older?.rating_count != null && row.rating_count !== older.rating_count &&
                <div className="text-muted-foreground">{row.rating_count > older.rating_count ? '增加 ' : '减少 '}
                  {number.format(Math.abs(row.rating_count - older.rating_count))}</div>}
            </td>
          </>}
          <td className="p-3">
            <div>{statusText[row.status]} · <a className="underline underline-offset-2" href={row.source_url} target="_blank" rel="noreferrer">查看来源</a></div>
            {row.issue && <div className="text-muted-foreground">{row.issue}</div>}
          </td>
        </tr>
      })}</tbody>
    </table>
  </div>
}

export function AmazonMonitor({ active, source }: { active: boolean; source: string }) {
  const [targets, setTargets] = useState<MonitorTarget[]>([])
  const [history, setHistory] = useState<MonitorHistory | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [confirmRemove, setConfirmRemove] = useState(false)
  const sending = useRef(false)
  const target = history?.target

  async function run(action: () => Promise<void>) {
    if (sending.current) return
    sending.current = true
    setBusy(true)
    setError('')
    try { await action() }
    catch (caught) { setError(caught instanceof Error ? caught.message : '读取监控失败。') }
    finally { sending.current = false; setBusy(false) }
  }

  async function load(id?: string) {
    const items = await amazonMonitor.list()
    const next = items.find((item) => item.id === id) ?? items[0]
    const result = next ? await amazonMonitor.history(next.id) : null
    setTargets(items)
    setHistory(result)
    setConfirmRemove(false)
  }

  const refreshOnOpen = useEffectEvent(() => { void run(() => load(target?.id)) })
  useEffect(() => {
    if (active) refreshOnOpen()
  }, [active])

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    const form = event.currentTarget
    const data = new FormData(form)
    void run(async () => {
      const saved = await amazonMonitor.create({
        source: String(data.get('source') ?? '').trim(),
        keyword: String(data.get('keyword') ?? '').trim(),
      })
      await load(saved.id)
      form.reset()
    })
  }

  return <div className="space-y-4" aria-busy={busy}>
    <p className="text-sm text-muted-foreground">留空关键词时跟踪公开价格、BSR 和评分数。填写关键词时跟踪商品在搜索样本中的位置。首次排入采样，之后每天采集一次。</p>
    <form className="grid gap-3 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)_auto] lg:items-end" onSubmit={submit}>
      <label className="min-w-0 space-y-1.5 text-sm">
        <span>ASIN 或商品链接</span>
        <Input key={source} name="source" defaultValue={source} maxLength={2048} placeholder="例如 B0033SHO4Q" required disabled={busy} />
      </label>
      <label className="min-w-0 space-y-1.5 text-sm">
        <span>搜索关键词（可选）</span>
        <Input name="keyword" maxLength={100} placeholder="例如 womens linen pants" disabled={busy} />
      </label>
      <Button type="submit" disabled={busy}>添加监控</Button>
    </form>
    {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
    <div className="flex flex-wrap items-end gap-2 border-t pt-4">
      {target && <label className="min-w-52 flex-1 space-y-1 text-sm">
        <span>监控目标</span>
        <select name="monitor" className="h-9 w-full rounded-md border bg-background px-2" value={target.id} disabled={busy}
          onChange={(event) => { const id = event.currentTarget.value; void run(() => load(id)) }}>
          {targets.map((item) => <option key={item.id} value={item.id}>{item.asin} · {item.keyword || '价格与 BSR'}{item.enabled ? '' : ' · 已暂停'}</option>)}
        </select>
      </label>}
      <Button type="button" variant="outline" disabled={busy} onClick={() => void run(() => load(target?.id))}>刷新记录</Button>
      {target && <Button type="button" variant="outline" disabled={busy} onClick={() => void run(async () => {
        await amazonMonitor.setEnabled(target.id, !target.enabled)
        await load(target.id)
      })}>{target.enabled ? '暂停' : '恢复'}</Button>}
      {target && <Button type="button" variant="ghost" disabled={busy} onClick={() => setConfirmRemove(true)}>删除</Button>}
    </div>
    {confirmRemove && target && <div className="flex flex-wrap items-center gap-2 rounded-md border p-3 text-sm" role="group" aria-label="确认删除监控">
      <p>删除 {target.asin} 的此项监控及采样记录？</p>
      <Button type="button" size="sm" variant="destructive" disabled={busy} onClick={() => void run(async () => {
        await amazonMonitor.remove(target.id)
        await load()
      })}>确认删除</Button>
      <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => setConfirmRemove(false)}>取消</Button>
    </div>}
    {history && <section aria-label="监控历史" className="space-y-3">
      <MonitorAlerts history={history} busy={busy} key={history.target.id} onSave={(thresholds) => void run(async () => {
        await amazonMonitor.setThresholds(history.target.id, thresholds)
        await load(history.target.id)
      })} />
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p role="status" className="text-sm text-muted-foreground">
          {history.target.enabled ? '下次采样计划 ' + amazonTime(history.target.next_at) : '已暂停'}
          {' · '}最近 {history.samples.length} 条
        </p>
        <Button type="button" variant="outline" size="sm" disabled={!history.samples.length} onClick={() =>
          downloadAmazonFile(JSON.stringify(history, null, 2) + '\n', `amazon-monitor-${history.target.id}.json`, 'application/json')
        }>下载记录</Button>
      </div>
      {history.samples.length ? <>
        {!history.target.keyword && <>
          <p className="text-sm text-muted-foreground">页面首次上架日期 {history.samples.find((row) => row.first_available)?.first_available ?? '未知'}</p>
          <RankTrend key={history.target.id} samples={history.samples} />
        </>}
        <MonitorRows history={history} />
      </> : <p className="text-sm text-muted-foreground">等待首条采样。</p>}
    </section>}
  </div>
}
