const assert = process.getBuiltinModule('node:assert/strict')
const { readFileSync } = process.getBuiltinModule('node:fs')
const { join } = process.getBuiltinModule('node:path')
const { before, test } = process.getBuiltinModule('node:test')

let getSlotRepairHistory
before(async () => {
  const { default: ts } = await import('typescript')
  const source = readFileSync(join(__dirname, '../src/lib/task-repair-history.ts'), 'utf8')
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  })
  const history = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
  getSlotRepairHistory = history.getSlotRepairHistory
})

const scene = { sku_id: 'sku-a', output_type: 'detail_page', platform: 'amazon:scene' }
const item = (generation_context, sku_id = scene.sku_id) => ({ sku_id, generation_context })
const request = (id, instruction, platform = scene.platform, output = scene.output_type, requested_at) => ({
  id, instruction, outputs: { [output]: [platform] }, requested_at,
})
const attempt = (prompt, fields = {}) => ({ output_type: scene.output_type, platform: scene.platform, prompt, ...fields })

test('preserves submission order, de-duplicates ids, and keeps a latest empty instruction', () => {
  const first = request('first', '保留原图走线', scene.platform, scene.output_type, '2026-12-02T03:00:00Z')
  const latest = request('latest', '', scene.platform, scene.output_type, '2026-12-02T02:00:00Z')
  const result = getSlotRepairHistory([item({
    repair_history: [first, latest],
    repair_request: { ...first, instruction: '不能用旧指针覆盖已记录的要求' },
  })], scene)

  assert.equal(result.latestRequest, latest)
  assert.equal(result.latestRequest.instruction, '')
  assert.deepEqual(result.earlierRequests, [first])
})

test('reads legacy-only requests and merges a distinct standalone submission', () => {
  const legacy = request('legacy', '使用更近的镜头')
  const first = request('first', '保留原图走线')
  const old = getSlotRepairHistory([item({ repair_request: legacy })], scene)
  assert.equal(old.latestRequest, legacy)
  assert.deepEqual(old.earlierRequests, [])

  const merged = getSlotRepairHistory([item({ repair_history: [first], repair_request: legacy })], scene)
  assert.equal(merged.latestRequest, legacy)
  assert.deepEqual(merged.earlierRequests, [first])
})

test('isolates both histories by SKU, output type, and full platform including detail variant', () => {
  const exact = request('scene', '场景图要求')
  const items = [
    item({ repair_request: request('other-sku', '不能串货'), image_attempts: [attempt('other sku')] }, 'sku-b'),
    item({
      repair_history: [exact, request('feature', '卖点图要求', 'amazon:feature'), request('base', '平台要求', 'amazon')],
      repair_request: request('type', '其他输出的要求', scene.platform, 'main_image'),
      image_attempts: [
        attempt('scene', { image_calls: 1 }),
        attempt('feature', { platform: 'amazon:feature', image_calls: 1 }),
        attempt('base', { platform: 'amazon', image_calls: 1 }),
        attempt('different output', { output_type: 'main_image', image_calls: 1 }),
      ],
    }),
  ]

  const result = getSlotRepairHistory(items, scene)
  assert.equal(result.latestRequest, exact)
  assert.deepEqual(result.earlierRequests, [])
  assert.equal(result.preferredPrompt.prompt, 'scene')
  assert.deepEqual(result.otherPrompts, [])

  const feature = getSlotRepairHistory(items, { ...scene, platform: 'amazon:feature' })
  assert.equal(feature.latestRequest.id, 'feature')
  assert.equal(feature.preferredPrompt.prompt, 'feature')
  assert.equal(getSlotRepairHistory(items, { ...scene, platform: 'amazon:closeup' }).latestRequest, undefined)
  assert.equal(getSlotRepairHistory(items, { ...scene, platform: null }).preferredPrompt, undefined)
})

test('prefers the latest actual attempt with a prompt, without attaching it to a repair round', () => {
  const latest = request('latest', '最新要求', scene.platform, scene.output_type, '2026-12-02T03:00:00Z')
  const result = getSlotRepairHistory([item({
    repair_history: [latest],
    image_attempts: [
      attempt('older actual', { image_calls: 1 }),
      attempt('saved image', { file_path: '/saved.png', started_at: '2026-12-02T01:00:00Z' }),
      attempt('no provider call', { image_calls: 0 }),
      attempt('  ', { image_calls: 1 }),
    ],
  })], scene)

  assert.equal(result.latestRequest, latest)
  assert.deepEqual(result.preferredPrompt, { prompt: 'saved image', execution: 'called', startedAt: '2026-12-02T01:00:00Z' })
  assert.deepEqual(result.otherPrompts.map(({ prompt, execution }) => [prompt, execution]), [
    ['no provider call', 'not-called'], ['older actual', 'called'],
  ])
})

test('keeps prompt snapshots separate from requests and does not infer a prompt from platform-only data', () => {
  const snapshot = getSlotRepairHistory([item({ image_attempts: [attempt('old snapshot')] })], scene)
  assert.equal(snapshot.latestRequest, undefined)
  assert.equal(snapshot.preferredPrompt.execution, 'unknown')

  const notCalled = getSlotRepairHistory([item({ image_attempts: [attempt('no call', { image_calls: 0 })] })], scene)
  assert.equal(notCalled.preferredPrompt.execution, 'not-called')

  const noAttempts = getSlotRepairHistory([item({ prompts: { [scene.platform]: 'platform-only prompt' } })], scene)
  assert.equal(noAttempts.preferredPrompt, undefined)
  assert.deepEqual(noAttempts.otherPrompts, [])
})
