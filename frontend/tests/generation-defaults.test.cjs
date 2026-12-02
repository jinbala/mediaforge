const assert = process.getBuiltinModule('node:assert/strict')
const { readFileSync } = process.getBuiltinModule('node:fs')
const { registerHooks } = process.getBuiltinModule('node:module')
const { extname } = process.getBuiltinModule('node:path')
const { before, test } = process.getBuiltinModule('node:test')
const { pathToFileURL } = process.getBuiltinModule('node:url')

async function loadGenerationDefaults() {
  const { default: ts } = await import('typescript')
  const sourceRoot = new URL('../src/', pathToFileURL(__filename))
  const hooks = registerHooks({
    resolve(specifier, context, nextResolve) {
      if (specifier.startsWith('@/')) {
        return nextResolve(new URL(`${specifier.slice(2)}.ts`, sourceRoot).href, context)
      }
      if (context.parentURL?.startsWith(sourceRoot.href) && specifier.startsWith('./') && !extname(specifier)) {
        return nextResolve(`${specifier}.ts`, context)
      }
      return nextResolve(specifier, context)
    },
    load(url, context, nextLoad) {
      if (!url.startsWith(sourceRoot.href) || !url.endsWith('.ts')) return nextLoad(url, context)
      const { outputText } = ts.transpileModule(readFileSync(new URL(url), 'utf8'), {
        compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
      })
      return { format: 'module', source: outputText, shortCircuit: true }
    },
  })

  try {
    return await import('../src/lib/generation-defaults.ts')
  } finally {
    hooks.deregister()
  }
}

let defaults
let key
before(async () => {
  defaults = await loadGenerationDefaults()
  key = defaults.generationDefaultsStorage('tenant-a', 'user-a')
})

function memoryStorage() {
  const entries = new Map()
  return {
    getItem: (key) => entries.get(key) ?? null,
    setItem: (key, value) => entries.set(key, String(value)),
  }
}

const creative = {
  target_platforms: 'amazon',
  output_types: ['main_image', 'detail_page'],
  presentation_mode: 'model_wear',
  model_preference: 'female',
  model_body_type: 'plus_size',
  style_hint: '自然侧光',
  style_presets: ['居家生活场景、自然光、温暖舒适'],
  reference_mode: 'none',
}
const image = { imageModel: 'pro', aspectRatio: '3:4', imageSize: '4K' }

function skuWith(overrides) {
  return {
    ...creative,
    sku_id: 'sample-sku',
    product_name: 'Sample bag',
    product_image_url: 'https://example.test/product.png',
    category: '箱包',
    market: 'US',
    ref_sku_id: '',
    inherits_batch_rules: false,
    ...overrides,
  }
}

test('isolates defaults by both account and tenant in shared storage', () => {
  const storage = memoryStorage()
  const otherAccount = defaults.generationDefaultsStorage('tenant-a', 'user-b')
  const otherTenant = defaults.generationDefaultsStorage('tenant-b', 'user-a')
  const otherTenantCreative = { ...creative, target_platforms: 'taobao' }

  defaults.writeGenerationDefaults(storage, key, { creative })
  assert.deepEqual(defaults.readGenerationDefaults(storage, otherAccount), {})
  assert.deepEqual(defaults.readGenerationDefaults(storage, otherTenant), {})

  defaults.writeGenerationDefaults(storage, otherAccount, { image })
  defaults.writeGenerationDefaults(storage, otherTenant, { creative: otherTenantCreative })
  assert.deepEqual(defaults.readGenerationDefaults(storage, defaults.generationDefaultsStorage('tenant-a', 'user-a')), { creative })
  assert.deepEqual(defaults.readGenerationDefaults(storage, otherAccount), { image })
  assert.deepEqual(defaults.readGenerationDefaults(storage, otherTenant), { creative: otherTenantCreative })
})

test('saving either group preserves the other group when both are present', () => {
  const storage = memoryStorage()
  defaults.writeGenerationDefaults(storage, key, { image })
  defaults.writeGenerationDefaults(storage, key, { creative: defaults.captureCreativeDefaults(skuWith()) })
  assert.deepEqual(defaults.readGenerationDefaults(storage, key), { creative, image })

  const updatedImage = { imageModel: 'fast', aspectRatio: '16:9', imageSize: '1K' }
  const capturedImage = defaults.captureImageDefaults({ ...updatedImage, product_image_url: 'https://example.test/other.png' })
  assert.deepEqual(capturedImage, updatedImage)
  defaults.writeGenerationDefaults(storage, key, { image: capturedImage })
  assert.deepEqual(defaults.readGenerationDefaults(storage, key), { creative, image: updatedImage })

  const updatedCreative = { ...creative, style_hint: '纯色背景', reference_mode: 'auto' }
  defaults.writeGenerationDefaults(storage, key, { creative: defaults.captureCreativeDefaults(skuWith(updatedCreative)) })
  assert.deepEqual(JSON.parse(storage.getItem(key)), { creative: updatedCreative, image: updatedImage })
})

test('keeps legacy creative defaults compatible and captures body type independently of gender', () => {
  const storage = memoryStorage()
  const legacy = { ...creative }
  delete legacy.model_body_type
  storage.setItem(key, JSON.stringify({ creative: legacy }))
  assert.equal(defaults.readGenerationDefaults(storage, key).creative.model_body_type, 'auto')

  const current = defaults.captureCreativeDefaults(skuWith({ model_body_type: 'plus_size' }))
  assert.equal(current.model_preference, 'female')
  assert.equal(current.model_body_type, 'plus_size')
})

test('ignores malformed JSON and non-object records and can save over corruption', () => {
  const storage = memoryStorage()
  for (const raw of ['{"creative":', 'null', '[]', '"legacy"']) {
    storage.setItem(key, raw)
    assert.deepEqual(defaults.readGenerationDefaults(storage, key), {}, `stored payload: ${raw}`)
  }

  storage.setItem(key, '{"image":')
  defaults.writeGenerationDefaults(storage, key, { image })
  assert.deepEqual(defaults.readGenerationDefaults(storage, key), { image })
})

test('discards invalid groups without losing the valid group', () => {
  const storage = memoryStorage()
  const corruptCreative = {
    target_platforms: ['amazon'],
    output_types: 'main_image',
    presentation_mode: 'invalid-mode',
    model_preference: 7,
    style_hint: false,
    style_presets: { value: 'not-an-array' },
    reference_mode: 'invalid-reference',
  }
  const corruptImage = { imageModel: false, aspectRatio: '5:7', imageSize: '8K' }

  storage.setItem(key, JSON.stringify({ creative: corruptCreative, image }))
  assert.deepEqual(defaults.readGenerationDefaults(storage, key), { image })
  storage.setItem(key, JSON.stringify({ creative, image: corruptImage }))
  assert.deepEqual(defaults.readGenerationDefaults(storage, key), { creative })
})

test('does not restore bad individual fields from otherwise valid records', () => {
  const storage = memoryStorage()
  for (const [field, invalid] of Object.entries({ presentation_mode: 'invalid-mode', style_hint: 123, style_presets: 'not-an-array' })) {
    storage.setItem(key, JSON.stringify({ creative: { ...creative, [field]: invalid }, image }))
    const restored = defaults.readGenerationDefaults(storage, key)
    assert.deepEqual(restored.image, image)
    assert.notDeepEqual(restored.creative?.[field], invalid, field)
  }
  for (const [field, invalid] of Object.entries({ imageModel: false, aspectRatio: '5:7', imageSize: '8K' })) {
    storage.setItem(key, JSON.stringify({ creative, image: { ...image, [field]: invalid } }))
    const restored = defaults.readGenerationDefaults(storage, key)
    assert.deepEqual(restored.creative, creative)
    assert.notDeepEqual(restored.image?.[field], invalid, field)
  }
})

test('captures only output types compatible with the selected platforms', () => {
  const outputTypes = ['main_image', 'detail_page', 'pdd_white_background']
  assert.deepEqual(defaults.captureCreativeDefaults(skuWith({ output_types: outputTypes })), creative)

  const mixedPlatforms = { ...creative, target_platforms: 'amazon, pinduoduo', output_types: outputTypes }
  assert.deepEqual(defaults.captureCreativeDefaults(skuWith({ ...mixedPlatforms, target_platforms: 'amazon,pinduoduo' })), mixedPlatforms)
  assert.equal(defaults.captureCreativeDefaults(skuWith({ target_platforms: '' })), null)
})

test('downgrades a specified reference to auto and never stores product-specific inputs', () => {
  const storage = memoryStorage()
  const sku = skuWith({
    reference_mode: 'specified',
    reference_fallback: 'strict',
    ref_sku_id: 'reference-sku',
    ref_product_id: 'reference-product',
    ref_image_url: 'https://example.test/reference.png',
    source_product_id: 'source-product',
    research_brief_id: 'research-brief',
    color_variant: 'blue',
    must_preserve: 'sample logo',
    product_photos: { front: 'https://example.test/front.png' },
    slot_product_photos: { 'main_image:amazon': ['front'] },
    skipped_image_slots: ['detail_page:amazon:scene'],
    amazon_image_references: { main: { image_url: 'https://example.test/amazon.png', direction: 'front' } },
  })
  const expected = { ...creative, reference_mode: 'auto' }
  const captured = defaults.captureCreativeDefaults(sku)

  assert.deepEqual(captured, expected)
  defaults.writeGenerationDefaults(storage, key, { creative: captured })
  assert.deepEqual(JSON.parse(storage.getItem(key)), { creative: expected })
})

test('uses a saved image model only while its alias is selectable', () => {
  const models = [
    { alias: 'fast', model_id: 'provider/fast', label: 'Fast' },
    { alias: 'pro', model_id: 'provider/pro', label: 'Pro' },
  ]

  assert.equal(defaults.resolveDefaultImageModel('pro', models, 'fast'), 'pro')
  assert.equal(defaults.resolveDefaultImageModel('retired-model', models, 'fast'), 'fast')
  assert.equal(defaults.resolveDefaultImageModel(undefined, models, 'fast'), 'fast')
})
