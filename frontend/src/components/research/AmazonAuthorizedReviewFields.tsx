'use client'

import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Textarea } from '@/components/ui/textarea'
import type { AuthorizedProductReview } from '@/lib/amazon-product'

export function AmazonAuthorizedReviewFields({ value, onChange, disabled }: {
  value: AuthorizedProductReview[]
  onChange: (rows: AuthorizedProductReview[]) => void
  disabled: boolean
}) {
  return <div className="mt-3 space-y-3">
    {value.map((row, index) => {
      function update(fields: Partial<AuthorizedProductReview>) {
        onChange(value.map((entry, position) => position === index ? { ...entry, ...fields } : entry))
      }
      return <fieldset key={index} className="space-y-2 rounded-md border p-3" disabled={disabled}>
        <legend className="px-1">授权评论 {index + 1}</legend>
        <label className="block space-y-1">评论原文
          <Textarea required maxLength={1000} value={row.text} onChange={(e) => update({ text: e.target.value })} />
        </label>
        <label className="block space-y-1">来源说明
          <Input required maxLength={300} value={row.source_detail} placeholder="例如已获授权的评论导出及批次" onChange={(e) => update({ source_detail: e.target.value })} />
        </label>
        <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-5">
          <label className="space-y-1">星级
            <Input type="number" min={1} max={5} placeholder="未知" value={row.stars ?? ''} onChange={(e) => update({ stars: e.target.value ? e.target.valueAsNumber : null })} />
          </label>
          <label className="space-y-1">评论日期
            <Input type="date" value={row.date ?? ''} onChange={(e) => update({ date: e.target.value || null })} />
          </label>
          <label className="space-y-1">变体
            <Input maxLength={160} placeholder="未知" value={row.variant ?? ''} onChange={(e) => update({ variant: e.target.value || null })} />
          </label>
          <label className="space-y-1">购买验证
            <select className="h-10 w-full rounded-md border bg-background px-3" value={row.verified == null ? '' : String(row.verified)}
              onChange={(e) => update({ verified: e.target.value ? e.target.value === 'true' : null })}>
              <option value="">未知</option><option value="true">已标记验证</option><option value="false">未标记验证</option>
            </select>
          </label>
          <label className="space-y-1">有帮助票数
            <Input type="number" min={0} max={100_000_000} placeholder="未知" value={row.helpful ?? ''} onChange={(e) => update({ helpful: e.target.value ? e.target.valueAsNumber : null })} />
          </label>
        </div>
        <Button type="button" size="sm" variant="ghost" onClick={() => onChange(value.filter((_, position) => position !== index))}>移除此条</Button>
      </fieldset>
    })}
    <Button type="button" size="sm" variant="outline" disabled={disabled || value.length >= 20} onClick={() => onChange([
      ...value, { text: '', source_detail: '', stars: null, date: null, variant: null, verified: null, helpful: null },
    ])}>添加授权评论</Button>
  </div>
}
