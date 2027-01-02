/**
 * DSH preset-scoped plugin for the 奶娃搬砖队 bundle.
 *
 * Mounted inside the preset (not as a global row), this plugin:
 * 1. restricts every tool inherited from Host plugins, so a mode's first
 *    request carries only its own declared tools instead of unrelated MCP and
 *    marketplace tool catalogs;
 * 2. registers two small read-only helpers adapted from the Python backend:
 *    `project_scan` and `code_outline`.
 *
 * The plugin deliberately has no runtime imports beyond Node built-ins, so it
 * keeps working when installed from a packed tarball or a linked directory.
 */

import { execFile } from 'node:child_process'
import { readFile, readdir, stat, unlink, writeFile } from 'node:fs/promises'
import path from 'node:path'

export const name = 'naiwa-crew-naiwa'
export const inject = ['tools']

const IGNORE_DIRS = new Set([
  '.git', '.hg', '.svn', 'node_modules', '__pycache__', '.venv', 'venv',
  'dist', 'build', '.idea', '.gradle', 'oh_modules', '.next', '.pytest_cache',
])

export const STACK_MANIFESTS = {
  android: ['settings.gradle', 'settings.gradle.kts', 'build.gradle', 'build.gradle.kts', 'AndroidManifest.xml'],
  ios: ['Podfile', 'Package.swift', 'Info.plist'],
  harmony: ['oh-package.json5', 'build-profile.json5', 'module.json5', 'hvigorfile.ts'],
  web: ['package.json', 'vite.config.ts', 'next.config.js', 'tsconfig.json'],
  python: ['pyproject.toml', 'requirements.txt', 'setup.py'],
  rust: ['Cargo.toml'],
  go: ['go.mod'],
}

export const BUILD_HINTS = {
  android: 'gradlew assembleDebug',
  ios: 'xcodebuild -scheme <scheme> build',
  harmony: 'hvigorw assembleHap',
  web: 'pnpm install && pnpm build',
  python: 'python -m pytest',
  rust: 'cargo build',
  go: 'go build ./...',
}

const JS_EXTENSIONS = new Set(['.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx'])

export function sessionCwd(exec) {
  const cwd = exec?.agent?.session?.header?.cwd
  return typeof cwd === 'string' && cwd ? cwd : process.cwd()
}

export async function detectStack(root) {
  let names
  try {
    names = new Set(await readdir(root))
  } catch {
    return 'unknown'
  }
  for (const [stack, manifests] of Object.entries(STACK_MANIFESTS)) {
    for (const manifest of manifests) {
      if (manifest.startsWith('*')) {
        if ([...names].some((name) => name.endsWith(manifest.slice(1)))) return stack
      } else if (names.has(manifest)) {
        return stack
      }
    }
  }
  return 'unknown'
}

async function compactJson(file, limit) {
  const raw = await readFile(file, 'utf8')
  if (file.toLowerCase().endsWith('.json')) {
    try {
      const data = JSON.parse(raw)
      if (data && typeof data === 'object' && !Array.isArray(data)) {
        const keep = {}
        for (const key of ['name', 'version', 'dependencies', 'devDependencies', 'scripts', 'main']) {
          if (key in data) keep[key] = data[key]
        }
        if (keep.devDependencies && typeof keep.devDependencies === 'object') {
          keep.devDependencies = Object.keys(keep.devDependencies).slice(0, 15)
        }
        if (keep.dependencies && typeof keep.dependencies === 'object') {
          keep.dependencies = Object.keys(keep.dependencies).slice(0, 20)
        }
        return JSON.stringify(keep, null, 2).slice(0, limit)
      }
    } catch {
      // Non-JSON or JSONC manifests still get a bounded raw preview.
    }
  }
  return raw.slice(0, limit)
}

export async function scanProject(root, maxEntries = 40) {
  const stack = await detectStack(root)
  const manifests = []
  for (const manifest of STACK_MANIFESTS[stack] ?? []) {
    if (manifest.startsWith('*')) continue
    const file = path.join(root, manifest)
    let info
    try {
      info = await stat(file)
    } catch {
      continue
    }
    if (!info.isFile()) continue
    const limit = manifest.endsWith('.json') ? 1500 : 1200
    try {
      manifests.push({ file: manifest, preview: await compactJson(file, limit) })
    } catch {
      // A manifest that disappears or is unreadable is listed only when read.
    }
  }

  const entries = []
  try {
    const dirents = await readdir(root, { withFileTypes: true })
    dirents.sort((a, b) => a.name.localeCompare(b.name))
    for (const entry of dirents) {
      if (IGNORE_DIRS.has(entry.name)) continue
      entries.push(entry.name + (entry.isDirectory() ? '/' : ''))
      if (entries.length >= maxEntries) break
    }
  } catch {
    // Leave entries empty; the caller still gets the detected stack.
  }

  return {
    stack,
    build: BUILD_HINTS[stack] ?? '',
    manifests,
    entries,
    hint: '先看清单和工作区结构，只读取与任务相关的文件，不要整目录读。',
  }
}

function outlinePython(source) {
  const items = []
  const classStack = []
  const lines = source.split(/\r?\n/)
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index]
    if (!line.trim()) continue
    const indent = line.match(/^\s*/)?.[0].length ?? 0
    while (classStack.length && indent <= classStack[classStack.length - 1].indent) classStack.pop()

    const cls = line.match(/^\s*class\s+([A-Za-z_]\w*)\s*(\([^)]*\))?\s*:/)
    if (cls) {
      items.push({
        type: 'class',
        line: index + 1,
        name: cls[1],
        signature: `${cls[1]}${cls[2] ?? ''}`,
        depth: classStack.length,
      })
      classStack.push({ indent, name: cls[1] })
      continue
    }

    const fn = line.match(/^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)\s*(\([^)]*\))?\s*(?:->\s*[^:]+)?\s*:/)
    if (fn) {
      const depth = classStack.length
      const signature = `${fn[1]}${fn[2] ?? '()'}`
      items.push({
        type: depth > 0 ? 'method' : 'function',
        line: index + 1,
        name: fn[1],
        signature: signature.slice(0, 180),
        ...(depth > 0 ? { depth } : {}),
      })
    }
  }
  return items
}

function outlineJavaScript(source) {
  const items = []
  const classRe = /^\s*(?:export\s+(?:default\s+)?)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)/
  const functionRe = /^\s*(?:export\s+(?:default\s+)?)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)\s*\(([^)]*)\)/
  const arrowRe = /^\s*(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:\(([^)]*)\)|([A-Za-z_$][\w$]*))\s*=>/
  const lines = source.split(/\r?\n/)
  for (let index = 0; index < lines.length; index++) {
    const line = lines[index]
    let match = line.match(classRe)
    if (match) {
      items.push({ type: 'class', line: index + 1, name: match[1], signature: `class ${match[1]}` })
      continue
    }
    match = line.match(functionRe)
    if (match) {
      items.push({ type: 'function', line: index + 1, name: match[1], signature: `${match[1]}(${match[2].trim()})`.slice(0, 180) })
      continue
    }
    match = line.match(arrowRe)
    if (match) {
      items.push({ type: 'function', line: index + 1, name: match[1], signature: `${match[1]}(${(match[2] ?? match[3] ?? '').trim()}) =>` })
    }
  }
  return items
}

async function loadOutline(file) {
  const extension = path.extname(file).toLowerCase()
  if (extension !== '.py' && !JS_EXTENSIONS.has(extension)) {
    throw new Error(`暂不支持 ${extension || '无扩展名'} 文件；支持 .py / .js / .jsx / .mjs / .cjs / .ts / .tsx`)
  }
  const info = await stat(file)
  if (!info.isFile()) throw new Error(`不是普通文件：${file}`)
  if (info.size > 2_000_000) throw new Error(`文件过大（${info.size} 字节），请缩小范围后再试`)
  const source = await readFile(file, 'utf8')
  const items = extension === '.py' ? outlinePython(source) : outlineJavaScript(source)
  return { extension, items, source }
}

export async function codeOutline(file, maxItems = 60) {
  const { extension, items } = await loadOutline(file)
  const limit = Math.max(1, Math.min(200, Math.trunc(maxItems)))
  return {
    language: extension === '.py' ? 'python' : 'javascript',
    items: items.slice(0, limit),
    total: items.length,
    truncated: items.length > limit,
  }
}

function symbolEnd(lines, start, python) {
  const indent = lines[start].search(/\S/)
  let end = start + 1
  let depth = 0
  let opened = false
  for (let i = start; i < lines.length; i++) {
    const line = lines[i]
    if (!line.trim()) continue
    if (i > start && !opened && line.search(/\S/) <= indent && (python || !line.trimStart().startsWith('{'))) break
    end = i + 1
    if (python) continue
    const code = line.replace(/"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|\/\/.*$/g, '')
    for (const brace of code.match(/[{}]/g) ?? []) {
      if (brace === '{') opened = true
      depth += brace === '{' ? 1 : -1
    }
    if (opened && depth <= 0) break
  }
  return end
}

export async function readSymbol(file, name, maxLines = 120) {
  const { source, extension, items } = await loadOutline(file)
  const lines = source.split(/\r?\n/)
  const python = extension === '.py'
  if (!python) {
    const method = /^\s*(?:(?:public|private|protected|static|async|override|get|set)\s+)*(?!if\b|for\b|while\b|switch\b|catch\b)([\w$]+)\s*\([^)]*\)\s*(?::[^{]+)?\{/
    lines.forEach((line, index) => {
      const match = line.match(method)
      if (match) items.push({ type: 'method', name: match[1], line: index + 1 })
    })
    items.sort((a, b) => a.line - b.line)
  }
  const parents = []
  const matches = []
  for (const item of items) {
    while (parents.length && parents.at(-1).end < item.line) parents.pop()
    const qualified = [...parents.map((parent) => parent.name), item.name].join('.')
    const end = symbolEnd(lines, item.line - 1, python)
    if (qualified === name || qualified.endsWith(`.${name}`)) matches.push({ item, qualified, end })
    if (end > item.line) parents.push({ name: item.name, end })
  }
  const exact = matches.filter((entry) => entry.qualified === name)
  const candidates = exact.length ? exact : matches
  if (!candidates.length) throw new Error(`未找到符号：${name}`)
  if (candidates.length > 1) throw new Error(`同名符号，请指定限定名：${candidates.slice(0, 8).map((m) => m.qualified).join(', ')}`)
  const { item, qualified, end } = candidates[0]
  const last = Math.min(end, item.line - 1 + integer(maxLines, 120, 1, 400))
  return { path: file, symbol: qualified, start_line: item.line, end_line: last,
    content: lines.slice(item.line - 1, last).join('\n'), truncated: last < end }
}

export function taskTriage(task) {
  const rules = [
    ['S', /生产环境|删库|不可逆|production/i, '先核对影响、授权和回滚方案'],
    ['A', /跨模块|架构|迁移|重构|refactor/i, '拆分范围，分阶段验证'],
    ['B', /实现|新增|多文件|功能|feature/i, '列清单，逐项实现和验证'],
    ['C', /修复|修改|调整|补测试|fix|bug/i, '局部修改并跑针对性测试'],
  ]
  for (const [level, pattern, strategy] of rules) {
    const hit = task.match(pattern)
    if (hit) return { level, reason: `命中「${hit[0]}」`, strategy, subagent: false }
  }
  return { level: 'D', reason: '未发现明确改动信号', strategy: '直接回答或只读核实', subagent: false }
}

export function taskTriageTool() {
  return {
    name: 'task_triage', description: '按任务描述建议 S/A/B/C/D 等级与执行方式，不启动子智能体。',
    parameters: { type: 'object', properties: { task: { type: 'string' } }, required: ['task'], additionalProperties: false },
    output: jsonOutput, isConcurrencySafe: () => true,
    async execute({ task }) { return taskTriage(task) },
  }
}

export function projectMemoryTool() {
  return {
    name: 'project_memory', description: '只读会话根目录的项目摘要，缺失时返回空摘要。',
    parameters: { type: 'object', properties: {}, additionalProperties: false },
    output: jsonOutput, isConcurrencySafe: () => true,
    async execute(_args, exec) {
      const file = path.join(sessionCwd(exec), '.dsh-project-memory.json')
      let data
      try {
        data = JSON.parse(await readFile(file, 'utf8'))
      } catch (error) {
        if (error.code === 'ENOENT') return { summary: '', truncated: false }
        throw error
      }
      const summary = ['stack', 'commands', 'rules', 'decisions', 'notes']
        .filter((key) => data?.[key] != null)
        .map((key) => `${key}: ${JSON.stringify(data[key])}`).join('\n')
      return { summary: summary.slice(0, 2000), truncated: summary.length > 2000 }
    },
  }
}

export function readSymbolTool() {
  return {
    name: 'read_symbol', description: '读取 Python/JS/TS 符号，重名时用 Class.method。',
    parameters: {
      type: 'object', required: ['path', 'name'], additionalProperties: false,
      properties: { path: { type: 'string' }, name: { type: 'string' }, max_lines: { type: 'integer' } },
    },
    output: jsonOutput, isConcurrencySafe: () => true,
    async execute(args, exec) {
      return readSymbol(path.resolve(sessionCwd(exec), args.path), args.name.trim(), args.max_lines)
    },
  }
}

function integer(value, fallback, min, max) {
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return fallback
  return Math.max(min, Math.min(max, Math.trunc(parsed)))
}

function shellCommand(command, timeoutMs, cwd) {
  const win = process.platform === 'win32'
  const exe = win ? (process.env.ComSpec || 'cmd.exe') : '/bin/sh'
  const args = win ? ['/d', '/s', '/c', command] : ['-c', command]
  return new Promise((resolve) => {
    const started = Date.now()
    execFile(
      exe,
      args,
      { timeout: timeoutMs, maxBuffer: 8 * 1024 * 1024, windowsHide: true, windowsVerbatimArguments: win, ...(cwd ? { cwd } : {}) },
      (error, stdout, stderr) => {
        resolve({
          code: error && typeof error.code === 'number' ? error.code : error ? 1 : 0,
          stdout: stdout ?? '',
          stderr: stderr ?? '',
          ms: Date.now() - started,
        })
      },
    )
  })
}

const lastFailure = new WeakMap()

async function runCheck(command, timeoutMs, cwd, session) {
  const key = `${cwd}\0${command.trim()}`
  if (lastFailure.get(session) === key) {
    return { code: null, ms: 0, stdout: '已跳过上次失败的命令，请先修复或更换验证方式。', skipped: true }
  }
  const result = await shellCommand(command, timeoutMs, cwd)
  if (result.code === 0) lastFailure.delete(session)
  else lastFailure.set(session, key)
  return result
}

function tail(text, lines) {
  const all = text.replace(/\s+$/, '').split(/\r?\n/)
  const kept = all.slice(-lines).join('\n')
  return { tail: kept, droppedBytes: Math.max(0, text.length - kept.length) }
}

/**
 * 一次往返完成「批量改文件 + 依次跑验证」。
 *
 * 存在意义只有一个：省往返。模型本来要「改三处 → 跑测试 → 看日志」，那是
 * 四到八次工具往返，每次都要把整段上下文重发一遍；折叠成一次调用后，中间的
 * diff 与完整日志留在本地，只把命中情况和命令尾部回灌上下文。
 *
 * 不适用于需要边看结果边决定下一步的场景——那时拆开单独调更好。
 */
export function applyAndCheckTool() {
  return {
    name: 'apply_and_check',
    description:
      '批量执行：按顺序应用多处改动，再依次运行校验命令，只返回摘要。改动两种写法——按行替换（给 start_line/end_line + 替换后片段，推荐，比贴整段原文省很多 token）或按原文替换（给 old_string）。按行模式下所有行号都以**改动前的原文件**为准，同一文件内的多处改动会自动倒序应用，不必自己折算行数变化；给 expect 片段可在行号漂移时跳过而非改坏文件。同一文件不要混用两种模式。任一命令非零退出即停止后续。适合「改法已定、需要立刻验证」的场景；需要根据中间结果改变策略时不要用它。',
    parameters: {
      type: 'object',
      properties: {
        edits: {
          type: 'array',
          description:
            '按顺序应用的改动。每个元素二选一：按行替换（给 start_line/end_line，推荐，省 token）或按原文替换（给 old_string）。',
          items: {
            type: 'object',
            properties: {
              path: { type: 'string', description: '文件路径，相对路径按会话工作目录解析' },
              start_line: { type: 'integer', description: '按行模式：起始行号，1 起算，与 read 输出的行号一致' },
              end_line: {
                type: 'integer',
                description: '按行模式：结束行号（含）。等于 start_line - 1 表示在该行前插入，不删除任何行',
              },
              new_string: { type: 'string', description: '替换成的文本，空字符串表示删除' },
              expect: {
                type: 'string',
                description: '按行模式可选：被替换区间里必须出现的片段，用于确认行号没漂；不匹配则跳过该处',
              },
              old_string: { type: 'string', description: '按原文模式：要被替换的原文' },
              replace_all: { type: 'boolean', description: '按原文模式：是否替换全部匹配，默认只替换第一处' },
            },
            required: ['path', 'new_string'],
            additionalProperties: false,
          },
        },
        commands: {
          type: 'array',
          description: '替换完成后依次运行的命令；任一非零退出即停止后续命令',
          items: { type: 'string' },
        },
        tail_lines: { type: 'integer', description: '每条命令保留末尾多少行输出（1–80，默认 20）' },
        timeout_ms: { type: 'integer', description: '单条命令超时毫秒（1000–600000，默认 120000）' },
      },
      required: ['edits'],
      additionalProperties: false,
    },
    output: jsonOutput,
    isConcurrencySafe: () => false,
    async execute(args, exec) {
      const cwd = sessionCwd(exec)
      const keep = integer(args.tail_lines, 20, 1, 80)
      const timeoutMs = integer(args.timeout_ms, 120000, 1000, 600000)
      const edits = Array.isArray(args.edits) ? args.edits : []
      const commands = Array.isArray(args.commands) ? args.commands : []
      if (edits.length === 0) throw new Error('edits 不能为空')
      if (edits.length > 50) throw new Error('一次最多 50 处替换，请拆开')

      const editResults = []
      const byFile = new Map()
      for (let index = 0; index < edits.length; index += 1) {
        const edit = edits[index]
        const rel = typeof edit.path === 'string' ? edit.path.trim() : ''
        if (!rel) throw new Error('edits[].path 必须是非空字符串')
        const file = path.resolve(cwd, rel)
        const isLine = Number.isInteger(edit.start_line)
        if (!isLine && (typeof edit.old_string !== 'string' || edit.old_string === '')) {
          throw new Error(`edits[${rel}] 需要 start_line 或非空 old_string`)
        }
        if (!byFile.has(file)) byFile.set(file, { rel, line: [], text: [] })
        const bucket = byFile.get(file)
        if (isLine) {
          const start = edit.start_line
          const end = Number.isInteger(edit.end_line) ? edit.end_line : start
          if (start < 1) throw new Error(`edits[${rel}] 的 start_line 必须大于等于 1`)
          if (end < start - 1) throw new Error(`edits[${rel}] 的 end_line 不能小于 start_line - 1`)
          bucket.line.push({ index, edit, start, end, from: Math.max(end, start - 1) })
        } else {
          bucket.text.push({ index, edit })
        }
      }

      for (const [file, bucket] of byFile) {
        if (bucket.line.length > 0 && bucket.text.length > 0) {
          throw new Error(`edits[${bucket.rel}] 同一文件里不要混用按行与按原文两种模式，统一成一种`)
        }
        const before = await readFile(file, 'utf8')
        let content = before

        if (bucket.text.length > 0) {
          for (const { index, edit } of bucket.text) {
            const hits = content.split(edit.old_string).length - 1
            if (hits === 0) {
              editResults[index] = { path: file, mode: 'text', hits: 0, ok: false, note: '原文未命中，文件未改动' }
              continue
            }
            content = edit.replace_all
              ? content.split(edit.old_string).join(edit.new_string)
              : content.replace(edit.old_string, edit.new_string)
            editResults[index] = { path: file, mode: 'text', hits, ok: true }
          }
        } else {
          let lines = before.split('\n')
          const ordered = [...bucket.line].sort((a, b) => b.start - a.start)
          for (const { index, edit, start, end, from } of ordered) {
            if (start > lines.length + 1) {
              editResults[index] = { path: file, mode: 'lines', ok: false, note: `文件共 ${lines.length} 行，起始行 ${start} 越界，未改动` }
              continue
            }
            const slice = lines.slice(start - 1, from).join('\n')
            if (typeof edit.expect === 'string' && edit.expect.trim() !== '' && !slice.includes(edit.expect)) {
              editResults[index] = { path: file, mode: 'lines', ok: false, note: `第 ${start}-${end} 行没有 expect 片段，行号可能已漂移，已跳过` }
              continue
            }
            const insert = edit.new_string === '' ? [] : String(edit.new_string).split('\n')
            lines = [...lines.slice(0, start - 1), ...insert, ...lines.slice(from)]
            editResults[index] = { path: file, mode: 'lines', ok: true, replaced: `${start}-${end}`, lines: insert.length }
          }
          content = lines.join('\n')
        }

        if (content !== before) {
          await writeFile(file, content, 'utf8')
          lastFailure.delete(exec?.agent?.session ?? exec ?? this)
        }
      }
      const applied = editResults.filter(Boolean)

      const results = []
      let stopped = false
      for (const command of commands) {
        if (typeof command !== 'string' || !command.trim()) continue
        const run = await runCheck(command, timeoutMs, cwd, exec?.agent?.session ?? exec ?? this)
        const out = tail(`${run.stdout}${run.stderr ? `\n${run.stderr}` : ''}`, keep)
        results.push({
          command,
          exit: run.code,
          ms: run.ms,
          output: out.tail,
          droppedBytes: out.droppedBytes,
        })
        if (run.code !== 0) {
          stopped = true
          break
        }
      }

      return {
        edits: applied,
        commands: results,
        stopped,
        skippedCommands: stopped ? commands.length - results.length : 0,
      }
    },
  }
}

const TEMP_SUFFIXES = ['.tmp', '.bak', '.orig', '.log', '.swp', '.swo']
const TEMP_NAMES = new Set(['.DS_Store', 'Thumbs.db', 'desktop.ini'])

export function isTempArtifact(name) {
  if (TEMP_NAMES.has(name)) return true
  if (name.endsWith('~')) return true
  const lower = name.toLowerCase()
  return TEMP_SUFFIXES.some((suffix) => lower.endsWith(suffix))
}

async function walkFiles(root, rel = '', depth = 0, out = []) {
  if (depth > 6) return out
  let dirents
  try {
    dirents = await readdir(path.join(root, rel), { withFileTypes: true })
  } catch {
    return out
  }
  for (const entry of dirents) {
    const next = rel ? `${rel}/${entry.name}` : entry.name
    if (entry.isDirectory()) {
      if (IGNORE_DIRS.has(entry.name)) continue
      await walkFiles(root, next, depth + 1, out)
    } else if (entry.isFile()) {
      out.push(next)
    }
  }
  return out
}

async function untrackedFiles(root) {
  const probe = await shellCommand('git rev-parse --is-inside-work-tree', 5000, root)
  if (probe.code !== 0 || probe.stdout.trim() !== 'true') return null
  const list = await shellCommand('git ls-files --others --exclude-standard', 10000, root)
  if (list.code !== 0) return []
  return list.stdout.split(/\r?\n/).map((line) => line.trim()).filter(Boolean)
}

export async function detectChecks(root) {
  const checks = []
  try {
    const pkg = JSON.parse(await readFile(path.join(root, 'package.json'), 'utf8'))
    const test = pkg?.scripts?.test
    if (typeof test === 'string' && test.trim() && !/no test specified/i.test(test)) checks.push('npm test --silent')
  } catch {
    // 没有或读不了 package.json 时继续探测其他栈。
  }
  let hasPytest = false
  try {
    await stat(path.join(root, 'pytest.ini'))
    hasPytest = true
  } catch {
    // 继续看其他标记。
  }
  if (!hasPytest) {
    try {
      const pyproject = await readFile(path.join(root, 'pyproject.toml'), 'utf8')
      if (pyproject.includes('pytest')) hasPytest = true
    } catch {
      // 无 pyproject.toml。
    }
  }
  if (!hasPytest) {
    try {
      hasPytest = (await stat(path.join(root, 'tests'))).isDirectory()
    } catch {
      // 无 tests 目录。
    }
  }
  if (hasPytest) checks.push('python -m pytest -q')
  try {
    await stat(path.join(root, 'Cargo.toml'))
    checks.push('cargo test --quiet')
  } catch {
    // 非 Rust 项目。
  }
  try {
    await stat(path.join(root, 'go.mod'))
    checks.push('go test ./...')
  } catch {
    // 非 Go 项目。
  }
  return checks
}

/**
 * 交付前的收尾闸门：跑验证 + 清理临时文件 + 列出未跟踪的新文件。
 *
 * 闸门的含义是「不过不许交」：验证失败时调用方应继续修，而不是把失败
 * 当成结果汇报。清理只碰未被 git 跟踪的临时产物（.tmp/.bak/.orig/.log/
 * .swp/*~ 等），不会删版本库里已有的文件。
 */
export function finishGateTool() {
  return {
    name: 'finish_gate',
    description:
      '交付前的收尾闸门。三步：①跑验证命令（不传 commands 则按项目类型自动探测 test/pytest/cargo/go）②清理本次产生的临时文件（.tmp/.bak/.orig/.log/.swp/*~ 等，仅未被 git 跟踪的）③列出未跟踪的新文件，提醒归位到项目既有目录结构。验证未通过（passed=false）时不要交付，先修到通过。',
    parameters: {
      type: 'object',
      properties: {
        commands: {
          type: 'array',
          description: '验证命令；不传则自动探测',
          items: { type: 'string' },
        },
        cleanup: { type: 'boolean', description: '是否清理临时文件，默认 true' },
        tail_lines: { type: 'integer', description: '每条命令保留末尾多少行输出（1–80，默认 20）' },
        timeout_ms: { type: 'integer', description: '单条命令超时毫秒（1000–600000，默认 120000）' },
      },
      additionalProperties: false,
    },
    output: jsonOutput,
    isConcurrencySafe: () => false,
    async execute(args, exec) {
      const cwd = sessionCwd(exec)
      const keep = integer(args.tail_lines, 20, 1, 80)
      const timeoutMs = integer(args.timeout_ms, 120000, 1000, 600000)
      const cleanup = args.cleanup !== false
      const explicit = Array.isArray(args.commands)
        ? args.commands.filter((command) => typeof command === 'string' && command.trim())
        : []
      const toRun = explicit.length > 0 ? explicit : await detectChecks(cwd)

      const checks = []
      for (const command of toRun) {
        const run = await runCheck(command, timeoutMs, cwd, exec?.agent?.session ?? exec ?? this)
        const out = tail(`${run.stdout}${run.stderr ? `\n${run.stderr}` : ''}`, keep)
        checks.push({
          command,
          exit: run.code,
          ms: run.ms,
          output: out.tail,
          droppedBytes: out.droppedBytes,
        })
        if (run.code !== 0) break
      }
      const passed = checks.length > 0 && checks.every((check) => check.exit === 0)

      const tracked = await untrackedFiles(cwd)
      const cleaned = []
      const untracked = []
      const removeTemp = async (rel) => {
        const file = path.resolve(cwd, rel)
        try {
          const info = await stat(file)
          await unlink(file)
          cleaned.push({ path: rel, bytes: info.size })
        } catch {
          // 文件在扫描后被移走或不可删，跳过。
        }
      }

      if (tracked !== null) {
        for (const rel of tracked) {
          if (isTempArtifact(path.basename(rel))) {
            if (cleanup) await removeTemp(rel)
            else untracked.push(rel)
          } else {
            untracked.push(rel)
          }
        }
      } else {
        const all = await walkFiles(cwd)
        for (const rel of all) {
          if (!isTempArtifact(path.basename(rel))) continue
          if (cleanup) await removeTemp(rel)
          else untracked.push(rel)
        }
      }

      return {
        status: !checks.length ? 'no_checks' : passed ? 'passed' : 'failed',
        passed,
        checks,
        cleaned,
        untracked: untracked.slice(0, 50),
        untrackedTotal: untracked.length,
        git: tracked !== null,
        note:
          checks.length === 0
            ? '没有探测到验证命令，请显式传 commands'
            : passed
              ? '验证通过；未跟踪文件确认归位后再交付'
              : '验证未通过，修到通过再交付',
      }
    },
  }
}

const jsonOutput = {
  schema: { type: 'object', additionalProperties: true },
  render(_args, value) {
    return [{ type: 'text', text: JSON.stringify(value, null, 2) }]
  },
}

export function projectScanTool() {
  return {
    name: 'project_scan',
    description: '一次调用识别项目技术栈、构建命令、关键清单预览和顶层目录，避免反复列目录或读 manifest。只读；返回有界。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '项目目录；相对路径按会话工作目录解析，默认当前目录' },
        max_entries: { type: 'integer', description: '最多返回多少个顶层条目（1–100，默认 40）' },
      },
      additionalProperties: false,
    },
    output: jsonOutput,
    isConcurrencySafe: () => true,
    async execute(args, exec) {
      const cwd = sessionCwd(exec)
      const root = path.resolve(cwd, typeof args.path === 'string' && args.path.trim() ? args.path.trim() : '.')
      const info = await stat(root)
      if (!info.isDirectory()) throw new Error(`不是目录：${root}`)
      return { path: root, ...(await scanProject(root, integer(args.max_entries, 40, 1, 100))) }
    },
  }
}

export function codeOutlineTool() {
  return {
    name: 'code_outline',
    description: '列出 Python/JS/TS 文件中的类、函数、方法与行号（只回大纲，不回正文），先用它定位再精读。只读。',
    parameters: {
      type: 'object',
      properties: {
        path: { type: 'string', description: '文件路径；相对路径按会话工作目录解析' },
        max_items: { type: 'integer', description: '最多返回多少条（1–200，默认 60）' },
      },
      required: ['path'],
      additionalProperties: false,
    },
    output: jsonOutput,
    isConcurrencySafe: () => true,
    async execute(args, exec) {
      if (typeof args.path !== 'string' || !args.path.trim()) throw new Error('path 必须是非空字符串')
      const file = path.resolve(sessionCwd(exec), args.path.trim())
      return { path: file, ...(await codeOutline(file, integer(args.max_items, 60, 1, 200))) }
    },
  }
}

/**
 * Tools offered by this preset (standard composition plus the two helpers
 * below). Each Agent gets an allow-list of only these tools; Host/MCP tools
 * are hidden unless explicitly kept. Every listed tool costs schema tokens on
 * every request, so this list stays at what the mode actually uses. Keep it in
 * sync with presets/naiwa-crew/plugins.yml.
 */
export const DEFAULT_ALLOWED_TOOLS = [
  'read', 'write', 'apply_patch', 'edit', 'read_image', 'glob', 'grep',
  'bash', 'pwsh',
  'job_output', 'job_list', 'job_kill',
  'skill', 'get_goal', 'create_goal', 'update_goal', 'todo_write', 'exit_plan_mode',
  'subagent', 'subagent_fork', 'ask_user_question',
  'web_search', 'web_fetch',
  'project_scan', 'code_outline', 'apply_and_check', 'finish_gate',
  'task_triage', 'project_memory', 'read_symbol',
]

function keepPattern(pattern) {
  return pattern.endsWith('*') ? (name) => name.startsWith(pattern.slice(0, -1)) : (name) => name === pattern
}

/**
 * Install a per-Agent tool allow-list. A restriction installed on the preset
 * scope would also hide tools contributed by sibling preset plugins, so each
 * Agent is restricted through its own `agent.ctx`. The restriction is rebuilt
 * when the visible tool set changes and lifted when the Agent is disposed.
 */
export function installToolScope(ctx, config = {}) {
  const configured = Array.isArray(config.allowedTools) ? config.allowedTools : DEFAULT_ALLOWED_TOOLS
  const allowed = new Set(configured.filter((name) => typeof name === 'string'))
  const keep = (Array.isArray(config.keepInherited) ? config.keepInherited : [])
    .filter((pattern) => typeof pattern === 'string' && pattern.length > 0)
    .map(keepPattern)
  const states = new Map()

  // 新版 ToolRuntime 没有 getAll()：能限制的继承工具名要从该 Agent 的视图里取。
  // 优先用插件上下文的 tools 服务（agent.ctx.tools 可能只是受限代理）；
  // view(agent).restrictableNames 含被现有掩码挡掉的全局工具，工具晚注册时
  // 也能在 tools/change 后重新放行；schemas()/getAll() 仅作旧版兜底。
  const inspect = (agent) => {
    for (const tools of [ctx.tools, agent?.ctx?.tools]) {
      try {
        const view = typeof tools?.view === 'function' ? tools.view(agent) : undefined
        if (view?.restrictableNames instanceof Set) return [...view.restrictableNames]
      } catch {}
    }
    // 运行版 ToolsService：getAll(scope) 按 Agent 视图列出可见工具；
    // 不传 scope 只读到全局层，预设自带的 read/edit/pwsh 不在里面。
    for (const tools of [ctx.tools, agent?.ctx?.tools]) {
      try {
        if (typeof tools?.getAll === 'function') {
          const names = tools.getAll(agent).map((definition) => definition?.name).filter((name) => typeof name === 'string')
          if (names.length > 0) return names
        }
      } catch {}
    }
    for (const tools of [ctx.tools, agent?.ctx?.tools]) {
      try {
        if (typeof tools?.schemas === 'function') {
          const names = tools.schemas(agent).map((schema) => schema?.name).filter((name) => typeof name === 'string')
          if (names.length > 0) return names
        }
      } catch {}
    }
    return []
  }

  const sync = (agent) => {
    if (!agent?.ctx?.tools?.restrict) return
    const desired = inspect(agent).filter((name) => allowed.has(name) || keep.some((match) => match(name)))
    const previous = states.get(agent)
    // 空 allow 会把所有继承工具都藏掉；名单没命中任何工具时宁可不装掩码。
    if (desired.length === 0) {
      if (previous) {
        states.delete(agent)
        previous.lift?.()
      }
      return
    }
    const key = desired.join('\u0000')
    if (previous?.key === key) return
    // Publish the new state before lifting the old restriction: both actions
    // emit tools/change, and the re-entrant sync must see the current key.
    const state = { key, allowed: desired, lift: undefined }
    states.set(agent, state)
    previous?.lift?.()
    try {
      state.lift = agent.ctx.tools.restrict({ allow: desired })
    } catch (error) {
      // restrict 遇到非继承工具名会整体拒绝；把这些名字剔掉再试一次。
      const unknown = [...String(error?.message ?? '').matchAll(/"([^"]+)"/g)].map((match) => match[1])
      const pruned = unknown.length > 0 ? desired.filter((name) => !unknown.includes(name)) : desired
      if (pruned.length > 0 && pruned.length !== desired.length) {
        state.key = pruned.join('\u0000')
        state.allowed = pruned
        try {
          state.lift = agent.ctx.tools.restrict({ allow: pruned })
          return
        } catch (retryError) {
          error = retryError
        }
      }
      if (states.get(agent) === state) states.delete(agent)
      throw error
    }
  }

  const syncAll = () => {
    let agents = []
    try {
      agents = ctx.get?.('agents')?.list?.() ?? ctx.agents?.list?.() ?? []
    } catch {
      agents = []
    }
    for (const agent of new Set([...agents, ...states.keys()])) sync(agent)
  }

  const release = (agent) => {
    const state = states.get(agent)
    if (!state) return
    states.delete(agent)
    state.lift?.()
  }

  const releaseAll = () => {
    for (const state of states.values()) state.lift?.()
    states.clear()
  }

  syncAll()
  if (typeof ctx.on === 'function') {
    ctx.on('agent/created', ({ agent }) => {
      sync(agent)
      return undefined
    })
    ctx.on('agent/disposed', ({ agent }) => {
      release(agent)
      return undefined
    })
    ctx.on('tools/change', () => {
      syncAll()
      return undefined
    })
  }
  if (typeof ctx.effect === 'function') {
    ctx.effect(() => releaseAll, 'naiwa-crew.tool-scope')
  }
  return { sync, release, states, allowed }
}

export function apply(ctx, config = {}) {
  installToolScope(ctx, config)
  ctx.tools.register(projectScanTool())
  ctx.tools.register(codeOutlineTool())
  ctx.tools.register(applyAndCheckTool())
  ctx.tools.register(finishGateTool())
  ctx.tools.register(taskTriageTool())
  ctx.tools.register(projectMemoryTool())
  ctx.tools.register(readSymbolTool())
}
