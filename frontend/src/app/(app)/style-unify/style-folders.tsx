import { useId, useRef, useState } from 'react'
import { Folder, FolderPlus, Pencil, RefreshCw, Trash2 } from 'lucide-react'

import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { galleryApi, type GalleryFolder } from '@/lib/gallery-api'
import { styleError } from '@/lib/style-unify-api'

import { StyleAlert } from './presentation'

export type StyleFolderAction = { type: 'create' } | { type: 'rename' | 'delete'; folder: GalleryFolder }
export type StyleFolderChange = { type: StyleFolderAction['type']; folder: GalleryFolder }
export type StyleFolderControls = {
  folders?: GalleryFolder[]; loading: boolean; error: string; notice: string
  onAction: (action: StyleFolderAction) => void; onRefresh: () => void
}

export function StyleFolderBar({ controls, filter, onFilter, allLabel }: {
  controls: StyleFolderControls; filter: string; onFilter: (value: string) => void; allLabel: string
}) {
  const { folders, loading, error, notice, onAction, onRefresh } = controls
  const selected = folders?.find(({ id }) => id === filter)
  return <div className="min-w-0 space-y-3 rounded-xl border bg-muted/25 p-3 sm:p-4">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <p className="flex items-center gap-2 text-sm font-semibold"><Folder aria-hidden="true" className="size-4 text-primary" />图库文件夹</p>
      <div className="flex flex-wrap gap-1">
        <Button type="button" size="sm" variant="ghost" disabled={loading} onClick={onRefresh}><RefreshCw aria-hidden="true" />刷新</Button>
        <Button type="button" size="sm" variant="outline" disabled={loading} onClick={() => onAction({ type: 'create' })}><FolderPlus aria-hidden="true" />新建</Button>
        {selected && <>
          <Button type="button" size="sm" variant="outline" disabled={loading} onClick={() => onAction({ type: 'rename', folder: selected })}><Pencil aria-hidden="true" />重命名</Button>
          <Button type="button" size="sm" variant="outline" className="text-destructive" disabled={loading} onClick={() => onAction({ type: 'delete', folder: selected })}><Trash2 aria-hidden="true" />删除</Button>
        </>}
      </div>
    </div>
    <nav data-style-folder-filters aria-label="选择共享图库文件夹" className="flex min-w-0 flex-wrap gap-2">
      {[{ id: 'all', name: allLabel }, { id: 'unfiled', name: '未归档' }, ...(folders ?? [])].map(({ id, name }) => <Button
        key={id} type="button" size="sm" variant={filter === id ? 'default' : 'outline'} aria-pressed={filter === id}
        title={name} className="max-w-full rounded-full" onClick={() => onFilter(id)}><span className="truncate">{name}</span></Button>)}
    </nav>
    {loading && <p role="status" className="text-xs text-muted-foreground">正在同步图库文件夹…</p>}
    {error && <StyleAlert>{`无法同步文件夹：${error}`}</StyleAlert>}
    {notice && <p role="status" className="text-sm text-muted-foreground">{notice}</p>}
  </div>
}

export function StyleFolderOptions({ folders }: { folders?: GalleryFolder[] }) {
  return <><option value="unfiled">未归档</option>{folders?.map(({ id, name }) => <option key={id} value={id}>{name}</option>)}</>
}

export const styleFolderSelectClass = 'h-10 w-full min-w-0 rounded-md border border-input bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-50'

export function StyleFolderDialog({ action, onClose, onChange }: {
  action: StyleFolderAction; onClose: () => void; onChange: (change: StyleFolderChange) => void
}) {
  const id = useId()
  const [name, setName] = useState(action.type === 'rename' ? action.folder.name : '')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const locked = useRef(false)
  const title = { create: '新建文件夹', rename: '重命名文件夹', delete: '删除文件夹' }[action.type]
  const deleting = action.type === 'delete'

  async function submit() {
    if (locked.current || (!deleting && !name.trim())) return
    locked.current = true
    setBusy(true)
    setError('')
    try {
      if (action.type === 'create') onChange({ type: 'create', folder: await galleryApi.createFolder(name.trim()) })
      else if (action.type === 'rename') onChange({ type: 'rename', folder: await galleryApi.renameFolder(action.folder.id, name.trim()) })
      else {
        await galleryApi.deleteFolder(action.folder.id)
        onChange({ type: 'delete', folder: action.folder })
      }
      onClose()
    } catch (cause) {
      setError(styleError(cause))
    } finally {
      locked.current = false
      setBusy(false)
    }
  }

  return <Dialog open onOpenChange={(open) => { if (!open && !locked.current) onClose() }}>
    <DialogContent className="w-11/12 rounded-xl" onCloseAutoFocus={(event) => {
      const selected = Array.from(document.querySelectorAll<HTMLElement>('[data-style-folder-filters] [aria-pressed="true"]'))
        .find((element) => element.getClientRects().length)
      if (selected) { event.preventDefault(); selected.focus() }
    }}>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription className="break-words">{deleting
          ? `删除「${action.folder.name}」后，里面的图片和修图任务都会移到「未归档」，不会删除任何图片或任务。`
          : '此文件夹与图库共享，名称也会在图库中同步更新。'}</DialogDescription>
      </DialogHeader>
      <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); void submit() }}>
        {!deleting && <div className="space-y-1.5">
          <label htmlFor={id} className="text-sm font-medium">文件夹名称</label>
          <Input id={id} value={name} onChange={(event) => setName(event.target.value)} disabled={busy} maxLength={80} required />
        </div>}
        {error && <StyleAlert>{error}</StyleAlert>}
        <DialogFooter className="gap-2 sm:space-x-0">
          <Button type="button" variant="outline" disabled={busy} onClick={onClose}>取消</Button>
          <Button type="submit" variant={deleting ? 'destructive' : 'default'} disabled={busy || (!deleting && !name.trim())}>{busy ? '处理中…' : title}</Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
}
