const assert = process.getBuiltinModule('node:assert/strict')
const { readFileSync } = process.getBuiltinModule('node:fs')
const { join } = process.getBuiltinModule('node:path')
const { before, test } = process.getBuiltinModule('node:test')

const jobId = 'aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa'
const front = '11111111-1111-4111-8111-111111111111'
const back = '22222222-2222-4222-8222-222222222222'
const selection = { color_ids: ['blue'], slot_ids: ['front', 'back'], expected_version_ids: [front, back] }
const missingMessage = '定稿文件不可用：蓝色 · 背面'
const zip = () => new Response('zip', { headers: { 'Content-Type': 'application/zip' } })
const conflict = (code, msg) => Response.json({ detail: { code, msg } }, { status: 409 })

let compiled
before(async () => {
  const { default: ts } = await import('typescript')
  compiled = Object.fromEntries(['api', 'recolor-api'].map((name) => {
    const source = readFileSync(join(__dirname, `../src/lib/${name}.ts`), 'utf8')
    const { outputText } = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
    })
    return [name, new Function('exports', 'require', 'fetch', 'process', outputText)]
  }))
})

function client(...responses) {
  const calls = []
  const api = {}
  const recolor = {}
  compiled.api(api, null, async (path, request) => {
    calls.push({ path, method: request.method, body: JSON.parse(request.body), headers: request.headers })
    assert.ok(responses.length, 'unexpected extra request')
    return responses.shift()
  }, { env: {} })
  compiled['recolor-api'](recolor, (path) => {
    assert.equal(path, '@/lib/api')
    return api
  })
  return { ...recolor, calls }
}

const exportBody = (allowPartial) => ({ ...selection, allow_partial: allowPartial })

test('full ZIP only retries partially after explicit confirmation and keeps the original version set', async () => {
  const { requestRecolorDownload, calls } = client(conflict('recolor_partial_available', missingMessage), zip())
  const blob = await requestRecolorDownload(jobId, selection, false, (message) => {
    assert.equal(message, missingMessage)
    assert.equal(calls.length, 1)
    return true
  })
  assert.equal(await blob.text(), 'zip')
  assert.deepEqual(calls.map(({ path, method, body }) => ({ path, method, body })), [false, true].map((mode) => ({
    path: `/api/v1/recolor/jobs/${jobId}/export`, method: 'POST', body: exportBody(mode),
  })))
})

test('cancelled fallback never sends a partial request', async () => {
  const { requestRecolorDownload, calls } = client(conflict('recolor_partial_available', missingMessage))
  assert.equal(await requestRecolorDownload(jobId, selection, false, () => false), null)
  assert.deepEqual(calls.map(({ body }) => body), [exportBody(false)])
})

test('a known incomplete suite requests only the finalized versions after confirmation', async () => {
  const { requestRecolorDownload, calls } = client(zip())
  const partial = { ...selection, expected_version_ids: [front] }
  const blob = await requestRecolorDownload(jobId, partial, true, (message) => {
    assert.equal(message, undefined)
    assert.equal(calls.length, 0)
    return true
  })
  assert.equal(await blob.text(), 'zip')
  assert.deepEqual(calls.map(({ body }) => body), [{ ...partial, allow_partial: true }])
})

test('successful full export, stale versions, and zero available files do not offer partial download', async () => {
  const noPrompt = () => assert.fail('unexpected partial download prompt')
  const success = client(zip())
  assert.equal(await (await success.requestRecolorDownload(jobId, selection, false, noPrompt)).text(), 'zip')
  for (const code of ['recolor_selection_changed', 'recolor_files_missing']) {
    const { requestRecolorDownload, calls } = client(conflict(code, missingMessage))
    await assert.rejects(requestRecolorDownload(jobId, selection, false, noPrompt), { status: 409, code })
    assert.deepEqual(calls.map(({ body }) => body), [exportBody(false)])
  }
})

test('a confirmed partial request surfaces a snapshot conflict instead of choosing new versions', async () => {
  const code = 'recolor_selection_changed'
  const { requestRecolorDownload, calls } = client(conflict('recolor_partial_available', missingMessage), conflict(code, '请刷新'))
  await assert.rejects(requestRecolorDownload(jobId, selection, false, () => true), { status: 409, code })
  assert.deepEqual(calls.map(({ body }) => body), [exportBody(false), exportBody(true)])
})

test('SKU import sends its expected versions with the idempotency key', async () => {
  const body = { color_id: 'blue', target_product_id: 'sku', slot_ids: selection.slot_ids, expected_version_ids: selection.expected_version_ids }
  const receipt = { product_id: 'sku', version_ids: body.expected_version_ids, urls: ['/file/front.png', '/file/back.png'] }
  const { recolorApi, calls } = client(Response.json(receipt))
  assert.deepEqual(await recolorApi.importColor(jobId, body, 'import-key'), receipt)
  const [request] = calls
  assert.equal(request.path, `/api/v1/recolor/jobs/${jobId}/library-import`)
  assert.equal(request.method, 'POST')
  assert.equal(request.headers.get('Idempotency-Key'), 'import-key')
  assert.deepEqual(request.body, body)
})
