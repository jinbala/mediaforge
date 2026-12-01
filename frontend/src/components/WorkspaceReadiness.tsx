'use client'

import { useState } from 'react'
import { api } from '@/lib/api'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'

type Readiness = {
  version: string
  system_model: string
  checks: Record<string, { status: string; waiting?: Record<string, number>; current?: string[]; expected?: string[]; count?: number }>
}
const CHECKS = { migration: '数据库迁移', queue: '图片队列', storage: '对象存储', index: '参考检索' } as const
const STATUS: Record<string, string> = {
  ok: '就绪', unavailable: '不可用', outdated: '需要迁移', unconfigured: '未配置', unsupported: '当前队列无法统计',
}

export function WorkspaceReadiness() {
  const [report, setReport] = useState<Readiness>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function check() {
    setBusy(true)
    setError('')
    setReport(undefined)
    try {
      setReport(await api.get<Readiness>('/v1/operations/readiness'))
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : '诊断不可用')
    } finally {
      setBusy(false)
    }
  }

  return <Card>
    <CardHeader className="flex flex-row flex-wrap items-center justify-between gap-3 space-y-0">
      <CardTitle className="text-lg">运行诊断</CardTitle>
      <Button type="button" variant="outline" size="sm" onClick={check} disabled={busy}>{busy ? '检查中' : '检查服务状态'}</Button>
    </CardHeader>
    <CardContent className="space-y-2 text-sm" aria-live="polite">
      {error && <p role="alert" className="text-destructive">{error}</p>}
      {report && <>
        <p>应用版本 {report.version} · 系统模型{report.system_model === 'configured' ? '已配置' : '未配置'}</p>
        <dl className="divide-y">{Object.entries(CHECKS).map(([key, label]) => {
          const entry = report.checks[key]
          if (!entry) return null
          return <div key={key} className="flex flex-wrap items-baseline justify-between gap-x-3 py-2">
            <dt>{label}</dt><dd className="break-all text-muted-foreground">
              {STATUS[entry.status] ?? '状态未知'}
              {entry.waiting && ` · 积压高 ${entry.waiting.high} / 普通 ${entry.waiting.normal} / 低 ${entry.waiting.low}`}
              {entry.current && ` · ${entry.current.join(', ') || '无'}`}
              {entry.status === 'outdated' && ` → ${entry.expected?.join(', ')}`}
              {entry.count != null && ` · ${entry.count} 条`}
              {key === 'index' && entry.status !== 'ok' && ' · 参考图语义检索受影响'}
              {key === 'storage' && entry.status !== 'ok' && ' · 上传、预览和图片交付受影响'}
            </dd>
          </div>
        })}</dl>
      </>}
    </CardContent>
  </Card>
}
