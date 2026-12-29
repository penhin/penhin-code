const { invoke, Channel } = window.__TAURI__.core
const app = $('#app'),
  nav = $('#projects'),
  flow = $('#flow'),
  timeline = $('#timeline'),
  input = $('#input'),
  menu = $('#menu'),
  dialog = $('#dialog')
const compact = matchMedia('(max-width:900px)')
let project = null,
  active = null,
  navigation = 0,
  sequence = 0
// Webview storage contains presentation preferences and recent paths, never the chat log.
const projects = JSON.parse(localStorage.getItem('recent') || '[]').map((path) => ({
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
  const running = operation?.running
  $('#composer').hidden = !active
  $('#more').hidden = !active
  $('#attach').disabled = !!operation || !!active?.request
  $('#model').disabled = !!operation
  $('#thinking').disabled = !!operation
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
  send.disabled = !running && (!!operation || !!waiting)
  input.placeholder = steering
    ? tr('补充当前任务的要求…', 'Add instructions to this task…')
    : !running && waiting
      ? tr('输入下一条消息…', 'Draft your next message…')
      : tr('输入需求，或输入 / 选择命令…', 'Describe a task or type / for commands…')
  $('#new').disabled = !!operation
  $('#more').disabled = !!operation && !running
  $('#jump-end').title = $('#jump-end').ariaLabel = tr('回到底部', 'Scroll to latest')
  $('#attach').title = $('#attach').ariaLabel = tr('引用文件或添加图片', 'Add files or images')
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
  $('#permission').dataset.mode = mode
  $('#permission span').textContent = label
  $('#permission').title = description
}

function age(updated) {
  if (!updated) return ''
  const minutes = Math.floor((Date.now() / 1000 - updated) / 60)
  if (minutes < 1) return tr('刚刚', 'Now')
  if (minutes < 60) return minutes + tr(' 分钟', 'm')
  if (minutes < 1440) return Math.floor(minutes / 60) + tr(' 小时', 'h')
  return new Date(updated * 1000).toLocaleDateString(document.documentElement.lang, {
    month: 'numeric',
    day: 'numeric',
  })
}
function threadTitle(thread) {
  return thread.title || tr('新会话', 'New chat')
}
function renderNav() {
  renderJobs()
  nav.innerHTML = projects
    .map(
      (p, i) => `<section class="project ${p.open ? 'open' : ''}">
    <button class="folder" data-folder="${i}" title="${escapeText(p.path)}" aria-expanded="${p.open}">${icon('folder')}<span class="ellipsis">${escapeText(p.name)}</span><span class="spacer"></span>${p.open ? '' : folderBadge(p)}${icon(p.open ? 'down' : 'right', 'small')}</button>
    ${p.open ? '<div class="group">' + p.threads.map((t, j) => `<button data-thread="${i}-${j}" class="thread ${t === active ? 'active' : ''}" aria-current="${t === active}"><span class="ellipsis">${escapeText(threadTitle(t))}</span>${taskBadge(t)}</button>`).join('') + '</div>' : ''}
    ${p.open && p.archived?.length ? `<button class="thread archived" data-archive="${i}">${icon('archive', 'small')}${tr('已归档', 'Archived')} · ${p.archived.length}</button>` : ''}
  </section>`,
    )
    .join('')
}
function renderThread() {
  $('#projectName').textContent = project?.name || ''
  $('#projectName').title = project?.path || ''
  $('.crumb').hidden = !project
  renderGit()
  $('h1').textContent = active ? threadTitle(active) : 'Penhin Code'
  const turns = visibleTurns(active)
  timeline.innerHTML = turns.length
    ? turns.map(turnHTML).join('')
    : `<div id="empty">${mark}<h2>${project ? tr('今天想做点什么？', 'What would you like to do today?') : tr('打开一个项目', 'Open a project')}</h2>${project ? '<small>' + escapeText(project.path) + '</small>' : '<button id="open" class="primary">' + icon('folder') + tr('选择工作区', 'Choose workspace') + '</button>'}</div>`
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
  const b = $('#model')
  const profile = currentModel(project)
  const label = project.model ? modelLabel(profile || project) : tr('选择模型', 'Choose model')
  b.title = label
  b.innerHTML =
    icon('box') + '<span class="ellipsis">' + escapeText(label) + '</span>' + icon('down', 'small')
  const effort = $('#thinking')
  effort.hidden = !profile?.levels?.length
  if (!effort.hidden) {
    const value = thinkingLabel(project.thinking)
    effort.title = effort.ariaLabel = tr('推理强度', 'Reasoning effort') + ' · ' + value
    effort.innerHTML = '<span class="ellipsis">' + escapeText(value) + '</span>' + icon('down', 'small')
  }
  refreshUsage()
}
function sizeInput() {
  input.style.height = 'auto'
  input.style.height = input.scrollHeight + 'px'
}
function showThread(p, t) {
  ++navigation
  closeMenu()
  if (active) {
    active.scroll = flow.scrollTop
    active.follow = nearBottom()
    active.draft = input.value
    active.answer = $('#pending textarea')?.value
  }
  active = t
  project = p
  t.unread = false
  p.last = t
  p.open = true
  localStorage.setItem('lastWorkspace', p.path)
  renderThread()
  if (t.answer && $('#pending textarea')) $('#pending textarea').value = t.answer
  renderFiles()
  renderModel()
  if (p.permission) renderPermission(p.permission)
  input.value = t.draft || ''
  sizeInput()
  input.focus({ preventScroll: true })
  const cursor = t.cursor ?? input.value.length
  input.setSelectionRange(cursor, cursor)
  flow.scrollTop = t.follow === false ? t.scroll : flow.scrollHeight
  feedBottom()
  app.classList.remove('show')
  $('.thread.active')?.scrollIntoView({ block: 'nearest' })
}

function updateThread(t, data) {
  if (t.pendingFor && t.pendingFor !== data.request?.id) {
    t.pendingFor = null
    restoreUpdates(t, t.updates.splice(0))
  }
  t.id = data.session
  t.title = data.title
  t.turns = data.turns
  t.request = data.request
  t.status = data.status
  t.outcome = data.turns.at(-1)?.task?.status
  t.needsRefresh = false
}
const openThread = guard(async (p, t) => {
  const ticket = ++navigation
  const job = jobs.get(p.path)
  if (job) {
    if (job.thread) showThread(p, job.thread)
    if (t !== job.thread) notify(tr('此工作区仍有任务在运行。', 'This workspace is busy.'))
    return
  }
  if (t.id) {
    const result = await exchange(p.path, { op: 'read', session: t.id })
    updateThread(t, result)
    p.permission = result.permission
    if (!t.retry) t.error = null
  }
  if (ticket === navigation) showThread(p, t)
})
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
  const sessions = result.sessions.map((row) => {
    const thread = previous.find((t) => t.id === row.id) || {}
    // A catalog row cannot confirm that an earlier approval is still current.
    if (row.status) thread.request = null
    return Object.assign(thread, row)
  })
  p.threads = previous.filter((t) => !t.id).concat(sessions)
  p.archived = result.archived || []
  p.permission = result.permission
}
const loadProject = guard(async (path) => {
  const current = projects.find((p) => p.path === path)
  if (current && jobs.get(path)?.thread) return showThread(current, jobs.get(path).thread)
  const ticket = ++navigation
  const result = await exchange(path, { op: 'list' })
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
  localStorage.setItem('recent', JSON.stringify(projects.slice(0, 12).map((item) => item.path)))
  refreshGit(p)
  if (ticket !== navigation) return renderNav()
  if (p !== project || !p.threads.includes(active)) return newThread(p)
  showThread(p, active)
  if (active.status === 'waiting' && !active.request) return openThread(p, active)
})
const pickProject = guard(async () => {
  const path = await invoke('select_workspace')
  if (path) {
    if (localStorage.getItem('restore') === 'on') trustWorkspace(path)
    await loadProject(path)
  }
})
nav.onclick = (e) => {
  const b = e.target.closest('button')
  if (!b) return
  if (b.dataset.archive != null) return showArchived(projects[b.dataset.archive])
  if (b.dataset.folder != null) {
    const p = projects[b.dataset.folder]
    if (!p.models) return loadProject(p.path)
    if (p !== project) {
      const last = jobs.get(p.path)?.thread || p.threads.find((t) => t.unread || t.request) || p.last
      if (last && p.threads.includes(last)) return openThread(p, last)
      return newThread(p)
    }
    p.open = !p.open
    renderNav()
  } else {
    const [i, j] = b.dataset.thread.split('-')
    openThread(projects[i], projects[i].threads[j])
  }
}

function send() {
  if (!active || currentJob()) return
  const text = input.value.trim()
  if (text === '/') {
    slashMenu()
    return
  }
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
  run({ op: 'run', text: (text + refs).trim(), ...(images.length ? { images } : {}) })
}
$('#send').onclick = () => (currentJob()?.running ? cancel() : send())
$('#steer').onclick = () => steer()
$('#steer-options').onclick = () => {
  const job = currentJob()
  popup($('#steer-options'), [
    [tr('补充当前任务', 'Guide this task'), () => steer(false, job), 'up'],
    [tr('优先纠偏 (Ctrl+Shift+Enter)', 'Prioritize correction (Ctrl+Shift+Enter)'), () => steer(true, job), 'activity'],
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
function closeMenu() {
  $('#usage').setAttribute('aria-expanded', 'false')
  clearTimeout(referenceTimer)
  ++referenceToken
  menu.hidden = true
}
function popup(anchor, items) {
  menu.innerHTML = ''
  for (const [label, action, svg, chosen] of items) {
    const b = document.createElement('button')
    b.title = label
    b.innerHTML =
      (svg ? icon(svg, 'small') : '') +
      '<span class="ellipsis">' +
      escapeText(label) +
      '</span>' +
      (chosen ? icon('check', 'small') : '')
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
}
function positionMenu(anchor) {
  const rect = anchor.getBoundingClientRect()
  const left =
    anchor === input ? rect.left : nav.contains(anchor) ? rect.left + 30 : rect.right - menu.offsetWidth
  menu.style.left = Math.max(12, Math.min(left, innerWidth - menu.offsetWidth - 12)) + 'px'
  const top = rect.top > menu.offsetHeight + 12 ? rect.top - menu.offsetHeight - 7 : rect.bottom + 7
  menu.style.top = Math.max(12, Math.min(top, innerHeight - menu.offsetHeight - 12)) + 'px'
}
function modal(title, body) {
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
  dialog.querySelector('input')?.focus()
}
function entry(title, initial, placeholder, action) {
  modal(
    title,
    `<form><input required maxlength="60" placeholder="${placeholder}" aria-label="${placeholder}" value="${escapeText(initial)}"><div class="flex"><span class="spacer"></span><button class="confirm">${tr('确定', 'Confirm')}</button></div></form>`,
  )
  $('dialog input').select()
  $('dialog form').onsubmit = (e) => {
    e.preventDefault()
    const value = $('dialog input').value.trim()
    if (value) {
      dialog.close()
      action(value)
    }
  }
}
function sidebar(show) {
  if (compact.matches) app.classList.toggle('show', show)
  else app.classList.toggle('folded', !show)
}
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
  field.onkeydown = (e) => {
    if (e.isComposing) return
    if (e.key === 'Enter') {
      e.preventDefault()
      $('#results button')?.click()
    }
    if (e.key === 'Escape') {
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
    [tr('管理模型与账号', 'Manage models and accounts'), () => settings('models'), 'settings'],
  ])
}
function chooseThinking() {
  if (currentJob() || !project) return
  const m = currentModel(project)
  if (!m?.levels?.length) return
  popup(
    $('#thinking'),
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
$('#new').onclick = () => newThread()
$('#model').onclick = chooseModel
$('#thinking').onclick = chooseThinking
$('#add-project').onclick = pickProject
$('#more').onclick = (e) => threadMenu(e.currentTarget, project, active)
bindWorkspace()
function commands() {
  return [
    ['/new', tr('新建会话', 'New chat'), () => newThread(), 'plus'],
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
  popup(
    input,
    commands().map(([key, label, action, svg]) => [
      key + '  ' + label,
      () => {
        resetSlash()
        action()
      },
      svg,
    ]),
  )
}
input.oninput = () => {
  active.draft = input.value
  if (active.steeringNotice) {
    active.steeringNotice = null
    taskStatus()
  }
  sizeInput()
  if (input.value === '/' && !currentJob()) slashMenu()
  else suggestReferences()
}
input.onblur = () => {
  if (active) active.cursor = input.selectionStart
}
input.onkeydown = (e) => {
  if (acceptReference(e)) return
  if (e.key === 'Enter' && e.shiftKey && (e.ctrlKey || e.metaKey) && !e.isComposing && currentJob()?.canSteer) {
    e.preventDefault()
    return steer(true)
  }
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
    if (useModifiedEnter() && !e.ctrlKey && !e.metaKey) return
    e.preventDefault()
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
    else if (currentJob()?.running) cancel()
    else if (compact.matches) sidebar(false)
    return
  }
  if (!(e.metaKey || e.ctrlKey)) return
  if (e.shiftKey && e.key.toLowerCase() === 'g' && project) {
    e.preventDefault()
    openReview(project)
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
guard(async () => {
  const { user, workspace, version, updater, gtkPaste } = await invoke('startup')
  if (gtkPaste) enableGtkPaste()
  initUpdates(updater)
  desktopVersion = version
  $('.foot strong').textContent = user
  $('.avatar').textContent = Array.from(user)[0]?.toUpperCase() || 'P'
  const initial = workspace || startupWorkspace()
  if (initial) await loadProject(initial)
  if (!project) refreshUsage()
})()
