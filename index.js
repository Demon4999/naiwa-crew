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
import { readFile, readdir, stat, writeFile } from 'node:fs/promises'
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

export async function codeOutline(file, maxItems = 60) {
  const extension = path.extname(file).toLowerCase()
  if (extension !== '.py' && !JS_EXTENSIONS.has(extension)) {
    throw new Error(`暂不支持 ${extension || '无扩展名'} 文件；支持 .py / .js / .jsx / .mjs / .cjs / .ts / .tsx`)
  }
  const info = await stat(file)
  if (!info.isFile()) throw new Error(`不是普通文件：${file}`)
  if (info.size > 2_000_000) throw new Error(`文件过大（${info.size} 字节），请缩小范围后再试`)
  const source = await readFile(file, 'utf8')
  const items = extension === '.py' ? outlinePython(source) : outlineJavaScript(source)
  const limit = Math.max(1, Math.min(200, Math.trunc(maxItems)))
  return {
    language: extension === '.py' ? 'python' : 'javascript',
    items: items.slice(0, limit),
    total: items.length,
    truncated: items.length > limit,
  }
}

function integer(value, fallback, min, max) {
  const parsed = Number(value)
  if (!Number.isFinite(parsed)) return fallback
  return Math.max(min, Math.min(max, Math.trunc(parsed)))
}

function shellCommand(command, timeoutMs) {
  const win = process.platform === 'win32'
  const exe = win ? (process.env.ComSpec || 'cmd.exe') : '/bin/sh'
  const args = win ? ['/d', '/s', '/c', command] : ['-c', command]
  return new Promise((resolve) => {
    const started = Date.now()
    execFile(
      exe,
      args,
      { timeout: timeoutMs, maxBuffer: 8 * 1024 * 1024, windowsHide: true },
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
      '批量执行：先按顺序应用多处文本替换，再依次运行校验命令，只返回摘要（每处替换命中与否、每条命令的退出码与末尾输出行）。适合「改法已定、需要立刻验证」的场景，能替代多次 edit 加多次命令调用的往返。需要根据中间结果改变策略时不要用它。',
    parameters: {
      type: 'object',
      properties: {
        edits: {
          type: 'array',
          description: '按顺序应用的替换；每处必须与文件里的原文逐字一致',
          items: {
            type: 'object',
            properties: {
              path: { type: 'string', description: '文件路径，相对路径按会话工作目录解析' },
              old_string: { type: 'string', description: '要被替换的原文' },
              new_string: { type: 'string', description: '替换成的文本，空字符串表示删除' },
              replace_all: { type: 'boolean', description: '是否替换全部匹配，默认只替换第一处' },
            },
            required: ['path', 'old_string', 'new_string'],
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

      const applied = []
      for (const edit of edits) {
        const rel = typeof edit.path === 'string' ? edit.path.trim() : ''
        if (!rel) throw new Error('edits[].path 必须是非空字符串')
        if (typeof edit.old_string !== 'string' || edit.old_string === '') {
          throw new Error(`edits[${rel}] 的 old_string 必须是非空字符串`)
        }
        const file = path.resolve(cwd, rel)
        const before = await readFile(file, 'utf8')
        const hits = before.split(edit.old_string).length - 1
        if (hits === 0) {
          applied.push({ path: file, hits: 0, ok: false, note: '原文未命中，文件未改动' })
          continue
        }
        const after = edit.replace_all
          ? before.split(edit.old_string).join(edit.new_string)
          : before.replace(edit.old_string, edit.new_string)
        await writeFile(file, after, 'utf8')
        applied.push({ path: file, hits, ok: true })
      }

      const results = []
      let stopped = false
      for (const command of commands) {
        if (typeof command !== 'string' || !command.trim()) continue
        const run = await shellCommand(command, timeoutMs)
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
  'project_scan', 'code_outline', 'apply_and_check',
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

  const inspect = () => {
    try {
      return ctx.tools.getAll().map((definition) => definition.name)
    } catch {
      return []
    }
  }

  const sync = (agent) => {
    if (!agent?.ctx?.tools?.restrict) return
    const desired = inspect().filter((name) => allowed.has(name) || keep.some((match) => match(name)))
    const key = desired.join('\u0000')
    const previous = states.get(agent)
    if (previous?.key === key) return
    // Publish the new state before lifting the old restriction: both actions
    // emit tools/change, and the re-entrant sync must see the current key.
    const state = { key, allowed: desired, lift: undefined }
    states.set(agent, state)
    previous?.lift?.()
    try {
      state.lift = agent.ctx.tools.restrict({ allow: desired })
    } catch (error) {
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
}
