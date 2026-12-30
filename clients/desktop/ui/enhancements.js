// Registrations belong to one activation in one retained chat. The command
// response can edit only the draft that was selected when it was invoked.
function enhancementTarget() {
  const p = project, t = active, session = t.id, mode = t.mode || 'solo', ticket = navigation
  const current = () => project === p && active === t && t.id === session &&
    (t.mode || 'solo') === mode && navigation === ticket && !settingsPage
  async function request(command) {
    if (!current()) throw Error(tr('会话已切换。', 'The chat changed.'))
    const result = await actionRequest(p, { op: 'live', command: { ...command, mode, session } })
    if (result?.session !== session) throw Error(tr('会话不匹配，请刷新。', 'Wrong chat. Refresh and try again.'))
    return result
  }
  return { current, request, session }
}

function enhancementButton(label, style, click) {
  const button = document.createElement('button')
  button.type = 'button'
  button.className = style
  button.textContent = label
  button.onclick = click
  return button
}

async function appendEnhancements(panel, intent) {
  const target = enhancementTarget()
  const controls = document.createElement('section')
  controls.id = 'enhancements'
  panel.append(controls)
  const visible = () => target.current() && controls.isConnected
  const show = (text, role = 'status') => {
    const message = document.createElement('p')
    message.textContent = text
    message.setAttribute('role', role)
    controls.replaceChildren(message)
  }

  async function load(action, name) {
    if (!visible()) return
    show(tr('正在读取会话模块…', 'Checking chat modules…'))
    try {
      const data = await target.request({ op: 'capability', action, ...(name ? { name } : {}) })
      if (!visible()) return
      if (intent && action === 'list' && intent.name) {
        const match = data.capabilities.find((item) => item.name === intent.name)
        if (!match) throw Error(tr('未找到这个已安装的模块。', 'No installed module with this name.'))
        if (match.enabled !== (intent.action === 'enable')) {
          if (match.enabled) return load('disable', match.name)
          return confirmEnable(match.name, data)
        }
      }
      render(data)
    } catch (error) {
      if (visible()) show(String(error), 'alert')
    }
  }

  function confirmEnable(name, data) {
    show(tr('只启用你信任的模块。模块代码会以你的本机权限运行，并可能读取对话和工作区。', 'Enable only trusted modules. Their code runs with your local permissions and may read your chat and workspace.'))
    const buttons = document.createElement('div')
    buttons.className = 'flex confirm-actions'
    const confirm = enhancementButton(tr('启用 ', 'Enable ') + name, 'primary', () => load('enable', name))
    confirm.id = 'confirm-enable'
    const cancel = enhancementButton(tr('取消', 'Cancel'), 'pref-button', () => render(data))
    buttons.append(cancel, confirm)
    controls.append(buttons)
    cancel.focus()
  }

  function render(data) {
    show(tr('会话模块 · 切换或关闭会话可能结束模块。', 'Chat modules · Changing or closing the chat can end activation.'))
    const items = data.capabilities.filter((item) => intent?.action !== 'active' || item.enabled)
    if (!items.length) show(tr('本会话没有可显示的模块。', 'No modules to show for this chat.'))
    for (const item of items) {
      const row = document.createElement('div')
      row.className = 'project-note'
      const label = document.createElement('span')
      label.className = 'ellipsis'
      label.textContent = item.name
      const action = item.enabled ? tr('停用', 'Disable') : tr('启用', 'Enable')
      const button = enhancementButton(action, 'pref-button', () => {
        if (!visible()) return
        if (item.enabled) load('disable', item.name)
        else confirmEnable(item.name, data)
      })
      button.dataset.capability = item.name
      button.title = button.ariaLabel = action + ' ' + item.name
      row.append(label, button)
      controls.append(row)
    }
    for (const command of data.commands) {
      const button = enhancementButton(command.name + ' · ' + command.title, 'item', () => {
        if (visible()) pluginForm(target, command)
      })
      button.dataset.plugin = command.name
      controls.append(button)
    }
  }
  await load('list')
}

function pluginForm(target, command) {
  const panel = composerPanel(tr('模块命令', 'Module command'), `<form id="plugin-form">
    <code></code>
    <input type="text" autocomplete="off" aria-label="${tr('命令参数', 'Arguments')}" placeholder="${tr('命令参数（可选）', 'Optional arguments')}">
    <p class="note">${tr('命令可能读取或修改草稿。修改后仍需你手动发送。', 'The command may read or edit your draft. You decide when to send it.')}</p>
    <button class="primary">${tr('运行', 'Run')}</button></form>`)
  const form = panel.querySelector('#plugin-form')
  form.querySelector('code').textContent = command.name
  form.querySelector('input').focus()
  form.onsubmit = (event) => {
    event.preventDefault()
    if (!target.current() || !form.isConnected) return
    const args = form.querySelector('input').value
    closeComposerPanel()
    runPlugin(target, command.name + (args ? ' ' + args : ''), command)
  }
}

async function runPlugin(target, text, selected) {
  const source = input.value
  let edited = false
  const change = () => { edited = true }
  const unchanged = () => target.current() && input.value === source && !edited
  input.addEventListener('input', change)
  try {
    let command = selected
    if (!command) {
      const data = await target.request({ op: 'capability', action: 'list' })
      command = data.commands.find((item) => item.name === text.split(/\s+/, 1)[0])
      if (!command) throw Error(tr('命令未启用。输入 /module 查看会话模块。', 'Unavailable command. See /module.'))
    }
    if (!unchanged()) return
    const draft = selected ? source : ''
    const request = { op: 'plugin', text, registration: command.registration, draft }
    const result = command.audio
      ? await recordForPlugin(target, request, unchanged)
      : await target.request(request)
    if (!result) return
    if (!target.current()) return
    if (!unchanged()) {
      notify(tr('草稿已更改，未应用模块结果。', 'Your draft changed. No edits applied.'))
      return
    }
    if (result.replacement !== null && typeof result.replacement !== 'string')
      throw Error(tr('模块未返回有效草稿。', 'Invalid draft response.'))
    if (typeof result.replacement === 'string' || !selected) {
      input.value = active.draft = result.replacement ?? ''
      sizeInput()
    }
    if (result.feedback) notify(result.feedback)
    if (!dialog.open) input.focus()
  } catch (error) {
    if (target.current()) status(String(error), true)
  } finally {
    input.removeEventListener('input', change)
  }
}

// Microphone access is scoped to a single invocation. The native recorder
// returns a clip directly to the plugin. No audio crosses the WebView bridge.
let microphone = null
function recordingStatus(job, event) {
  const capture = microphone
  if (!capture || capture.job !== job || capture.session !== event.session) return
  if (!capture.valid()) return capture.cancel()
  capture.status.textContent = event.active
    ? tr('录音中，最长 ' + event.seconds + ' 秒。', 'Recording for up to ' + event.seconds + 's.')
    : tr('录音已结束，正在处理…', 'Recording stopped. Processing…')
  capture.finish.disabled = !event.active
  if (event.active) capture.finish.focus()
}

async function recordForPlugin(target, request, unchanged) {
  if (microphone) throw Error(tr('麦克风正在使用。', 'The microphone is busy.'))
  modal(tr('允许本次录音？', 'Allow one recording?'), `<section id="plugin-audio">
    <code></code>
    <p role="status">${tr('录音将交给所选模块。关闭、按 Esc 或切换窗口会取消操作。', 'The selected module will receive your audio. Close, press Esc or switch windows to cancel.')}</p>
    <div class="flex confirm-actions">
      <button class="pref-button" id="audio-cancel">${tr('取消', 'Cancel')}</button>
      <button class="primary" id="audio-allow">${tr('允许并开始', 'Allow and start')}</button>
      <button class="primary" id="audio-finish" hidden disabled>${tr('结束录音', 'Finish recording')}</button>
    </div></section>`)
  const panel = $('#plugin-audio'), cancel = $('#audio-cancel'), allow = $('#audio-allow')
  panel.querySelector('code').textContent = request.text.split(/\s+/, 1)[0]
  const capture = microphone = {
    session: target.session, status: panel.querySelector('[role=status]'), finish: $('#audio-finish'),
    valid: () => !cancelled && unchanged() && panel.isConnected && dialog.open,
    cancel: () => {
      if (cancelled) return
      cancelled = true
      decide(false)
      if (capture.job) stop()
      if (panel.isConnected && dialog.open) dialog.close()
    },
  }
  let cancelled = false, decide
  const allowed = new Promise((resolve) => { decide = resolve })
  async function stop() {
    const job = capture.job
    if (!job || jobs.get(job.path) !== job || capture !== microphone) return
    try {
      if (!await invoke('cancel', { id: job.id })) setTimeout(stop, 100)
    } catch (error) {
      notify(String(error))
    }
  }
  capture.finish.onclick = async () => {
    const job = capture.job
    if (!capture.valid() || !job || currentJob() !== job) return
    capture.finish.disabled = true
    try {
      await invoke('steer', { id: job.id, session: capture.session, update: { op: 'finish_audio' } })
    } catch {
      capture.cancel()
    }
  }
  cancel.onclick = capture.cancel
  cancel.focus()
  allow.onclick = () => decide(true)
  const watch = new MutationObserver(() => {
    if (!capture.valid()) capture.cancel()
  })
  watch.observe(dialog, { childList: true, attributes: true, attributeFilter: ['open'] })
  window.addEventListener('blur', capture.cancel)
  try {
    if (!await allowed || !capture.valid()) return
    allow.hidden = true
    capture.finish.hidden = false
    capture.status.textContent = tr('等待模块开始录音…', 'Waiting for the module to record…')
    const operation = target.request({ ...request, record: true })
    capture.job = currentJob()
    const result = await operation
    if (capture.valid()) return result
  } finally {
    watch.disconnect()
    window.removeEventListener('blur', capture.cancel)
    microphone = null
    if (panel.isConnected && dialog.open) dialog.close()
  }
}

function dispatchPlugin(text) {
  const manage = text.match(/^\/module\s+(?:(enable|disable)\s+([A-Za-z][A-Za-z0-9_-]*)|active)$/)
  const plugin = /^\/[A-Za-z][A-Za-z0-9_-]*:[A-Za-z][A-Za-z0-9_-]*(?:\s|$)/.test(text)
  if ((!plugin && !manage) || text.startsWith('/skill:')) return false
  if (!liveEnabled(project) || !supports('enhancements') || !active?.id || currentJob()) {
    notify(tr('请先打开支持模块的空闲会话，草稿已保留。', 'Open an idle chat with module support. Draft kept.'))
    return true
  }
  closeMenu()
  if (manage) {
    resetSlash()
    const panel = composerPanel(tr('会话模块', 'Chat modules'), '<section id="action-panel"></section>')
    appendEnhancements(panel.querySelector('#action-panel'), { action: manage[1] || 'active', name: manage[2] })
  } else {
    runPlugin(enhancementTarget(), text)
  }
  return true
}
