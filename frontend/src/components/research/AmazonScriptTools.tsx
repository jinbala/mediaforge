import { useRef, useState, type FormEvent } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { AmazonScriptInputs, readScriptInputs } from '@/components/research/AmazonScriptInputs'
import { AmazonScriptResults } from '@/components/research/AmazonScriptResults'
import { api } from '@/lib/api'
import { amazonTime, downloadAmazonFile } from '@/lib/amazon-research'
import {
  mergeScriptRetry, readScriptHistory, saveScriptHistory, scriptStatus, scriptTools,
  type ScriptInput, type ScriptResult, type ScriptTool,
} from '@/lib/amazon-script-tools'

type ProjectResult = { project: string; inputs: ScriptInput; report: ScriptResult; downloads: string[] }
const projectRoute = '/v1/research/amazon/tool-projects'
const keywordsForTool: Record<ScriptTool, string[]> = {
  keywords: ['搜索词', '长尾词'], listing: ['改 Listing', '写标题', '五点', '商品详情'],
  ppc: ['广告', '竞品词'], fba: ['配送费', '仓储费'], landed: ['核算到岸成本', '进口成本', '关税'], hs: ['税号', '海关编码'],
}

function resultSummary(report: ScriptResult) {
  switch (report.tool) {
    case 'landed': return report.per_unit_usd == null ? `单件到岸成本待补齐，已知合计 USD ${report.known_subtotal_usd}` : `每件到岸 USD ${report.per_unit_usd}`
    case 'fba': return report.total_usd == null ? `总费待补齐，已知 USD ${report.known_subtotal_usd}` : `费用合计 USD ${report.total_usd}`
    case 'keywords': return `采样 ${report.samples.length} 个查询，共 ${report.keywords.length} 个候选关键词`
    case 'listing': return `${report.listing.asin} · ${report.listing.title || '标题待采集'}`
    case 'ppc': return `共 ${report.competitors.length} 个竞品，${report.competitors.filter((item) => item.status === 'success').length} 个读取成功`
    case 'hs': return `${report.candidates.length} 个编码候选 · ${report.pending.length} 项待核验`
  }
}

export function AmazonScriptTools({ historyKey, keyword, source }: { historyKey: string | null; keyword: string; source: string }) {
  const [tool, setTool] = useState<ScriptTool>('keywords')
  const [report, setReport] = useState<ScriptResult | null>(null)
  const [history, setHistory] = useState<ScriptResult[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [toolQuery, setToolQuery] = useState('')
  const [project, setProject] = useState('')
  const [projects, setProjects] = useState<ProjectResult[] | null>(null)
  const [projectBusy, setProjectBusy] = useState(false)
  const [lastInput, setLastInput] = useState<ScriptInput | null>(null)
  const [activeProject, setActiveProject] = useState<ProjectResult | null>(null)
  const sending = useRef(false)
  const toolMatches = (Object.keys(scriptTools) as ScriptTool[]).filter((key) => (
    [scriptTools[key].label, ...keywordsForTool[key]].some((name) => name.toLowerCase().includes(toolQuery.trim().toLowerCase()))
  ))

  async function run(body: ScriptInput, previous?: ScriptResult) {
    if (sending.current) return
    sending.current = true
    setBusy(true)
    setError('')
    setNotice('')
    try {
      const response = await api.post<ScriptResult>('/v1/research/amazon/tools', body)
      const result = previous ? mergeScriptRetry(previous, response) : response
      setReport(result)
      if (!previous || !lastInput) setLastInput(body)
      setActiveProject(null)
      if (historyKey) {
        try {
          saveScriptHistory(historyKey, result)
          const saved = readScriptHistory(historyKey)
          setHistory((open) => open === null ? null : saved)
        } catch { setNotice('本浏览器未能保存报告，仍可下载。') }
      }
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '执行失败，请稍后重试。')
    } finally {
      sending.current = false
      setBusy(false)
    }
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    try { void run(readScriptInputs(tool, new FormData(event.currentTarget))) }
    catch (caught) { setError(caught instanceof Error ? caught.message : '请核对表单。') }
  }

  function retry(current: ScriptResult) {
    if (current.tool === 'keywords') {
      return run({ tool: 'keywords', keyword: current.keyword, queries: current.samples.filter((row) => row.status === 'failed').map((row) => row.query) }, current)
    }
    if (current.tool === 'ppc') return run({ tool: 'ppc', sources: current.competitors.filter((row) => row.status === 'failed').map((row) => row.asin) }, current)
    if (current.tool === 'listing') return run({ tool: 'listing', source: current.listing.asin })
    if (current.tool === 'hs') return run({ tool: 'hs', query: current.query })
  }

  async function projectAction(action: () => Promise<void>) {
    setProjectBusy(true)
    setError('')
    try { await action() }
    catch (error) { setError(error instanceof Error ? error.message : '读取项目失败') }
    finally { setProjectBusy(false) }
  }

  function openSaved(item: ProjectResult) {
    setTool(item.report.tool)
    setProject(item.project)
    setLastInput(item.inputs)
    setReport(item.report)
    setActiveProject(item)
    setNotice(`已打开项目「${item.project}」`)
  }

  async function download(current: ScriptResult) {
    if (activeProject?.report.report_id === current.report_id) {
      const saved = await api.post<ProjectResult>(`${projectRoute}/download`, { project: activeProject.project, report_id: current.report_id })
      setActiveProject(saved)
    }
    downloadAmazonFile(JSON.stringify({ req: scriptTools[current.tool].req, input: lastInput, ...current }, null, 2) + '\n', `${scriptTools[current.tool].req}-${current.report_id}.json`, 'application/json')
  }

  return <div className="space-y-4" id="amazon-script-tools">
    <label className="grid gap-1 text-sm">按工作问题找工具<Input value={toolQuery} onChange={(event) => setToolQuery(event.target.value)} placeholder="例如 核算到岸成本、改 Listing" /></label>
    <div className="grid grid-cols-2 gap-2 lg:grid-cols-3" role="group" aria-label="选择调研工具">
      {toolMatches.map((item) => <Button key={item} type="button" aria-pressed={item === tool} disabled={busy} variant={item === tool ? 'default' : 'outline'} className="h-auto min-h-10 whitespace-normal px-2" onClick={() => { setTool(item); setError('') }}>
        {scriptTools[item].label}
      </Button>)}
      {toolMatches.length === 0 && <p className="text-sm text-muted-foreground">未找到工具，试试商品详情、运费或关税。</p>}
    </div>
    <form className="space-y-3" onSubmit={submit} autoComplete="off" aria-busy={busy}>
      <fieldset key={tool} disabled={busy} className="space-y-3">
        <AmazonScriptInputs tool={tool} keyword={keyword} source={source} />
        <div className="flex flex-wrap gap-2">
          <Button type="submit">{busy ? '处理中…' : `执行${scriptTools[tool].label}`}</Button>
          {historyKey && <Button type="button" variant="outline" aria-expanded={history !== null} onClick={() => {
            if (history !== null) return setHistory(null)
            try { setHistory(readScriptHistory(historyKey)); setNotice('') }
            catch { setHistory([]); setNotice('暂时无法读取本浏览器的工具历史。') }
          }}>工具历史</Button>}
          {historyKey && <Button type="button" variant="outline" disabled={projectBusy} aria-expanded={projects !== null} onClick={() => projects ? setProjects(null) : void projectAction(async () => setProjects(await api.get<ProjectResult[]>(projectRoute)))}>已保存项目</Button>}
        </div>
      </fieldset>
    </form>
    {error && <p role="alert" className="break-words rounded-md border p-3 text-sm text-destructive">{error}</p>}
    {notice && <p role="status" className="text-sm text-muted-foreground">{notice}</p>}
    {history !== null && <section aria-label="工具历史" className="space-y-2 rounded-md border p-3">
      {history.length === 0 && <p className="text-sm text-muted-foreground">暂无本浏览器的工具报告。</p>}
      {history.map((item) => <Button key={item.report_id} type="button" disabled={busy} variant="ghost" className="h-auto min-h-9 whitespace-normal text-left" onClick={() => { setTool(item.tool); setReport(item); setLastInput(null); setActiveProject(null); setError(''); setHistory(null) }}>
        {scriptTools[item.tool].label} · {scriptStatus[item.status]} · {amazonTime(item.collected_at)}
      </Button>)}
    </section>}
    {projects && <section aria-label="已保存项目" className="space-y-2 rounded-md border p-3">
      {projects.length === 0 && <p className="text-sm text-muted-foreground">暂无已保存项目。</p>}
      {projects.map((item) => <Button key={`${item.project}:${item.report.report_id}`} type="button" variant="outline" className="block h-auto min-h-9 max-w-full whitespace-normal text-left" onClick={() => openSaved(item)}>{item.project} · {scriptTools[item.report.tool].label} · {amazonTime(item.report.collected_at)}</Button>)}
      {projects.length >= 30 && projects.length % 30 === 0 && <Button type="button" variant="outline" disabled={projectBusy} onClick={() => void projectAction(async () => setProjects([...projects, ...await api.get<ProjectResult[]>(`${projectRoute}?offset=${projects.length}`)]))}>加载更多</Button>}
    </section>}
    {report && <section className="space-y-3 border-t pt-4" aria-label="工具报告" aria-live="polite">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-1">
          <h2 className="font-semibold">{scriptTools[report.tool].req} · {scriptTools[report.tool].label} · {scriptStatus[report.status]}</h2>
          <p className="break-all text-xs text-muted-foreground">{report.site} · {amazonTime(report.collected_at)} · 报告 {report.report_id}</p>
          <p className="break-words text-sm">{resultSummary(report)}</p>
        </div>
        <div className="flex flex-wrap gap-2">
          {(report.status === 'partial_fail' || report.status === 'failed') && <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void retry(report)}>重试失败项</Button>}
          <Button type="button" size="sm" variant="outline" disabled={projectBusy} onClick={() => void projectAction(() => download(report))}>下载 JSON</Button>
        </div>
      </div>
      {lastInput && <div className="flex flex-wrap items-end gap-2">
        <label className="grid gap-1 text-sm">项目名<Input maxLength={100} value={project} onChange={(event) => setProject(event.target.value)} /></label>
        <Button type="button" size="sm" variant="outline" disabled={projectBusy || !project.trim()} onClick={() => void projectAction(async () => {
          const saved = await api.put<ProjectResult>(projectRoute, { project, inputs: lastInput, report })
          setActiveProject(saved)
          setProjects((current) => current ? [saved, ...current.filter((item) => item.project !== saved.project || item.report.report_id !== saved.report.report_id)] : current)
          setNotice(`已保存到项目「${saved.project}」`)
        })}>保存到项目</Button>
        {activeProject && <Button type="button" size="sm" variant="outline" disabled={busy} onClick={() => void run(activeProject.inputs)}>用保存的输入重算</Button>}
      </div>}
      {activeProject && <details className="text-sm"><summary>原始输入与下载记录（{activeProject.downloads.length}）</summary>
        <pre className="mt-2 max-h-48 overflow-auto whitespace-pre-wrap break-all rounded-md bg-muted p-2 text-xs">{JSON.stringify(activeProject.inputs, null, 2)}</pre>
        <ul className="space-y-1 text-xs">{activeProject.downloads.map((time) => <li key={time}>{amazonTime(time)}</li>)}</ul>
      </details>}
      <AmazonScriptResults report={report} />
      <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">{report.warnings.map((text) => <li key={text}>{text}</li>)}</ul>
    </section>}
  </div>
}
