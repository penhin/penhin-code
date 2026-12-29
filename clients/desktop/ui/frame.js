// The window belongs to the shell. A close request must still pass through
// CloseRequested on the Rust side, including when a dialog is already open.
function mountWindowFrame() {
  const native = window.__TAURI__?.window?.getCurrentWindow()
  const frame = document.createElement('div')
  frame.id = 'frame'
  frame.innerHTML = `<div id="window-bar">
    <div class="brand" lang="en">${mark}Penhin Code</div>
    <div id="window-controls" role="group">
      <button id="window-minimize">
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M2 8.5h12"/></svg>
      </button>
      <button id="window-maximize">
        <svg viewBox="0 0 16 16" aria-hidden="true"><rect x="2.5" y="2.5" width="11" height="11" rx="1"/></svg>
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M5.5 4V2.5h8v8H12"/><rect x="2.5" y="5.5" width="8" height="8" rx="1"/></svg>
      </button>
      <button id="window-close">
        <svg viewBox="0 0 16 16" aria-hidden="true"><path d="m3 3 10 10M3 13 13 3"/></svg>
      </button>
    </div>
  </div>`
  document.body.prepend(frame)
  if (!native) {
    $('#window-controls').hidden = true
    return
  }

  const bar = $('#window-bar')
  const controls = $('#window-controls')
  const minimize = $('#window-minimize')
  const maximize = $('#window-maximize')
  const close = $('#window-close')
  const handles = document.createElement('div')
  handles.id = 'resize-handles'
  handles.setAttribute('aria-hidden', 'true')
  frame.append(handles)

  function labels() {
    controls.setAttribute('aria-label', tr('窗口控制', 'Window controls'))
    minimize.setAttribute('aria-label', tr('最小化', 'Minimize'))
    maximize.setAttribute('aria-label', handles.hidden ? tr('还原', 'Restore') : tr('最大化', 'Maximize'))
    close.setAttribute('aria-label', tr('关闭窗口', 'Close window'))
  }
  labels()
  new MutationObserver(labels).observe(document.documentElement, { attributes: true, attributeFilter: ['lang'] })

  // showModal() makes the rest of the document inert. Keep the controls in
  // the active layer even when the dialog's contents are replaced in place.
  const modal = $('#dialog')
  new MutationObserver(() => {
    close.disabled = typeof updatePhase !== 'undefined' && updatePhase === 'installing'
    const parent = modal.open ? modal : document.body
    if (frame.parentNode !== parent) {
      if (modal.open) modal.append(frame)
      else document.body.prepend(frame)
    }
  }).observe(modal, { attributes: true, attributeFilter: ['open'], childList: true })

  function report(error) {
    const text = tr('窗口操作失败', 'Window action failed') + ' · ' + String(error)
    if (typeof notify === 'function') notify(text)
    else console.error(text)
  }
  let revision = 0
  async function synchronize() {
    const current = ++revision
    const maximized = await native.isMaximized()
    if (current !== revision) return
    handles.hidden = maximized
    maximize.classList.toggle('restore', maximized)
    labels()
  }
  const refresh = () => synchronize().catch(report)
  window.addEventListener('resize', refresh)
  refresh()
  minimize.onclick = () => window.__TAURI__.core.invoke('minimize_window').catch(report)
  maximize.onclick = () => native.toggleMaximize().then(refresh, report)
  close.onclick = () => native.close().catch(report)
  bar.onmousedown = (event) => {
    if (event.button !== 0 || event.target.closest('button')) return
    event.preventDefault()
    if (event.detail === 2) maximize.click()
    else native.startDragging().catch(report)
  }

  for (const direction of ['North', 'East', 'South', 'West', 'NorthEast', 'NorthWest', 'SouthEast', 'SouthWest']) {
    const handle = document.createElement('div')
    handle.dataset.resize = direction
    handle.onmousedown = (event) => {
      if (event.button !== 0 || handles.hidden) return
      event.preventDefault()
      native.startResizeDragging(direction).catch(report)
    }
    handles.append(handle)
  }
}

mountWindowFrame()

function prepareDesktop() {
  const screen = document.createElement('div')
  screen.id = 'startup-screen'
  screen.innerHTML = `${mark}<strong lang="en">Penhin Code</strong>
    <span role="status">${tr('正在启动…', 'Starting…')}</span>
    <div class="startup-track" aria-hidden="true"></div>`
  document.body.append(screen)
  const blockShortcuts = (event) => {
    if (event.ctrlKey || event.metaKey) event.stopPropagation()
  }
  document.addEventListener('keydown', blockShortcuts, true)
  function failed(error) {
    screen.querySelector('.startup-track').remove()
    const message = screen.querySelector('[role=status]')
    message.setAttribute('role', 'alert')
    message.textContent = tr('启动失败', 'Unable to start') + ' · ' + String(error)
    const retry = document.createElement('button')
    retry.className = 'primary'
    retry.textContent = tr('重试', 'Try again')
    retry.onclick = () => location.reload()
    screen.append(retry)
    retry.focus()
  }
  // Scripts below frame.js load synchronously. A missing script must not
  // leave the user looking at an inert workspace without a way to retry.
  const unavailable = () => failed(tr('无法加载界面。', 'Could not load the interface.'))
  document.addEventListener('DOMContentLoaded', unavailable, { once: true })
  return async (initialize) => {
    document.removeEventListener('DOMContentLoaded', unavailable)
    try {
      await initialize()
    } catch (error) {
      return failed(error)
    }
    document.removeEventListener('keydown', blockShortcuts, true)
    screen.remove()
    document.body.classList.remove('starting')
    $('#app').inert = false
    if (document.activeElement === document.body) ($('#open') || $('#input')).focus({ preventScroll: true })
  }
}

const startDesktop = prepareDesktop()

// Suppress the WebView's native hover bubble while a control owns a hint.
// Keep existing titles outside that interval and respect any live label change.
function mountTooltips() {
  const tip = document.createElement('div')
  tip.id = 'control-tip'
  tip.setAttribute('role', 'tooltip')
  let target, timer, title, temporaryLabel
  const changes = new MutationObserver((records) => {
    if (records.some((change) => change.attributeName === 'title')) title = ''
    clear()
  })
  const size = new ResizeObserver(place)
  function place() {
    if (!target?.getClientRects().length) return clear()
    const box = target.getBoundingClientRect()
    const left = (box.left + box.right - tip.offsetWidth) / 2
    const above = box.top - tip.offsetHeight - 6
    tip.style.left = Math.max(6, Math.min(left, innerWidth - tip.offsetWidth - 6)) + 'px'
    tip.style.top = (above < 6 ? box.bottom + 6 : above) + 'px'
  }

  function clear() {
    if (!target) return
    clearTimeout(timer)
    size.disconnect()
    changes.disconnect()
    if (title && !target.title) target.title = title
    if (temporaryLabel && target.getAttribute('aria-label') === temporaryLabel) target.removeAttribute('aria-label')
    tip.remove()
    target = null
  }
  function show(event) {
    const button = event.target.closest('button, summary, a[href], [role="button"]')
    // A layout change can move non-interactive content under a stationary pointer.
    if (!button && event.type === 'pointerover' && target?.matches(':focus-visible')) return
    if (button === target && (event.type === 'focusin' || !button?.title)) return
    clear()
    if (!button || (event.type === 'focusin' && !button.matches(':focus-visible'))) return
    title = button.title
    const state = button.querySelector('.task-badge .state-icon')?.getAttribute('aria-label')
    const parts = button.matches('[role="menuitem"]') ? [...button.querySelectorAll('.ellipsis')] : []
    const clipped = parts.some((el) => el.scrollWidth > el.clientWidth)
    const hint = clipped ? parts.map((el) => el.textContent).join(' · ') : ''
    const help = button.matches('.info-tip') && button.getAttribute('aria-description')
    const label = [help || title || button.getAttribute('aria-label') || hint, state].filter(Boolean).join(' · ')
    if (!label) return
    target = button
    temporaryLabel = !button.hasAttribute('aria-label') && !button.textContent.trim() ? title : ''
    if (temporaryLabel) button.setAttribute('aria-label', temporaryLabel)
    if (title && event.type === 'pointerover') button.title = ''
    changes.observe(button, { attributes: true, attributeFilter: ['aria-label', 'title'] })
    timer = setTimeout(() => {
      if (!button.getClientRects().length) return clear()
      tip.textContent = label
      ;(button.closest('dialog') || document.body).append(tip)
      size.observe(button)
      const panel = button.closest('#composer-panel')
      if (panel) size.observe(panel)
      place()
    }, help && event.type !== 'pointerover' ? 0 : 450)
  }
  document.addEventListener('pointerover', show)
  document.addEventListener('focusin', show)
  document.addEventListener('click', (event) => {
    if (event.target.closest('.info-tip')) show(event)
  })
  document.addEventListener('pointerout', (event) => {
    if (target?.contains(event.target) && !target.contains(event.relatedTarget)) clear()
  })
  document.addEventListener('keydown', (event) => {
    if (event.key === 'Escape' && target?.matches('.info-tip') && tip.isConnected) {
      event.preventDefault()
      event.stopPropagation()
    }
    clear()
  }, true)
  for (const event of ['focusout', 'pointerdown', 'click', 'scroll']) {
    document.addEventListener(event, clear, true)
  }
  window.addEventListener('blur', clear)
  window.addEventListener('resize', clear)
}

mountTooltips()
