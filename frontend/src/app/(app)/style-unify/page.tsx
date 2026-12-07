'use client'

import { useEffect, useRef, useState } from 'react'
import { FolderInput, History, Plus } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { galleryApi, type GalleryFolder } from '@/lib/gallery-api'
import { STYLE_JOB_MOVE_LIMIT, styleFolderId, validStyleFolder, type StyleJob } from '@/lib/style-unify'
import { STYLE_HISTORY_PAGE_SIZE, styleError, styleUnifyApi } from '@/lib/style-unify-api'

import { statusLabel, StyleAlert, styleDate } from './presentation'
import {
  StyleFolderBar, StyleFolderDialog, StyleFolderOptions, styleFolderSelectClass,
  type StyleFolderAction, type StyleFolderChange, type StyleFolderControls,
} from './style-folders'
import { StyleForm } from './style-form'
import { StyleJobView } from './style-job-view'

type View = { kind: 'new' | 'history' } | { kind: 'job'; id: string; initial?: StyleJob }

export default function StyleUnifyPage() {
  const [view, setView] = useState<View>({ kind: 'new' })
  const [draftVersion, setDraftVersion] = useState(0)
  const [historyFilter, setHistoryFilter] = useState('all')
  const [sourceFilter, setSourceFilter] = useState('all')
  const [revision, setRevision] = useState(0)
  const [folderData, setFolderData] = useState<{ folders?: GalleryFolder[]; revision: number; error: string }>({ revision: -1, error: '' })
  const [folderAction, setFolderAction] = useState<StyleFolderAction>()
  const [folderNotice, setFolderNotice] = useState('')
  const folderRead = useRef<AbortController | null>(null)
  const historyFolder = validStyleFolder(historyFilter, folderData.folders)
  const sourceFolder = validStyleFolder(sourceFilter, folderData.folders)

  useEffect(() => {
    const controller = new AbortController()
    folderRead.current = controller
    void galleryApi.folders(controller.signal).then((folders) => {
      if (controller.signal.aborted) return
      setFolderData({ folders, revision, error: '' })
      setHistoryFilter((value) => validStyleFolder(value, folders))
      setSourceFilter((value) => validStyleFolder(value, folders))
    }).catch((cause) => {
      if (!controller.signal.aborted) setFolderData((current) => ({ ...current, revision, error: styleError(cause) }))
    })
    return () => controller.abort()
  }, [revision])

  function refresh() {
    folderRead.current?.abort()
    setRevision((value) => value + 1)
  }

  function navigate(kind: 'new' | 'history') {
    if (kind === view.kind) return
    if (kind === 'new' && view.kind === 'history') setSourceFilter(historyFolder)
    setView({ kind })
    refresh()
  }

  function updateFolder({ type, folder }: StyleFolderChange) {
    setFolderData((current) => {
      const folders = (current.folders ?? []).filter(({ id }) => id !== folder.id)
      if (type !== 'delete') folders.push(folder)
      return { ...current, folders: folders.sort((a, b) => a.name.localeCompare(b.name, 'zh-CN')), error: '' }
    })
    if (type === 'delete') {
      setHistoryFilter((value) => value === folder.id ? 'unfiled' : value)
      setSourceFilter((value) => value === folder.id ? 'unfiled' : value)
      setFolderNotice('文件夹已删除，图片和修图任务已保留在「未归档」。')
    } else if (type === 'create') {
      if (view.kind === 'history') setHistoryFilter(folder.id)
      else setSourceFilter(folder.id)
      setFolderNotice('已新建共享文件夹。')
    } else setFolderNotice('已重命名共享文件夹。')
    refresh()
  }

  const controls: StyleFolderControls = {
    folders: folderData.folders, loading: folderData.revision !== revision,
    error: folderData.revision === revision ? folderData.error : '', notice: folderNotice,
    onAction: setFolderAction, onRefresh: refresh,
  }

  return <main className="mx-auto max-w-[1480px] min-w-0 space-y-5">
    <header className="flex flex-col gap-4 border-b pb-4 sm:flex-row sm:items-end sm:justify-between">
      <div className="space-y-1.5">
        <h1 className="text-2xl font-semibold tracking-tight">批量统一款式</h1>
        <p className="text-sm text-muted-foreground">按标准图修正同款细节，不换色。先试修一张，确认合格后再处理其余图片。</p>
      </div>
      <nav className="flex flex-wrap gap-2" aria-label="风格统一任务导航">
        <Button type="button" variant={view.kind === 'new' ? 'default' : 'outline'} aria-current={view.kind === 'new' ? 'page' : undefined} onClick={() => navigate('new')}><Plus aria-hidden="true" />新建试修</Button>
        <Button type="button" variant={view.kind === 'history' ? 'default' : 'outline'} aria-current={view.kind === 'history' ? 'page' : undefined} onClick={() => navigate('history')}><History aria-hidden="true" />历史任务</Button>
      </nav>
    </header>
    <div hidden={view.kind !== 'new'}>
      <StyleForm key={draftVersion} active={view.kind === 'new'} controls={controls} folder={sourceFolder}
        onFolder={setSourceFilter} revision={revision} onCreated={(job) => {
          setDraftVersion((version) => version + 1)
          setView({ kind: 'job', id: job.id, initial: job })
        }} />
    </div>
    {view.kind === 'history' && <StyleHistory controls={controls} folder={historyFolder} revision={revision}
      onFolder={setHistoryFilter} open={(id) => {
        setSourceFilter(historyFolder)
        setView({ kind: 'job', id })
      }} />}
    {view.kind === 'job' && <StyleJobView key={view.id} jobId={view.id} initial={view.initial} />}
    {folderAction && <StyleFolderDialog action={folderAction} onClose={() => setFolderAction(undefined)} onChange={updateFolder} />}
  </main>
}

function StyleHistory({ controls, folder, revision, onFolder, open }: {
  controls: StyleFolderControls; folder: string; revision: number; onFolder: (folder: string) => void; open: (id: string) => void
}) {
  const [page, setPage] = useState<{ key: string; items: StyleJob[]; hasMore: boolean; error: string }>()
  const [position, setPosition] = useState({ folder, revision, offset: 0 })
  const [reload, setReload] = useState(0)
  const [checked, setChecked] = useState<string[]>([])
  const [moveTo, setMoveTo] = useState('')
  const [moving, setMoving] = useState(false)
  const [moveError, setMoveError] = useState('')
  const [notice, setNotice] = useState('')
  const moveLock = useRef(false)
  const destination = moveTo === 'unfiled' || controls.folders?.some(({ id }) => id === moveTo) ? moveTo : ''
  const offset = position.folder === folder && position.revision === revision ? position.offset : 0
  const key = JSON.stringify([folder, offset, revision, reload])
  const current = page?.key === key ? page : undefined

  useEffect(() => {
    const controller = new AbortController()
    void styleUnifyApi.list(controller.signal, folder, offset).then((result) => {
      if (!controller.signal.aborted) setPage({ ...result, key, error: '' })
    }).catch((cause) => {
      if (!controller.signal.aborted) setPage({ key, items: [], hasMore: false, error: styleError(cause) })
    })
    return () => controller.abort()
  }, [folder, key, offset])

  async function move() {
    if (!destination || !checked.length || moveLock.current) return
    moveLock.current = true
    setMoving(true)
    setMoveError('')
    setNotice('')
    try {
      const moved = await styleUnifyApi.move(styleFolderId(destination), checked)
      setNotice(moved ? `已更新 ${moved} 个任务的归档位置。` : '所选任务已在目标位置，无需移动。')
      setChecked([])
      setMoveTo('')
      setPosition({ folder, revision, offset: 0 })
      setReload((value) => value + 1)
    } catch (cause) {
      setMoveError(styleError(cause))
    } finally {
      moveLock.current = false
      setMoving(false)
    }
  }

  return <section className="min-w-0 space-y-4" aria-labelledby="style-history-title">
    <h2 id="style-history-title" className="text-lg font-semibold">历史任务</h2>
    <StyleFolderBar controls={controls} filter={folder} allLabel="全部任务" onFilter={(value) => {
      if (value !== folder) { onFolder(value); setPosition({ folder: value, revision, offset: 0 }) }
    }} />
    <form className="flex flex-col gap-3 rounded-xl border bg-card p-3 sm:flex-row sm:flex-wrap sm:items-end sm:justify-between sm:p-4"
      onSubmit={(event) => { event.preventDefault(); void move() }}>
      <div className="space-y-1">
        <p className="flex items-center gap-2 text-sm font-semibold"><FolderInput aria-hidden="true" className="size-4 text-primary" />批量归档</p>
        <p role="status" className="text-xs text-muted-foreground">已选 {checked.length} / {STYLE_JOB_MOVE_LIMIT} 个任务。切换文件夹或分页不会清除选择。</p>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <select aria-label="所选任务的目标文件夹" className={`${styleFolderSelectClass} sm:w-48`} value={destination} onChange={(event) => setMoveTo(event.target.value)} disabled={moving || !checked.length}>
          <option value="" disabled>选择归档位置</option>
          <StyleFolderOptions folders={controls.folders} />
        </select>
        <Button type="submit" disabled={moving || controls.loading || !checked.length || !destination}>{moving ? '正在移动…' : destination === 'unfiled' ? '取消归档' : '移动任务'}</Button>
        <Button type="button" variant="ghost" disabled={moving || !checked.length} onClick={() => { setChecked([]); setMoveError('') }}>清空选择</Button>
      </div>
      {moveError && <div className="w-full"><StyleAlert>{moveError}</StyleAlert></div>}
      {notice && <p role="status" className="w-full text-sm text-muted-foreground">{notice}</p>}
    </form>
    {!current && <p role="status" className="text-sm text-muted-foreground">正在加载历史任务…</p>}
    {current?.error && <StyleAlert>{current.error}</StyleAlert>}
    {current && !current.error && !current.items.length && <p className="rounded-xl border border-dashed p-6 text-center text-sm text-muted-foreground">此处暂无修图任务。</p>}
    <ul className="space-y-2">
      {current?.items.map((job) => {
        const trial = job.items.find(({ asset_id }) => asset_id === job.trial_asset_id)
        const ready = job.items.filter(({ status }) => status === 'ready').length
        const selected = checked.includes(job.id)
        const folderName = job.folder_id ? controls.folders?.find(({ id }) => id === job.folder_id)?.name ?? '图库文件夹' : '未归档'
        return <li key={job.id} className="flex flex-wrap items-center gap-2 rounded-xl border bg-card p-3 sm:gap-4 sm:p-4">
          <label className="flex min-h-9 shrink-0 cursor-pointer items-center gap-2 text-xs">
            <input type="checkbox" className="size-4 accent-primary" aria-label={`选择 SKU ${job.sku_id} 任务 ${job.id}`} checked={selected}
              disabled={moving || (!selected && checked.length >= STYLE_JOB_MOVE_LIMIT)} onChange={() => setChecked((ids) => ids.includes(job.id)
                ? ids.filter((id) => id !== job.id) : ids.length < STYLE_JOB_MOVE_LIMIT ? [...ids, job.id] : ids)} />
          </label>
          <div className="min-w-0 flex-1 basis-40 space-y-1">
            <p className="break-words text-sm font-medium">SKU {job.sku_id} · {styleDate(job.created_at)}</p>
            <p className="text-xs text-muted-foreground">{job.trial_approved ? '试修已确认' : trial ? `试修：${statusLabel[trial.status]}` : '试修未确认'} · 就绪 {ready}/{job.items.length} 张</p>
            <p className="break-all text-xs text-muted-foreground">任务 {job.id}</p>
            <span className="inline-block max-w-full break-all rounded-full bg-muted px-2 py-0.5 text-xs text-muted-foreground">{folderName}</span>
          </div>
          <Button type="button" size="sm" variant="outline" disabled={moving} onClick={() => open(job.id)}>查看任务</Button>
        </li>
      })}
    </ul>
    {(offset > 0 || current?.hasMore) && <nav aria-label="历史任务分页" className="flex flex-wrap items-center justify-center gap-2">
      <Button type="button" size="sm" variant="outline" disabled={!current || moving || offset === 0} onClick={() => setPosition({ folder, revision, offset: Math.max(0, offset - STYLE_HISTORY_PAGE_SIZE) })}>上一页</Button>
      <span className="text-sm text-muted-foreground">第 {Math.floor(offset / STYLE_HISTORY_PAGE_SIZE) + 1} 页</span>
      <Button type="button" size="sm" variant="outline" disabled={!current?.hasMore || moving} onClick={() => setPosition({ folder, revision, offset: offset + STYLE_HISTORY_PAGE_SIZE })}>下一页</Button>
    </nav>}
  </section>
}
