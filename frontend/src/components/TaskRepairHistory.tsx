'use client'

import { Button } from '@/components/ui/button'
import type { getSlotRepairHistory, ImageAttemptPrompt } from '@/lib/task-repair-history'

type InstructionEditor = {
  value: string
  onChange: (value: string) => void
  disabled?: boolean
}

function RecordedTime({ value }: { value?: string }) {
  if (!value) return null
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return null
  return <time dateTime={value} className="text-xs text-muted-foreground">{date.toLocaleString()}</time>
}

function PromptSnapshot({ attempt }: { attempt: ImageAttemptPrompt }) {
  const status = {
    called: '实际生成尝试',
    'not-called': '未调用生成',
    unknown: '未记录是否调用生成',
  }[attempt.execution]
  return (
    <div className="space-y-1">
      <div className="flex flex-wrap gap-x-2 text-xs text-muted-foreground">
        <span>{status}</span><RecordedTime value={attempt.startedAt} />
      </div>
      <p tabIndex={0} className="max-h-32 overflow-y-auto whitespace-pre-wrap break-words rounded bg-muted/50 p-2 text-xs">{attempt.prompt}</p>
    </div>
  )
}

export function TaskRepairHistory({ history, editor }: {
  history: ReturnType<typeof getSlotRepairHistory>
  editor?: InstructionEditor
}) {
  const { latestRequest, earlierRequests, preferredPrompt, otherPrompts } = history
  const previous = latestRequest?.instruction

  const applyPrevious = () => {
    if (!editor || editor.disabled || !previous?.trim() || previous === editor.value) return
    if (editor.value !== '' && !window.confirm('用上一轮补生成要求替换当前输入？取消将保留当前输入。')) return
    editor.onChange(previous)
  }

  return (
    <div className="min-w-0 space-y-3 rounded-md border p-3 text-sm">
      <div className="space-y-1">
        <p className="font-medium">上一轮补生成要求</p>
        <RecordedTime value={latestRequest?.requested_at} />
        {previous?.trim() ? <p className="whitespace-pre-wrap break-words">{previous}</p> : (
          <p className="text-muted-foreground">{latestRequest ? '上一轮未填写补生成要求。' : '此图位暂无补生成要求记录。'}</p>
        )}
        {editor && previous?.trim() && (
          <Button type="button" size="sm" variant="outline" disabled={editor.disabled || editor.value === previous} onClick={applyPrevious}>
            带入上一轮要求
          </Button>
        )}
        {earlierRequests.length > 0 && (
          <details>
            <summary className="cursor-pointer text-muted-foreground">较早补生成要求（{earlierRequests.length}）</summary>
            <ul className="mt-1 space-y-2 border-l pl-3">
              {earlierRequests.map(request => (
                <li key={request.id}>
                  <RecordedTime value={request.requested_at} />
                  <p className="whitespace-pre-wrap break-words">{request.instruction.trim() ? request.instruction : '未填写补生成要求。'}</p>
                </li>
              ))}
            </ul>
          </details>
        )}
      </div>
      <div className="space-y-1 border-t pt-2">
        <p className="font-medium">原系统提示词（生成尝试快照）</p>
        <p className="text-xs text-muted-foreground">按图位记录，不与上方补生成要求逐轮对应。</p>
        {preferredPrompt ? <PromptSnapshot attempt={preferredPrompt} /> : <p className="text-muted-foreground">此图位暂无系统提示词记录。</p>}
        {otherPrompts.length > 0 && (
          <details>
            <summary className="cursor-pointer text-muted-foreground">其他生成尝试提示词（{otherPrompts.length}）</summary>
            <ul className="mt-2 space-y-2">
              {otherPrompts.map((attempt, index) => <li key={index}><PromptSnapshot attempt={attempt} /></li>)}
            </ul>
          </details>
        )}
      </div>
    </div>
  )
}
