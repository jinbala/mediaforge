'use client'

import { useEffect, useRef, useState } from 'react'
import Image from 'next/image'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle } from '@/components/ui/dialog'

type ImportStatus = 'ready' | 'invalid' | 'uploading' | 'success' | 'failed'
type ImportEntry = { file: File; status: ImportStatus; error: string }

const MAX_FILES = 200
const MAX_FILE_SIZE = 15 * 1024 * 1024
const ALLOWED_EXTENSIONS = new Set(['jpg', 'jpeg', 'png', 'webp'])

function ImagePreview({ file }: { file: File }) {
  const [url, setUrl] = useState('')

  useEffect(() => {
    const objectUrl = URL.createObjectURL(file)
    setUrl(objectUrl)
    return () => URL.revokeObjectURL(objectUrl)
  }, [file])

  return url ? <Image src={url} alt="" width={48} height={48} unoptimized className="h-12 w-12 shrink-0 rounded object-cover" />
    : <div aria-hidden="true" className="h-12 w-12 shrink-0 rounded bg-muted" />
}

function fileError(file: File) {
  const extension = file.name.split('.').pop()?.toLowerCase() ?? ''
  if (!ALLOWED_EXTENSIONS.has(extension)) return '仅支持 JPG、PNG 或 WebP 图片。'
  if (file.size > MAX_FILE_SIZE) return '图片不能大于 15 MiB。'
  return ''
}

export function FolderImportDialog({ onClose, onUpload }: {
  onClose: () => void
  onUpload: (file: File, folderName: string) => Promise<void>
}) {
  const inputRef = useRef<HTMLInputElement>(null)
  const cancelledRef = useRef(false)
  const [entries, setEntries] = useState<ImportEntry[]>([])
  const [folderName, setFolderName] = useState('')
  const [selectionError, setSelectionError] = useState('')
  const [uploading, setUploading] = useState(false)
  const [started, setStarted] = useState(false)

  useEffect(() => {
    inputRef.current?.setAttribute('webkitdirectory', '')
  }, [])

  function close() {
    cancelledRef.current = true
    onClose()
  }

  function selectFolder(files: FileList | null) {
    const allFiles = Array.from(files ?? [])
    const selected = allFiles.filter((file) => ALLOWED_EXTENSIONS.has(file.name.split('.').pop()?.toLowerCase() ?? ''))
    const ignoredCount = allFiles.length - selected.length
    if (!selected.length) {
      setEntries([])
      setFolderName('')
      setSelectionError('所选目录中没有图片文件。')
      return
    }
    if (selected.length > MAX_FILES) {
      setEntries([])
      setFolderName('')
      setSelectionError(`一次最多导入 ${MAX_FILES} 张图片；当前选择了 ${selected.length} 个文件。`)
      return
    }

    const firstPath = selected[0].webkitRelativePath
    const rootName = firstPath?.split('/')[0]?.trim() ?? ''
    setFolderName(rootName)
    setSelectionError(rootName ? (ignoredCount ? `已跳过 ${ignoredCount} 个非图片文件。` : '') : '无法读取所选目录名称，请重新选择目录。')
    setEntries(selected.map((file) => {
      const error = fileError(file)
      return { file, status: error ? 'invalid' : 'ready', error }
    }))
  }

  async function uploadAll() {
    if (uploading || started || !folderName || entries.length === 0 || !entries.some((entry) => entry.status !== 'invalid')) return
    setStarted(true)
    setUploading(true)
    cancelledRef.current = false

    for (let index = 0; index < entries.length; index += 1) {
      if (cancelledRef.current) break
      const entry = entries[index]
      if (entry.status === 'success' || entry.status === 'invalid') continue

      setEntries((current) => current.map((item, itemIndex) => itemIndex === index
        ? { ...item, status: 'uploading', error: '' }
        : item))
      try {
        await onUpload(entry.file, folderName)
        if (cancelledRef.current) return
        setEntries((current) => current.map((item, itemIndex) => itemIndex === index
          ? { ...item, status: 'success', error: '' }
          : item))
      } catch (cause) {
        if (cancelledRef.current) return
        const message = cause instanceof Error ? cause.message : '上传失败，请重试。'
        setEntries((current) => current.map((item, itemIndex) => itemIndex === index
          ? { ...item, status: 'failed', error: message || '上传失败，请重试。' }
          : item))
      }
    }

    if (!cancelledRef.current) setUploading(false)
  }

  async function retry(index: number) {
    if (uploading || cancelledRef.current) return
    const entry = entries[index]
    if (!entry || entry.status !== 'failed') return

    setEntries((current) => current.map((item, itemIndex) => itemIndex === index
      ? { ...item, status: 'uploading', error: '' }
      : item))
    try {
      await onUpload(entry.file, folderName)
      if (cancelledRef.current) return
      setEntries((current) => current.map((item, itemIndex) => itemIndex === index
        ? { ...item, status: 'success', error: '' }
        : item))
    } catch (cause) {
      if (cancelledRef.current) return
      const message = cause instanceof Error ? cause.message : '上传失败，请重试。'
      setEntries((current) => current.map((item, itemIndex) => itemIndex === index
        ? { ...item, status: 'failed', error: message || '上传失败，请重试。' }
        : item))
    }
  }

  const validCount = entries.filter((entry) => entry.status !== 'invalid').length
  const successCount = entries.filter((entry) => entry.status === 'success').length
  const canUpload = !uploading && !started && validCount > 0 && Boolean(folderName)
  const statusLabel: Record<ImportStatus, string> = {
    ready: '待上传', invalid: '不符合要求', uploading: '上传中', success: '已导入', failed: '失败',
  }

  return <Dialog open onOpenChange={(open) => { if (!open) close() }}>
    <DialogContent className="w-11/12 max-w-2xl" onCloseAutoFocus={(event) => event.preventDefault()}>
      <DialogHeader>
        <DialogTitle>导入文件夹图片</DialogTitle>
        <DialogDescription>
          选择一个目录，图片将按目录名归入图库文件夹。图片仅作为风格参考，不会作为商品底图或复色底图。
        </DialogDescription>
      </DialogHeader>

      <div className="space-y-3">
        <div className="flex flex-wrap items-center gap-3">
          <input
            ref={inputRef}
            type="file"
            multiple
            accept=".jpg,.jpeg,.png,.webp,image/jpeg,image/png,image/webp"
            aria-label="选择图片目录"
            disabled={started}
            onChange={(event) => {
              selectFolder(event.currentTarget.files)
              event.currentTarget.value = ''
            }}
            className="sr-only"
          />
          <Button type="button" variant="outline" disabled={started} onClick={() => inputRef.current?.click()}>
            选择目录
          </Button>
          {folderName && <span className="text-sm">图库文件夹：<strong>{folderName}</strong></span>}
          <span className="text-sm text-muted-foreground">{entries.length} 张图片</span>
        </div>
        {selectionError && <p role={selectionError.startsWith('已跳过') ? 'status' : 'alert'} className={`text-sm ${selectionError.startsWith('已跳过') ? 'text-muted-foreground' : 'text-destructive'}`}>{selectionError}</p>}
        {entries.length > 0 && <div className="max-h-72 space-y-2 overflow-y-auto rounded-md border p-3" aria-label="待导入图片">
          {entries.map((entry, index) => <div key={`${entry.file.webkitRelativePath || entry.file.name}-${index}`} className="flex items-center gap-3 text-sm">
            <ImagePreview file={entry.file} />
            <div className="min-w-0 flex-1">
              <p className="truncate" title={entry.file.webkitRelativePath || entry.file.name}>{entry.file.webkitRelativePath || entry.file.name}</p>
              {entry.error && <p role={entry.status === 'failed' ? 'alert' : undefined} className="break-words text-destructive">{entry.error}</p>}
            </div>
            <span className="shrink-0 text-muted-foreground">{statusLabel[entry.status]}</span>
            {entry.status === 'failed' && <Button type="button" variant="outline" size="sm" disabled={uploading} onClick={() => void retry(index)}>重试</Button>}
          </div>)}
        </div>}
        {entries.length > 0 && <p className="text-xs text-muted-foreground">支持 JPG、PNG、WebP；单张不超过 15 MiB，最多 200 张。{successCount > 0 ? ` 已成功导入 ${successCount} 张。` : ''}</p>}
        {started && !uploading && entries.some((entry) => entry.status === 'failed') &&
          <p className="text-sm text-muted-foreground">已成功导入的图片不会重复上传；失败图片可单独重试。</p>}
        {uploading && <p role="status" className="text-sm text-muted-foreground">正在逐张上传。关闭弹窗会停止后续图片；当前请求可能完成，已保存图片不会回滚。</p>}
      </div>

      <DialogFooter className="gap-2 sm:space-x-0">
        <Button type="button" variant="outline" onClick={close}>关闭</Button>
        <Button type="button" disabled={!canUpload} onClick={() => void uploadAll()}>
          {uploading ? '上传中…' : started ? '上传已开始' : `导入 ${validCount} 张有效图片`}
        </Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>
}
