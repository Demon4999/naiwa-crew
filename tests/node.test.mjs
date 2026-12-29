import assert from 'node:assert/strict'
import { mkdtemp, mkdir, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import test from 'node:test'

import {
  apply,
  codeOutline,
  DEFAULT_ALLOWED_TOOLS,
  detectStack,
  installToolScope,
  projectScanTool,
  scanProject,
} from '../index.js'

async function fixture() {
  return mkdtemp(path.join(tmpdir(), 'dsh-agent-kit-'))
}

test('project_scan detects stack, keeps manifest previews bounded, and skips heavy dirs', async () => {
  const root = await fixture()
  try {
    await mkdir(path.join(root, 'src'))
    await mkdir(path.join(root, 'node_modules'))
    await writeFile(path.join(root, 'node_modules', 'noise.js'), '')
    await writeFile(
      path.join(root, 'package.json'),
      JSON.stringify({
        name: 'demo',
        version: '1.0.0',
        scripts: { test: 'node --test' },
        dependencies: Object.fromEntries(Array.from({ length: 30 }, (_, i) => [`dep-${i}`, '1.0.0'])),
      }),
    )
    const result = await scanProject(root, 10)
    assert.equal(result.stack, 'web')
    assert.match(result.build, /pnpm install/)
    assert.equal(result.manifests[0].file, 'package.json')
    assert.match(result.manifests[0].preview, /"name": "demo"/)
    assert.ok(result.manifests[0].preview.length <= 1500)
    assert.deepEqual(result.entries, ['package.json', 'src/'])
    assert.equal(await detectStack(root), 'web')
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('code_outline lists Python classes, methods, functions and line numbers', async () => {
  const root = await fixture()
  try {
    const file = path.join(root, 'sample.py')
    await writeFile(
      file,
      [
        'class Worker:',
        '    def run(self, value):',
        '        return value',
        '',
        'async def helper(a, b):',
        '    return a + b',
      ].join('\n'),
    )
    const result = await codeOutline(file)
    assert.equal(result.language, 'python')
    assert.deepEqual(
      result.items.map(({ type, line, name }) => ({ type, line, name })),
      [
        { type: 'class', line: 1, name: 'Worker' },
        { type: 'method', line: 2, name: 'run' },
        { type: 'function', line: 5, name: 'helper' },
      ],
    )
    assert.equal(result.items[1].depth, 1)
    assert.match(result.items[2].signature, /helper\(a, b\)/)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('code_outline lists JS/TS functions and classes with a result cap', async () => {
  const root = await fixture()
  try {
    const file = path.join(root, 'sample.ts')
    await writeFile(
      file,
      [
        'export function one(a: string) { return a }',
        'export const two = (x: number) => x + 1',
        'export class Demo {',
        '  method() { return 1 }',
        '}',
      ].join('\n'),
    )
    const result = await codeOutline(file, 2)
    assert.equal(result.total, 3)
    assert.equal(result.truncated, true)
    assert.equal(result.items.length, 2)
    assert.deepEqual(result.items.map((item) => item.name), ['one', 'two'])
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('code_outline rejects unsupported files', async () => {
  const root = await fixture()
  try {
    const file = path.join(root, 'notes.txt')
    await writeFile(file, 'hello')
    await assert.rejects(() => codeOutline(file), /暂不支持/)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('installToolScope allow-lists per Agent, keeps configured inherited tools, and updates on changes', () => {
  const available = [{ name: 'read' }, { name: 'project_scan' }, { name: 'web_fetch' }, { name: 'foreign' }]
  const calls = []
  const lifts = []
  const listeners = new Map()
  const cleanups = []
  const ctx = {
    tools: {
      getAll: () => available,
    },
    on: (event, handler) => listeners.set(event, handler),
    get: () => ({ list: () => [] }),
    effect: (fn) => cleanups.push(fn()),
  }
  const agent = {
    ctx: {
      tools: {
        restrict: (filter) => {
          calls.push(filter)
          return () => lifts.push(calls.at(-1)?.allow)
        },
      },
    },
  }
  const state = installToolScope(ctx, {
    allowedTools: ['read', 'project_scan', 'web_fetch', 'missing'],
    keepInherited: ['foreign_late*'],
  })
  listeners.get('agent/created')({ agent })
  assert.deepEqual(calls[0].allow, ['read', 'project_scan', 'web_fetch'])
  assert.equal(typeof listeners.get('tools/change'), 'function')
  assert.equal(typeof listeners.get('agent/disposed'), 'function')
  assert.equal(state.states.has(agent), true)

  available.push({ name: 'foreign_late' }, { name: 'foreign_ignored' })
  listeners.get('tools/change')()
  assert.deepEqual(calls.at(-1).allow, ['read', 'project_scan', 'web_fetch', 'foreign_late'])
  assert.equal(calls.length, 2)
  assert.equal(lifts.length, 1)
  listeners.get('tools/change')()
  assert.equal(calls.length, 2, 'an unchanged allow-list must not re-restrict the Agent')

  listeners.get('agent/disposed')({ agent })
  assert.equal(lifts.length, 2)
  assert.equal(state.states.has(agent), false)
  cleanups[0]()
})

test('apply installs per-Agent scoping and registers the two helper tools', () => {
  const registered = []
  const events = []
  const calls = []
  const listeners = new Map()
  const ctx = {
    tools: {
      getAll: () => [{ name: 'read' }, { name: 'foreign_tool' }],
      register: (tool) => {
        events.push(['register', tool.name])
        registered.push(tool)
        return () => {}
      },
    },
    on: (event, handler) => listeners.set(event, handler),
    get: () => ({ list: () => [] }),
    effect: () => {},
  }
  apply(ctx)
  assert.deepEqual(registered.map((tool) => tool.name), ['project_scan', 'code_outline'])
  assert.equal(typeof listeners.get('agent/created'), 'function')
  assert.equal(DEFAULT_ALLOWED_TOOLS.includes('read'), true)
  const agent = { ctx: { tools: { restrict: (filter) => { calls.push(filter); return () => {} } } } }
  listeners.get('agent/created')({ agent })
  assert.deepEqual(calls[0].allow, ['read'])
  assert.equal(projectScanTool().name, 'project_scan')
  assert.equal(projectScanTool().isConcurrencySafe({}), true)
})
