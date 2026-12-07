const assert = process.getBuiltinModule('node:assert/strict')
const { readFileSync } = process.getBuiltinModule('node:fs')
const { join } = process.getBuiltinModule('node:path')
const { before, test } = process.getBuiltinModule('node:test')

let resolveTaskDetailAssets
before(async () => {
  const { default: ts } = await import('typescript')
  const source = readFileSync(join(__dirname, '../src/lib/task-assets.ts'), 'utf8')
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 },
  })
  const taskAssets = await import(`data:text/javascript;base64,${Buffer.from(outputText).toString('base64')}`)
  resolveTaskDetailAssets = taskAssets.resolveTaskDetailAssets
})

const qcAttempt = {
  asset_id: 'first', sku_id: 'SKU-001', output_type: 'main_image', platform: 'amazon',
  status: 'failed', file_path: '/qc-attempt.png', created_at: '2026-12-01T06:38:58Z',
  error_msg: '生成图质量检查未通过: {"product_consistency":30}',
}
const providerFailure = {
  ...qcAttempt, asset_id: 'second', file_path: null, error_msg: 'Connection error.',
  created_at: '2026-12-01T06:45:04Z',
}
const retrySuccess = { ...providerFailure, status: 'success', file_path: '/retried.png', error_msg: null }
const item = (status, sku_id = qcAttempt.sku_id) => ({ sku_id, status })

test('a saved QC rejection is previewable while running and is not a failed result', () => {
  for (const job_items of [[item('running')], [item('retrying')], []]) {
    const snapshot = { status: 'running', assets: [qcAttempt], job_items }
    assert.deepEqual(resolveTaskDetailAssets(snapshot), {
      results: [], attempts: [], activeFailures: [qcAttempt],
    })
  }
})

test('the terminal provider failure replaces the current result without losing the QC file or reason', () => {
  const detail = resolveTaskDetailAssets({
    status: 'failed', assets: [qcAttempt, providerFailure], job_items: [item('failed')],
  })
  assert.deepEqual(detail.results, [providerFailure])
  assert.deepEqual(detail.attempts, [qcAttempt])
  assert.deepEqual(detail.activeFailures, [])
})

test('a successful retry keeps the rejected file only in attempt history', () => {
  assert.deepEqual(resolveTaskDetailAssets({
    status: 'done', assets: [qcAttempt, retrySuccess], job_items: [item('done')],
  }), { results: [retrySuccess], attempts: [qcAttempt], activeFailures: [] })
})

test('a completed SKU failure remains a result while another SKU is still running', () => {
  const settled = { ...providerFailure, sku_id: 'SKU-002' }
  assert.deepEqual(resolveTaskDetailAssets({
    status: 'running', assets: [qcAttempt, settled], job_items: [item('running'), item('failed', settled.sku_id)],
  }), { results: [settled], attempts: [], activeFailures: [qcAttempt] })
})

test('existing failed results remain available during manual repair', () => {
  assert.deepEqual(resolveTaskDetailAssets({
    status: 'running', assets: [qcAttempt, providerFailure], job_items: [item('repair_running')],
  }), { results: [providerFailure], attempts: [qcAttempt], activeFailures: [] })
})
