const assert = process.getBuiltinModule('node:assert/strict')
const { readFileSync } = process.getBuiltinModule('node:fs')
const { join } = process.getBuiltinModule('node:path')
const { before, test } = process.getBuiltinModule('node:test')

const first = '11111111-1111-4111-8111-111111111111'
const second = '22222222-2222-4222-8222-222222222222'
const third = '33333333-3333-4333-8333-333333333333'
const job = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
const folder = { id: 'bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb', name: '选品', created_at: '2026-12-05T00:00:00Z' }
const image = {
  id: first, kind: 'generated', job_id: job, sku_id: '123', output_type: 'main_image', platform: null,
  file_url: '/api/v1/files/example.png', created_at: null, review_status: null, is_final: false, color_name: null,
}

let client
let recolorApi
let handlers
class ApiError extends Error {
  constructor(status, message, code = null) {
    super(message)
    this.status = status
    this.code = code
  }
}

before(async () => {
  const { default: ts } = await import('typescript')
  handlers = {}
  const modules = new Map([['api', { api: handlers, ApiError }]])
  function load(name) {
    if (modules.has(name)) return modules.get(name)
    const source = readFileSync(join(__dirname, `../src/lib/${name}.ts`), 'utf8')
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    })
    const exports = {}
    new Function('exports', 'require', outputText)(exports, (path) => load(path.replace('@/lib/', '')))
    modules.set(name, exports)
    return exports
  }
  client = load('gallery-api')
  recolorApi = load('recolor-api').recolorApi
})

test('gallery preserves folder/search/type filters and accepts optional eligibility', async () => {
  const { signal } = new AbortController()
  handlers.get = async (path, options) => {
    assert.deepEqual(options, { signal, cache: 'no-store' })
    const url = new URL(path, 'https://gallery.example')
    assert.equal(url.pathname, '/v1/gallery')
    assert.deepEqual(Object.fromEntries(url.searchParams), { offset: '24', limit: '24', q: 'SKU 123', kind: 'all', folder: folder.id })
    return { items: [{ ...image, folder_id: folder.id, template_eligible: false }, { ...image, id: second }], has_more: true }
  }
  const page = await client.galleryApi.list(24, 24, 'SKU 123', 'all', signal, folder.id)
  assert.equal(page.has_more, true)
  assert.equal(page.items[0].folder_id, folder.id)
  assert.equal(client.isGalleryTemplate(page.items[0]), false)
  assert.equal(page.items[1].folder_id, null)
  assert.equal(client.isGalleryTemplate(page.items[1]), true)
})

test('gallery listing sends an exact job ID alongside its existing filters only when supplied', async () => {
  const { signal } = new AbortController()
  const params = []
  handlers.get = async (path, options) => {
    assert.deepEqual(options, { signal, cache: 'no-store' })
    const url = new URL(path, 'https://gallery.example')
    assert.equal(url.pathname, '/v1/gallery')
    params.push(Object.fromEntries(url.searchParams))
    return { items: [], has_more: false }
  }
  await client.galleryApi.list(0, 24, 'SKU 123', 'recolor', signal, undefined, job)
  await client.galleryApi.list(0, 24, 'SKU 123', 'recolor', signal, undefined, '')
  const base = { offset: '0', limit: '24', q: 'SKU 123', kind: 'recolor', folder: 'all' }
  assert.deepEqual(params, [{ ...base, job_id: job }, base])
})

test('recolor job list and detail polling bypass the fetch cache', async () => {
  const { signal } = new AbortController()
  const calls = []
  handlers.get = async (path, options) => {
    calls.push(path)
    assert.deepEqual(options, { signal, cache: 'no-store' })
    if (path.includes('?')) return { items: [] }
    return {
      id: job, created_at: '2026-12-05T00:00:00Z', approved_trials: {}, versions: [],
      snapshot: { name: '换色', colors: [], slots: [], trial_slot_id: 'front', image_model: 'base', image_size: '1K', must_preserve: '' },
    }
  }
  assert.deepEqual(await recolorApi.list(0, signal), [])
  assert.equal((await recolorApi.detail(job, signal)).id, job)
  assert.deepEqual(calls, ['/v1/recolor/jobs?offset=0&limit=25', `/v1/recolor/jobs/${job}`])
})

test('filing sends kind and ID, even for the same ID across kinds', async () => {
  const selected = [image, { ...image, kind: 'recolor' }]
  handlers.put = async (path, body) => {
    assert.equal(path, '/v1/gallery/folders/items')
    assert.deepEqual(body, { folder_id: null, items: [{ kind: 'generated', id: first }, { kind: 'recolor', id: first }] })
    return { moved: 2 }
  }
  assert.notEqual(client.galleryItemKey(selected[0]), client.galleryItemKey(selected[1]))
  assert.equal(await client.galleryApi.move(null, selected), 2)
})

test('the gallery requests trash explicitly and keeps all as the default folder', async () => {
  const { signal } = new AbortController()
  const folders = []
  handlers.get = async (path, options) => {
    assert.equal(options.signal, signal)
    const url = new URL(path, 'https://gallery.example')
    assert.equal(url.pathname, '/v1/gallery')
    folders.push(url.searchParams.get('folder'))
    return { items: folders.at(-1) === 'trash' ? [{ ...image, folder_id: folder.id }] : [], has_more: false }
  }
  const page = await client.galleryApi.list(0, 24, '', 'all', signal, client.GALLERY_TRASH_FOLDER)
  assert.equal(page.items[0].folder_id, folder.id)
  assert.deepEqual((await client.galleryApi.list(0, 24, '', 'all', signal)).items, [])
  assert.deepEqual(folders, ['trash', 'all'])
})

test('trash and restore use kind and ID and accept partial and no-op receipts', async () => {
  const selected = [image, { ...image, kind: 'recolor' }]
  const paths = []
  handlers.put = async (path, body) => {
    paths.push(path)
    assert.deepEqual(body, { items: [{ kind: 'generated', id: first }, { kind: 'recolor', id: first }] })
    return { changed: path.endsWith('/restore') ? 0 : 1 }
  }
  assert.equal(await client.galleryApi.trash(selected), 1)
  assert.equal(await client.galleryApi.restore(selected), 0)
  assert.deepEqual(paths, ['/v1/gallery/trash', '/v1/gallery/trash/restore'])
})

test('trash and restore reject malformed changed counts', async () => {
  for (const changed of [undefined, null, '1', -1, 0.5, 2]) {
    handlers.put = async () => ({ changed })
    await assert.rejects(client.galleryApi.trash([image]), /格式不正确/)
    await assert.rejects(client.galleryApi.restore([image]), /格式不正确/)
  }
})

test('template eligibility excludes recolor images and grouped outputs, not individual detail images', () => {
  assert.equal(client.isGalleryTemplate({ ...image, kind: 'recolor', template_eligible: true }), false)
  assert.equal(client.isGalleryTemplate({ ...image, output_type: 'detail_set' }), false)
  assert.equal(client.isGalleryTemplate({ ...image, output_type: 'group_image' }), false)
  assert.equal(client.isGalleryTemplate({ ...image, output_type: 'detail_page', platform: 'amazon:detail_set' }), false)
  assert.equal(client.isGalleryTemplate({ ...image, output_type: 'detail_page', platform: 'amazon:scene' }), true)
})

test('template requests send one uploaded product and replay the exact body and key after uncertainty', async () => {
  const product = {
    image_url: '/api/v1/files/workspace-upload.webp', sku_id: 'OWN-001', product_name: '帆布包', category: '箱包',
    model_preference: 'female', hide_model_face: true,
  }
  const draft = { ...product }
  const request = client.newTemplateBatchRequest([first, second, third], '提亮', draft)
  assert.match(request.key, /^[\da-f]{8}-[\da-f]{4}-4[\da-f]{3}-[89ab][\da-f]{3}-[\da-f]{12}$/)
  const calls = []
  handlers.post = async (path, body, options) => {
    calls.push({ path, body, options })
    if (calls.length === 1) throw new DOMException('No response', 'TimeoutError')
    return { items: [{ asset_id: first, job_id: job, error: null }, { asset_id: second, job_id: job, error: '队列失败' }, { asset_id: third, job_id: null, error: '未创建' }] }
  }
  await assert.rejects(client.galleryApi.generate(request), { name: 'TimeoutError' })
  Object.assign(draft, {
    image_url: '/api/v1/files/another-upload.webp', sku_id: 'OTHER', product_name: '外套', category: '服装',
    model_preference: 'male', hide_model_face: false,
  })
  const result = await client.galleryApi.generate(request)
  assert.equal(calls.length, 2)
  assert.deepEqual(calls[1], calls[0])
  assert.deepEqual(calls[0], {
    path: '/v1/gallery/template-batches',
    body: { asset_ids: [first, second, third], direction: '提亮', product },
    options: { headers: { 'Idempotency-Key': request.key }, timeoutMs: 120000 },
  })
  assert.deepEqual(result.map(client.templateResultStatus), ['queued', 'tracked', 'failed'])

  const retry = client.newTemplateBatchRequest(result.filter((entry) => client.templateResultStatus(entry) === 'failed').map((entry) => entry.asset_id), request.direction, request.product)
  assert.deepEqual(retry.assetIds, [third])
  assert.notEqual(retry.key, request.key)
  handlers.post = async (path, body, options) => {
    assert.equal(path, '/v1/gallery/template-batches')
    assert.deepEqual(body, { asset_ids: [third], direction: '提亮', product })
    assert.equal(options.headers['Idempotency-Key'], retry.key)
    return { items: [{ asset_id: third, job_id: job, error: null }] }
  }
  assert.deepEqual(await client.galleryApi.generate(retry), [{ asset_id: third, job_id: job, error: null }])
})

test('template requests preserve explicit auto and male choices independently of face visibility', async () => {
  const base = { image_url: '/api/v1/files/workspace-upload.webp', sku_id: 'OWN-001', product_name: '衬衫', category: '服装' }
  for (const [model_preference, hide_model_face] of [['auto', false], ['male', true], ['male', false]]) {
    const product = { ...base, model_preference, hide_model_face }
    handlers.post = async (path, body) => {
      assert.equal(path, '/v1/gallery/template-batches')
      assert.deepEqual(body, { asset_ids: [third], direction: '', product })
      return { items: [{ asset_id: third, job_id: job, error: null }] }
    }
    await client.galleryApi.generate(client.newTemplateBatchRequest([third], '', product))
  }
})

test('template batches reject an incomplete receipt', async () => {
  const request = client.newTemplateBatchRequest([third], '', {
    image_url: '/api/v1/files/workspace-upload.webp', sku_id: 'OWN-001', product_name: '衬衫', category: '服装',
    model_preference: 'auto', hide_model_face: false,
  })
  handlers.post = async () => ({ items: [] })
  await assert.rejects(client.galleryApi.generate(request), /格式不正确/)
})

test('looking up a template receipt uses only GET with the original key, without resubmitting', async () => {
  const request = client.newTemplateBatchRequest([first, second], '提亮', {
    image_url: '/api/v1/files/workspace-upload.webp', sku_id: 'OWN-001', product_name: '衬衫', category: '服装',
    model_preference: 'auto', hide_model_face: false,
  })
  const items = [
    { asset_id: first, job_id: job, error: '队列待核实' },
    { asset_id: second, job_id: null, error: '不可用' },
  ]
  let response = new ApiError(404, '暂未找到回执', 'template_batch_receipt_not_found')
  handlers.post = () => assert.fail('receipt lookup must never submit a new request')
  handlers.get = async (path, options) => {
    assert.equal(path, `/v1/gallery/template-batches/${request.key}/receipt`)
    assert.deepEqual(options, { cache: 'no-store' })
    if (response instanceof Error) throw response
    return response
  }

  assert.equal(await client.galleryApi.lookupTemplateReceipt(request), null)
  response = { items }
  assert.deepEqual(await client.galleryApi.lookupTemplateReceipt(request), items)
  response = { items: [items[0], { ...items[1], asset_id: third }] }
  await assert.rejects(client.galleryApi.lookupTemplateReceipt(request), /格式不正确/)
  response = new ApiError(404, 'Route not found')
  await assert.rejects(client.galleryApi.lookupTemplateReceipt(request), (error) => error === response)
  response = new ApiError(403, '无权查询此回执')
  await assert.rejects(client.galleryApi.lookupTemplateReceipt(request), (error) => error === response)
})
