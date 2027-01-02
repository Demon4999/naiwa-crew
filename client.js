window.__ModuleLoader__.load({
  id: 'naiwa-crew',
  factory() {
    const MERMAID_CDN = 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js'
    const COMPACT_ALIASES = new Set(['压缩上下文', '压缩对话', '压缩一下上下文', 'compact context', 'compact'])
    let loader = null
    let observer = null
    let scheduled = false
    let counter = 0

    function loadMermaid() {
      if (window.mermaid) return Promise.resolve(window.mermaid)
      if (loader) return loader
      loader = new Promise((resolve, reject) => {
        const script = document.createElement('script')
        script.src = MERMAID_CDN
        script.async = true
        script.onload = () => {
          try {
            if (!window.mermaid) throw new Error('mermaid 未就绪')
            window.mermaid.initialize({ startOnLoad: false, securityLevel: 'strict' })
            resolve(window.mermaid)
          } catch (error) {
            reject(error)
          }
        }
        script.onerror = () => reject(new Error('mermaid 库加载失败（离线或 CSP 限制）'))
        document.head.appendChild(script)
      })
      return loader
    }

    function isMermaidBlock(block) {
      const info = block.querySelector('[class*="infostring"]')
      return !!info && info.textContent.trim().toLowerCase() === 'mermaid'
    }

    function pendingBlocks() {
      const out = []
      for (const block of document.querySelectorAll('div.md-code-block')) {
        if (!isMermaidBlock(block)) continue
        if (block.dataset.naiwaMermaid === 'pending') continue
        const code = block.querySelector('pre code')
        if (!code) continue
        const source = code.textContent || ''
        const rendered = block.dataset.naiwaSource === source && block.querySelector('.naiwa-mermaid')
        if (!rendered) out.push({ block, source })
      }
      return out
    }

    // 让 mermaid 图可平移（按住左键拖拽）和缩放（Ctrl+滚轮，双击复位）。
    function makeInteractive(holder, svg) {
      svg.style.maxWidth = 'none'
      svg.style.display = 'block'
      const vb = svg.viewBox && svg.viewBox.baseVal
      const baseW = vb && vb.width > 0 ? vb.width : svg.getBoundingClientRect().width || 600
      const baseH = vb && vb.height > 0 ? vb.height : svg.getBoundingClientRect().height || 400
      let scale = 1

      const apply = () => {
        svg.setAttribute('width', String(Math.round(baseW * scale)))
        svg.setAttribute('height', String(Math.round(baseH * scale)))
        svg.style.width = `${Math.round(baseW * scale)}px`
        svg.style.height = `${Math.round(baseH * scale)}px`
      }
      apply()

      holder.style.cssText = 'overflow:auto;padding:8px 0;cursor:grab;max-height:70vh'
      holder.title = '左键拖动平移 · Ctrl+滚轮缩放 · 双击复位'

      let dragging = false
      let startX = 0
      let startY = 0
      let startLeft = 0
      let startTop = 0
      holder.addEventListener('mousedown', (event) => {
        if (event.button !== 0) return
        dragging = true
        startX = event.clientX
        startY = event.clientY
        startLeft = holder.scrollLeft
        startTop = holder.scrollTop
        holder.style.cursor = 'grabbing'
        event.preventDefault()
      })
      const onMove = (event) => {
        if (!dragging) return
        holder.scrollLeft = startLeft - (event.clientX - startX)
        holder.scrollTop = startTop - (event.clientY - startY)
      }
      const onUp = () => {
        if (!dragging) return
        dragging = false
        holder.style.cursor = 'grab'
      }
      window.addEventListener('mousemove', onMove)
      window.addEventListener('mouseup', onUp)
      holder.addEventListener('wheel', (event) => {
        if (!event.ctrlKey) return
        event.preventDefault()
        const factor = event.deltaY < 0 ? 1.15 : 1 / 1.15
        const next = Math.min(4, Math.max(0.3, scale * factor))
        if (next === scale) return
        const rect = holder.getBoundingClientRect()
        const px = (event.clientX - rect.left + holder.scrollLeft) / Math.max(1, holder.scrollWidth)
        const py = (event.clientY - rect.top + holder.scrollTop) / Math.max(1, holder.scrollHeight)
        scale = next
        apply()
        holder.scrollLeft = px * holder.scrollWidth - (event.clientX - rect.left)
        holder.scrollTop = py * holder.scrollHeight - (event.clientY - rect.top)
      }, { passive: false })
      holder.addEventListener('dblclick', () => {
        scale = 1
        apply()
        holder.scrollLeft = 0
        holder.scrollTop = 0
      })
    }

    async function renderBlock(block, source) {
      block.dataset.naiwaMermaid = 'pending'
      try {
        const mermaid = await loadMermaid()
        const { svg } = await mermaid.render(`naiwa-mermaid-${++counter}`, source)
        for (const old of block.querySelectorAll('.naiwa-mermaid')) old.remove()
        const holder = document.createElement('div')
        holder.className = 'naiwa-mermaid'
        holder.innerHTML = svg
        const svgEl = holder.querySelector('svg')
        if (svgEl) makeInteractive(holder, svgEl)
        const pre = block.querySelector('pre')
        if (pre) pre.style.display = 'none'
        ;(pre || block).insertAdjacentElement('afterend', holder)
        block.dataset.naiwaSource = source
        block.dataset.naiwaMermaid = 'done'
      } catch (error) {
        for (const old of block.querySelectorAll('.naiwa-mermaid-note')) old.remove()
        const note = document.createElement('div')
        note.className = 'naiwa-mermaid-note'
        note.style.cssText = 'font-size:11px;opacity:.6;padding:4px 8px'
        note.textContent = 'mermaid 渲染失败：' + (error && error.message ? error.message : String(error))
        block.appendChild(note)
        block.dataset.naiwaSource = source
        block.dataset.naiwaMermaid = 'error'
      }
    }

    function scan() {
      scheduled = false
      for (const item of pendingBlocks()) renderBlock(item.block, item.source)
    }

    function schedule() {
      if (scheduled) return
      scheduled = true
      window.setTimeout(scan, 80)
    }

    // 用户在输入框里发「压缩上下文」时，自动改成 DSH 的 /compact 命令发送。
    function rewriteCompactAlias(el) {
      if (!el) return false
      const editable = el.tagName === 'TEXTAREA' || el.tagName === 'INPUT' || el.isContentEditable
      if (!editable) return false
      const raw = el.isContentEditable ? el.textContent : el.value
      const text = (raw || '').trim()
      if (!COMPACT_ALIASES.has(text)) return false
      if (el.isContentEditable) {
        el.textContent = '/compact'
        el.dispatchEvent(new InputEvent('input', { bubbles: true, inputType: 'insertText', data: '/compact' }))
        return true
      }
      const proto = el.tagName === 'TEXTAREA' ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype
      const setter = Object.getOwnPropertyDescriptor(proto, 'value')?.set
      if (!setter) return false
      setter.call(el, '/compact')
      el.dispatchEvent(new Event('input', { bubbles: true }))
      return true
    }

    function installComposerAlias() {
      document.addEventListener('keydown', (event) => {
        if (event.key !== 'Enter' || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return
        const el = document.activeElement
        if (!rewriteCompactAlias(el)) return
        event.preventDefault()
        event.stopPropagation()
        window.setTimeout(() => {
          el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', bubbles: true, cancelable: true }))
        }, 40)
      }, true)
    }

    function start() {
      if (observer || typeof MutationObserver === 'undefined') return
      observer = new MutationObserver((mutations) => {
        for (const mutation of mutations) {
          if (mutation.type === 'childList' && mutation.addedNodes.length > 0) {
            schedule()
            return
          }
        }
      })
      observer.observe(document.body, { childList: true, subtree: true })
      schedule()
      installComposerAlias()
    }

    function stop() {
      if (observer) {
        observer.disconnect()
        observer = null
      }
    }

    return {
      inject: [],
      apply(ctx) {
        start()
        if (ctx && typeof ctx.effect === 'function') {
          ctx.effect(() => stop, 'naiwa-crew.mermaid')
        }
      },
      dispose: stop,
    }
  },
})
