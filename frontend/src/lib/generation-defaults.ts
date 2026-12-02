import type { Sku } from '@/components/SkuForm'
import { PLATFORM_OPTIONS, STYLE_PRESETS } from '@/lib/sku-options'
import type { AspectRatio, ImageSize, ModelBodyType } from '@/types/job'

export type CreativeDefaults = Pick<Sku,
  'target_platforms' | 'output_types' | 'presentation_mode' | 'model_preference' | 'model_body_type' | 'style_hint'
> & {
  style_presets: string[]
  reference_mode: 'auto' | 'none'
}

export type ImageDefaults = {
  imageModel: string
  aspectRatio: AspectRatio
  imageSize: ImageSize
}

export type GenerationDefaults = { creative?: CreativeDefaults; image?: ImageDefaults }

const platformValues = new Set(PLATFORM_OPTIONS.map(({ value }) => value))
const stylePresetValues = new Set(STYLE_PRESETS.map(({ value }) => value))
const aspectRatios = ['auto', '1:1', '3:4', '4:5', '9:16', '16:9', '4:1', '1:4'] as const satisfies readonly AspectRatio[]
const imageSizes = ['1K', '2K', '4K'] as const satisfies readonly ImageSize[]

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value)
}

function isOption<T extends string>(value: unknown, options: readonly T[]): value is T {
  return options.some((option) => option === value)
}

function parseCreativeDefaults(value: unknown): CreativeDefaults | null {
  if (!isRecord(value)) return null
  const { target_platforms, output_types, presentation_mode, model_preference, model_body_type, style_hint, style_presets, reference_mode } = value
  if (
    typeof target_platforms !== 'string' || !Array.isArray(output_types) ||
    !isOption(presentation_mode, ['auto', 'model_wear', 'product_only']) ||
    !isOption(model_preference, ['auto', 'female', 'male', 'no_face']) ||
    (model_body_type !== undefined && !isOption(model_body_type, ['auto', 'standard', 'plus_size'])) ||
    typeof style_hint !== 'string' || !Array.isArray(style_presets) ||
    (reference_mode !== 'auto' && reference_mode !== 'none')
  ) return null

  const platforms = new Set(target_platforms.split(',')
    .map((platform) => platform.trim().toLowerCase())
    .filter((platform) => platformValues.has(platform)))
  if (!platforms.size) return null

  const outputs: Sku['output_types'] = ['main_image']
  if (output_types.includes('detail_page')) outputs.push('detail_page')
  if (platforms.has('pinduoduo') && output_types.includes('pdd_white_background')) outputs.push('pdd_white_background')

  const presets = new Set<string>()
  for (const preset of style_presets) {
    if (typeof preset === 'string' && stylePresetValues.has(preset)) presets.add(preset)
  }

  return {
    target_platforms: [...platforms].join(', '),
    output_types: outputs,
    presentation_mode,
    model_preference,
    model_body_type: (model_body_type as ModelBodyType | undefined) ?? 'auto',
    style_hint,
    style_presets: [...presets],
    reference_mode,
  }
}

function parseImageDefaults(value: unknown): ImageDefaults | null {
  if (!isRecord(value)) return null
  const { imageModel, aspectRatio, imageSize } = value
  if (
    typeof imageModel !== 'string' || !imageModel.trim() ||
    !isOption(aspectRatio, aspectRatios) || !isOption(imageSize, imageSizes)
  ) return null
  return { imageModel, aspectRatio, imageSize }
}

function parseGenerationDefaults(value: unknown): GenerationDefaults {
  if (!isRecord(value)) return {}
  const defaults: GenerationDefaults = {}
  const creative = parseCreativeDefaults(value.creative)
  const image = parseImageDefaults(value.image)
  if (creative) defaults.creative = creative
  if (image) defaults.image = image
  return defaults
}

export function generationDefaultsStorage(tenantId: string, userId: string): string {
  return `mediaforge:generation-defaults:v1:${encodeURIComponent(tenantId)}:${encodeURIComponent(userId)}`
}

export function readGenerationDefaults(storage: Pick<Storage, 'getItem'>, key: string): GenerationDefaults {
  const raw = storage.getItem(key)
  if (raw === null) return {}
  let value: unknown
  try {
    value = JSON.parse(raw)
  } catch {
    return {}
  }
  return parseGenerationDefaults(value)
}

export function writeGenerationDefaults(
  storage: Pick<Storage, 'getItem' | 'setItem'>,
  key: string,
  patch: GenerationDefaults,
): GenerationDefaults {
  const defaults = { ...readGenerationDefaults(storage, key), ...parseGenerationDefaults(patch) }
  storage.setItem(key, JSON.stringify(defaults))
  return defaults
}

export function captureCreativeDefaults(sku: Sku): CreativeDefaults | null {
  return parseCreativeDefaults({
    target_platforms: sku.target_platforms,
    output_types: sku.output_types,
    presentation_mode: sku.presentation_mode,
    model_preference: sku.model_preference,
    model_body_type: sku.model_body_type ?? 'auto',
    style_hint: sku.style_hint,
    style_presets: sku.style_presets ?? [],
    reference_mode: sku.reference_mode === 'specified' ? 'auto' : sku.reference_mode,
  })
}

export function captureImageDefaults(settings: { imageModel: string; aspectRatio: AspectRatio; imageSize: ImageSize }): ImageDefaults {
  const { imageModel, aspectRatio, imageSize } = settings
  return { imageModel, aspectRatio, imageSize }
}

export function resolveDefaultImageModel(savedModel: string | undefined, models: readonly { alias: string }[], fallback: string): string {
  return savedModel && models.some(({ alias }) => alias === savedModel) ? savedModel : fallback
}
