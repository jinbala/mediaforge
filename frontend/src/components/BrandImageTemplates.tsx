'use client'

import { useState } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import type { Sku } from '@/components/SkuForm'
import type { AspectRatio, ImageSize } from '@/types/job'

export type BrandImageSettings = Pick<Sku, 'target_platforms' | 'output_types' | 'style_hint' | 'style_presets' | 'presentation_mode'> & {
  model: string
  aspectRatio: AspectRatio
  size: ImageSize
}

type Template = { name: string; settings: BrandImageSettings }

export function BrandImageTemplates({ scope, settings, onApply }: {
  scope: string
  settings: BrandImageSettings
  onApply: (configuration: BrandImageSettings) => string | undefined
}) {
  const key = `mediaforge:brand-image-templates:v1:${scope}`
  const [templates, setTemplates] = useState<Template[]>([])
  const [name, setName] = useState('')
  const [selected, setSelected] = useState('')
  const [message, setMessage] = useState('')

  const read = (): Template[] => {
    const items: unknown = JSON.parse(localStorage.getItem(key) ?? '[]')
    if (!Array.isArray(items)) return []
    return items.filter((item): item is Template => typeof item?.name === 'string' && typeof item?.settings?.model === 'string' && Array.isArray(item?.settings?.output_types))
  }

  const refresh = () => {
    try {
      setTemplates(read())
    } catch {
      setMessage('无法读取此浏览器中的品牌模板。')
    }
  }

  const persist = (update: (items: Template[]) => Template[], success: string) => {
    setMessage('')
    try {
      const updated = update(read())
      localStorage.setItem(key, JSON.stringify(updated))
      setTemplates(updated)
      setMessage(success)
      return true
    } catch (caught) {
      setMessage(caught instanceof RangeError ? caught.message : '模板未保存，请检查浏览器存储空间。')
      return false
    }
  }

  const save = () => {
    const label = name.trim()
    if (!settings.target_platforms || !settings.output_types.length) {
      setMessage('请选择平台和图型后再保存。')
      return
    }
    if (persist((items) => {
      if (items.some((item) => item.name === label)) throw new RangeError('已有同名模板，请改用其他名称。')
      return [...items, { name: label, settings }]
    }, '当前配置已保存为品牌模板。')) {
      setName('')
      setSelected(label)
    }
  }

  return <details className="mt-2 rounded-md border p-3 text-sm" onToggle={(event) => { if (event.currentTarget.open) refresh() }}>
    <summary className="cursor-pointer font-medium">品牌模板</summary>
    <p className="mt-2 text-xs text-muted-foreground">模板保存在当前账号和浏览器中，可复用模型、平台、图型、尺寸与风格设置。商品照片和参考款由每次创作单独选择。</p>
    <div className="mt-2 flex flex-wrap items-end gap-2">
      <label className="grid gap-1">模板名称<Input maxLength={60} value={name} onChange={(event) => setName(event.target.value)} /></label>
      <Button type="button" variant="outline" size="sm" disabled={!name.trim() || !settings.model} onClick={save}>保存当前配置</Button>
    </div>
    {!!templates.length && <div className="mt-2 flex flex-wrap items-end gap-2">
      <label className="grid min-w-0 gap-1">已保存模板<select className="max-w-full rounded-md border bg-background p-2" value={selected} onChange={(event) => setSelected(event.target.value)}><option value="">选择模板</option>{templates.map((template) => <option key={template.name}>{template.name}</option>)}</select></label>
      <Button type="button" size="sm" disabled={!selected} onClick={() => {
        const template = templates.find((item) => item.name === selected)
        if (template) setMessage(onApply(template.settings) ?? `已应用「${selected}」，请核对图位后提交。`)
      }}>应用模板</Button>
      <Button type="button" size="sm" variant="ghost" disabled={!selected} onClick={() => {
        if (persist((items) => items.filter((item) => item.name !== selected), '模板已移除。')) setSelected('')
      }}>移除模板</Button>
    </div>}
    {message && <p className="mt-2 break-words" role="status">{message}</p>}
  </details>
}
