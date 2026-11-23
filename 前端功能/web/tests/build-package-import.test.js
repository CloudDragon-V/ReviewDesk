import test from 'node:test'
import assert from 'node:assert/strict'
import { selectPythonFiles } from '../src/v3-utils.js'

const file = (path, size = 20) => ({ name: path.split('/').at(-1), webkitRelativePath: path, size })

test('business build packages are selected regardless of initialization-file order', () => {
  const paths = ['demo/main.py', 'demo/src/build/models.py', 'demo/src/build/__init__.py', 'demo/src/build/services/worker.py']
  for (const order of [paths, [...paths].reverse()]) {
    const selected = selectPythonFiles(order.map(path => file(path)), true)
    assert.equal(selected.root, 'demo')
    assert.deepEqual(selected.files.map(item => item.webkitRelativePath).sort(), [...paths].sort())
    assert.equal(selected.skipped, 0)
  }
})

test('package markers cannot bypass generated directories or excluded ancestors', () => {
  const kept = ['demo/main.py', 'demo/business/build/__init__.py', 'demo/business/build/models.py']
  const excluded = ['demo/build/lib/pkg/__init__.py', 'demo/build/lib/pkg/models.py',
    'demo/build/nested/build/__init__.py', 'demo/build/nested/build/models.py',
    'demo/node_modules/build/__init__.py', 'demo/node_modules/build/models.py',
    'demo/.hidden/build/__init__.py', 'demo/.hidden/build/models.py',
    'demo/pkg.egg-info/build/__init__.py', 'demo/pkg.egg-info/build/models.py',
    'demo/business/build/build/generated.py', 'demo/business/build/dist/generated.py',
    'demo/business/build/secrets.py', 'demo/dist/__init__.py', 'demo/dist/models.py']
  const selected = selectPythonFiles([...kept, ...excluded].map(path => file(path)), true)
  assert.deepEqual(selected.files.map(item => item.webkitRelativePath), kept)
  assert.equal(selected.skipped, excluded.length)
})

test('nested build packages are admitted only when every build ancestor has a marker', () => {
  const paths = ['demo/build/__init__.py', 'demo/build/inside/build/models.py', 'demo/build/inside/build/__init__.py']
  assert.equal(selectPythonFiles(paths.map(path => file(path)), true).files.length, 3)
  const noOuterMarker = ['demo/main.py', ...paths.slice(1)]
  assert.deepEqual(selectPythonFiles(noOuterMarker.map(path => file(path)), true).files.map(item => item.webkitRelativePath), ['demo/main.py'])
})

test('admitted build packages still obey file count and byte limits', () => {
  const marker = file('demo/build/__init__.py', 0)
  assert.throws(() => selectPythonFiles([marker, file('demo/build/huge.py', 262145)], true), /256 KiB/)
  assert.throws(() => selectPythonFiles([marker, ...Array.from({ length: 33 }, (_, i) => file(`demo/build/${i}.py`, 262144))], true), /8 MiB/)
  assert.equal(selectPythonFiles([marker, ...Array.from({ length: 1499 }, (_, i) => file(`demo/build/${i}.py`))], true).files.length, 1500)
  assert.throws(() => selectPythonFiles([marker, ...Array.from({ length: 1500 }, (_, i) => file(`demo/build/${i}.py`))], true), /1500/)
})

test('selecting build itself as the source root preserves its direct source paths', () => {
  const paths = ['build/models.py', 'build/__init__.py']
  const selected = selectPythonFiles(paths.map(path => file(path)), true)
  assert.equal(selected.root, 'build')
  assert.deepEqual(selected.files.map(item => item.webkitRelativePath), paths)
})
