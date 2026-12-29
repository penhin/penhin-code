// One retained host per workspace. Only wrap known interactive operations
// when both the native bridge and the Python host support the protocol.
let runtimeBridge = false
function liveEnabled(p) {
  return runtimeBridge && !!p?.capabilities?.has('workspace_runtime')
}
function workspaceRequest(p, request, thread) {
  if (!liveEnabled(p)) return request
  if (request.op === 'report')
    return { op: 'live', command: { op: 'report', session: request.session, ...connection(p) } }
  if (!['read', 'run', 'reply', 'continue', 'compact', 'plan', 'rename', 'resolve'].includes(request.op))
    return request
  const t = thread || p.threads.find((item) => item.id && item.id === request.session)
  const { for_session, ...action } = request
  return { op: 'live', command: { op: 'chat', mode: t?.mode || 'solo', action,
    ...(for_session ? { for_session: true } : {}) } }
}

function modeMenu() {
  const items = []
  if (liveEnabled(project) && !currentJob()) {
    const lead = active.mode === 'coordinator'
    items.push(['Solo', () => switchMode('solo'), 'mode', !lead],
      [tr('协作', 'Coordinator'), () => switchMode('coordinator'), 'team', lead])
  }
  if (!currentJob()) {
    if (supports('plan') && !active.planning && !pendingThread(active))
      items.push([tr('进入规划模式', 'Start planning'), startPlan, 'note'])
    items.push([tr('权限设置', 'Permissions') + ' · ' +
      ($('#permission').textContent.trim() || tr('默认', 'Default')), () => settings('permissions'), 'shield'])
  }
  if (items.length) popup($('#mode'), items)
}
const switchMode = guard(async (mode, identifier) => {
  const p = project, ticket = ++navigation
  if (!liveEnabled(p) || jobs.has(p.path)) return
  if (mode === 'solo') {
    const matches = p.threads.filter((t) => t.mode !== 'coordinator' && (!identifier || t.id?.startsWith(identifier)))
    if (identifier && matches.length !== 1) throw new Error(tr('请选择唯一的 Solo 会话。', 'Choose one Solo chat.'))
    const selection = await exchange(p.path, { op: 'live', command: { op: 'solo' } })
    if (project !== p || ticket !== navigation) return
    // Keep a local unsent draft. On a fresh client recover the shared project
    // selection only if it is still one of this workspace's visible Solo chats.
    const saved = selection.preferred_solo && matches.find((t) => t.id === selection.preferred_solo)
    const target = !identifier && matches.includes(p.lastSolo) ? p.lastSolo : saved || matches[0]
    return target ? openThread(p, target) : newThread(p)
  }
  if (active.mode !== 'coordinator') p.lastSolo = active
  const data = await exchange(p.path, { op: 'live', command: { op: 'open' } })
  if (!data.session || data.session !== data.owner || !Array.isArray(data.turns)) throw new Error(tr('协调会话无效。', 'Invalid Coordinator.'))
  let t = p.threads.find((item) => item.id === data.session)
  if (!t) {
    t = {}
    p.threads.unshift(t)
  }
  updateThread(t, data)
  if (project === p && ticket === navigation) showThread(p, t)
})

const withdrawTask = guard(async (job) => {
  if (!job?.retractable || currentJob() !== job || job.thread !== active || job.cancelRequested) return
  await invoke('steer', { id: job.id, session: active.id, update: { op: 'withdraw' } })
  if (currentJob() === job) {
    job.cancelRequested = job.stopping = true
    job.message = tr('正在尝试撤回…', 'Checking whether the message can be withdrawn…')
    controls()
    taskStatus()
  }
})

// Poll only while work is outstanding. A report is an ordinary conversation
// turn on its original Coordinator, even when the user is reading another tab.
function syncTeam(p, result) {
  if (!p || !Array.isArray(result.workers)) return
  p.team = { owner: result.owner, workers: result.workers, suggestions: result.suggestions || [],
    running: result.active_workers, pending: result.can_report }
  const lead = p.threads.find((item) => item.id && item.id === result.owner)
  if (lead) {
    lead.memberRunning = result.active_workers > 0
    lead.memberInput = result.workers.some((m) => !m.archived && ['waiting', 'interrupted'].includes(m.status))
    if (lead.memberInput || lead.memberRunning) lead.unread = false
  }
  p.teamError = null
  clearTimeout(p.teamTimer)
  if (p.team.running || p.team.pending) scheduleTeam(p)
}
function scheduleTeam(p) {
  clearTimeout(p.teamTimer)
  p.teamTimer = setTimeout(async () => {
    if (closing || !liveEnabled(p)) return
    if (jobs.has(p.path) || (p === project && (dialog.open || $('#composer-panel') || !menu.hidden))) return scheduleTeam(p)
    const t = p.threads.find((item) => item.id === p.team.owner && item.mode === 'coordinator')
    if (p.team.pending && p.model && t && t === active && !pendingThread(t) && !t.error)
      return run({ op: 'report' }, false, p, t)
    if (p.team.running) await refreshTeam(p)
  }, p.team.pending ? 180 : 650)
}
async function refreshTeam(p) {
  if (jobs.has(p.path)) return
  try {
    await exchange(p.path, { op: 'live', command: { op: 'team' } })
  } catch (error) {
    p.teamError = String(error)
    if (p === project) status(p.teamError, true)
  }
}
function renderTeam() {
  const panel = $('#team')
  const p = project, t = active, team = p?.team
  panel.hidden = !liveEnabled(p) || !team?.owner || t?.id !== team.owner
  if (panel.hidden) {
    panel.replaceChildren()
    return
  }
  const focused = panel.contains(document.activeElement) ? document.activeElement.dataset.key : null
  const scroll = panel.querySelector('.team-members')?.scrollLeft || 0
  const members = team.workers.filter((m) => !m.archived)
  const count = members.length
  const refreshLabel = tr('刷新协作', 'Refresh team')
  panel.innerHTML = `<div class="team-header">
    <span>${tr(count + ' 位成员', count === 1 ? '1 member' : count + ' members')}</span>
    <button id="team-refresh" data-key="refresh" class="icon" aria-label="${refreshLabel}">${icon('refresh')}</button></div><div class="team-members"></div>`
  const refresh = $('#team-refresh')
  refresh.disabled = !!currentJob()
  refresh.onclick = () => openThread(p, t)
  const list = panel.querySelector('.team-members')
  const statusLabels = {
    running: tr('运行中', 'Running'), waiting: tr('待回应', 'Needs input'), paused: tr('已暂停', 'Paused'),
    complete: tr('已完成', 'Complete'), interrupted: tr('待核实', 'Check result'), blocked: tr('等待依赖', 'Blocked'),
    failed: tr('失败', 'Failed'), queued: tr('已排队', 'Queued'),
  }
  function add(key, name, label, status, action) {
    const button = document.createElement('button')
    button.className = 'team-member flex'
    button.dataset.key = key
    button.dataset.status = status
    button.title = button.ariaLabel = name + ' · ' + label
    button.innerHTML = '<span class="ellipsis"></span>'
    button.firstChild.textContent = name
    if (status !== 'complete') button.insertAdjacentHTML('beforeend', stateIcon(status, label))
    button.disabled = !!currentJob()
    button.onclick = action
    list.append(button)
  }
  for (const m of members)
    add(m.id, m.name, statusLabels[m.status] || m.status, m.status, () => inspectMember(p, t, m))
  for (const s of team.suggestions)
    add('note-' + s.key, s.topic, tr('保存建议', 'Review suggestion'), 'waiting', () => reviewSuggestion(p, t, s))
  list.scrollLeft = scroll
  if (focused) Array.from(panel.querySelectorAll('button')).find((b) => b.dataset.key === focused)?.focus({ preventScroll: true })
}

const memberAction = guard(async (p, t, command) => {
  if (project !== p || active !== t || jobs.has(p.path) || t.id !== p.team?.owner) return
  const ticket = navigation, panel = $('#composer-panel')
  const connected = ['resume_member', 'reply_member'].includes(command.op)
  if (connected && !p.model) return settings('models')
  const data = await exchange(p.path, { op: 'live', command: { ...command, session: t.id, ...(connected ? connection(p) : {}) } })
  if (data.session !== t.id) throw new Error(tr('会话已更改。', 'Chat changed.'))
  if (ticket === navigation && t === active && panel === $('#composer-panel')) {
    closeComposerPanel(false)
    input.focus()
  }
})
function reviewSuggestion(p, t, s) {
  const panel = composerPanel(escapeText(s.topic || tr('固定约定', 'Pinned note')), '<p class="note"></p><div class="flex confirm-actions"></div>')
  panel.querySelector('p').textContent = s.text
  for (const accept of [false, true]) {
    const b = document.createElement('button')
    b.className = accept ? 'primary' : 'pref-button'
    b.textContent = accept ? tr('记住', 'Remember') : tr('忽略', 'Dismiss')
    b.onclick = () => memberAction(p, t, { op: 'decide', key: s.key, accept })
    panel.querySelector('.confirm-actions').append(b)
  }
}
const inspectMember = guard(async (p, t, m) => {
  const member = m.id, ticket = navigation
  let state
  if (['waiting', 'interrupted'].includes(m.status)) {
    const data = await exchange(p.path, { op: 'live', command: { op: 'member', session: t.id, member } })
    state = data.member_view
    if (data.session !== t.id || state?.id !== member) throw new Error(tr('成员已更改，请刷新。', 'Member changed. Refresh.'))
  }
  if (t !== active || p !== project || ticket !== navigation || dialog.open || settingsPage) return
  Array.from(document.querySelectorAll("#team .team-member")).find((b) => b.dataset.key === member)?.focus()
  const request = state?.request
  composerPanel(escapeText(m.name), '<section id="member-request" class="request"><div class="request-message"></div><div class="choices flex"></div></section>')
  const section = $('#member-request')
  const details = section.querySelector('.request-message')
  const action = (op, fields = {}) => memberAction(p, t, { member, op,
    ...(['pause_member', 'resume_member'].includes(op) ? { expected_revision: m.revision } : {}), ...fields })
  function button(label, submit, primary = false) {
    const b = document.createElement('button')
    b.className = primary ? 'primary' : 'pref-button'
    b.textContent = label
    b.onclick = submit
    section.querySelector('.choices').append(b)
  }
  function field(label) {
    const area = document.createElement('textarea')
    area.placeholder = area.ariaLabel = label
    area.rows = 3
    section.querySelector('.choices').before(area)
    area.focus()
    return area
  }
  if (request) {
    const reply = (fields) => action('reply_member', { request: request.id, ...fields })
    if (request.kind === 'tool_approval') {
      approvalCard(section, request)
      section.querySelector('strong').id = 'member-approval'
      button(tr('拒绝', 'Deny'), () => reply({ decision: 'deny' }))
      button(tr('拒绝并附言', 'Deny with feedback'), () =>
        denialFeedback((feedback) => reply({ decision: 'deny', feedback })))
      if (request.allow_session)
        button(tr('本会话允许相同调用', 'Allow matching calls in this chat'), () => reply({ decision: 'approve', for_session: true }))
      button(tr('允许一次', 'Allow once'), () => reply({ decision: 'approve' }), true)
    } else {
      details.textContent = request.message
      for (const [text, label] of request.options || []) button(label, () => reply({ text }))
      if (!request.options?.length) {
        const area = field(tr('输入回答…', 'Answer…'))
        const send = () => area.value.trim() && reply({ text: area.value.trim() })
        button(tr('提交回答', 'Submit answer'), send, true)
        area.onkeydown = (e) => {
          if (e.key === 'Enter' && !e.isComposing && !e.shiftKey && (!useModifiedEnter() || e.ctrlKey || e.metaKey)) {
            e.preventDefault()
            send()
          }
        }
      }
    }
  } else if (state?.recovery) {
    details.textContent = state.recovery.tool + ' · ' + state.recovery.text
    const area = field(tr('先核实实际结果，填写依据。', 'Verify the result and describe the evidence.'))
    for (const outcome of ['failure', 'success'])
      button(outcome === 'success' ? tr('核实成功', 'Verified success') : tr('核实失败', 'Verified failure'), () =>
        area.value.trim() && action('resolve_member', { outcome, call: state.recovery.id, expected_revision: state.revision, text: area.value.trim() }))
  } else {
    const blocked = m.blocked_by?.length ? tr('等待依赖', 'Waiting for') + ' · ' + m.blocked_by.join(', ') : ''
    const delivery = m.delivery === 'delivered' ? tr('已交付', 'Delivered') :
      m.delivery === 'incomplete' ? tr('交付未完成', 'Delivery incomplete') : ''
    details.textContent = [m.summary, blocked, delivery].filter(Boolean).join('\n') || m.status
    if (['running', 'queued', 'blocked'].includes(m.status)) button(tr('暂停成员', 'Pause member'), () => action('pause_member'))
    if (m.status === 'paused') button(tr('继续成员', 'Resume member'), () => action('resume_member'), true)
  }
})

// The first Esc stops immediately. A second Esc may request rollback only
// after the exact same job has returned its stopped checkpoint.
let recentStop
function stopOrWithdraw() {
  const job = currentJob()
  if (recentStop && recentStop.thread === active && performance.now() < recentStop.until &&
      (!job || job === recentStop)) {
    const stopped = recentStop
    recentStop = null
    const withdraw = guard(async () => {
      const t = stopped.thread, p = project
      if (t !== active || currentJob() || closing || !Number.isSafeInteger(stopped.stoppedAt) ||
          t.revision !== stopped.stoppedAt || t.status !== 'pending') return
      const data = await exchange(p.path, { op: 'live', command: {
        op: 'withdraw', session: t.id, expected_revision: stopped.stoppedAt, text: stopped.query,
      } })
      if (t.id !== data.session || !data.retracted) return
      updateThread(t, data)
      restoreUpdates(t, [{ text: stopped.query }], true)
      if (active === t) {
        renderThread()
        input.focus()
      }
    })
    // Let run() finish rendering and restoring any outstanding steering first.
    if (job) stopped.onSettled = () => setTimeout(withdraw, 0)
    else withdraw()
    return
  }
  recentStop = null
  if (!job?.running) return
  if (job.retractable && job.thread === active && !active.updates?.length && !active.followUps?.length) {
    recentStop = job
    job.until = performance.now() + 600
    setTimeout(() => { if (recentStop === job) recentStop = null }, 620)
  }
  cancel(job)
}
