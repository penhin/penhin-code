const { invoke, Channel } = window.__TAURI__.core
const app = $('#app'),
  nav = $('#projects'),
  flow = $('#flow'),
  timeline = $('#timeline'),
  workspaceSwitch = $('#switch-workspace'),
  input = $('#input'),
  menu = $('#menu'),
  dialog = $('#dialog')
const compact = matchMedia('(max-width:900px)')
let project = null,
  active = null,
  navigation = 0,
  sequence = 0
// Webview storage contains presentation preferences and recent paths, never the chat log.
let recentPaths = JSON.parse(localStorage.getItem('recent') || '[]')
const projects = recentPaths.map((path) => ({
  path,
  name: path.split(/[\\/]/).pop() || path,
  threads: [],
  open: false,
}))

function status(message = '', error = false) {
  const el = $('#status')
  el.hidden = !message
  el.textContent = message
  el.classList.toggle('error', error)
}

function controls() {
  const operation = currentJob()
  if (operation && !operation.predicting) clearDraftHelp()
  const writing = operation?.predicting && input.value
  const running = operation?.running && !writing
  $('#composer').hidden = !active
  $('#more').hidden = !active
  const mode = $('#mode')
  const lead = active?.mode === 'coordinator'
  if (lead !== mode.classList.contains('coordinator')) mode.querySelector('.i').outerHTML = icon(lead ? 'team' : 'mode')
  mode.classList.toggle('coordinator', lead)
  const modeName = active?.planning ? tr('规划', 'Plan') : lead ? tr('协作', 'Coordinator') : 'Solo'
  mode.querySelector('span').textContent = modeName
  renderTeam()
  mode.classList.toggle('planning', !!active?.planning)
  const modeMenuLabel = tr('会话模式与权限', 'Mode and permissions')
  mode.title = active?.planning
    ? tr('规划中，确认计划后执行', 'Planning · approval required')
    : modeMenuLabel
  mode.ariaLabel = modeName + ' · ' + modeMenuLabel
  mode.disabled = !!operation
  $('#attach').disabled = !!operation || !!active?.request || pickingFiles
  $('#model').disabled = !!operation
  const send = $('#send')
  send.innerHTML = running ? '<span class="stop"></span>' : icon('up')
  const shortcut = useModifiedEnter() ? 'Ctrl/Cmd+Enter' : 'Enter'
  const steering = operation?.canSteer && operation.thread === active && !operation.cancelRequested
  $('#steer-actions').hidden = !steering
  $('#steer').textContent = tr('补充', 'Update')
  $('#steer').title = tr(`补充当前任务 (${shortcut})`, `Guide this task (${shortcut})`)
  $('#steer-options').title = $('#steer-options').ariaLabel = tr('补充选项', 'Update options')
  renderSteering()
  send.title = running
    ? tr('停止本轮 (Esc)', 'Stop (Esc)')
    : tr(`发送消息 (${shortcut})`, `Send message (${shortcut})`)
  send.setAttribute('aria-label', send.title)
  const waiting = pendingThread(active)
  send.disabled = !running && ((!writing && !!operation) || !!waiting)
  input.ariaLabel = steering
    ? tr('补充当前任务的要求', 'Add instructions to this task')
    : running || waiting
      ? tr('下一条消息草稿', 'Draft your next message')
      : tr('输入消息', 'Message')
  input.placeholder = steering || running || waiting
    ? input.ariaLabel + '…'
    : messagePlaceholder()
  $('#new').disabled = !!operation
  $('#more').disabled = !!operation && !running
  $('#jump-end').title = $('#jump-end').ariaLabel = tr('回到底部', 'Scroll to latest')
}

function renderPermission(mode) {
  const descriptions = {
    default: [
      tr('默认权限', 'Default'),
      tr(
        '写入文件前询问，常见只读检查直接运行',
        'Ask before writing files. Run common read-only checks directly.',
      ),
    ],
    'auto-review': [
      tr('自动审核', 'Auto-review'),
      tr(
        '普通项目文件可直接写入，受保护文件和其他命令由模型审核',
        'Write ordinary project files directly. The model reviews protected files and other commands.',
      ),
    ],
    'full-access': [
      tr('完全访问', 'Full access'),
      tr('直接运行工具和命令，跳过审批', 'Run tools and commands without approval.'),
    ],
  }
  const [label, description] = descriptions[mode]
  $('#permission').hidden = mode === 'default'
  $('#permission').dataset.mode = mode
  $('#permission span').textContent = label
  $('#permission').title = description
}

function threadTitle(thread) {
  if (thread.title && !(thread.naming && thread.title_source === 'fallback')) return thread.title
  return thread.mode === 'coordinator' ? tr('项目协作', 'Project team') : tr('新会话', 'New chat')
}
function renderWorkspaceSwitch() {
  // Keep the same switcher available when the first message replaces the welcome screen.
  const home = $('#open')
  const location = $('#workspace-location') || home?.parentElement || $('#chat-heading')
  if (workspaceSwitch.parentElement !== location) {
    if (location.id === 'chat-heading') $('#jump-end').before(workspaceSwitch)
    else location.append(workspaceSwitch)
  }
  workspaceSwitch.hidden = !project && !projects.length
  workspaceSwitch.querySelector('.ellipsis').textContent = project?.name || tr('最近工作区', 'Recent workspaces')
  const switchLabel = tr('切换工作区', 'Switch workspace')
  workspaceSwitch.ariaLabel = project ? switchLabel + ' · ' + project.name : tr('最近工作区', 'Recent workspaces')
  const shortcut = /Mac/.test(navigator.platform) ? '⌘+O' : 'Ctrl+O'
  workspaceSwitch.title = `${switchLabel} (${shortcut})` + (project ? ' · ' + project.path : '')
}
function setChatTitle(title) {
  $('#chat-title').textContent = title
  workspaceSwitch.classList.toggle('icon-only', title === project?.name && workspaceSwitch.parentElement.id === 'chat-heading')
}
// Older conversations and disconnected providers may still use the first request.
const promptVisibility = new IntersectionObserver((entries) => {
  const entry = entries.at(-1)
  if (entry.target.isConnected && active && !['manual', 'generated'].includes(active.title_source))
    setChatTitle(entry.isIntersecting ? project.name : threadTitle(active))
}, { root: flow })
function renderChatTitle() {
  promptVisibility.disconnect()
  renderWorkspaceSwitch()
  const title = active ? threadTitle(active) : tr('工作区', 'Workspace')
  const prompt = timeline.querySelector('.turn:first-child .prompt-bubble')
  const question = visibleTurns(active)[0]?.question?.trim().replace(/\s+/g, ' ')
  const repeated = prompt && question && !['manual', 'generated'].includes(active.title_source) && title === question
  setChatTitle(repeated ? project.name : title)
  if (repeated) promptVisibility.observe(prompt)
}
// A background task can reorder both lists while a row or its menu has focus.
const navIds = new WeakMap()
let nextNavId = 0
function navRow(item, attributes, content, options) {
  if (!navIds.has(item)) navIds.set(item, 'nav-' + ++nextNavId)
  const id = navIds.get(item)
  const more = options ? `<button id="${id}-more" class="nav-more icon" aria-label="${options}"
    aria-labelledby="${id}-more ${id}" aria-haspopup="menu" aria-controls="menu" aria-expanded="false">${icon('more')}</button>` : ''
  return `<div class="nav-row"><button id="${id}" ${attributes}>${content}</button>${more}</div>`
}
function navProject(p, i) {
  const folder = navRow(p,
    `class="folder" data-folder="${i}" title="${escapeText(p.path)}" aria-expanded="${p.open}"`,
    `${icon('folder')}<span class="ellipsis" ${p === project ? 'id="projectName"' : ''}>${escapeText(p.name)}</span>
      <span class="spacer"></span>${p.open ? '' : folderBadge(p)}${icon(p.open ? 'down' : 'right', 'small')}`,
    p.models && tr('工作区选项', 'Workspace options'))
  const job = jobs.get(p.path)
  const group = `<section class="project ${p.open ? 'open' : ''}" data-job="${job?.running ? job.id : ''}">${folder}`
  if (!p.open) return group + '</section>'
  const threads = p.threads.map((t, j) => navRow(t,
    `data-thread="${i}-${j}" class="thread ${t === active ? 'active' : ''}" aria-current="${t === active}"`,
    `<span class="ellipsis">${t.mode === 'coordinator' ? icon('team', 'small') : ''}<span class="thread-title">${escapeText(threadTitle(t))}</span></span>${taskBadge(t)}`,
    (!job?.thread || job.thread === t) && tr('会话选项', 'Chat options'))).join('')
  const archive = p.archived?.length ? `<button class="thread archived" data-archive="${i}">${icon('archive', 'small')}${tr('已归档', 'Archived')} · ${p.archived.length}</button>` : ''
  return `${group}<div class="group">${threads}</div>${archive}</section>`
}
function renderNav() {
  renderJobs()
  const tools = $('#project-tools')
  const panelButton = nav.contains(panelAnchor) && panelAnchor.id
  const anchor = nav.contains(menuAnchor) ? menuAnchor : null
  const focus = anchor || (nav.contains(document.activeElement) ? document.activeElement : null)
  const previous = focus?.closest('.project')
  nav.innerHTML = projects.map(navProject).join('')
  const folder = $('#projectName')?.closest('.nav-row')
  tools.hidden = !folder || !project.open
  if (folder) folder.after(tools)
  else nav.append(tools)
  if (panelButton) panelAnchor = document.getElementById(panelButton)
  if (!focus) return
  const next = focus.isConnected ? focus : document.getElementById(focus.id)
  if (anchor && next && previous.dataset.job === next.closest('.project').dataset.job) {
    menuAnchor = next
    next.setAttribute('aria-expanded', 'true')
    positionMenu(next)
  } else {
    if (anchor) closeMenu()
    const fallback = previous?.querySelector('.folder').id
    ;(next || document.getElementById(fallback))?.focus({ preventScroll: true })
  }
}
function welcome() {
  if (!project) return `<button id="open" class="primary">${icon('folder')}${tr('打开项目文件夹', 'Open project folder')}</button>`
  if (active?.planning) return `<h2>${tr('制定计划', 'Plan task')}</h2>
    <small>${tr('确认计划前只读取文件和提问。', 'Only reading and asking questions until you approve the plan.')}</small>`
  if (active?.compacted) return `<h2>${tr('已压缩上下文', 'Context compacted')}</h2>
    <small>${tr('已保留摘要，可在检查点查看原对话。', 'Summary saved. Earlier messages are in Checkpoints.')}</small>`
  return `<h2 id="workspace-location"></h2><small>${escapeText(project.path)}</small>`
}
const promptSizes = new ResizeObserver((entries) => fitPrompts(entries.map((entry) => entry.target)))
function renderThread() {
  renderGit()
  const turns = visibleTurns(active)
  promptSizes.disconnect()
  timeline.innerHTML = turns.length
    ? turns.map(turnHTML).join('')
    : `<div id="empty">${mark}${welcome()}</div>`
  observePrompts(timeline)
  renderChatTitle()
  if (!project) $('#open').onclick = pickProject
  $('#pending').replaceChildren()
  if (active && !active.live) showRequest(active)
  taskStatus()
  renderNav()
  controls()
}
function currentModel(p) {
  return p.models.find((m) => m.provider === p.provider && m.model === p.model)
}
function renderModel() {
  if (prediction && !prediction.valid()) clearDraftHelp()
  const b = $('#model')
  const profile = currentModel(project)
  const label = project.model ? modelLabel(profile || project) : tr('选择模型', 'Choose model')
  const effort = profile?.levels?.length ? thinkingLabel(project.thinking) : ''
  const model = project.model ? tr('模型', 'Model') + ' · ' + label : label
  b.title = b.ariaLabel = effort ? model + ' · ' + tr('推理强度', 'Reasoning effort') + ' ' + effort : model
  b.innerHTML = '<span class="ellipsis">' + escapeText(label) + '</span>' +
    (effort ? '<span id="thinking">' + escapeText(effort) + '</span>' : '') + icon('down', 'small')
  refreshUsage()
}
function sizeInput() {
  if (draftHelpText !== input.value) clearDraftHelp()
  // Measuring at auto height briefly grows the viewport and can clamp scrollTop.
  const top = flow.scrollTop
  const follow = nearBottom()
  input.style.height = 'auto'
  input.style.height = input.scrollHeight + 'px'
  if (follow) scrollEnd()
  else flow.scrollTop = top
}
function leaveThread() {
  clearDraftHelp()
  closeComposerPanel(false)
  ++navigation
  closeMenu()
  sidebarDismiss()
  if (active) {
    active.scroll = flow.scrollTop
    active.follow = nearBottom()
    active.draft = input.value
    const field = $('#pending textarea')
    active.answer = field?.value ? { request: field.dataset.request, value: field.value } : null
  }
}
function showHome() {
  leaveThread()
  active = project = null
  for (const p of projects) p.open = false
  input.value = ''
  $('#files').replaceChildren()
  renderThread()
  refreshUsage()
  $('#open').focus({ preventScroll: true })
}
function showThread(p, t) {
  leaveThread()
  active = t
  project = p
  t.unread = false
  p.last = t
  if (t.id && t.id === p.team?.owner && p.team.pending) scheduleTeam(p)
  p.open = true
  localStorage.setItem('lastWorkspace', p.path)
  // Keep the sidebar stationary. The picker follows actual visits, including cached workspaces.
  if (recentPaths[0] !== p.path) {
    recentPaths = [p.path, ...recentPaths.filter((path) => path !== p.path)]
    localStorage.setItem('recent', JSON.stringify(recentPaths.slice(0, 12)))
  }
  renderThread()
  // A different client may have answered this question while we were away.
  const field = $('#pending textarea')
  if (t.answer?.request && field?.dataset.request === t.answer.request) field.value = t.answer.value
  t.answer = null
  renderFiles()
  renderModel()
  if (p.permission) renderPermission(p.permission)
  input.value = t.draft || ''
  sizeInput()
  input.focus({ preventScroll: true })
  const cursor = t.cursor ?? input.value.length
  input.setSelectionRange(cursor, cursor)
  refreshDraftHelp()
  flow.scrollTop = t.follow === false ? t.scroll : flow.scrollHeight
  feedBottom()
  $('.thread.active')?.scrollIntoView({ block: 'nearest' })
}

function updateThread(t, data) {
  if (t.pendingFor && t.pendingFor !== data.request?.id) {
    t.pendingFor = null
    restoreUpdates(t, t.updates.splice(0))
  }
  t.id = data.session
  t.mode = data.mode || t.mode
  t.revision = data.revision
  // A later turn may already have been in flight when the title was published.
  const sameFirst = t.turns?.[0] && t.turns[0].question === data.turns[0]?.question &&
    t.turns[0].task?.id === data.turns[0]?.task?.id
  if (!sameFirst || data.title_source !== 'fallback' || t.title_source !== 'generated') {
    t.title = data.title
    t.title_source = data.title_source
  }
  if (!sameFirst || data.title_source !== 'fallback') t.naming = null
  for (const index of t.expandedPrompts || []) {
    const previous = t.live && index === t.liveIndex ? t.live : t.turns[index]
    if (previous?.question !== data.turns[index]?.question) t.expandedPrompts.delete(index)
  }
  t.turns = data.turns
  t.request = data.request
  t.status = data.status
  t.planning = data.planning
  t.compacted = data.compacted
  t.recovery = data.recovery
  t.outcome = data.turns.at(-1)?.task?.status
  t.needsRefresh = false
}
async function visitThread(p, t, current = () => true) {
  const ticket = ++navigation
  const job = jobs.get(p.path)
  if (job) {
    if (job.thread) showThread(p, job.thread)
    if (t !== job.thread) notify(tr('此工作区仍有任务在运行。', 'This workspace is busy.'))
    return
  }
  if (t.id) {
    const result = await exchange(p.path, { op: 'read', session: t.id })
    if (!current()) return
    updateThread(t, result)
    p.permission = result.permission
    if (!t.retry) t.error = null
  }
  if (ticket === navigation) showThread(p, t)
}
const openThread = guard(visitThread)
function newThread(p = project) {
  if (!p) return pickProject()
  if (jobs.has(p.path)) return
  let t = p.threads.find((t) => !t.id && !t.draft && !t.files?.length && !t.images?.length && !t.error)
  if (!t) {
    t = { turns: [] }
    p.threads.unshift(t)
  }
  showThread(p, t)
}
function mergeCatalog(p, result) {
  const previous = p.threads || []
  const sessions = result.sessions.filter((row) => row.mode !== 'coordinator' || runtimeBridge).map((row) => {
    const thread = previous.find((t) => t.id === row.id) || {}
    // A catalog row cannot confirm that an earlier approval is still current.
    if (row.status) thread.request = null
    return Object.assign(thread, row)
  })
  p.threads = previous.filter((t) => !t.id).concat(sessions)
  p.archived = result.archived || []
  p.permission = result.permission
  p.capabilities = new Set(result.capabilities || [])
}
async function visitProject(path, { refresh = false, current = () => true } = {}) {
  const cached = projects.find((p) => p.path === path)
  const job = jobs.get(path)
  if (cached && job?.thread) return showThread(cached, job.thread)
  if (job) throw new Error(tr('此工作区仍有任务在运行。', 'This workspace is busy.'))
  if (cached?.models && !refresh) {
    if (cached === project) return
    const last = cached.threads.find((t) => t.unread || t.request) || cached.last
    if (last && cached.threads.includes(last)) return visitThread(cached, last, current)
    return newThread(cached)
  }
  const ticket = ++navigation
  const result = await exchange(path, { op: 'list' })
  if (!current()) return
  let p = projects.find((x) => x.path === result.path)
  if (p) projects.splice(projects.indexOf(p), 1)
  else p = {}
  mergeCatalog(p, result)
  Object.assign(p, {
    name: result.name,
    path: result.path,
    models: result.models,
    modelLocked: result.model_locked,
  })
  if (!p.modelOverride || !currentModel(p)) {
    p.modelOverride = false
    p.model = result.model
    p.provider = result.provider
    p.thinking = result.thinking ?? currentModel(p)?.thinking
  }
  projects.unshift(p)
  refreshGit(p)
  if (ticket !== navigation) return renderNav()
  if (p !== project || !p.threads.includes(active)) return newThread(p)
  showThread(p, active)
  if (active.status === 'waiting' && !active.request) return openThread(p, active)
}
const loadProject = guard((path) => visitProject(path, { refresh: true }))
const resumeProject = guard(visitProject)
async function selectFolder(current = () => true) {
  const path = await invoke('select_workspace')
  if (!current()) return
  if (path && localStorage.getItem('restore') === 'on') trustWorkspace(path)
  return path
}
const pickProject = guard(async () => {
  const path = await selectFolder()
  if (path) await loadProject(path)
})
nav.onclick = (e) => {
  const b = e.target.closest('button')
  if (!b) return
  if (b.matches('.nav-more')) return navMenu(b.parentElement)
  if (b.dataset.archive != null) return showArchived(projects[b.dataset.archive])
  if (b.dataset.folder != null) {
    const p = projects[b.dataset.folder]
    if (p !== project) return resumeProject(p.path)
    p.open = !p.open
    renderNav()
  } else if (b.dataset.thread) {
    const [i, j] = b.dataset.thread.split('-')
    openThread(projects[i], projects[i].threads[j])
  }
}

function send() {
  if (currentJob()?.predicting) return sendAfterPrediction()
  if (!active || currentJob()) return
  closeComposerPanel(false)
  const text = input.value.trim()
  if (text === '/') {
    slashMenu()
    return
  }
  if (dispatchAction(text)) return
  const local = commands().find(([key]) => key === text)
  if (local) {
    resetSlash()
    local[2]()
    return
  }
  if (pendingThread(active)) {
    notify(
      tr(
        '请先处理当前请求，草稿会保留。',
        'Please respond to the current request first. Your draft will be kept.',
      ),
    )
    return
  }
  const files = active.files || []
  const images = active.images || []
  if (!text && !files.length && !images.length) {
    input.focus()
    return
  }
  const refs = files.length ? '\n\n' + tr('引用文件 ', 'Referenced files ') + JSON.stringify(files) : ''
  // The send button becomes Stop immediately. Keep the next keystroke in the draft.
  input.focus({ preventScroll: true })
  run({ op: 'run', text: (text + refs).trim(), ...(images.length ? { images } : {}) })
}
$('#send').onclick = () => {
  const job = currentJob()
  if (job?.running && !(job.predicting && input.value)) cancel(job)
  else send()
}
$('#steer').onclick = () => steer()
$('#steer-options').onclick = () => {
  const job = currentJob()
  popup($('#steer-options'), [
    ...(job?.retractable && !active.updates?.length ? [[tr('尝试撤回并停止', 'Withdraw if unanswered and stop'), () => withdrawTask(job), 'back']] : []),
    [tr('补充当前任务', 'Guide this task'), () => steer(false, job), 'up'],
    [tr('优先纠偏 (Ctrl+Shift+Enter)', 'Prioritize correction (Ctrl+Shift+Enter)'), () => steer(true, job), 'activity'],
    ...(supports('queue') ? [[tr('排入下一任务 (Alt+Enter)', 'Queue next task (Alt+Enter)'), () => steer(false, job, true), 'plus']] : []),
  ])
}
const systemTheme = matchMedia('(prefers-color-scheme: dark)')
function tone(mode = localStorage.getItem('tone') || 'light') {
  const night = mode === 'system' ? systemTheme.matches : mode === 'night'
  document.documentElement.dataset.tone = night ? 'night' : 'light'
  const b = $('#tone')
  b.title = b.ariaLabel = night ? tr('切换浅色', 'Use light theme') : tr('切换深色', 'Use dark theme')
  b.innerHTML = icon(night ? 'sun' : 'moon')
  localStorage.setItem('tone', mode)
  paintWinter(settingsPage || 'workspace')
}
systemTheme.addEventListener('change', () => {
  if (localStorage.getItem('tone') === 'system') tone()
})
let toastTimer
function notify(text) {
  clearTimeout(toastTimer)
  $('#notice').textContent = text
  $('#notice').hidden = false
  toastTimer = setTimeout(() => ($('#notice').hidden = true), 2400)
}
let menuAnchor
function closeMenu() {
  if (menuAnchor) {
    menuAnchor.setAttribute('aria-expanded', 'false')
    if (menu.contains(document.activeElement)) menuAnchor.focus({ preventScroll: true })
    menuAnchor = null
  }
  menu.removeAttribute('role')
  $('#usage').setAttribute('aria-expanded', 'false')
  clearTimeout(referenceTimer)
  ++referenceToken
  menu.hidden = true
}
function popup(anchor, items) {
  closeMenu()
  menuAnchor = anchor
  anchor.setAttribute('aria-expanded', 'true')
  anchor.setAttribute('aria-controls', 'menu')
  menu.setAttribute('role', 'menu')
  menu.innerHTML = ''
  for (const item of items) {
    if (!item) {
      const divider = document.createElement('div')
      divider.setAttribute('role', 'separator')
      menu.append(divider)
      continue
    }
    const [label, action, svg, chosen, shortcut] = item
    const b = document.createElement('button')
    b.setAttribute('role', 'menuitem')
    b.innerHTML =
      (svg ? icon(svg, 'small') : '') +
      '<span class="ellipsis">' +
      escapeText(label) +
      '</span>' +
      (chosen ? icon('check', 'small') : '') +
      (shortcut ? '<kbd>' + escapeText(shortcut) + '</kbd>' : '')
    b.classList.toggle('chosen', !!chosen)
    b.onclick = () => {
      closeMenu()
      action()
    }
    menu.append(b)
  }
  menu.dataset.anchor = anchor.id
  menu.hidden = false
  menu.scrollTop = 0
  positionMenu(anchor)
  if (anchor !== input) (menu.querySelector('.chosen') || menu.firstElementChild)?.focus({ preventScroll: true })
}
function menuKeys(e) {
  if (!menuAnchor || menu.hidden || e.isComposing || menu.dataset.anchor === 'references') return false
  if (e.key === 'Tab' && menu.contains(e.target)) {
    closeMenu()
    return false
  }
  if (!['ArrowDown', 'ArrowUp', 'Home', 'End', 'Escape'].includes(e.key)) return false
  if (e.target === input && !['ArrowDown', 'ArrowUp', 'Escape'].includes(e.key)) return false
  e.preventDefault()
  e.stopPropagation()
  if (e.key === 'Escape') closeMenu()
  else {
    const items = [...menu.querySelectorAll('[role=menuitem]')]
    const index = items.indexOf(e.target)
    const first = items[0], last = items.at(-1)
    const destination = { Home: first, End: last,
      ArrowDown: items[index + 1] || first,
      ArrowUp: items[index - 1] || last }
    destination[e.key]?.focus()
  }
  return true
}
menu.addEventListener('keydown', menuKeys)
// Float editor actions in the space above the input. Nothing in the
// transcript or the draft is resized or scrolled to make room for them.
function editorSpace() {
  const box = $('#composer').getBoundingClientRect()
  const ceiling = $('#window-bar').getBoundingClientRect().bottom + 8
  const bottom = box.top - 10
  return { box, bottom, height: Math.max(0, bottom - ceiling) }
}
function positionMenu(anchor) {
  const fromDraft = !!anchor.closest('.draft')
  const { box, bottom, height } = editorSpace()
  const rect = anchor.getBoundingClientRect()
  menu.classList.toggle('from-draft', fromDraft)
  menu.style.width = anchor === input ? Math.min(360, box.width) + 'px' : ''
  menu.style.maxHeight = fromDraft ? Math.min(340, height) + 'px' : ''
  const alignRight = anchor.id === 'model' || anchor.id === 'steer-options'
  const left = fromDraft ? (alignRight ? box.right - menu.offsetWidth : box.left)
    : anchor.id === 'more' ? rect.left : nav.contains(anchor) ? rect.left + 30 : rect.right - menu.offsetWidth
  menu.style.left = Math.max(12, Math.min(left, innerWidth - menu.offsetWidth - 12)) + 'px'
  const top = fromDraft ? bottom - menu.offsetHeight
    : rect.top > menu.offsetHeight + 12 ? rect.top - menu.offsetHeight - 7 : rect.bottom + 7
  const bar = $('#window-bar').getBoundingClientRect().bottom
  menu.style.top = Math.max(bar + 4, Math.min(top, innerHeight - menu.offsetHeight - 12)) + 'px'
}

let panelAnchor = null
function positionComposerPanel() {
  const panel = $('#composer-panel')
  if (!panel) return
  const { bottom, height } = editorSpace()
  const dock = $('#dock').getBoundingClientRect()
  panel.style.bottom = dock.bottom - bottom + 'px'
  panel.style.maxHeight = Math.min(340, height) + 'px'
}
const editorResize = new ResizeObserver(() => {
  positionComposerPanel()
  if (!menu.hidden && menuAnchor?.closest('.draft')) positionMenu(menuAnchor)
})
for (const element of [$('#dock'), $('#composer'), flow]) editorResize.observe(element)

function closeComposerPanel(restore = true) {
  const panel = $('#composer-panel')
  if (!panel) return
  const target = panelAnchor
  panel.remove()
  panelAnchor = null
  if (target?.getAttribute('aria-controls') === 'composer-panel') target.setAttribute('aria-expanded', 'false')
  if (restore) (target?.isConnected && !target.disabled ? target : input).focus({ preventScroll: true })
}
function composerPanel(title, body) {
  closeMenu()
  // Drawer actions must release the inert workspace before focusing the card.
  if (app.classList.contains('show')) sidebar(false)
  const target = panelAnchor || document.activeElement
  closeComposerPanel(false)
  panelAnchor = target?.closest('button') || input
  if (panelAnchor.getAttribute('aria-controls') === 'composer-panel') panelAnchor.setAttribute('aria-expanded', 'true')
  const panel = document.createElement('section')
  panel.id = 'composer-panel'
  panel.tabIndex = -1
  panel.setAttribute('aria-labelledby', 'panel-title')
  panel.innerHTML = `<div class="panel-heading flex"><h2 id="panel-title" class="ellipsis">${title}</h2>
    <span class="spacer"></span><button id="panel-dismiss" type="button" class="icon"
    aria-label="${tr('收起 (Esc)', 'Collapse (Esc)')}">${icon('close')}</button></div>
    <div class="panel-body">${body}</div>`
  $('#dock').append(panel)
  positionComposerPanel()
  $('#panel-dismiss').onclick = () => closeComposerPanel()
  const field = panel.querySelector('input:not([type=hidden]),textarea:not([readonly])')
  const initial = field || panel
  initial.focus({ preventScroll: true })
  return panel
}
document.addEventListener('click', (event) => {
  if (event.target === input && $('#spelling-panel')) return
  if (!event.target.closest('#composer-panel, #menu, dialog')) closeComposerPanel(false)
}, true)

function modal(title, body) {
  closeComposerPanel(false)
  closeMenu()
  dialog.innerHTML =
    '<h2 id="dialog-title" class="flex">' +
    title +
    `<span class="spacer"></span><button class="icon" id="dismiss" aria-label="${tr('关闭', 'Close')}">` +
    icon('close') +
    '</button></h2>' +
    body
  $('#dismiss').onclick = () => dialog.close()
  if (!dialog.open) dialog.showModal()
  const field = dialog.querySelector('input:not([type=hidden]),textarea')
  if (field) field.focus()
  else $('#dismiss').focus({ preventScroll: true })
}
// Keep form validation inside the application, including dynamically replaced login forms.
document.addEventListener('invalid', (event) => {
  event.preventDefault()
  const field = event.target
  field.setAttribute('aria-invalid', 'true')
  field.focus()
  let error = $('#validation-error')
  if (!error) {
    error = document.createElement('p')
    error.id = 'validation-error'
    error.setAttribute('role', 'alert')
    field.form?.append(error)
  }
  error.textContent = field.validity.valueMissing
    ? tr('请填写必填项。', 'Fill in the required field.')
    : tr('请检查输入的格式。', 'Check the field format.')
}, true)
document.addEventListener('input', (event) => {
  event.target.removeAttribute('aria-invalid')
  $('#validation-error')?.remove()
})
function entry(title, initial, placeholder, action) {
  const panel = composerPanel(
    title,
    `<form><input required maxlength="60" placeholder="${placeholder}" aria-label="${placeholder}" value="${escapeText(initial)}"><div class="flex"><span class="spacer"></span><button class="confirm">${tr('确定', 'Confirm')}</button></div></form>`,
  )
  panel.querySelector('input').select()
  panel.querySelector('form').onsubmit = (e) => {
    e.preventDefault()
    const value = panel.querySelector('input').value.trim()
    if (value) {
      closeComposerPanel()
      action(value)
    }
  }
}
function sidebarDismiss() {
  app.classList.remove('show')
  $('main').inert = false
}
function sidebar(show) {
  closeMenu()
  if (compact.matches) {
    app.classList.toggle('show', show)
    $('main').inert = show
  } else app.classList.toggle('folded', !show)
  $(show ? '#hide-nav' : '#show-nav').focus({ preventScroll: true })
}
compact.addEventListener('change', sidebarDismiss)
function copy(text) {
  if (!navigator.clipboard) {
    notify(tr('请选中内容后手动复制', 'Select the text and copy it manually.'))
    return
  }
  navigator.clipboard
    .writeText(text)
    .then(() => notify(tr('已复制', 'Copied')))
    .catch(() => notify(tr('无法写入剪贴板，请手动复制', 'Clipboard unavailable. Please copy manually.')))
}

function bindSearchKeys(field, results) {
  function navigate(event) {
    if (event.isComposing || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
    const { target, key } = event
    if (target === field && key === 'Enter') {
      event.preventDefault()
      results.querySelector('button.item:enabled:not([hidden])')?.click()
      return
    }
    if (target === field && (key === 'Home' || key === 'End')) return
    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(key)) return
    event.preventDefault()
    const rows = [...results.querySelectorAll('button:enabled:not([hidden])')]
    const index = rows.indexOf(target)
    const destination = {
      Home: rows[0], End: rows.at(-1),
      ArrowDown: rows[index + 1], ArrowUp: target === field ? rows.at(-1) : rows[index - 1],
    }
    ;(destination[key] || field).focus()
  }
  field.addEventListener('keydown', navigate)
  results.addEventListener('keydown', navigate)
}

function search() {
  modal(
    tr('搜索会话', 'Search chats'),
    `<input type="search" placeholder="${tr('搜索已打开工作区的会话标题', 'Search chat titles in open workspaces')}" aria-label="${tr('搜索会话标题', 'Search chat titles')}"><div id="results"></div>`,
  )
  const field = $('dialog input')
  function results() {
    const query = field.value.toLowerCase().trim()
    const panel = $('#results')
    panel.replaceChildren()
    for (const p of projects)
      for (const t of p.threads) {
        if (!threadTitle(t).toLowerCase().includes(query)) continue
        const row = document.createElement('button')
        row.className = 'item'
        row.innerHTML =
          icon('message', 'small') +
          '<span class="ellipsis">' +
          escapeText(threadTitle(t)) +
          '</span><span class="spacer"></span><small class="ellipsis">' +
          escapeText(p.name) +
          '</small>'
        row.onclick = () => {
          dialog.close()
          openThread(p, t)
        }
        panel.append(row)
      }
    if (!panel.childElementCount)
      panel.innerHTML = `<p class="note">${tr('没有匹配的会话', 'No matching chats')}</p>`
  }
  field.oninput = results
  bindSearchKeys(field, $('#results'))
  field.onkeydown = (e) => {
    if (!e.isComposing && e.key === 'Escape') {
      e.preventDefault()
      e.stopPropagation()
      dialog.close()
    }
  }
  results()
}
function chooseModel() {
  if (currentJob() || !project) return
  const models = [...modelChoices(project.models).values()].sort(
    ([a], [b]) => Number(b.model === project.model) - Number(a.model === project.model),
  )
  if (!models.length) return settings('models')
  const selected = currentModel(project)
  const select = (m) => {
    project.model = m.model
    project.provider = m.provider
    project.thinking = m.thinking
    project.modelOverride = true
    renderModel()
  }
  function pick(accounts) {
    if (accounts.length === 1) return select(accounts[0])
    popup($('#model'), [
      [modelLabel(accounts[0]), chooseModel, 'back'],
      ...accounts.map((m) => [accountLabel(m, accounts), () => select(m), null, m === selected]),
    ])
  }
  popup($('#model'), [
    ...models.map((accounts) => [
      modelLabel(accounts[0]),
      () => pick(accounts),
      null,
      accounts.includes(selected),
    ]),
    ...(selected?.levels?.length ? [[tr('推理强度', 'Reasoning effort') + ' · ' + thinkingLabel(project.thinking), chooseThinking, 'box']] : []),
    [tr('管理模型与账号', 'Manage models and accounts'), () => settings('models'), 'settings'],
  ])
}
function chooseThinking() {
  if (currentJob() || !project) return
  const m = currentModel(project)
  if (!m?.levels?.length) return
  popup(
    $('#model'),
    m.levels.map((level) => [
      thinkingLabel(level),
      () => {
        m.thinking = project.thinking = level
        project.modelOverride = true
        renderModel()
      },
      null,
      level === project.thinking,
    ]),
  )
}
function toggleTone() {
  tone(document.documentElement.dataset.tone === 'night' ? 'light' : 'night')
}
$('#tone').onclick = toggleTone
$('#settings').onclick = () => settings()
$('#permission').onclick = () => settings('permissions')
$('#hide-nav').onclick = $('#veil').onclick = () => sidebar(false)
$('#show-nav').onclick = () => sidebar(true)
$('#search').onclick = search
workspaceSwitch.onclick = chooseWorkspace
$('#new').onclick = () => newThread()
$('#mode').onclick = modeMenu
$('#model').onclick = chooseModel
$('#add-project').onclick = pickProject
$('#more').onclick = (e) => threadMenu(e.currentTarget, project, active)
bindWorkspace()
// Accepted local input includes compatibility spellings. Discovery is narrower
// and contextual. Hiding a shortcut must never forward its text to a model.
function commands() {
  return [
    ['/new', tr('新建会话', 'New chat'), () => newThread(), 'plus'],
    ...actionCommands(),
    ['/search', tr('搜索会话', 'Search chats'), search, 'search'],
    ['/model', tr('选择模型', 'Choose model'), chooseModel, 'box'],
    ['/tasks', tr('后台任务', 'Background tasks'), showTasks, 'activity'],
    ['/review', tr('变更审阅', 'Review changes'), () => openReview(project), 'diff'],
    ['/branch', tr('分支和改动', 'Branches and changes'), () => showBranches(project), 'branch'],
    ['/settings', tr('设置', 'Settings'), settings, 'settings'],
  ]
}
function resetSlash() {
  input.value = ''
  active.draft = ''
  sizeInput()
  closeMenu()
}
function slashMenu() {
  const matches = input.value === '/' ? quickActions() :
    discoverableActions().filter(([key]) => key.startsWith(input.value))
  if (!matches.length) return closeMenu()
  popup(
    input,
    matches.map(([key, label, action, svg]) => [
      label,
      () => {
        resetSlash()
        action()
      },
      svg,
      false,
      key,
    ]),
  )
}
input.oninput = (event) => {
  // The spelling card works on the live draft. Allow editing while it is open.
  if (!$('#spelling-panel') || /^[/@]/.test(input.value)) closeComposerPanel(false)
  active.draft = input.value
  if (active.steeringNotice) {
    active.steeringNotice = null
    taskStatus()
  }
  sizeInput()
  if (!event?.isComposing) refreshDraftHelp()
  if (currentJob()?.predicting) controls()
  if (featureEnabled('commands') && /^\/[a-z:]*$/.test(input.value) && !currentJob()) slashMenu()
  else suggestReferences()
}
input.onblur = () => {
  if (active) active.cursor = input.selectionStart
}
input.onkeydown = (e) => {
  if (acceptReference(e) || menuKeys(e) || handleDraftKey(e)) return
  if (e.key === 'Enter' && e.altKey && !e.isComposing && currentJob()) {
    e.preventDefault()
    return steer(false, currentJob(), true)
  }
  if (e.key === 'Enter' && e.shiftKey && (e.ctrlKey || e.metaKey) && !e.isComposing && currentJob()?.canSteer) {
    e.preventDefault()
    return steer(true)
  }
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    if (useModifiedEnter() && !e.ctrlKey && !e.metaKey) return
    e.preventDefault()
    if (currentJob()?.predicting) return send()
    if (currentJob() && dispatchLiveAction(input.value.trim())) return
    if (currentJob()) steer()
    else send()
  }
}
document.addEventListener('pointerdown', (e) => {
  if (!menu.contains(e.target) && !$('#usage').contains(e.target)) closeMenu()
})
window.addEventListener('resize', () => {
  closeMenu()
  sizeInput()
})
document.addEventListener('keydown', (e) => {
  if (dialog.open || e.isComposing) return
  if ((e.metaKey || e.ctrlKey) && e.key === ',') {
    e.preventDefault()
    if (!settingsPage) settings()
    return
  }
  if (settingsPage) {
    if (e.key === 'Escape') {
      if (usageOpen()) closeMenu()
      else closeSettings()
    }
    return
  }
  if (e.key === 'Escape') {
    if (!menu.hidden) closeMenu()
    else if ($('#composer-panel')) { e.preventDefault(); closeComposerPanel() }
    else if (app.classList.contains('show')) sidebar(false)
    else stopOrWithdraw()
    return
  }
  if (!(e.metaKey || e.ctrlKey)) return
  if (e.key.toLowerCase() === 'o' && !e.shiftKey && !e.altKey) {
    e.preventDefault()
    if (!e.repeat) chooseWorkspace()
    return
  }
  if (e.shiftKey && e.key.toLowerCase() === 'g' && project) {
    e.preventDefault()
    openReview(project)
  }
  if (e.key.toLowerCase() === 't' && active && !currentJob() && liveEnabled(project)) {
    e.preventDefault()
    switchMode(active.mode === 'coordinator' ? 'solo' : 'coordinator')
  }
  if (e.key.toLowerCase() === 'j') {
    e.preventDefault()
    showTasks()
  }
  if (e.key.toLowerCase() === 'k') {
    e.preventDefault()
    search()
  }
  if (e.shiftKey && e.key.toLowerCase() === 'r' && active && !currentJob()) {
    e.preventDefault()
    renameThread(project, active)
  }
  if (e.key.toLowerCase() === 'n') {
    e.preventDefault()
    newThread()
  }
  if (e.key.toLowerCase() === 'b') {
    e.preventDefault()
    sidebar(compact.matches ? !app.classList.contains('show') : app.classList.contains('folded'))
  }
})

tone()
applyAppearance()
applyChatLanguage()
startDesktop(async () => {
  const { user, workspace, version, updater, gtkPaste, runtime } = await invoke('startup')
  runtimeBridge = runtime === true
  if (gtkPaste) enableGtkPaste()
  initUpdates(updater)
  desktopVersion = version
  $('.foot strong').textContent = user
  $('.avatar').textContent = Array.from(user)[0]?.toUpperCase() || 'P'
  const initial = workspace || startupWorkspace()
  if (initial) await loadProject(initial)
  if (!project) refreshUsage()
})
