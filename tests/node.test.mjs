import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { mkdtemp, mkdir, readFile, rm, stat, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import path from 'node:path'
import test from 'node:test'

import {
  apply,
  applyAndCheckTool,
  codeOutline,
  DEFAULT_ALLOWED_TOOLS,
  detectChecks,
  detectStack,
  finishGateTool,
  installToolScope,
  isTempArtifact,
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
    tools: {},
    on: (event, handler) => listeners.set(event, handler),
    get: () => ({ list: () => [] }),
    effect: (fn) => cleanups.push(fn()),
  }
  const agent = {
    ctx: {
      tools: {
        view: () => ({ restrictableNames: new Set(available.map((definition) => definition.name)) }),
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

test('triage and memory are bounded and read-only', async (t) => {
  const { taskTriage, projectMemoryTool } = await import('../index.js')
  const tasks = ['生产环境', '重构', '新增', '修复', '解释'].map(taskTriage)
  assert.equal(tasks.map((item) => item.level).join(''), 'SABCD')
  assert.ok(tasks.every((item) => item.reason && item.strategy && !item.subagent))
  const cwd = await fixture()
  t.after(() => rm(cwd, { recursive: true, force: true }))
  const exec = { agent: { session: { header: { cwd } } } }
  const file = path.join(cwd, '.dsh-project-memory.json')
  const read = () => projectMemoryTool().execute({}, exec)
  assert.equal((await read()).summary, '')
  await assert.rejects(stat(file), { code: 'ENOENT' })
  const raw = JSON.stringify({ stack: 'node', history: 'private', notes: 'x'.repeat(3000) })
  await writeFile(file, raw)
  const result = await read()
  assert.equal(result.summary.length, 2000)
  assert.match(result.summary, /node/)
  assert.doesNotMatch(result.summary, /private/)
  assert.equal(await readFile(file, 'utf8'), raw)
})

test('read_symbol resolves nested definitions and limits output', async (t) => {
  const { readSymbol } = await import('../index.js')
  const root = await fixture()
  t.after(() => rm(root, { recursive: true, force: true }))
  const py = path.join(root, 'a.py')
  await writeFile(py, 'class A:\n    def go(self):\n        return 1\nclass B:\n    def go(self):\n        return 2\n')
  await assert.rejects(readSymbol(py, 'go'), /同名/)
  await assert.rejects(readSymbol(py, 'none'), /未找到/)
  const item = await readSymbol(py, 'B.go')
  assert.deepEqual([item.start_line, item.end_line, item.symbol], [5, 6, 'B.go'])
  assert.match(item.content, /return 2/)
  for (const ext of ['js', 'ts']) {
    const file = path.join(root, `a.${ext}`)
    await writeFile(file, 'class A {\n  go() {\n    return { ok: true }\n  }\n  next() {}\n}')
    assert.equal((await readSymbol(file, 'A.go')).end_line, 4)
    assert.equal((await readSymbol(file, 'go', 1)).content, '  go() {')
  }
})

test('gate distinguishes missing checks and blocks consecutive failures across tools', async (t) => {
  const cwd = await fixture()
  t.after(() => rm(cwd, { recursive: true, force: true }))
  const exec = { agent: { session: { header: { cwd } } } }
  const gate = finishGateTool()
  const empty = await gate.execute({}, exec)
  assert.equal(empty.status, 'no_checks')
  assert.equal(empty.passed, false)
  await writeFile(path.join(cwd, 'file'), 'a')
  const commands = ['node -e "process.exit(2)"']
  const edits = [{ path: 'file', old_string: 'a', new_string: 'b' }]
  assert.equal((await applyAndCheckTool().execute({ edits, commands }, exec)).commands[0].exit, 2)
  const blocked = await gate.execute({ commands }, exec)
  assert.equal(blocked.status, 'failed')
  assert.match(blocked.checks[0].output, /跳过/)
  assert.equal((await gate.execute({ commands: ['node -v'] }, exec)).status, 'passed')
})

test('apply installs per-Agent scoping and registers the preset tools', () => {
  const registered = []
  const events = []
  const calls = []
  const listeners = new Map()
  const ctx = {
    tools: {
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
  assert.deepEqual(registered.map((tool) => tool.name), [
    'project_scan', 'code_outline', 'apply_and_check', 'finish_gate', 'task_triage', 'project_memory', 'read_symbol',
  ])
  assert.ok(registered.every(({ name }) => DEFAULT_ALLOWED_TOOLS.includes(name)))
  assert.equal(typeof listeners.get('agent/created'), 'function')
  assert.equal(DEFAULT_ALLOWED_TOOLS.includes('read'), true)
  const agent = {
    ctx: {
      tools: {
        view: () => ({ restrictableNames: new Set(['read', 'foreign_tool']) }),
        restrict: (filter) => { calls.push(filter); return () => {} },
      },
    },
  }
  listeners.get('agent/created')({ agent })
  assert.deepEqual(calls[0].allow, ['read'])
  assert.equal(projectScanTool().name, 'project_scan')
  assert.equal(projectScanTool().isConcurrencySafe({}), true)
})

test('installToolScope falls back to schemas() and skips an empty allow-list', () => {
  const calls = []
  const listeners = new Map()
  const ctx = {
    tools: {},
    on: (event, handler) => listeners.set(event, handler),
    get: () => ({ list: () => [] }),
    effect: () => {},
  }
  const agent = {
    ctx: {
      tools: {
        schemas: () => [{ name: 'read' }, { name: 'unknown_tool' }],
        restrict: (filter) => { calls.push(filter); return () => {} },
      },
    },
  }
  installToolScope(ctx, { allowedTools: ['read', 'missing'] })
  listeners.get('agent/created')({ agent })
  assert.deepEqual(calls[0].allow, ['read'])

  const emptyAgent = {
    ctx: {
      tools: {
        schemas: () => [{ name: 'other' }],
        restrict: (filter) => { calls.push(filter); return () => {} },
      },
    },
  }
  listeners.get('agent/created')({ agent: emptyAgent })
  assert.equal(calls.length, 1, 'an allow-list matching nothing must not install an empty mask')
})

test('installToolScope retries after dropping unknown names rejected by restrict()', () => {
  const calls = []
  const listeners = new Map()
  const ctx = {
    tools: {},
    on: (event, handler) => listeners.set(event, handler),
    get: () => ({ list: () => [] }),
    effect: () => {},
  }
  const agent = {
    ctx: {
      tools: {
        view: () => ({ restrictableNames: new Set(['read', 'subagent']) }),
        restrict: (filter) => {
          calls.push(filter)
          if (filter.allow.includes('subagent')) {
            throw new Error('tools.restrict() names unknown global tool "subagent"; known global tools: read')
          }
          return () => {}
        },
      },
    },
  }
  installToolScope(ctx, { allowedTools: ['read', 'subagent'] })
  listeners.get('agent/created')({ agent })
  assert.deepEqual(calls[0].allow, ['read', 'subagent'])
  assert.deepEqual(calls[1].allow, ['read'])
})

test('installToolScope reads getAll(agent) so preset-layer tools are seen', () => {
  const calls = []
  const seen = []
  const listeners = new Map()
  const ctx = {
    tools: {},
    on: (event, handler) => listeners.set(event, handler),
    get: () => ({ list: () => [] }),
    effect: () => {},
  }
  const agent = {
    ctx: {
      tools: {
        getAll: (scope) => {
          seen.push(scope)
          return [{ name: 'read' }, { name: 'pwsh' }, { name: 'mcp__ashareapi__quote' }]
        },
        restrict: (filter) => { calls.push(filter); return () => {} },
      },
    },
  }
  installToolScope(ctx, { allowedTools: ['read', 'pwsh'] })
  listeners.get('agent/created')({ agent })
  assert.equal(seen[0], agent)
  assert.deepEqual(calls[0].allow, ['read', 'pwsh'])
})

function execIn(cwd) {
  return { agent: { session: { header: { cwd } } } }
}

test('apply_and_check applies edits in order and reports command summaries', async () => {
  const root = await fixture()
  try {
    await writeFile(path.join(root, 'a.txt'), 'foo\nbar\nfoo\n')
    const tool = applyAndCheckTool()
    const result = await tool.execute(
      {
        edits: [{ path: 'a.txt', old_string: 'foo', new_string: 'baz' }],
        commands: ['node -v'],
        tail_lines: 5,
      },
      execIn(root),
    )
    assert.equal(result.edits.length, 1)
    assert.equal(result.edits[0].hits, 2)
    assert.equal(result.edits[0].ok, true)
    assert.equal(result.commands[0].exit, 0)
    assert.equal(result.stopped, false)
    const body = await readFile(path.join(root, 'a.txt'), 'utf8')
    assert.equal(body, 'baz\nbar\nfoo\n', '默认只替换第一处')
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('apply_and_check edits by line number: replace, insert, and skip drifted ranges', async () => {
  const root = await fixture()
  try {
    await writeFile(path.join(root, 'c.txt'), 'one\ntwo\nthree\nfour\n')
    const tool = applyAndCheckTool()
    const result = await tool.execute(
      {
        edits: [
          { path: 'c.txt', start_line: 2, end_line: 2, new_string: 'TWO' },
          { path: 'c.txt', start_line: 4, end_line: 4, new_string: 'FOUR-A\nFOUR-B' },
          { path: 'c.txt', start_line: 1, end_line: 1, new_string: 'zero', expect: 'one' },
          { path: 'c.txt', start_line: 1, end_line: 1, new_string: 'oops', expect: '不存在的片段' },
          { path: 'c.txt', start_line: 99, end_line: 99, new_string: 'x' },
        ],
      },
      execIn(root),
    )
    assert.deepEqual(result.edits.map((edit) => edit.ok), [true, true, true, false, false])
    assert.equal(result.edits[0].mode, 'lines')
    assert.equal(result.edits[0].replaced, '2-2')
    assert.equal(result.edits[3].ok, false, 'expect 不匹配时跳过')
    assert.equal(result.edits[4].ok, false, '越界行号跳过')
    const body = await readFile(path.join(root, 'c.txt'), 'utf8')
    assert.equal(body, 'zero\nTWO\nthree\nFOUR-A\nFOUR-B\n')
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('apply_and_check applies same-file line edits bottom-up and writes once', async () => {
  const root = await fixture()
  try {
    await writeFile(path.join(root, 'd.txt'), 'a\nb\nc\nd\ne\n')
    const tool = applyAndCheckTool()
    const result = await tool.execute(
      {
        edits: [
          { path: 'd.txt', start_line: 2, end_line: 2, new_string: 'B1\nB2\nB3' },
          { path: 'd.txt', start_line: 4, end_line: 4, new_string: 'D' },
        ],
      },
      execIn(root),
    )
    assert.deepEqual(result.edits.map((edit) => edit.ok), [true, true])
    const body = await readFile(path.join(root, 'd.txt'), 'utf8')
    assert.equal(body, 'a\nB1\nB2\nB3\nc\nD\ne\n', '行号以原文件为准，倒序应用避免漂移')
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('apply_and_check rejects mixing line and text modes in one file', async () => {
  const root = await fixture()
  try {
    await writeFile(path.join(root, 'e.txt'), 'x\ny\n')
    const tool = applyAndCheckTool()
    await assert.rejects(
      () =>
        tool.execute(
          {
            edits: [
              { path: 'e.txt', start_line: 1, end_line: 1, new_string: 'X' },
              { path: 'e.txt', old_string: 'y', new_string: 'Y' },
            ],
          },
          execIn(root),
        ),
      /不要混用/,
    )
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('apply_and_check stops after a failing command and flags misses', async () => {
  const root = await fixture()
  try {
    await writeFile(path.join(root, 'b.txt'), 'hello\n')
    const tool = applyAndCheckTool()
    const result = await tool.execute(
      {
        edits: [
          { path: 'b.txt', old_string: 'hello', new_string: 'hi', replace_all: true },
          { path: 'b.txt', old_string: '不存在的原文', new_string: 'x' },
        ],
        commands: ['node --flag-that-does-not-exist', 'node -v'],
      },
      execIn(root),
    )
    assert.equal(result.edits[0].ok, true)
    assert.equal(result.edits[1].ok, false)
    assert.equal(result.edits[1].hits, 0)
    assert.equal(result.commands.length, 1, '失败后不再跑后续命令')
    assert.notEqual(result.commands[0].exit, 0)
    assert.equal(result.stopped, true)
    assert.equal(result.skippedCommands, 1)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('finish_gate runs checks, cleans untracked temp files, and lists new files', async () => {
  const root = await fixture()
  try {
    execFileSync('git', ['init', '-q'], { cwd: root })
    await writeFile(path.join(root, 'keep.txt'), 'ok')
    await writeFile(path.join(root, 'newfile.md'), 'doc')
    await writeFile(path.join(root, 'debug.log'), 'noise')
    await writeFile(path.join(root, 'out.tmp'), 'noise')
    const tool = finishGateTool()
    const result = await tool.execute({ commands: ['node -v'] }, execIn(root))
    assert.equal(result.passed, true)
    assert.equal(result.git, true)
    assert.deepEqual(result.cleaned.map((item) => item.path).sort(), ['debug.log', 'out.tmp'])
    assert.deepEqual(result.untracked.sort(), ['keep.txt', 'newfile.md'])
    await assert.rejects(stat(path.join(root, 'out.tmp')), '临时文件应被删除')
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('finish_gate reports failed checks and cleans temp files outside git', async () => {
  const root = await fixture()
  try {
    await writeFile(path.join(root, 'a.tmp'), 'x')
    await writeFile(path.join(root, 'note.bak'), 'x')
    const tool = finishGateTool()
    const result = await tool.execute({ commands: ['node --flag-that-does-not-exist'] }, execIn(root))
    assert.equal(result.passed, false)
    assert.equal(result.git, false)
    assert.equal(result.cleaned.length, 2)
    assert.equal(result.checks.length, 1)
    assert.notEqual(result.checks[0].exit, 0)
    await assert.rejects(stat(path.join(root, 'a.tmp')))
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('detectChecks finds npm test and pytest markers; isTempArtifact matches temp names', async () => {
  const root = await fixture()
  try {
    await writeFile(path.join(root, 'package.json'), JSON.stringify({ scripts: { test: 'node --test' } }))
    await mkdir(path.join(root, 'tests'))
    assert.deepEqual(await detectChecks(root), ['npm test --silent', 'python -m pytest -q'])
    assert.equal(isTempArtifact('a.log'), true)
    assert.equal(isTempArtifact('a.js'), false)
  } finally {
    await rm(root, { recursive: true, force: true })
  }
})

test('client bundle is wired for the web module loader and renders mermaid', async () => {
  const pkg = JSON.parse(await readFile(new URL('../package.json', import.meta.url), 'utf8'))
  assert.equal(pkg.exports['./client'], './client.js')
  assert.equal(pkg.dsh.client.platform, 'web')
  assert.equal(pkg.files.includes('client.js'), true)
  const src = await readFile(new URL('../client.js', import.meta.url), 'utf8')
  assert.match(src, /window\.__ModuleLoader__\.load\(/)
  assert.match(src, /id:\s*'naiwa-crew'/)
  assert.match(src, /mermaid/i)
  assert.match(src, /ctrlKey/)
  assert.match(src, /wheel/)
  assert.match(src, /mousedown/)
  assert.match(src, /compact/)
})
