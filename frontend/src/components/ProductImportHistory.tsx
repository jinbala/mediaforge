'use client'

import { useCallback, useEffect, useState } from 'react'

import { api, type ProductImportBatch, type ProductImportBatchDetail } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Dialog, DialogContent, DialogDescription, DialogHeader, DialogTitle } from '@/components/ui/dialog'

const STATUS: Record<string, string> = {
  pending: '等待处理', running: '处理中', complete: '已完成',
  storage_failed: '图片保存失败', index_failed: '索引失败', superseded: '已有更新的导入',
}

export function ProductImportHistory({ open, onOpenChange, initialBatch }: {
  open: boolean
  onOpenChange: (open: boolean) => void
  initialBatch?: string
}) {
  const [batches, setBatches] = useState<ProductImportBatch[]>([])
  const [batchId, setBatchId] = useState(initialBatch)
  const [detail, setDetail] = useState<ProductImportBatchDetail>()
  const [batchOffset, setBatchOffset] = useState(0)
  const [rowOffset, setRowOffset] = useState(0)
  const [revision, setRevision] = useState(0)
  const [retrying, setRetrying] = useState<string>()
  const [error, setError] = useState('')
  const refresh = useCallback(() => setRevision((value) => value + 1), [])

  useEffect(() => {
    if (!open) return
    let current = true
    void api.productImportBatches(batchOffset).then((result) => {
      if (!current) return
      setBatches(result)
      setBatchId((previous) => previous || result[0]?.id)
    }).catch((cause: Error) => { if (current) setError(cause.message) })
    return () => { current = false }
  }, [open, batchOffset, revision])

  useEffect(() => {
    if (!open || !batchId) return
    let current = true
    void api.productImportBatch(batchId, rowOffset).then((result) => {
      if (!current) return
      setDetail(result)
      setError('')
    }).catch((cause: Error) => {
      if (current) {
        setDetail(undefined)
        setError(cause.message)
      }
    })
    return () => { current = false }
  }, [open, batchId, rowOffset, revision])

  const active = detail?.rows.some((row) => row.status === 'pending' || row.status === 'running')
  useEffect(() => {
    if (!open || !active || error) return
    const timer = window.setInterval(refresh, 10000)
    return () => window.clearInterval(timer)
  }, [open, active, error, refresh])

  async function retry(sku: string) {
    if (!batchId || retrying) return
    setRetrying(sku)
    setError('')
    try {
      await api.retryProductImportRow(batchId, sku)
      refresh()
    } catch (cause) {
      setError(cause instanceof Error ? cause.message : '重试失败')
    } finally {
      setRetrying(undefined)
    }
  }

  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="max-h-[90dvh] max-w-2xl overflow-y-auto">
        <DialogHeader>
          <DialogTitle>商品导入记录</DialogTitle>
          <DialogDescription>查看存图与索引进度，单独重试失败行。已保存的图片会继续沿用。</DialogDescription>
        </DialogHeader>
        <div className="flex flex-wrap items-end gap-2">
          <label className="min-w-0 flex-1 text-sm">
            导入批次
            <select className="mt-1 w-full rounded-md border bg-background p-2" value={batchId || ''} onChange={(event) => {
              setDetail(undefined)
              setRowOffset(0)
              setBatchId(event.target.value)
            }}>
              {!batches.length && <option value="">暂无批次</option>}
              {batchId && !batches.some((batch) => batch.id === batchId) && (
                <option value={batchId}>{batchId}</option>
              )}
              {batches.map((batch) => (
                <option key={batch.id} value={batch.id}>{new Date(batch.created_at).toLocaleString()} · {batch.id.slice(0, 8)}</option>
              ))}
            </select>
          </label>
          <Button variant="outline" onClick={refresh}>刷新</Button>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="ghost" size="sm" disabled={batchOffset === 0} onClick={() => setBatchOffset(batchOffset - 30)}>较新批次</Button>
          <Button variant="ghost" size="sm" disabled={batches.length < 30} onClick={() => setBatchOffset(batchOffset + 30)}>较早批次</Button>
        </div>
        {error && <p role="alert" className="text-sm text-destructive">{error}</p>}
        {detail && (
          <>
            <p className="break-all text-xs text-muted-foreground">批次 {detail.id}</p>
            <ul className="divide-y rounded-md border">
              {detail.rows.map((row) => (
                <li key={row.sku} className="flex flex-wrap items-center justify-between gap-2 p-3 text-sm">
                  <div className="min-w-0 flex-1">
                    <p className="break-all font-medium">第 {row.row_number} 行 · {row.sku}</p>
                    <p>{STATUS[row.status] || row.status} · 已存 {row.saved_images} 张</p>
                    {row.issue && <p className="break-words text-muted-foreground">{row.issue}</p>}
                  </div>
                  {['storage_failed', 'index_failed'].includes(row.status) && (
                    <Button size="sm" variant="outline" disabled={!!retrying} onClick={() => void retry(row.sku)}>
                      {retrying === row.sku ? '提交中' : '仅重试此行'}
                    </Button>
                  )}
                </li>
              ))}
            </ul>
            {Boolean(rowOffset || detail.has_next) && <div className="flex gap-2">
              <Button variant="outline" size="sm" disabled={rowOffset === 0} onClick={() => setRowOffset(rowOffset - 100)}>上一页</Button>
              <Button variant="outline" size="sm" disabled={!detail.has_next} onClick={() => setRowOffset(rowOffset + 100)}>下一页</Button>
            </div>}
          </>
        )}
      </DialogContent>
    </Dialog>
  )
}
