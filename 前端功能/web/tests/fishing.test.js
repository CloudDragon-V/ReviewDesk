import test from 'node:test'
import assert from 'node:assert/strict'
import { catalog, qualities, drawCatch, recordCatch } from '../src/fishing.js'

function drawWith(...rolls) {
  return drawCatch(() => rolls.shift())
}

test('图鉴有一百种以上独立渔获，五种品质涵盖整张概率表', () => {
  assert.ok(catalog.length >= 100)
  assert.equal(new Set(catalog.map(item => item.id)).size, catalog.length)
  assert.equal(new Set(catalog.map(item => item.name)).size, catalog.length)
  assert.equal(qualities.length, 5)
  assert.equal(new Set(qualities.map(quality => quality.name)).size, 5)
  assert.equal(qualities.reduce((sum, quality) => sum + quality.weight, 0), 100)
  assert.deepEqual(new Set(catalog.map(item => item.quality)), new Set(qualities.map(quality => quality.id)))
  for (const item of catalog) {
    assert.ok(item.minSize > 0 && item.maxSize >= item.minSize, item.name)
    assert.ok(item.note && item.sprite && item.category && /^#[0-9a-f]{6}$/i.test(item.color), item.name)
  }
})

test('所有图鉴条目均能由实际收竿抽到，且品质抽选与品质内条目数无关', () => {
  let start = 0
  const catches = new Set()
  for (const quality of qualities) {
    const entries = catalog.filter(item => item.quality === quality.id)
    assert.ok(quality.weight > 0 && entries.length > 0)
    const qualityRoll = (start + quality.weight / 2) / 100
    for (const [i, item] of entries.entries()) {
      const itemRoll = (i + 0.5) / entries.length
      const caught = drawWith(qualityRoll, itemRoll, 0)
      assert.deepEqual(caught, { id: item.id, size: item.minSize })
      catches.add(caught.id)
      assert.equal(drawWith(qualityRoll, itemRoll, 0.999999).size, item.maxSize)
    }
    assert.equal(drawWith((start + 0.001) / 100, 0, 0).id, entries[0].id)
    assert.equal(drawWith((start + quality.weight - 0.001) / 100, 0.999999, 0).id, entries.at(-1).id)
    start += quality.weight
  }
  assert.equal(catches.size, catalog.length)
})

test('重复渔获保留个人最大尺寸、累计次数，旧图鉴可原样写入存档', () => {
  const first = recordCatch({}, { id: 'crucian', size: 12.1 })
  const second = recordCatch(first, { id: 'crucian', size: 10.2 })
  assert.deepEqual(first.crucian, { count: 1, best: 12.1 })
  assert.deepEqual(second.crucian, { count: 2, best: 12.1 })
  const saved = JSON.parse(JSON.stringify(second))
  const third = recordCatch(saved, { id: 'crucian', size: 18.3 })
  const fourth = recordCatch(third, { id: 'old-boot', size: 26.7 })
  assert.deepEqual(fourth, {
    crucian: { count: 3, best: 18.3 },
    'old-boot': { count: 1, best: 26.7 },
  })
})
