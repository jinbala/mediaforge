'use client'

import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'
import { galleryApi, type GalleryItemRef } from '@/lib/gallery-api'
import { recolorError } from '@/lib/recolor-api'

export type TrashAction = { type: 'trash' | 'restore'; items: GalleryItemRef[] }

export function TrashActionDialog({ action, onClose, onChange }: {
  action: TrashAction; onClose: () => void; onChange: (action: TrashAction, changed: number) => void
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const restoring = action.type === 'restore'

  async function submit() {
    if (busy) return
    setBusy(true)
    setError('')
    try {
      const changed = await galleryApi[action.type](action.items)
      onChange(action, changed)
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
      document.getElementById('gallery-batch-selection')?.focus()
    }}>
      <DialogHeader>
        <DialogTitle>{restoring ? '还原图片' : '移入回收站'}</DialogTitle>
        <DialogDescription>
          {restoring
            ? `还原 ${action.items.length} 张图片？图片会回到原文件夹；如果原文件夹已删除或图片原本未归档，则回到「未归档」。`
            : `将 ${action.items.length} 张图片移入回收站？原图文件、关联任务和审核记录会保留。图片将从普通图库隐藏，可在回收站还原。`}
        </DialogDescription>
      </DialogHeader>
      {error && <p role="alert" className="break-words text-sm text-destructive">{error}</p>}
      <DialogFooter className="gap-2 sm:space-x-0">
        <Button variant="outline" disabled={busy} onClick={onClose}>取消</Button>
        <Button variant={restoring ? 'default' : 'destructive'} disabled={busy} onClick={() => void submit()}>
          {busy ? '处理中…' : restoring ? '确认还原' : '移入回收站'}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}
