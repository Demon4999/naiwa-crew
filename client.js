window.__ModuleLoader__.load({
  id: 'naiwa-crew',
  factory() {
    const MERMAID_CDN = 'https://cdn.jsdelivr.net/npm/mermaid@11/dist/mermaid.min.js'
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

    async function renderBlock(block, source) {
      block.dataset.naiwaMermaid = 'pending'
      try {
        const mermaid = await loadMermaid()
        const { svg } = await mermaid.render(`naiwa-mermaid-${++counter}`, source)
        for (const old of block.querySelectorAll('.naiwa-mermaid')) old.remove()
        const holder = document.createElement('div')
        holder.className = 'naiwa-mermaid'
        holder.style.cssText = 'overflow-x:auto;padding:8px 0'
        holder.innerHTML = svg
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
