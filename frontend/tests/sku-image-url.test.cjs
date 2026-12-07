const assert = require('node:assert/strict')
const { test } = require('node:test')

const source = { document_id: 'catalog-1', sku_code: 'SKU-1', image_url: '/catalog.png', category: '服装' }

test('changing a catalog image URL detaches its source without replacing the selected SKU', async () => {
  const { manualProductImageFields, sourceProductFields } = await import('../src/lib/sku-options.ts')
  const sku = sourceProductFields(source)
  const updated = { ...sku, ...manualProductImageFields(sku, 'https://example.com/own.png') }
  assert.equal(updated.product_image_url, 'https://example.com/own.png')
  assert.equal(updated.source_product_id, null)
  assert.equal(updated.sku_id, source.sku_code)
  assert.equal(manualProductImageFields(sku, sku.product_image_url).source_product_id, source.document_id)
  assert.equal(manualProductImageFields(sku, '').source_product_id, null)
})
