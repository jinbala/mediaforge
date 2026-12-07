const assert = process.getBuiltinModule('node:assert/strict')
const { readFileSync } = process.getBuiltinModule('node:fs')
const { join } = process.getBuiltinModule('node:path')
const { before, test } = process.getBuiltinModule('node:test')

let getRecolorCompletion
before(async () => {
  const { default: ts } = await import('typescript')
  const source = readFileSync(join(__dirname, '../src/lib/recolor-progress.ts'), 'utf8')
  const { outputText } = ts.transpileModule(source, {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022 },
  })
  const exports = {}
  new Function('exports', outputText)(exports)
  getRecolorCompletion = exports.getRecolorCompletion
})

const slot = (id) => ({ id, name: id })
const version = (id, kind, color_id, slot_id, fields = {}) => ({
  id, kind, color_id, slot_id, previous_version_id: kind === 'photo' ? null : 'previous',
  trial_version_id: null, status: 'ready', file_url: `/files/${id}.png`, review: null, is_final: false, ...fields,
})
const color = (id) => ({ id, name: id })
const job = (overrides = {}) => ({
  snapshot: { colors: [color('approved'), color('unapproved')], slots: [slot('a'), slot('b'), slot('c')], trial_slot_id: 'a' },
  approved_trials: { approved: 'trial-id', unapproved: null },
  versions: [
    version('trial-id', 'trial', 'approved', 'a'),
    version('photo', 'photo', 'approved', 'b'),
    version('failed-image', 'image', 'approved', 'c', { status: 'failed', file_url: null }),
  ],
  ...overrides,
})

test('completion targets only unoccupied slots for approved colors; failed images are not retried', () => {
  assert.deepEqual(getRecolorCompletion(job()).pending, [{ color_id: 'approved', color_name: 'approved', slot_ids: ['a'] }])
  const partial = job({ versions: [version('trial-id', 'trial', 'approved', 'a'), version('photo', 'photo', 'approved', 'b')] })
  assert.deepEqual(getRecolorCompletion(partial).pending, [{ color_id: 'approved', color_name: 'approved', slot_ids: ['a', 'c'] }])
})

test('one completion action can target multiple approved colors without waiting for another color', () => {
  const detail = job()
  detail.snapshot.colors.push(color('also-approved'))
  detail.approved_trials['also-approved'] = 'another-trial'
  detail.versions.push(version('another-trial', 'trial', 'also-approved', 'a', {
    is_final: true, review: { decision: 'approved' },
  }))
  assert.deepEqual(getRecolorCompletion(detail).pending.map(({ color_id, slot_ids }) => [color_id, slot_ids]), [
    ['approved', ['a']], ['also-approved', ['b', 'c']],
  ])
})

test('finalized trial occupies its slot; gallery readiness excludes photos', () => {
  const trialFinal = version('trial-id', 'trial', 'approved', 'a', { is_final: true, review: { decision: 'approved' } })
  const pending = job({ versions: [trialFinal], delivery_version_ids: ['trial-id'] })
  assert.deepEqual(getRecolorCompletion(pending).pending, [{ color_id: 'approved', color_name: 'approved', slot_ids: ['b', 'c'] }])
  assert.equal(getRecolorCompletion(job({ versions: [version('photo', 'photo', 'approved', 'a')] })).viewable, false)
  assert.equal(getRecolorCompletion(job()).viewable, true)
})
