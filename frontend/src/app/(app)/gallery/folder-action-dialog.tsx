'use client'

import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { galleryApi, type GalleryFolder } from '@/lib/gallery-api'
import { recolorError, type GalleryItem } from '@/lib/recolor-api'

export type FolderAction = { type: 'create' } | { type: 'rename'; folder: GalleryFolder } | { type: 'delete'; folder: GalleryFolder } | { type: 'move'; items: GalleryItem[] }
export type FolderChange = { type: 'create' | 'rename'; folder: GalleryFolder } | { type: 'delete'; folder: GalleryFolder } | { type: 'move'; items: GalleryItem[]; moved: number }

export function FolderActionDialog({ action, folders, onClose, onChange }: {
  action: FolderAction; folders: GalleryFolder[]; onClose: () => void; onChange: (change: FolderChange) => void
}) {
  const [name, setName] = useState(action.type === 'rename' ? action.folder.name : '')
  const [destination, setDestination] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const title = { create: '新建文件夹', rename: '重命名文件夹', delete: '删除文件夹', move: '移动所选图片' }[action.type]
  const needsName = action.type === 'create' || action.type === 'rename'

  async function submit() {
    if (busy || (needsName && !name.trim()) || (action.type === 'move' && !destination)) return
    setBusy(true)
    setError('')
    try {
      switch (action.type) {
        case 'create': onChange({ type: 'create', folder: await galleryApi.createFolder(name.trim()) }); break
        case 'rename': onChange({ type: 'rename', folder: await galleryApi.renameFolder(action.folder.id, name.trim()) }); break
        case 'delete':
          await galleryApi.deleteFolder(action.folder.id)
          onChange({ type: 'delete', folder: action.folder })
          break
        case 'move': {
          const moved = await galleryApi.move(destination === 'unfiled' ? null : destination, action.items)
          onChange({ type: 'move', moved, items: action.items })
          break
        }
      }
      onClose()
    } catch (cause) {
      setError(recolorError(cause))
    } finally {
      setBusy(false)
    }
  }

  return <Dialog open onOpenChange={(open) => { if (!open && !busy) onClose() }}>
    <DialogContent className="w-11/12" onCloseAutoFocus={(event) => {
      event.preventDefault()
      document.getElementById(action.type === 'move' ? 'gallery-batch-selection' : 'gallery-folder-navigation')?.focus()
    }}>
      <DialogHeader>
        <DialogTitle>{title}</DialogTitle>
        <DialogDescription className="break-words">
          {action.type === 'delete' ? `删除「${action.folder.name}」不会删除任何图片，里面的图片会回到「未归档」。`
            : action.type === 'move' ? `将 ${action.items.length} 张所选图片移到同一位置。选择「未归档」可从文件夹中移出。`
              : '输入一个易于辨认的文件夹名称。'}
        </DialogDescription>
      </DialogHeader>
      <form className="space-y-4" onSubmit={(event) => { event.preventDefault(); void submit() }}>
        {needsName && <div className="space-y-1">
          <label htmlFor="gallery-folder-name" className="text-sm font-medium">文件夹名称</label>
          <Input id="gallery-folder-name" value={name} onChange={(event) => setName(event.target.value)} disabled={busy} maxLength={80} required />
        </div>}
        {action.type === 'move' && <div className="space-y-1">
          <label htmlFor="gallery-folder-destination" className="text-sm font-medium">移到</label>
          <select id="gallery-folder-destination" value={destination} onChange={(event) => setDestination(event.target.value)} disabled={busy} required
            className="h-10 w-full rounded-md border bg-background px-3 text-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring">
            <option value="" disabled>请选择目标文件夹</option>
            <option value="unfiled">未归档（移出文件夹）</option>
            {folders.map((folder) => <option key={folder.id} value={folder.id}>{folder.name}</option>)}
          </select>
        </div>}
        {error && <p role="alert" className="break-words text-sm text-destructive">{error}</p>}
        <DialogFooter className="gap-2 sm:space-x-0">
          <Button type="button" variant="outline" disabled={busy} onClick={onClose}>取消</Button>
          <Button type="submit" variant={action.type === 'delete' ? 'destructive' : 'default'} disabled={busy || (needsName && !name.trim()) || (action.type === 'move' && !destination)}>
            {busy ? '处理中…' : title}
          </Button>
        </DialogFooter>
      </form>
    </DialogContent>
  </Dialog>
}
