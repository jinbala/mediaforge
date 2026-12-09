const assert = process.getBuiltinModule('node:assert/strict')
const { readFileSync } = process.getBuiltinModule('node:fs')
const { join } = process.getBuiltinModule('node:path')
const { before, test } = process.getBuiltinModule('node:test')

let workflow, styleUnifyApi, newStyleIdempotencyKey
before(async () => {
  const { default: ts } = await import('typescript')
  const modules = new Map()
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
  workflow = load('style-unify')
  ;({ styleUnifyApi, newStyleIdempotencyKey } = load('style-unify-api'))
})

const image = (id, job_id = 'source-a', sku_id = '540') => ({
  id, kind: 'generated', job_id, sku_id, file_url: `/api/v1/files/${id}.png`, output_type: 'main_image', platform: null, created_at: null,
})
const asset = (asset_id, status, extra = {}) => ({ asset_id, source_url: image(asset_id).file_url, status, attempt: status === 'waiting' ? 0 : 1, ...extra })
const review = (attempt, note = '人工核对通过') => ({ attempt, note, reviewed_at: '2026-12-04T01:10:00Z', reviewer_id: 'operator-1' })
const job = (trial, trial_approved = false, rest = [asset('remaining', 'waiting')]) => ({
  id: 'job/1', created_at: '2026-12-04T01:00:00Z', sku_id: '540', reference_url: image('ref').file_url,
  requirements: '保留背景', trial_asset_id: trial.asset_id, trial_approved, items: [trial, ...rest],
})

test('standard image can be picked directly; rejects wrong SKU and keeps reference out of targets', () => {
  const { emptyStyleDraft, getDraftSku, setStyleReference, toggleStyleTarget, buildStyleRequest } = workflow
  const standard = image('ref')
  const target = image('target')
  const withStandard = setStyleReference(emptyStyleDraft, { kind: 'gallery', image: standard })
  assert.equal(getDraftSku(withStandard), '540')
  assert.equal(toggleStyleTarget(withStandard, standard), withStandard)
  assert.equal(toggleStyleTarget(withStandard, { ...standard, id: 'alias' }), withStandard)
  assert.equal(toggleStyleTarget(withStandard, image('other', 'source-a', '541')), withStandard)
  const selected = toggleStyleTarget(withStandard, target)
  assert.equal(buildStyleRequest(selected), null, 'trial is not picked implicitly')
  const trial = { ...selected, trialId: target.id }
  assert.deepEqual(buildStyleRequest(trial).target_asset_ids, ['target'])
  assert.equal(setStyleReference(trial, { kind: 'gallery', image: image('other', 'source-a', '541') }), trial)
  const changed = setStyleReference(trial, { kind: 'gallery', image: target })
  assert.deepEqual(changed.targets, [])
  assert.equal(changed.trialId, '')
  assert.equal(buildStyleRequest(changed), null)
})

test('folder imports can only be used as style references, never targets', () => {
  const { emptyStyleDraft, setStyleReference, toggleStyleTarget, buildStyleRequest } = workflow
  const imported = { ...image('local', 'unused', 'look.png'), kind: 'uploaded', job_id: null, original_name: 'look.png' }
  const target = image('target')
  const reference = { kind: 'upload', url: imported.file_url, originalName: imported.original_name }
  let draft = setStyleReference(emptyStyleDraft, reference)
  draft = { ...toggleStyleTarget(draft, target), trialId: target.id }
  assert.equal(toggleStyleTarget(draft, imported), draft)
  assert.deepEqual(buildStyleRequest(draft), {
    sku_id: '540', reference_upload_url: imported.file_url, target_asset_ids: ['target'],
    trial_asset_id: 'target', requirements: '优先保留同色原图的颜色、场景、构图和主体内容；仅按标准图修正款式细节，不换色、不更换原图场景。',
    confirm_same_product: false,
  })
})

test('cross-task confirmation includes the gallery reference and resets on selection changes', () => {
  const { buildStyleRequest, emptyStyleDraft, setStyleReference, toggleStyleTarget, SOURCE_PRIORITY, SKU_540_REQUIREMENT } = workflow
  const target = image('target')
  let draft = toggleStyleTarget(emptyStyleDraft, target)
  draft = setStyleReference(draft, { kind: 'gallery', image: image('standard', 'source-b') })
  draft = { ...draft, trialId: target.id, requirements: SKU_540_REQUIREMENT }
  assert.equal(buildStyleRequest(draft), null)
  draft = { ...draft, confirmed: true }
  assert.deepEqual(buildStyleRequest(draft), {
    sku_id: '540', reference_asset_id: 'standard', target_asset_ids: ['target'], trial_asset_id: 'target',
    requirements: `${SOURCE_PRIORITY}\n${SKU_540_REQUIREMENT}`, confirm_same_product: true,
  })
  const added = toggleStyleTarget(draft, image('second', 'source-b'))
  assert.equal(added.confirmed, false)
  assert.equal(buildStyleRequest(added), null)

  const replaced = setStyleReference(draft, { kind: 'upload', url: '/api/v1/files/upload.png' })
  assert.equal(replaced.confirmed, false)
  const request = buildStyleRequest(replaced)
  assert.equal(request.reference_upload_url, '/api/v1/files/upload.png')
  assert.equal('reference_asset_id' in request, false)
  assert.equal(request.confirm_same_product, false)
})

test('only a current ready or review-required result can be approved and unlock waiting items', () => {
  const { getStyleJobActions, canRetryStyleItem } = workflow
  for (const status of ['waiting', 'queued', 'running', 'failed']) {
    const trial = asset('trial', status, { result_url: image('trial-result').file_url })
    assert.equal(getStyleJobActions(job(trial)).canApprove, false, status)
    assert.equal(getStyleJobActions(job(trial, true)).pendingBatch, 0, status)
  }
  const rest = ['waiting', 'queued', 'running', 'failed', 'review_required', 'ready'].map((status) => asset(status, status,
    ['ready', 'review_required'].includes(status) ? { result_url: image(`${status}-result`).file_url } : {}))
  for (const status of ['ready', 'review_required']) {
    assert.equal(getStyleJobActions(job(asset('trial', status))).canApprove, false, status)
    assert.equal(canRetryStyleItem(asset('trial', status)), false, status)
    const trial = asset('trial', status, { attempt: 2, result_url: image('trial-result').file_url })
    assert.equal(getStyleJobActions(job(trial)).canApprove, true, status)
    assert.equal(getStyleJobActions(job(trial)).pendingBatch, 0, status)
    const actions = getStyleJobActions({ ...job(trial, true, rest), trial_review: review(2) })
    assert.equal(actions.trialApproved, true, status)
    assert.equal(actions.canApprove, false, status)
    assert.equal(actions.pendingBatch, 1, status)
    assert.equal(actions.shouldPoll, true, status)
    assert.equal(canRetryStyleItem(trial), true, status)
    const stale = getStyleJobActions({ ...job(trial, true, rest), trial_review: review(1) })
    assert.equal(stale.canApprove, true, status)
    assert.equal(stale.pendingBatch, 0, status)
  }
  const rerunTrial = asset('trial', 'queued', { attempt: 3 })
  const actions = getStyleJobActions(job(rerunTrial, false, rest))
  assert.equal(actions.trialApproved, false)
  assert.equal(actions.pendingBatch, 0)
  assert.equal(actions.shouldPoll, true)
  assert.deepEqual(actions.remaining, rest, 'already-submitted batch items are still visible during a trial retry')
  assert.deepEqual(rest.filter(canRetryStyleItem).map((item) => item.status), ['failed', 'review_required', 'ready'])
})

test('approval and single-item retry bind the current attempt and validate text by character', () => {
  const { buildStyleApproval, buildStyleRetry } = workflow
  const trial = asset('trial', 'review_required', { attempt: 3, result_url: image('trial-result').file_url })
  const maxText = '𠮷'.repeat(1000)
  assert.equal(buildStyleApproval(trial, '　 \n'), null)
  assert.equal(buildStyleApproval({ ...trial, result_url: undefined }, '已核对'), null)
  assert.deepEqual(buildStyleApproval(trial, ' 已人工核对 \n'), { attempt: 3, note: '已人工核对' })
  assert.deepEqual(buildStyleApproval({ ...trial, status: 'ready' }, ''), { attempt: 3, note: '' })
  assert.deepEqual(buildStyleApproval(trial, maxText), { attempt: 3, note: maxText })
  assert.equal(buildStyleApproval(trial, `${maxText}字`), null)
  for (const status of ['ready', 'review_required', 'failed']) {
    assert.deepEqual(buildStyleRetry({ ...trial, status }, ' 保留背景，只调整抽绳。 '), { attempt: 3, instruction: '保留背景，只调整抽绳。' })
  }
  assert.deepEqual(buildStyleRetry(trial, ' \n'), { attempt: 3, instruction: '' })
  assert.deepEqual(buildStyleRetry(trial, maxText), { attempt: 3, instruction: maxText })
  assert.equal(buildStyleRetry(trial, `${maxText}字`), null)
  assert.equal(buildStyleRetry({ ...trial, status: 'running' }, '不应提交'), null)
  assert.deepEqual(buildStyleRetry({ ...trial, status: 'failed', result_url: undefined }, ''), { attempt: 3, instruction: '' })
})

test('wire contract: parses attempts, history and review, and sends versioned mutation payloads', async (t) => {
  const history = [
    { attempt: 1, status: 'failed', instruction: null, result_url: null },
    { attempt: 2, status: 'ready', instruction: '保留颜色', result_url: image('prior-result').file_url },
  ]
  const trial = asset('trial/a', 'review_required', {
    attempt: 3, instruction: '请改成圆形抽绳', result_url: image('trial-result').file_url, history,
    checks: { details_match: false, original_scene_preserved: null, issues: ['请核对抽绳'] },
  })
  const fixture = job(trial)
  const trialReview = review(3, '已对比，抽绳形状正确')
  const approved = { ...fixture, trial_approved: true, trial_review: trialReview }
  const submitted = { ...approved, items: [trial, asset('remaining', 'queued')] }
  const instruction = '下一版只调整扣具'
  const previous = { attempt: trial.attempt, status: trial.status, instruction: trial.instruction, result_url: trial.result_url }
  const retried = { ...submitted, trial_approved: false, trial_review: null, items: [
    asset(trial.asset_id, 'queued', { attempt: 4, instruction, history: [...history, previous] }), submitted.items[1],
  ] }
  const queue = [
    { items: [{ ...image('normal') }, {
      kind: 'uploaded', id: 'local-1', job_id: null, sku_id: 'look.png', original_name: 'look.png',
      file_url: '/api/v1/files/gallery/uploads/look.png', output_type: '本地导入图片', platform: null, created_at: null,
    }, { ...image('recolor'), kind: 'recolor' }], has_more: true },
    { url: image('upload').file_url }, fixture, { items: [fixture] }, fixture, approved, submitted, retried,
  ]
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(queue.shift()))
  const signal = new AbortController().signal
  const page = await styleUnifyApi.gallery('540 同款', 24, signal)
  assert.deepEqual(page, { items: [image('normal'), {
    kind: 'uploaded', id: 'local-1', job_id: null, sku_id: 'look.png', original_name: 'look.png',
    file_url: '/api/v1/files/gallery/uploads/look.png', output_type: '本地导入图片', platform: null, created_at: null,
  }], hasMore: true })
  const [galleryUrl, galleryOptions] = fetch.mock.calls[0].arguments
  const url = new URL(galleryUrl, 'https://example.invalid')
  assert.equal(url.pathname, '/api/v1/gallery')
  assert.deepEqual(Object.fromEntries(url.searchParams), { kind: 'all', q: '540 同款', offset: '24', limit: '24', folder: 'all' })
  assert.equal(galleryOptions.method, 'GET')

  const uploadUrl = await styleUnifyApi.upload(new File(['image'], 'standard.png', { type: 'image/png' }))
  assert.equal(uploadUrl, image('upload').file_url)
  assert.equal(fetch.mock.calls[1].arguments[1].body.get('file').name, 'standard.png')

  const key = newStyleIdempotencyKey()
  assert.match(key, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i)
  const payload = { sku_id: '540', reference_upload_url: uploadUrl, target_asset_ids: ['trial/a', 'remaining'], trial_asset_id: 'trial/a', requirements: fixture.requirements, confirm_same_product: false }
  assert.equal((await styleUnifyApi.create(payload, key)).trial_approved, false)
  const [createUrl, createOptions] = fetch.mock.calls[2].arguments
  assert.equal(createUrl, '/api/v1/style-unify/jobs')
  assert.equal(createOptions.headers.get('Idempotency-Key'), key)
  assert.deepEqual(JSON.parse(createOptions.body), payload)
  const historyPage = await styleUnifyApi.list(signal)
  assert.equal(historyPage.items[0].trial_asset_id, 'trial/a')
  assert.equal(historyPage.hasMore, false)
  const [detail] = (await styleUnifyApi.detail(fixture.id, signal)).items
  assert.equal(detail.attempt, 3)
  assert.equal(detail.instruction, trial.instruction)
  assert.deepEqual(detail.history, [{ ...history[0], instruction: undefined, result_url: undefined }, history[1]])
  assert.deepEqual(detail.checks, trial.checks)

  const afterApproval = await styleUnifyApi.approve(fixture.id, { attempt: 3, note: trialReview.note })
  assert.deepEqual(afterApproval.trial_review, trialReview)
  assert.equal(afterApproval.items[0].status, 'review_required')
  assert.deepEqual(afterApproval.items[0].checks, trial.checks)
  await styleUnifyApi.run(fixture.id)
  const afterRetry = await styleUnifyApi.retry(fixture.id, trial.asset_id, { attempt: 3, instruction })
  assert.equal(afterRetry.trial_approved, false)
  assert.equal(afterRetry.trial_review, undefined)
  assert.equal(afterRetry.items[0].attempt, 4)
  assert.deepEqual(afterRetry.items[0].history.at(-1), previous)
  assert.equal(afterRetry.items[1].status, 'queued')
  const mutations = fetch.mock.calls.slice(5).map(({ arguments: [path, options] }) => [path, options.method, options.body && JSON.parse(options.body)])
  assert.deepEqual(mutations, [
    ['/api/v1/style-unify/jobs/job%2F1/approve-trial', 'POST', { attempt: 3, note: trialReview.note }],
    ['/api/v1/style-unify/jobs/job%2F1/run', 'POST', undefined],
    ['/api/v1/style-unify/jobs/job%2F1/items/trial%2Fa/retry', 'POST', { attempt: 3, instruction }],
  ])
})

test('legacy responses without attempt metadata are readable; invalid new attempts and history URLs are rejected', async (t) => {
  const legacy = job({ ...asset('trial', 'ready', { result_url: image('trial-result').file_url }), attempt: undefined }, true)
  const queue = [
    legacy,
    job(asset('trial', 'ready', { attempt: '3' })),
    job(asset('trial', 'ready', { history: [{ attempt: 1, status: 'ready', result_url: '//untrusted.invalid/image.png' }] })),
  ]
  t.mock.method(globalThis, 'fetch', async () => Response.json(queue.shift()))
  const signal = new AbortController().signal
  const parsed = await styleUnifyApi.detail(legacy.id, signal)
  assert.equal(parsed.items[0].attempt, 0)
  assert.equal(parsed.items[0].history, undefined)
  assert.equal(parsed.trial_review, undefined)
  assert.equal(parsed.folder_id, undefined)
  assert.equal(workflow.getStyleJobActions(parsed).pendingBatch, 1)
  assert.equal(workflow.getStyleJobActions({ ...parsed, trial_approved: false }).canApprove, false)
  assert.equal(workflow.buildStyleRetry(parsed.items[0], '修改要求'), null)
  await assert.rejects(() => styleUnifyApi.detail(legacy.id, signal), /不符合风格统一接口约定/)
  await assert.rejects(() => styleUnifyApi.detail(legacy.id, signal), /不符合风格统一接口约定/)
})

const folderId = '314bae6e-0de6-45e9-8594-f3083bc796a3'
const secondFolderId = '76f0b362-321c-48ec-b3cd-e6a17c9b8e41'

test('folder selection changes task placement without touching pinned selections or SKU validation', () => {
  const { buildStyleRequest, emptyStyleDraft, setStyleReference, styleTaskDestination, toggleStyleTarget, validStyleFolder } = workflow
  const folders = [{ id: folderId }, { id: secondFolderId }]
  const reference = image('ref')
  const target = image('target')
  let draft = setStyleReference(emptyStyleDraft, { kind: 'gallery', image: reference })
  draft = { ...toggleStyleTarget(draft, target), trialId: target.id }

  const initiallyFiled = buildStyleRequest(draft, styleTaskDestination(folderId, '', folders))
  assert.equal(initiallyFiled.folder_id, folderId)
  assert.equal(styleTaskDestination(secondFolderId, '', folders), secondFolderId, 'browsing updates the automatic destination')
  const overridden = buildStyleRequest(draft, styleTaskDestination(folderId, secondFolderId, folders))
  assert.deepEqual(overridden, { ...initiallyFiled, folder_id: secondFolderId })
  assert.equal(validStyleFolder(folderId, [{ id: secondFolderId }]), 'unfiled')
  assert.equal(styleTaskDestination(secondFolderId, folderId, [{ id: secondFolderId }]), null, 'a removed override is unfiled, not silently moved to the source folder')
  assert.equal('folder_id' in buildStyleRequest(draft, styleTaskDestination(folderId, 'unfiled', folders)), false)
  assert.equal('folder_id' in buildStyleRequest(draft, styleTaskDestination('all', '', folders)), false)
  assert.equal(toggleStyleTarget(draft, image('other-sku', 'source-b', '541')), draft)
  assert.deepEqual(draft.targets, [target])
  assert.equal(draft.reference.image, reference)
})

test('folder wire contract: source filters, paged history, optional creation folder and batch move/unfile', async (t) => {
  const trial = asset('trial', 'ready', { result_url: image('trial-result').file_url })
  const fixture = { ...job(trial), id: 'b3ecea05-1ebc-440e-a950-6d4d89db5da3', folder_id: folderId }
  const unfiled = { ...fixture, folder_id: null }
  const queue = [
    { items: [
      { ...image('ordinary') },
      { ...image('video'), output_type: 'video' },
      { ...image('deleted'), deleted_at: '2026-12-06T00:00:00Z' },
    ], has_more: false },
    { items: [fixture], has_more: true },
    { items: Array(25).fill(unfiled) },
    fixture, { moved: 1 }, { moved: 1 }, { moved: 2 },
  ]
  const fetch = t.mock.method(globalThis, 'fetch', async () => Response.json(queue.shift()))
  const signal = new AbortController().signal

  assert.deepEqual(await styleUnifyApi.gallery('540', 0, signal, folderId), { items: [image('ordinary')], hasMore: false })
  const gallery = new URL(fetch.mock.calls[0].arguments[0], 'https://example.invalid')
  assert.equal(gallery.searchParams.get('folder'), folderId)
  assert.equal(gallery.searchParams.get('q'), '540')
  const page = await styleUnifyApi.list(signal, folderId, 25)
  assert.equal(page.items[0].folder_id, folderId)
  assert.equal(page.hasMore, true)
  const history = new URL(fetch.mock.calls[1].arguments[0], 'https://example.invalid')
  assert.equal(history.pathname, '/api/v1/style-unify/jobs')
  assert.deepEqual(Object.fromEntries(history.searchParams), { folder: folderId, offset: '25', limit: '25' })
  const legacyPage = await styleUnifyApi.list(signal, 'unfiled')
  assert.equal(legacyPage.items[0].folder_id, null)
  assert.equal(legacyPage.hasMore, true, 'a full legacy page still permits pagination')
  assert.match(fetch.mock.calls[2].arguments[0], /[?&]folder=unfiled(?:&|$)/)

  const payload = { sku_id: '540', reference_asset_id: 'reference', target_asset_ids: ['trial'], trial_asset_id: 'trial', requirements: '', confirm_same_product: false, folder_id: folderId }
  assert.equal((await styleUnifyApi.create(payload, newStyleIdempotencyKey())).folder_id, folderId)
  assert.deepEqual(JSON.parse(fetch.mock.calls[3].arguments[1].body), payload)

  assert.equal(await styleUnifyApi.move(secondFolderId, [fixture.id]), 1)
  assert.equal(await styleUnifyApi.move(null, [fixture.id]), 1)
  assert.deepEqual(fetch.mock.calls.slice(4, 6).map(({ arguments: [path, options] }) => [path, options.method, JSON.parse(options.body)]), [
    ['/api/v1/style-unify/jobs/folders', 'PUT', { folder_id: secondFolderId, job_ids: [fixture.id] }],
    ['/api/v1/style-unify/jobs/folders', 'PUT', { folder_id: null, job_ids: [fixture.id] }],
  ])
  await assert.rejects(() => styleUnifyApi.move(null, [fixture.id]), /不符合风格统一接口约定/)
  await assert.rejects(() => styleUnifyApi.move(null, Array(101).fill(fixture.id)), /1 至 100/)
  assert.equal(fetch.mock.calls.length, 7, 'out-of-limit requests are not sent')
})
