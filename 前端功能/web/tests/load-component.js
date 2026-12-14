import assert from 'node:assert/strict'
import fs from 'node:fs'
import { compileScript, parse } from '@vue/compiler-sfc'
import * as Vue from 'vue'
import * as VueSSR from 'vue/server-renderer'
import * as utils from '../src/utils.js'
import * as v3 from '../src/v3-utils.js'
import * as explorer from '../src/explorer-utils.js'
import * as labGraph from '../src/lab-graph.js'

const modules = { vue: Vue, 'vue/server-renderer': VueSSR, '../utils.js': utils,
  '../v3-utils.js': v3, '../explorer-utils.js': explorer, '../lab-graph.js': labGraph }

/** Compile the real component for SSR rendering or for exercising its setup handlers. */
export function component(name, ssr = true, id = name, inlineTemplate = ssr) {
  const file = new URL(`../src/components/${name}.vue`, import.meta.url)
  const { descriptor } = parse(fs.readFileSync(file, 'utf8'))
  const script = compileScript(descriptor, { id, inlineTemplate, templateOptions: { ssr } }).content
  const source = script.replace(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g, (_, bindings, module) => {
    assert.ok(Object.hasOwn(modules, module), `unsupported test import: ${module}`)
    return `const {${bindings.replace(/\s+as\s+/g, ':')}} = modules[${JSON.stringify(module)}]`
  }).replace(/import\s+(\w+)\s+from\s*['"]\.\/(\w+)\.vue['"]/g, (_, binding, child) =>
    `const ${binding} = component(${JSON.stringify(child)}, ${ssr}, ${JSON.stringify(child)}, ${inlineTemplate})`).replace('export default', 'return')
  return new Function('modules', 'component', source)(modules, component)
}
