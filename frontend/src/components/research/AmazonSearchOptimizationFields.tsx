import { useRef, useState } from 'react'
import { Plus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'

const maxCount = 100_000_000
const maxRows = 40
const maxDataLength = 5000
const selectStyle = 'h-10 w-full rounded-md border border-input bg-background px-2 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring'

// 技能接口仍接收原有的六列数据，由表单处理分隔与缺省值。
export function readSearchOptimizationRows(data: FormData) {
  const rows = data.getAll('search-row').map((id, index) => {
    const value = (key: string) => String(data.get(`search-${id}-${key}`) ?? '').trim()
    const term = value('term')
    if (!term || term.includes('|')) throw new Error(`请检查第 ${index + 1} 个搜索词，填写词或短语并去掉竖线。`)
    const rank = value('rank-status') === 'observed' ? value('rank') : value('rank-status')
    return [term, value('relevance'), value('indexed'), rank, value('impressions') || '未知', value('clicks') || '未知'].join('|')
  }).join('\n')
  if (Array.from(rows).length > maxDataLength) throw new Error('搜索词数据超出长度限制，请缩短搜索词或分批生成报告。')
  return rows
}

function SearchTermFields({ id, index, remove }: { id: number; index: number; remove?: () => void }) {
  const [rankStatus, setRankStatus] = useState('未知')
  const [impressions, setImpressions] = useState('')
  const [clicks, setClicks] = useState('')
  const clicksExceedImpressions = impressions !== '' && clicks !== '' && Number(clicks) > Number(impressions)
  const name = (key: string) => `search-${id}-${key}`

  return <fieldset className="min-w-0 space-y-2">
    <legend className="sr-only">搜索词 {index + 1}</legend>
    <input type="hidden" name="search-row" value={id} />
    <div className="flex items-center justify-between gap-2">
      <span className="text-sm font-medium" aria-hidden="true">搜索词 {index + 1}</span>
      {remove && <Button type="button" variant="ghost" size="sm" className="h-7 px-2 text-muted-foreground" aria-label={`删除搜索词 ${index + 1}`} onClick={remove}>删除</Button>}
    </div>
    <div className="grid grid-cols-2 items-start gap-3 xl:grid-cols-[minmax(0,2fr)_minmax(0,0.8fr)_minmax(0,0.8fr)_minmax(0,1.2fr)_minmax(0,0.8fr)_minmax(0,0.8fr)]">
      <label className="col-span-2 block space-y-1 text-sm xl:col-span-1">搜索词（必填）
        <Input name={name('term')} placeholder="如 wide leg work pants" required pattern={'[^\\|]*[^\\s\\|][^\\|]*'} title="请输入搜索词，避免使用竖线" />
      </label>
      <div className="space-y-1 text-sm">
        <label className="block" htmlFor={name('relevance')}>相关性（必填）</label>
        <select className={selectStyle} id={name('relevance')} name={name('relevance')} defaultValue="" required>
          <option value="" disabled>请选择</option>
          <option value="高">高</option><option value="低">低</option>
        </select>
      </div>
      <div className="space-y-1 text-sm">
        <label className="block" htmlFor={name('indexed')}>商品已索引</label>
        <select className={selectStyle} id={name('indexed')} name={name('indexed')} defaultValue="未知">
          <option>未知</option><option>是</option><option>否</option>
        </select>
      </div>
      <div className="col-span-2 space-y-2 xl:col-span-1">
        <div className="space-y-1 text-sm">
          <label className="block" htmlFor={name('rank-status')}>自然排名</label>
          <select className={selectStyle} id={name('rank-status')} name={name('rank-status')} value={rankStatus} onChange={(event) => setRankStatus(event.target.value)}>
            <option>未知</option><option value="observed">有排名</option><option value="未见">已查未见</option>
          </select>
        </div>
        {rankStatus === 'observed' && <label className="block space-y-1 text-sm">名次
          <Input name={name('rank')} type="number" min={1} max={maxCount} step={1} placeholder="如 12" required />
        </label>}
      </div>
      <label className="block space-y-1 text-sm">曝光
        <Input name={name('impressions')} type="number" min={0} max={maxCount} step={1} placeholder="未知" value={impressions} onChange={(event) => setImpressions(event.target.value)} />
      </label>
      <div className="space-y-1">
        <label className="block space-y-1 text-sm">点击
          <Input name={name('clicks')} type="number" min={0} max={impressions === '' ? maxCount : Math.min(Number(impressions), maxCount)} step={1} placeholder="未知" value={clicks} onChange={(event) => setClicks(event.target.value)} aria-invalid={clicksExceedImpressions || undefined} aria-describedby={clicksExceedImpressions ? name('clicks-error') : undefined} />
        </label>
        {clicksExceedImpressions && <p id={name('clicks-error')} className="text-xs text-destructive">点击不能超过曝光。</p>}
      </div>
    </div>
  </fieldset>
}

export function AmazonSearchOptimizationFields() {
  const [ids, setIds] = useState([0])
  const nextId = useRef(1)

  function addRow() {
    const id = nextId.current++
    setIds((current) => [...current, id])
  }

  return <section className="space-y-3 rounded-md border p-3 sm:p-4" aria-label="搜索词诊断">
    <div className="flex flex-wrap items-start justify-between gap-2">
      <div>
        <h3 className="text-sm font-medium">搜索词诊断</h3>
        <p className="mt-1 text-sm text-muted-foreground">填一个词就可以开始。曝光、点击填同一统计期的数据，缺少数据时留空。</p>
      </div>
      <Button type="button" variant="outline" size="sm" disabled={ids.length >= maxRows} onClick={addRow}><Plus className="size-4" aria-hidden="true" />添加搜索词</Button>
    </div>
    <div className="space-y-3 border-t pt-3">
      {ids.map((id, index) => <SearchTermFields key={id} id={id} index={index} remove={ids.length > 1 ? () => setIds((current) => current.filter((rowId) => rowId !== id)) : undefined} />)}
    </div>
    {ids.length >= maxRows && <p className="text-sm text-muted-foreground">每份报告最多填写 {maxRows} 个搜索词。</p>}
  </section>
}
