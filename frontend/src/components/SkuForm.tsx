'use client'

import { useEffect, useRef, useState, type Dispatch, type SetStateAction } from 'react'
import Image from 'next/image'
import Link from 'next/link'
import { ImageOff, Loader2, Trash2, Upload } from 'lucide-react'

import { api } from '@/lib/api'
import { AMAZON_IMAGE_ROLES, AMAZON_REFERENCE_DIRECTION_LIMIT, amazonImageRoles, cleanAmazonImageReferences } from '@/lib/amazon-image-references'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select'
import { ReferenceProductPicker, type ReferenceProduct } from '@/components/ReferenceProductPicker'
import { SkuCatalogPhotos } from '@/components/SkuCatalogPhotos'
import {
  CATEGORY_OPTIONS,
  GENERATION_OUTPUT_LABELS,
  generationPlan,
  generationSlotKey,
  inferMarketFromPlatforms,
  manualProductImageFields,
  PHOTO_ROLES,
  PLATFORM_OPTIONS,
  platformRuleSummary,
  productPhotoRoles,
  sourceProductFields,
  STYLE_PRESETS,
} from '@/lib/sku-options'
import type { AmazonImageReferences, ModelBodyType, ModelPreference, OutputType, PresentationMode, ProductPhotoRole, ProductPhotoSelection, ReferenceMode } from '@/types/job'

export type Sku = {
  sku_id: string
  product_image_url: string
  product_name: string
  category: string
  target_platforms: string
  output_types: OutputType[]
  style_hint: string
  must_preserve?: string
  product_photos?: Partial<Record<ProductPhotoRole, string>>
  slot_product_photos?: Record<string, ProductPhotoSelection>
  skipped_image_slots?: string[]
  color_variant?: string
  style_presets?: string[]
  amazon_image_references?: AmazonImageReferences
  presentation_mode: PresentationMode
  model_preference: ModelPreference
  model_body_type: ModelBodyType
  market: string
  reference_mode: ReferenceMode
  reference_fallback?: 'auto' | 'strict'
  source_product_id?: string | null
  research_brief_id?: string | null
  ref_product_id?: string | null
  ref_image_url?: string | null
  ref_sku_id: string
  inherits_batch_rules: boolean
}

type SkuFormProps = {
  sku: Sku
  index: number
  canRemove: boolean
  onChange: Dispatch<SetStateAction<Sku>>
  onRemove: () => void
  onSaveCreativeDefaults?: () => void
  embedded?: boolean
  showGenerationSettings?: boolean
  singleScreen?: boolean
}

export function SkuForm({
  sku,
  index,
  canRemove,
  onChange,
  onRemove,
  onSaveCreativeDefaults,
  embedded = false,
  showGenerationSettings = true,
  singleScreen = false,
}: SkuFormProps) {
  const [uploading, setUploading] = useState(false)
  const [uploadError, setUploadError] = useState<string | null>(null)
  const uploadAttempt = useRef(0)
  const uploadInput = useRef<HTMLInputElement>(null)
  const photoAttempts = useRef<Partial<Record<ProductPhotoRole, symbol>>>({})
  const [photoStatus, setPhotoStatus] = useState<Partial<Record<ProductPhotoRole, string>>>({})
  const [sourceChanged, setSourceChanged] = useState(false)
  useEffect(() => () => {
    uploadAttempt.current++
    photoAttempts.current = {}
  }, [])
  const [failedReferences, setFailedReferences] = useState<string[]>([])
  const update = (updates: Partial<Sku>) => onChange((current) => ({ ...current, ...updates }))

  const selectedPlatforms = sku.target_platforms.split(',').map((value) => value.trim()).filter(Boolean)
  const detailPageSelected = sku.output_types.includes('detail_page')
  const pddSelected = selectedPlatforms.includes('pinduoduo')
  const pddWhiteSelected = sku.output_types.includes('pdd_white_background')
  const amazonReferences = cleanAmazonImageReferences(sku.amazon_image_references)
  const selectedReferenceRoles = amazonImageRoles.filter((role) => amazonReferences[role])
  const ownPhotoSlots = generationPlan(selectedPlatforms, sku.output_types).flatMap((row) => row.slots.map((slot) => ({
    key: generationSlotKey(row.platform, slot), label: `${row.label} · ${GENERATION_OUTPUT_LABELS[slot]}`,
  })))

  function setSlotPhotos(key: string, roles: ProductPhotoRole[]) {
    onChange((current) => {
      const assignments = { ...current.slot_product_photos }
      if (roles.length) assignments[key] = roles
      else delete assignments[key]
      return { ...current, slot_product_photos: assignments }
    })
  }

  async function uploadProductPhoto(role: ProductPhotoRole, file?: File) {
    if (!file) return
    const attempt = Symbol()
    photoAttempts.current[role] = attempt
    setPhotoStatus((current) => ({ ...current, [role]: '上传中…' }))
    try {
      const { url } = await api.upload(file)
      if (photoAttempts.current[role] !== attempt) return
      onChange((current) => ({ ...current, product_photos: { ...current.product_photos, [role]: url } }))
      setPhotoStatus((current) => ({ ...current, [role]: '已上传' }))
    } catch (error) {
      if (photoAttempts.current[role] === attempt) {
        setPhotoStatus((current) => ({ ...current, [role]: error instanceof Error ? error.message : '上传失败，请重试' }))
      }
    }
  }

  function assignProductPhoto(role: ProductPhotoRole, url?: string) {
    delete photoAttempts.current[role]
    setPhotoStatus((current) => ({ ...current, [role]: url ? '已从商品相册选用' : undefined }))
    onChange((current) => {
      const photos = { ...current.product_photos }
      if (url) photos[role] = url
      else delete photos[role]
      return { ...current, product_photos: photos }
    })
  }

  function selectSourceProduct(product: ReferenceProduct) {
    if (product.document_id && product.document_id === sku.source_product_id) return
    uploadAttempt.current++
    photoAttempts.current = {}
    setUploading(false)
    setUploadError(null)
    setPhotoStatus({})
    setSourceChanged(Boolean(sku.product_image_url || sku.color_variant || sku.must_preserve || Object.keys(sku.product_photos ?? {}).length))
    update({
      ...sourceProductFields(product),
      must_preserve: '',
      product_photos: {},
    })
  }

  const toggleDetailPage = () => {
    update({
      output_types: detailPageSelected
        ? sku.output_types.filter((value) => value !== 'detail_page')
        : [...sku.output_types, 'detail_page'],
    })
  }

  const togglePddWhiteBackground = () => {
    update({
      output_types: pddWhiteSelected
        ? sku.output_types.filter((value) => value !== 'pdd_white_background')
        : [...sku.output_types, 'pdd_white_background'],
    })
  }

  const togglePlatform = (platform: string) => {
    const next = selectedPlatforms.includes(platform)
      ? selectedPlatforms.filter((value) => value !== platform)
      : [...selectedPlatforms, platform]
    update({
      target_platforms: next.join(', '),
      market: inferMarketFromPlatforms(next),
      output_types: next.includes('pinduoduo')
        ? sku.output_types
        : sku.output_types.filter((value) => value !== 'pdd_white_background'),
    })
  }

  const toggleStylePreset = (value: string) => {
    onChange((current) => {
      const presets = current.style_presets ?? []
      return {
        ...current,
        style_presets: presets.includes(value) ? presets.filter((preset) => preset !== value) : [...presets, value],
      }
    })
  }

  const handleUpload = async (file: File | undefined) => {
    if (!file) return
    const attempt = ++uploadAttempt.current
    setUploading(true)
    setUploadError(null)
    try {
      const { url } = await api.upload(file)
      if (attempt === uploadAttempt.current) update({ product_image_url: url, source_product_id: null })
    } catch (error) {
      if (attempt === uploadAttempt.current) setUploadError(error instanceof Error ? error.message : '上传失败，请重新选择文件。')
    } finally {
      if (attempt === uploadAttempt.current) setUploading(false)
    }
  }

  function changeImageUrl(url: string) {
    uploadAttempt.current++
    setUploading(false)
    setUploadError(null)
    onChange((current) => ({ ...current, ...manualProductImageFields(current, url) }))
  }

  return (
    <div className={embedded ? (singleScreen ? 'space-y-2' : 'space-y-3') : 'rounded-lg border border-border p-4'}>
      {!embedded && (
        <div className="mb-4 flex items-center justify-between">
          <h3 className="text-sm font-semibold">SKU #{index + 1}</h3>
          {canRemove && (
            <Button type="button" variant="ghost" size="icon" onClick={onRemove}>
              <Trash2 className="h-4 w-4 text-destructive" />
              <span className="sr-only">删除此 SKU</span>
            </Button>
          )}
        </div>
      )}

      {/* 调研带入时会写入参考图字段，空映射也要显示，方便核对只带入文案的情况。 */}
      {showGenerationSettings && sku.amazon_image_references !== undefined && <section className="space-y-2 rounded-md border border-primary/25 bg-muted/10 p-3" aria-label="亚马逊逐图参考">
        <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
          <h3 className="text-sm font-medium">亚马逊参考图 · {selectedReferenceRoles.length} 张</h3>
          {selectedReferenceRoles.length === 0 && <Link href="/research" className="text-xs text-primary underline-offset-4 hover:underline">去亚马逊调研选图</Link>}
        </div>
        {selectedReferenceRoles.length === 0 ? <p className="text-xs text-muted-foreground">
          {sku.style_hint.trim() ? '当前仅有文字需求。' : '当前没有亚马逊参考图。'} 可在调研结果的「逐张借鉴商品图」为各图位选择图片。
        </p> : <div className="grid gap-2 sm:grid-cols-2">
          {selectedReferenceRoles.map((role) => {
            const reference = amazonReferences[role]!
            const { label, output } = AMAZON_IMAGE_ROLES[role]
            const applies = selectedPlatforms.includes('amazon') && sku.output_types.includes(output)
            return <div className="flex min-w-0 items-start gap-3 rounded-md border bg-background p-2" key={role}>
              <a href={reference.image_url} target="_blank" rel="noreferrer" aria-label={`查看${label}参考原图`} className="grid h-20 w-20 shrink-0 place-items-center overflow-hidden rounded border bg-white focus-visible:outline-2 focus-visible:outline-primary" title="在新标签页查看原图">
                {failedReferences.includes(reference.image_url)
                  ? <span className="grid justify-items-center gap-1 text-[10px] text-slate-600"><ImageOff size={16} aria-hidden="true" />预览失败</span>
                  : <Image src={reference.image_url} alt={`${label}参考`} width={80} height={80} className="h-full w-full object-contain" unoptimized referrerPolicy="no-referrer"
                    onError={() => setFailedReferences((current) => [...current, reference.image_url])} />}
              </a>
              <label className="min-w-0 flex-1 space-y-1 text-xs">
                <span className="font-medium">{label}借鉴要求</span>
                <Textarea value={reference.direction} maxLength={AMAZON_REFERENCE_DIRECTION_LIMIT} className="min-h-12 text-xs"
                  onChange={(event) => update({ amazon_image_references: { ...amazonReferences, [role]: { ...reference, direction: event.target.value } } })} />
                {!applies && <span className="block text-muted-foreground">当前输出未启用此参考图</span>}
              </label>
              <Button type="button" size="icon" variant="ghost" className="size-7 shrink-0" aria-label={`移除${label}参考`} onClick={() => {
                const remaining = { ...amazonReferences }
                delete remaining[role]
                update({ amazon_image_references: remaining })
              }}><Trash2 className="size-4" aria-hidden="true" /></Button>
            </div>
          })}
        </div>}
      </section>}

      <div className={singleScreen ? 'space-y-2' : 'space-y-3'}>
        <div className={embedded ? `grid ${singleScreen ? 'gap-2 lg:grid-cols-[112px_minmax(0,1fr)]' : 'gap-3 lg:grid-cols-[140px_minmax(0,1fr)]'}` : 'space-y-4'}>
          <div className="space-y-2">
          <Label>商品主体图</Label>
          <button
            type="button"
            onClick={() => uploadInput.current?.click()}
            aria-busy={uploading}
            className={`group flex w-full cursor-pointer items-center justify-center overflow-hidden rounded-lg border border-dashed bg-muted/20 transition-colors hover:border-primary/60 hover:bg-primary/[0.03] ${singleScreen ? 'min-h-20' : 'min-h-28'}`}
          >
            {sku.product_image_url ? (
              <div className={`flex w-full items-center gap-4 p-3 ${embedded ? 'flex-col text-center' : ''}`}>
                <img
                  src={sku.product_image_url}
                  alt={`${sku.sku_id || 'SKU'} 商品图`}
                  className={`${singleScreen ? 'h-14 w-14' : embedded ? 'h-20 w-20' : 'h-24 w-24'} rounded-md border bg-background object-cover`}
                />
                <div className="min-w-0 text-sm">
                  <p className="font-medium">点击替换商品图</p>
                  {!embedded && <p className="mt-1 text-xs leading-5 text-muted-foreground">系统会从图片提取颜色、版型和服装结构。</p>}
                </div>
              </div>
            ) : (
              <div className={singleScreen ? 'py-3 text-center' : 'py-6 text-center'}>
                {uploading ? <Loader2 className="mx-auto h-5 w-5 animate-spin" /> : <Upload className="mx-auto h-5 w-5 text-muted-foreground" />}
                <p className="mt-2 text-sm font-medium">上传商品图</p>
                <p className="mt-1 text-xs text-muted-foreground">PNG、JPG 或 WebP</p>
              </div>
            )}
          </button>
          <input
            ref={uploadInput}
            type="file"
            accept="image/*"
            className="hidden"
            onChange={(event) => {
              const file = event.currentTarget.files?.[0]
              event.currentTarget.value = ''
              void handleUpload(file)
            }}
          />
          {uploadError && <p role="alert" className="text-xs text-destructive">{uploadError} 可点击上方重新上传。</p>}
          <div className="pt-1">
            <ReferenceProductPicker
              compact
              purpose="source"
              value={sku.sku_id}
              documentId={sku.source_product_id ?? undefined}
              onSelect={selectSourceProduct}
            />
          </div>
          </div>
          <div className={`grid content-start ${singleScreen ? 'gap-2 sm:grid-cols-3' : 'gap-3 sm:grid-cols-2'}`}>
            <div className={`space-y-1.5 ${singleScreen ? 'sm:col-span-2' : 'sm:col-span-2'}`}>
              <Label htmlFor={`product-name-${index}`}>商品名称</Label>
              <Input id={`product-name-${index}`} value={sku.product_name} onChange={(event) => update({ product_name: event.target.value })} placeholder="例如：针织开衫半身裙两件套" />
            </div>
            <div className="space-y-1.5">
              <Label>商品类目</Label>
              <Select value={sku.category} onValueChange={(value) => update({ category: value })}>
                <SelectTrigger><SelectValue placeholder="请选择类目" /></SelectTrigger>
                <SelectContent>{CATEGORY_OPTIONS.map((option) => <SelectItem key={option.value} value={option.value}>{option.label}</SelectItem>)}</SelectContent>
              </Select>
            </div>
            <div className="space-y-1.5">
              <Label htmlFor={`sku-id-${index}`}>SKU 编码</Label>
              <Input id={`sku-id-${index}`} value={sku.sku_id} onChange={(event) => update({ sku_id: event.target.value })} placeholder="SKU-12345" />
            </div>
            <div className={`space-y-1.5 ${singleScreen ? 'sm:col-span-2' : ''}`}>
              <Label htmlFor={`image-url-${index}`}>图片 URL（可直接粘贴）</Label>
              <Input id={`image-url-${index}`} value={sku.product_image_url} onChange={(event) => changeImageUrl(event.target.value)} placeholder="https://..." />
            </div>
          </div>
        </div>

        {sourceChanged && <p role="status" className="text-xs text-muted-foreground">已更换商品，请核对颜色、必保细节和各图位所需的照片。</p>}
        {showGenerationSettings && (
          <details className="rounded-md border p-3 text-sm">
            <summary className="cursor-pointer font-medium">自有商品补充照片</summary>
            <label className="my-2 grid gap-1">当前 SKU 颜色 <Input maxLength={100} value={sku.color_variant ?? ''} onChange={(event) => update({ color_variant: event.target.value })} /></label>
            <div className="grid gap-2 sm:grid-cols-3">
              {(Object.keys(PHOTO_ROLES) as ProductPhotoRole[]).map((role) => <div key={role} className="min-w-0 space-y-1">
                <label className="block">{PHOTO_ROLES[role]}照片 <input className="block max-w-full text-xs" type="file" accept="image/*" onChange={(event) => {
                  void uploadProductPhoto(role, event.currentTarget.files?.[0])
                  event.currentTarget.value = ''
                }} /></label>
                {sku.product_photos?.[role] && <div className="flex flex-wrap items-center gap-x-2">
                  <a className="underline" href={sku.product_photos[role]} target="_blank" rel="noreferrer">查看{PHOTO_ROLES[role]}图</a>
                  <Button type="button" variant="ghost" size="sm" className="h-7" onClick={() => assignProductPhoto(role)}>移除{PHOTO_ROLES[role]}图</Button>
                </div>}
                <p role="status" className="break-words text-xs">{photoStatus[role]}</p>
              </div>)}
            </div>
            {sku.source_product_id && <SkuCatalogPhotos key={sku.source_product_id} documentId={sku.source_product_id} assignedPhotos={sku.product_photos} onAssign={assignProductPhoto} />}
            <p className="mt-3 text-xs text-muted-foreground">每个图位可按顺序使用多张照片。第一张决定商品视角，其他照片帮助核对细节。未选择时使用封面。</p>
            <div className="mt-3 grid gap-2 sm:grid-cols-2">
              {ownPhotoSlots.map(({ key, label }) => {
                const roles = productPhotoRoles(sku.slot_product_photos?.[key])
                const skipped = sku.skipped_image_slots?.includes(key) ?? false
                const missing = roles.filter((role) => !sku.product_photos?.[role])
                return <fieldset key={key} className="min-w-0 space-y-1 rounded-md border px-2 pb-2">
                  <legend className="px-1">{label}</legend>
                  <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={skipped} onChange={(event) => {
                    const checked = event.currentTarget.checked
                    onChange((current) => ({ ...current, skipped_image_slots: checked
                      ? [...(current.skipped_image_slots ?? []), key]
                      : (current.skipped_image_slots ?? []).filter((slot) => slot !== key),
                    }))
                  }} />跳过此图位</label>
                  {!skipped && <>
                    <div className="flex flex-wrap gap-1">
                      {(Object.keys(PHOTO_ROLES) as ProductPhotoRole[]).map((role) => <Button type="button" key={role} size="sm" className="h-7" variant={roles.includes(role) ? 'secondary' : 'outline'} aria-pressed={roles.includes(role)} onClick={() => setSlotPhotos(key, roles.includes(role) ? roles.filter((item) => item !== role) : [...roles, role])}>{PHOTO_ROLES[role]}</Button>)}
                    </div>
                    {roles.length ? <ol className="list-inside list-decimal space-y-1 text-xs">
                      {roles.map((role, position) => <li key={role}>{PHOTO_ROLES[role]}{position === 0 ? '（主视角）' : ''}
                        {position > 0 && <Button type="button" size="sm" variant="ghost" className="ml-1 h-7" aria-label={`上移${PHOTO_ROLES[role]}照片`} onClick={() => {
                          const reordered = [...roles]
                          reordered.splice(position - 1, 2, role, roles[position - 1])
                          setSlotPhotos(key, reordered)
                        }}>上移</Button>}
                      </li>)}
                    </ol> : <p className="text-xs text-muted-foreground">使用封面</p>}
                    {!!missing.length && <p role="alert" className="text-xs text-destructive">请补{missing.map((role) => PHOTO_ROLES[role]).join('、')}图，或跳过此图位。</p>}
                  </>}
                </fieldset>
              })}
            </div>
          </details>
        )}

        {showGenerationSettings && (
          <div className={`grid border-t xl:grid-cols-12 ${singleScreen ? 'gap-2 pt-2' : 'gap-3 pt-3'}`}>
            <div className="space-y-2 xl:col-span-3">
              <Label>输出类型</Label>
              <div className="flex flex-wrap gap-1.5">
                <Button type="button" size="sm" className="pointer-events-none h-8">主图 1 张</Button>
                <Button type="button" size="sm" className="h-8" variant={detailPageSelected ? 'default' : 'outline'} onClick={toggleDetailPage}>
                  详情图组 3 张
                </Button>
                {pddSelected && (
                  <Button type="button" size="sm" className="h-8" variant={pddWhiteSelected ? 'default' : 'outline'} onClick={togglePddWhiteBackground}>
                    拼多多白底图 1 张
                  </Button>
                )}
              </div>
              <p className="text-[11px] text-muted-foreground">
                单平台基础 {detailPageSelected ? 4 : 1} 张{pddWhiteSelected ? '，另加拼多多白底图 1 张' : ''}
              </p>
            </div>

            <div className="space-y-2 xl:col-span-9">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Label>目标电商平台</Label>
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-[11px] text-muted-foreground">目标市场按平台自动匹配</span>
                  {onSaveCreativeDefaults && <Button type="button" variant="outline" size="sm" className="h-6 px-2 text-xs" aria-label="将创作选项设为默认" title="保存平台、输出类型、展示方式、模特偏好、场景风格和参考方式" onClick={onSaveCreativeDefaults}>设为默认</Button>}
                </div>
              </div>
              <div className="flex flex-wrap gap-1.5">
                {PLATFORM_OPTIONS.map((platform) => (
                  <Button
                    key={platform.value}
                    type="button"
                    size="sm"
                    className="h-8 px-3"
                    variant={selectedPlatforms.includes(platform.value) ? 'default' : 'outline'}
                    onClick={() => togglePlatform(platform.value)}
                    title={platform.hint}
                  >
                    {platform.label}
                  </Button>
                ))}
              </div>
              <p className="truncate text-[11px] text-muted-foreground">{platformRuleSummary(selectedPlatforms)}</p>
            </div>

            <div className="grid gap-3 sm:grid-cols-2 xl:col-span-4">
              <div className="space-y-2">
                <Label>展示方式</Label>
                <Select value={sku.presentation_mode} onValueChange={(value) => update({ presentation_mode: value as PresentationMode })}>
                  <SelectTrigger><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="auto">自动推荐</SelectItem>
                    <SelectItem value="model_wear">模特上身</SelectItem>
                    <SelectItem value="product_only">商品静物</SelectItem>
                  </SelectContent>
                </Select>
              </div>
              {sku.presentation_mode !== 'product_only' && (
                <div className="grid gap-2 sm:grid-cols-2">
                  <div className="space-y-2">
                    <Label>模特偏好</Label>
                    <Select value={sku.model_preference} onValueChange={(value) => update({ model_preference: value as ModelPreference })}>
                      <SelectTrigger><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="auto">自动匹配</SelectItem>
                        <SelectItem value="female">女模特</SelectItem>
                        <SelectItem value="male">男模特</SelectItem>
                        <SelectItem value="no_face">不露脸</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                  <div className="space-y-2">
                    <Label>模特体型</Label>
                    <Select value={sku.model_body_type ?? 'auto'} onValueChange={(value) => update({ model_body_type: value as ModelBodyType })}>
                      <SelectTrigger><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="auto">自动</SelectItem>
                        <SelectItem value="standard">标准</SelectItem>
                        <SelectItem value="plus_size">大码</SelectItem>
                      </SelectContent>
                    </Select>
                  </div>
                </div>
              )}
            </div>

            <div className="space-y-2 xl:col-span-8">
              <Label>场景与风格</Label>
              <div className="flex flex-wrap gap-1.5">
                {STYLE_PRESETS.map((preset) => {
                  const selected = sku.style_presets?.includes(preset.value) ?? false
                  return <Button key={preset.value} type="button" variant={selected ? 'default' : 'outline'} size="sm" className="h-8" onClick={() => toggleStylePreset(preset.value)}>{preset.label}</Button>
                })}
              </div>
              <Textarea value={sku.style_hint} onChange={(event) => update({ style_hint: event.target.value })} placeholder="可继续补充具体场景、光线或构图要求" className={`${singleScreen ? 'min-h-10 h-10' : 'min-h-16'} resize-none`} />
              <Label htmlFor={`must-preserve-${index}`}>商品必保细节</Label>
              <Textarea id={`must-preserve-${index}`} value={sku.must_preserve ?? ''} maxLength={1000} onChange={(event) => update({ must_preserve: event.target.value })} placeholder="填写必须保留的颜色、纽扣、刺绣、小字或版型，逐图审查时会显示" className="min-h-10" />
            </div>

            <div className={`grid items-start rounded-md border bg-muted/10 md:grid-cols-[minmax(180px,1fr)_260px] xl:col-span-12 ${singleScreen ? 'gap-2 p-2' : 'gap-3 p-3'}`}>
              <div>
                <Label>爆款风格参考</Label>
                <p className="mt-1 text-xs text-muted-foreground">只参考构图、灯光、场景和色彩。</p>
              </div>
              <Select value={sku.reference_mode} onValueChange={(value) => update(value === 'specified'
                ? { reference_mode: value }
                : { reference_mode: value as ReferenceMode, ref_sku_id: '', ref_product_id: null, ref_image_url: null })}>
                <SelectTrigger><SelectValue /></SelectTrigger>
                <SelectContent>
                  <SelectItem value="auto">自动匹配相似爆款</SelectItem>
                  <SelectItem value="specified">指定爆款商品</SelectItem>
                  <SelectItem value="none">不使用爆款库参考</SelectItem>
                </SelectContent>
              </Select>
              {sku.reference_mode === 'specified' && <div className="space-y-2 md:col-span-2">
                <ReferenceProductPicker compact={singleScreen} value={sku.ref_sku_id} documentId={sku.ref_product_id ?? undefined}
                  imageUrl={sku.ref_image_url} onSelect={(product, imageUrl) => update({
                    ref_sku_id: product.sku_code, ref_product_id: product.document_id, ref_image_url: imageUrl,
                  })} />
                <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={sku.reference_fallback === 'strict'} onChange={(event) => update({ reference_fallback: event.target.checked ? 'strict' : 'auto' })} />指定参考失效时暂停该商品，等待我重新选择</label>
              </div>}
            </div>
          </div>
        )}
      </div>
    </div>
  )
}
