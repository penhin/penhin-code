// Presentation of host capabilities. A missing capability must never turn a
// local command (especially a private note) into a model prompt.
const supports = (name) => !!project?.capabilities?.has(name)
const terminalInput = (text) => /^[!$](?:\s|$)/.test(text)
const isActionText = (text) => text.startsWith('/')

function chatActions() {
  if (!active?.id) return []
  const items = []
  if (supports('status')) items.push([tr('会话状态', 'Chat status'), showSessionStatus, 'activity'])
  if (!currentJob() && supports('history'))
    items.push([active.mode === 'coordinator' ? tr('检查点记录', 'Checkpoint log') : tr('检查点与分支', 'Checkpoints and branches'), () => checkpoints(), 'branch'])
  if (!currentJob() && supports('compact') && !pendingThread(active))
    items.push([tr('压缩上下文', 'Compact context'), () => compactChat(), 'files'])
  return items
}

function actionCommands() {
  const items = [['/help', tr('更多操作', 'More actions'), commandHelp, 'more']]
  if (supports('opening_prompt')) items.push(['/review recent', tr('起草最近提交的复查请求', 'Draft a commit review'), draftReview, 'branch'])
  if (supports('queue')) items.push(['/queue', tr('查看待发送内容', 'Show queued input'), showQueue, 'activity'])
  if (supports('plan')) items.push(['/plan', tr('进入规划模式', 'Start planning'), startPlan, 'note'])
  if (supports('status')) items.push(['/status', tr('会话状态', 'Chat status'), showSessionStatus, 'activity'])
  if (supports('aside')) items.push(['/btw', tr('旁问', 'Side question'), () => askAside(), 'message'])
  if (supports('history')) items.push(['/chat', tr('会话管理', 'Manage chat'), () => threadMenu($('#more'), project, active), 'branch'])
  if (liveEnabled(project) && supports('spelling'))
    items.push(['/settings editor', tr('草稿与拼写', 'Draft and spelling'), () => showEditorSettings(), 'edit'])
  if (supports('skills')) items.push(['/skill:', tr('工作区技能', 'Workspace skills'), showSkills, 'files'])
  if (supports('project')) {
    items.push(['/memory', tr('项目记忆', 'Project memory'), () => projectPanel('memory'), 'note'])
    items.push(['/access', tr('专属输入', 'Private inputs'), () => projectPanel('access'), 'shield'])
  }
  if (supports('workers') || liveEnabled(project)) items.push(['/mode', tr('切换会话模式', 'Switch mode'), liveEnabled(project) ? modeMenu : () => workersPanel(), 'mode'])
  if (liveEnabled(project) && supports('editor') && active?.id)
    items.push(['/editor', tr('生成一次输入预测', 'Predict next message'), () => predictInput(project, active), 'note'])
  if (supports('modules')) items.push(['/module', tr('已安装模块', 'Module catalog'), showModules, 'box'])
  for (const key of ['/login', '/logout'])
    items.push([key, tr('模型与账户', 'Models and accounts'), () => settings('models'), 'settings'])
  return items
}

// These are presentation choices, never permission checks. The host
// validates the requested operation again against the current session.
function discoverableActions() {
  return commands().filter(([key]) => {
    if (currentJob() && !['/queue', '/status', '/btw', '/tasks', '/help'].includes(key)) return false
    switch (key) {
      case '/login': case '/logout': return false // Both open the same account settings.
      case '/btw': case '/status': case '/editor': return !!active?.id
      case '/queue': return !!(active?.updates?.length || active?.followUps?.length)
      case '/plan': return !active.planning && !pendingThread(active)
      case '/review recent': return !pendingThread(active)
      case '/branch': return !!project?.branch
      default: return true
    }
  })
}

function quickActions() {
  const available = new Map(discoverableActions().map((row) => [row[0], row]))
  const keys = active?.id
    ? ['/queue', '/btw', '/skill:', '/plan', '/status', '/help']
    : ['/skill:', '/plan', '/review recent', '/help']
  return keys.map((key) => available.get(key)).filter(Boolean)
}

function commandHelp() {
  const rows = discoverableActions().filter(([key]) => key !== '/help')
  const panel = composerPanel(tr('可用操作', 'Available actions'), rows.map(([key, label, , glyph], i) =>
    `<button class="item" data-command="${i}">${icon(glyph, 'small')}<span>${label}</span><code>${key}</code></button>`).join(''))
  panel.querySelectorAll('[data-command]').forEach((b) => {
    b.onclick = () => {
      closeComposerPanel()
      rows[b.dataset.command][2]()
    }
  })
}

function dispatchLiveAction(text) {
  if (text === '/queue' && supports('queue')) {
    resetSlash()
    showQueue()
    return true
  }
  const aside = text.match(/^\/btw(?:\s+([\s\S]+))?$/)
  if (!active?.id || !(aside || text === '/status')) return false
  if (!supports(aside ? 'aside' : 'status')) return false
  resetSlash()
  if (aside) askAside(aside[1])
  else showSessionStatus()
  return true
}

function dispatchAction(text) {
  if (terminalInput(text)) {
    if (liveEnabled(project)) {
      confirmLocalCommand(text)
      return true
    }
    notify(tr('本地命令请在终端运行。草稿已保留，未发送给模型。', 'Run local commands in the terminal. Draft kept and nothing sent to the model.'))
    return true
  }
  if (liveEnabled(project) && supports('enhancements') && isActionText(text) && dispatchPlugin(text)) return true
  if (!isActionText(text) || commands().some(([key]) => key === text)) return false
  if (text.startsWith('/skill:') && supports('skills')) return false
  if (dispatchLiveAction(text)) return true
  if (liveEnabled(project) && /^\/mode (solo|coordinator)(?:\s+\S+)?$/.test(text)) {
    const [, mode, id] = text.split(/\s+/)
    if (mode === 'solo' || !id) {
      resetSlash()
      switchMode(mode, id)
      return true
    }
  }
  const chat = text.match(/^\/chat\s+(history|fork|restore|rename|compact)(?:\s+([\s\S]+))?$/)
  if (chat && active.id && supports('history')) {
    const [, action, args] = chat
    if (active.mode === 'coordinator' && ['fork', 'restore'].includes(action)) {
      notify(tr('检查点操作仅适用于 Solo 会话。', 'Checkpoints require a Solo chat.'))
      return true
    }
    if (!args || (action === 'history' && args === 'all') || action === 'compact' || action === 'rename' || /^\d+$/.test(args)) {
      resetSlash()
      if (action === 'rename') renameThread(project, active, args)
      else if (action === 'compact' && supports('compact')) compactChat(args)
      else checkpoints(action, args)
      return true
    }
  }
  if (text === '/model worker' && supports('workers')) {
    resetSlash()
    workersPanel()
    return true
  }
  const page = { '/settings permission': 'permissions', '/settings theme': 'appearance', '/settings language': 'general',
    '/settings features': 'features' }[text]
  if (page) {
    resetSlash()
    settings(page)
    return true
  }
  notify(tr('此命令或参数不可用。输入 /help 查看操作，草稿已保留。', 'Unavailable command or arguments. See /help. Draft kept.'))
  closeMenu()
  return true
}

async function draftReview() {
  const t = active, p = project
  if (!t || currentJob()) return
  if (input.value.trim()) {
    notify(tr('请先处理当前草稿。', 'Finish the current draft first.'))
    return
  }
  try {
    const { draft } = await actionRequest(p, { op: 'opening_prompt', language: tr('zh', 'en') })
    if (project !== p || active !== t || input.value || settingsPage || dialog.open) return
    if (!draft) {
      notify(tr('没有可供复查的本地提交，或项目设有专属输入。', 'No local commit to review, or this project has private inputs.'))
      return
    }
    input.value = t.draft = draft
    sizeInput()
    input.focus()
  } catch (error) {
    if (project === p && active === t) notify(String(error))
  }
}

function savedChat() {
  if (active?.id) return true
  notify(tr('请先打开已保存的会话。', 'Open a saved chat first.'))
  return false
}

function connection(p) {
  return { provider: p.provider, model: p.model, ...(p.thinking ? { thinking: p.thinking } : {}) }
}

// Never redirect a result or a retry to a new tab. If a write lost its
// acknowledgement, reconcile the original ID exactly once, without replay.
async function changeChat(command, t = active, p = project) {
  if (jobs.has(p.path) || active !== t || project !== p) return
  closeComposerPanel()
  const ticket = ++navigation
  let destination = t
  try {
    const data = await exchange(p.path, { ...command, session: t.id })
    if (command.op === 'fork') {
      destination = { turns: [] }
      p.threads.unshift(destination)
    }
    updateThread(destination, data)
    destination.error = destination.retry = null
    destination.updated = Date.now() / 1000
  } catch (error) {
    if (t.id) {
      try {
        updateThread(t, await exchange(p.path, { op: 'read', session: t.id }))
      } catch {
        t.needsRefresh = true
        t.request = null
      }
    }
    t.error = String(error)
  }
  if (active === t && ticket === navigation && !settingsPage) showThread(p, destination)
  else renderNav()
}

function startPlan() {
  if (active.planning || pendingThread(active)) {
    notify(active.planning ? tr('已在规划模式', 'Already planning') : tr('请先处理当前请求', 'Complete the current request first'))
    return
  }
  return changeChat({ op: 'plan' })
}

// Keep a captured panel identity across awaits, including replacement
// by a request to quit. All server text is written via textContent or escaped.
async function actionPanel(title, request, render) {
  const p = project, t = active
  composerPanel(title, `<section id="action-panel" aria-busy="true"><p role="status">${tr('正在读取…', 'Loading…')}</p></section>`)
  const panel = $('#action-panel')
  try {
    const data = await actionRequest(p, request)
    if (!panel.isConnected || active !== t) return
    panel.replaceChildren()
    render(panel, data)
  } catch (error) {
    panel.setAttribute('role', 'alert')
    panel.textContent = String(error)
  } finally {
    panel.removeAttribute('aria-busy')
  }
}

function showSessionStatus() {
  if (!savedChat()) return
  return actionPanel(tr('会话状态', 'Chat status'), { op: 'status', session: active.id }, (panel, data) => {
    const states = {
      complete: tr('已完成', 'Complete'), pending: tr('已暂停', 'Paused'),
      running: tr('运行中', 'Running'), waiting: tr('等待回应', 'Waiting for input'),
      interrupted: tr('待核实', 'Check result'),
    }
    const permissions = {
      default: tr('默认权限', 'Default'), 'auto-review': tr('自动审核', 'Auto-review'),
      'full-access': tr('完全访问', 'Full access'),
    }
    const rows = [
      [tr('状态', 'Status'), data.planning ? tr('规划', 'Planning') : states[data.status] || data.status],
      [tr('模型', 'Model'), [project.provider, project.model, project.thinking].filter(Boolean).join(' · ') || '—'],
      [tr('权限', 'Permissions'), permissions[data.permission] || data.permission],
      [tr('上下文估计', 'Estimated context'), '~' + data.estimated_input_tokens.toLocaleString() + ' tokens'],
    ]
    if (data.latest_usage) rows.push([tr('最近用量（输入 / 输出）', 'Last usage (in / out)'), data.latest_usage.input_tokens + ' / ' + data.latest_usage.output_tokens])
    if (data.latest_compaction) rows.push([tr('最近压缩', 'Last compaction'), data.latest_compaction.before_tokens + ' → ' + data.latest_compaction.after_tokens])
    const details = [
      [tr('工作区', 'Workspace'), project.path],
      [tr('会话', 'Chat'), data.session],
      [tr('检查点', 'Checkpoint'), '#' + data.revision],
    ]
    const list = (items) => `<dl>${items.map(([label, value]) => `<dt>${label}</dt><dd>${escapeText(value)}</dd>`).join('')}</dl>`
    panel.innerHTML = list(rows) + `<details><summary>${tr('工作区与检查点', 'Workspace and checkpoint')}</summary>${list(details)}</details>`
  })
}

function askAside(question = '') {
  if (!savedChat()) return
  if (!project.model) return settings('models')
  const t = active
  const title = tr('旁问', 'Side question')
  composerPanel(title, `<form id="aside-form"><p class="note">${tr('参考最近对话，单独调用模型。不会执行工具或写入会话。', 'Uses a separate model request with recent context. No tools or chat changes.')}</p>
    <textarea rows="3" required aria-label="${title}">${escapeText(question)}</textarea>
    <button class="primary">${tr('提问', 'Ask')}</button><p role="status"></p></form>`)
  const form = $('#aside-form'), field = form.querySelector('textarea')
  const send = form.querySelector('button'), message = form.querySelector('[role=status]')
  form.onsubmit = async (e) => {
    e.preventDefault()
    const text = field.value.trim()
    if (active !== t || !text || send.disabled) return
    send.disabled = field.readOnly = true
    message.textContent = tr('正在回答…', 'Answering…')
    try {
      const data = await actionRequest(project, { op: 'aside', session: t.id, text, ...connection(project) })
      if (!form.isConnected || active !== t) return
      send.remove()
      message.textContent = data.answer
      const note = form.querySelector('.note')
      note.textContent = tr('基于检查点', 'Based on checkpoint') + ' #' + data.revision +
        (data.truncated ? tr(' · 仅最近部分', ' · Recent excerpt only') : '')
    } catch (error) {
      send.disabled = field.readOnly = false
      message.textContent = String(error)
    }
  }
  if (question) form.requestSubmit()
}

function showSkills() {
  return actionPanel(tr('工作区技能', 'Workspace skills'), { op: 'skills' }, (panel, { skills }) => {
    for (const [name, description] of Object.entries(skills)) {
      const item = document.createElement('button')
      item.className = 'item'
      item.textContent = name + ' · ' + description
      item.onclick = () => {
        closeComposerPanel()
        input.value = active.draft = '/skill:' + name + ' ' + input.value
        sizeInput()
        input.focus()
      }
      panel.append(item)
    }
    if (!panel.children.length) panel.textContent = tr('当前工作区没有可用技能。', 'No skills in this workspace.')
  })
}

function showModules() {
  return actionPanel(tr('模块目录', 'Module catalog'), { op: 'modules' }, (panel, data) => {
    for (const module of data.modules) {
      const row = document.createElement('p')
      row.textContent = module.id + ' · ' + (module.installed_version || tr('未安装', 'Not installed'))
      panel.append(row)
    }
    const note = document.createElement('p')
    note.className = 'note'
    note.textContent = tr('已发现的能力', 'Discovered capabilities') + ' · ' + (data.capabilities.join(', ') || '—') +
      (liveEnabled(project) && supports('enhancements') ? '' : tr('。安装与启用请使用终端。', '. Install and enable from the terminal.'))
    panel.append(note)
    if (liveEnabled(project) && supports('enhancements') && active?.id) appendEnhancements(panel)
  })
}

function checkpoints(action, number, before) {
  if (!savedChat()) return
  const t = active
  const request = { op: 'history', session: t.id, ...(before != null ? { before } : {}) }
  return actionPanel(t.mode === 'coordinator' ? tr('检查点记录', 'Checkpoint log') : tr('检查点与分支', 'Checkpoints and branches'), request, (panel, data) => {
    panel.innerHTML = `<p class="note">${data.prompts} ${tr('次输入', 'prompts')} · ${data.count} ${tr('个检查点，仅列出已完成的可见对话。', 'checkpoints. Only completed, visible turns are listed.')}</p>`
    if (data.revisions) {
      const all = document.createElement('details')
      all.id = 'revision-log'
      all.open = number === 'all' || t.mode === 'coordinator'
      const title = document.createElement('summary')
      title.textContent = tr('全部修订号（含工具进度和状态变更）', 'All revisions including tool progress and status updates')
      const list = document.createElement('code')
      list.textContent = data.revisions.join(' · ')
      all.append(title, list)
      panel.append(all)
    }
    if (t.mode === 'coordinator') {
      panel.querySelector('p').textContent = tr(`${data.prompts} 次输入 · ${data.report_batches} 批成员汇报`,
        `${data.prompts} prompts · ${data.report_batches} report batches`)
      return
    }
    const choices = [[data.revision, tr('当前对话', 'Current chat')], ...data.checkpoints]
    for (const [revision, label] of choices) {
      const row = document.createElement('div')
      row.className = 'checkpoint'
      row.innerHTML = `<code>#${revision}</code><span class="ellipsis" title="${escapeText(label)}">${escapeText(label)}</span>`
      for (const [op, name] of [['fork', tr('创建分支', 'Fork')], ['rewind', tr('恢复至此', 'Restore')]]) {
        if (op === 'rewind' && revision === data.revision) continue
        const button = document.createElement('button')
        button.className = 'pref-button'
        button.textContent = name
        button.dataset[op] = revision
        button.disabled = !!pendingThread(t) || (revision === data.revision && !data.prompts)
        button.onclick = () => {
          composerPanel(name + ' · #' + revision, `<p>${escapeText(label)}</p><p class="note">${op === 'fork'
            ? tr('创建独立会话，保留原会话和草稿。已保存的图片会随会话复制。', 'Creates a separate chat. The original and draft stay intact. Saved images are copied to the new chat.')
            : tr('仅恢复对话，不会回滚工作区文件或重新运行工具。', 'Restores chat history only. Files stay unchanged and tools will not rerun.')}</p>
            <div class="flex confirm-actions"><button class="pref-button" id="cancel-checkpoint">${tr('取消', 'Cancel')}</button>
            <button class="primary" id="apply-checkpoint">${name}</button></div>`)
          $('#cancel-checkpoint').onclick = () => closeComposerPanel()
          $('#apply-checkpoint').onclick = () => changeChat({ op, revision, expected_revision: data.revision }, t)
        }
        row.append(button)
      }
      panel.append(row)
    }
    if (data.before != null) {
      const older = document.createElement('button')
      older.className = 'item'
      older.textContent = tr('更早的对话…', 'Earlier turns…')
      older.onclick = () => checkpoints(action, number, data.before)
      panel.append(older)
    }
    if (number && ['fork', 'restore'].includes(action))
      panel.querySelector(`[data-${action === 'restore' ? 'rewind' : 'fork'}="${number}"]`)?.click()
  })
}

function compactChat(hint = '') {
  if (!savedChat()) return
  if (!project.model) return settings('models')
  const t = active
  if (pendingThread(t)) return notify(tr('请先处理当前请求', 'Complete the current request first'))
  return actionPanel(tr('压缩上下文', 'Compact context'), { op: 'status', session: t.id }, (panel, data) => {
    const label = tr('希望摘要保留哪些信息？（选填）', 'What should the summary retain? (optional)')
    panel.innerHTML = `<p class="note">${tr('调用模型总结较早的对话，保留当前请求。', 'Summarize earlier messages using the model. The current request is kept.')}</p>
      <textarea aria-label="${label}" rows="3" placeholder="${label}">${escapeText(hint)}</textarea>
      <button id="compact-chat" class="primary">${tr('开始压缩', 'Compact')}</button>`
    $('#compact-chat').onclick = () => changeChat({
      op: 'compact', text: panel.querySelector('textarea').value, expected_revision: data.revision, ...connection(project),
    }, t)
  })
}

function reviewOutcome(t) {
  const { id, tool, text, revision } = t.recovery
  const label = tr('记录实际观察到的结果', 'Describe the verified result')
  const panel = composerPanel(tr('核实执行结果', 'Review outcome'), `<p>${escapeText(tool)} · ${escapeText(text)}<br><code>${escapeText(id)}</code></p>
    <p class="note">${tr('请先核对文件或命令输出。不能确定时请收起。记录后任务仍处于暂停状态。', 'Inspect files or command output first. Close this section if unsure. Recording the outcome leaves this task paused.')}</p>
    <textarea rows="3" aria-label="${label}" placeholder="${label}"></textarea>
    <div class="flex confirm-actions"><button class="pref-button" disabled data-outcome="failure">${tr('已核实失败', 'Verified failure')}</button>
    <button class="primary" disabled data-outcome="success">${tr('已核实成功', 'Verified success')}</button></div>`)
  const field = panel.querySelector('textarea')
  const buttons = panel.querySelectorAll('[data-outcome]')
  field.oninput = () => buttons.forEach((b) => (b.disabled = !field.value.trim()))
  buttons.forEach((b) => {
    b.onclick = () => changeChat({ op: 'resolve', call: id, outcome: b.dataset.outcome, text: field.value, expected_revision: revision }, t)
  })
}

function workersPanel(request = { op: 'workers' }) {
  return actionPanel(tr('协作记录与子任务模型', 'Workers and model'), request, (panel, data) => {
    const label = tr('子任务模型', 'Worker model')
    const models = project.models.filter((m) => m.configured)
    const selected = data.worker_model
    panel.innerHTML = `<p class="note">${liveEnabled(project) ? tr('在协作会话中查看成员并处理请求。', 'Review members and requests in your Coordinator chat.') : tr('显示已保存的工作区记录。请在终端启动、继续或审批协作任务。', 'Saved workspace records. Start, resume or approve coordinated tasks in the terminal.')}</p>
      <label>${label}<select id="worker-model"></select></label>
      <button id="save-worker-model" class="pref-button">${tr('保存', 'Save')}</button>`
    const select = $('#worker-model')
    select.add(new Option(tr('跟随主对话', 'Follow main chat'), ''))
    for (const [index, m] of models.entries()) {
      const label = [m.provider, m.model, m.thinking].filter(Boolean).join(' · ')
      select.add(new Option(label, String(index)))
    }
    if (selected) {
      select.add(new Option(selected.filter(Boolean).join(' · '), 'current'))
      select.value = 'current'
    }
    const save = $('#save-worker-model')
    save.disabled = true
    select.onchange = () => (save.disabled = select.value === 'current' || (!selected && !select.value))
    save.onclick = () => workersPanel({ op: 'worker_model', ...(select.value ? connection(models[select.value]) : {}) })
    for (const worker of data.workers) {
      const row = document.createElement('div')
      row.className = 'project-note'
      const deps = worker.blocked_by?.join(', ')
      row.textContent = [worker.name, worker.status, worker.delivery,
        deps && tr('依赖 ', 'Waiting for ') + deps].filter(Boolean).join(' · ')
      panel.append(row)
    }
    if (!data.workers.length) {
      const empty = document.createElement('p')
      empty.textContent = tr('暂无子任务记录。', 'No saved workers.')
      panel.append(empty)
    }
  })
}

function projectPanel(section, request = { op: 'project' }) {
  const memory = section === 'memory'
  const title = memory ? tr('项目记忆', 'Project memory') : tr('专属输入', 'Private inputs')
  return actionPanel(title, request, (panel, data) => {
    const apply = (change) => projectPanel(section, change)
    const label = memory ? tr('项目约定', 'Project note') : tr('工作区文件路径', 'Workspace file path')
    const hint = memory
      ? tr('与终端共用，供协作任务读取。留空主题可添加固定约定。', 'Shared with terminal workers. Leave the topic empty to pin a note.')
      : tr('仅限制 Coordinator 和子任务，不限制 Solo。有专属输入时协作任务禁用命令和新工作树。', 'Only coordinated tasks are restricted. Private inputs disable their shell and new worktrees. Solo is unaffected.')
    panel.innerHTML = `<p class="note">${hint}</p><form id="project-entry">
      ${memory ? `<input id="topic" aria-label="${tr('主题', 'Topic')}" placeholder="${tr('主题（可选）', 'Topic (optional)')}">` : ''}
      <textarea required id="project-value" rows="${memory ? 3 : 1}" aria-label="${label}" placeholder="${label}"></textarea>
      <button class="primary">${memory ? tr('保存约定', 'Save note') : tr('设为专属', 'Reserve')}</button></form>`
    const field = $('#project-value')
    const topic = $('#topic')
    const confirm = (title, value, change) => {
      composerPanel(title, `<p>${escapeText(value)}</p><div class="flex confirm-actions">
        <button class="pref-button" id="cancel-project">${tr('取消', 'Cancel')}</button>
        <button class="danger" id="confirm-project">${tr('确认', 'Confirm')}</button></div>`)
      $('#cancel-project').onclick = () => projectPanel(section)
      $('#confirm-project').onclick = () => apply(change)
    }
    $('#project-entry').onsubmit = (e) => {
      e.preventDefault()
      const text = field.value.trim()
      if (!text) return field.focus()
      if (!memory) return apply({ op: 'reserve', path: text })
      const name = topic.value.trim()
      const change = { op: 'remember', text, ...(name ? { topic: name } : {}) }
      if (Object.hasOwn(data.topics, name))
        confirm(tr('替换主题？', 'Replace topic?'), name + ' · ' + text, change)
      else apply(change)
    }
    function row(text, action, change) {
      const item = document.createElement('div')
      item.className = 'project-note'
      const content = document.createElement('span')
      content.textContent = text
      item.append(content)
      if (change) {
        const button = document.createElement('button')
        button.className = 'pref-button'
        button.textContent = action
        button.onclick = () => confirm(action + '?', text, change)
        item.append(button)
      }
      panel.append(item)
    }
    if (memory) {
      for (const note of data.notes) row(note)
      for (const [name, value] of Object.entries(data.topics))
        row(name + ' · ' + value, tr('删除主题', 'Forget'), { op: 'forget', topic: name })
      if (data.notes.length || Object.keys(data.topics).length) {
        const clear = document.createElement('button')
        clear.className = 'danger'
        clear.textContent = tr('清空项目记忆', 'Clear project memory')
        clear.onclick = () => confirm(clear.textContent + '?', project.path, { op: 'clear_memory' })
        panel.append(clear)
      }
    } else {
      for (const path of data.private_inputs) row(path, tr('解除限制', 'Release'), { op: 'release_input', path })
    }
  })
}
