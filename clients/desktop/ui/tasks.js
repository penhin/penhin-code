// Capture both the workspace and the thread before any IPC. Switching views must
// never redirect a delta, approval, cancellation or retry to another conversation.
function guard(action) {
  return async (...args) => {
    try {
      await action(...args)
    } catch (error) {
      status(String(error), true)
    }
  }
}
const jobs = new Map()
const currentJob = () => jobs.get(project?.path)
function pendingThread(t) {
  return t?.needsRefresh || t?.request || ['pending', 'interrupted', 'waiting', 'running'].includes(t?.status)
}
function taskState(t) {
  if (t.live) return ['running', tr('运行中', 'Running')]
  if (t.memberInput) return ['waiting', tr('成员待回应', 'Member needs input')]
  if (t.memberRunning) return ['running', tr('协作中', 'Workers active')]
  if (t.needsRefresh) return ['error', tr('需刷新会话', 'Refresh chat')]
  if (t.status === 'interrupted') return ['error', tr('结果未知', 'Outcome unknown')]
  const outcome = t.outcome ?? t.turns?.at(-1)?.task?.status
  if (outcome === 'failed' && t.status === 'pending') return ['error', tr('执行失败', 'Failed')]
  if (t.error) return ['error', tr('需处理', 'Check task')]
  if (t.request || t.status === 'waiting') return ['waiting', tr('等待确认', 'Needs input')]
  if (outcome === 'cancelled' && t.status === 'pending') return ['paused', tr('已取消', 'Cancelled')]
  if (t.status === 'pending') return ['paused', tr('已暂停', 'Paused')]
  if (t.unread) return ['ready', tr('有新回复', 'Unread reply')]
  return null
}
function taskBadge(t) {
  const state = taskState(t)
  if (!state) return ''
  const [kind, label] = state
  return `<span class="task-badge ${kind}">${stateIcon(kind, label)}</span>`
}
function renderJobs() {
  const button = $('#jobs')
  const count = [...jobs.values()].filter((j) => j.running).length
  const pending = projects.some((p) =>
    p.threads.some((t) => t.request || t.error || t.memberInput || ['waiting', 'interrupted'].includes(t.status)),
  )
  button.title = button.ariaLabel = tr('后台任务', 'Background tasks') + ' (Ctrl+J)'
  button.classList.toggle('attention', pending)
  button.classList.toggle('running', !!count)
  button.innerHTML = icon('activity')
  if ($('#task-list')) taskRows()
}
function showTasks() {
  modal(tr('后台任务', 'Background tasks'), '<div id="task-list"></div>')
  taskRows()
}
// Opening follows the thread, but stopping belongs to one specific run.
const taskTargets = new WeakMap()
function taskRows() {
  const panel = $('#task-list')
  if (!panel) return
  const focused = taskTargets.get(document.activeElement)
  let next
  function track(button, target) {
    taskTargets.set(button, target)
    if (target === focused) next = button
  }
  panel.replaceChildren()
  for (const p of projects)
    for (const t of p.threads) {
      if (!taskState(t)) continue
      const row = document.createElement('div')
      row.className = 'job-row flex'
      row.innerHTML = `<button class="item"><span class="ellipsis">${escapeText(p.name)} · ${escapeText(threadTitle(t))}</span><span class="spacer"></span>${taskBadge(t)}</button>`
      track(row.firstChild, t)
      row.firstChild.onclick = () => {
        dialog.close()
        openThread(p, t)
      }
      const job = jobs.get(p.path)
      if (t.live && job?.thread === t) {
        const b = document.createElement('button')
        b.className = 'icon'
        b.title = b.ariaLabel = tr('停止任务', 'Stop task')
        b.innerHTML = '<span class="stop"></span>'
        track(b, job)
        b.onclick = () => cancel(job)
        row.append(b)
      }
      panel.append(row)
    }
  if (!panel.children.length)
    panel.innerHTML = `<p class="note">${tr('没有后台任务', 'No background tasks')}</p>`
  if (focused) (next || $('#dismiss')).focus()
}

function taskStatus() {
  const job = currentJob()
  if (job) status(job.message)
  else if (active?.error) {
    status(active.error, true)
    if (active.retry) {
      const t = active
      const button = document.createElement('button')
      button.textContent = tr('重试', 'Retry')
      button.onclick = () => {
        if (t !== active || currentJob() || !t.retry) return
        const original = t.retry
        const same =
          input.value === original.draft && t.files === original.files && t.images === original.images
        run(original.command, !same)
      }
      $('#status').append(button)
    }
  } else status(active?.steeringNotice)
}

function renderSteering() {
  const panel = $('#steering')
  const pending = active?.updates || []
  const queued = active?.followUps || []
  const job = currentJob()
  const canRecall = job ? job.canSteer && !job.cancelRequested && job.thread === active : active?.pendingFor
  panel.hidden = !pending.length && !queued.length
  panel.innerHTML = pending.map((update, index) => {
    const label = active.pendingFor
      ? tr('答复后补充', 'After your reply')
      : update.urgent ? tr('优先纠偏', 'Priority') : tr('待送达', 'Pending')
    const recall = canRecall
      ? `<button data-recall="${index}">${tr('取回', 'Recall')}</button>` : ''
    const text = escapeText(update.text)
    return `<div class="flex"><span class="label">${label}</span><span class="ellipsis" title="${text}">${text}</span>${recall}</div>`
  }).join('') + queued.map((item, index) =>
    `<div class="flex"><span class="label">${tr('下一任务', 'Next task')}</span><span class="ellipsis" title="${escapeText(item.text)}">${escapeText(item.text)}</span><button data-dequeue="${index}">${tr('取回', 'Recall')}</button></div>`
  ).join('')
  panel.onclick = (event) => {
    if (currentJob() !== job) return
    const next = event.target.closest('[data-dequeue]')
    if (next) {
      restoreUpdates(active, queued.splice(Number(next.dataset.dequeue), 1), true)
      input.focus()
      return
    }
    const button = event.target.closest('[data-recall]')
    if (!button) return
    const index = Number(button.dataset.recall)
    if (job) {
      button.disabled = true
      return sendControl(job, pending[index], true)
    }
    const removed = pending.splice(index, 1)
    if (!pending.length) active.pendingFor = null
    restoreUpdates(active, removed, true)
    input.focus()
  }
}

function restoreUpdates(t, updates, recalled = false) {
  if (!updates.length) return
  t.draft = [...updates.map((u) => u.text), t.draft].filter(Boolean).join('\n\n')
  if (!recalled) t.steeringNotice = tr('有补充未确认送达，已放回草稿。请先核对会话。', 'Unconfirmed updates returned to your draft. Check the chat before resending.')
  if (active === t) {
    input.value = t.draft
    sizeInput()
    renderSteering()
  }
}

function showQueue() {
  const first = $('#steering button')
  if (first) first.focus()
  else notify(tr('没有待发送的任务或补充。', 'No queued tasks or updates.'))
}

function steer(urgent = false, job = currentJob(), followUp = false) {
  if (!job?.canSteer || job.cancelRequested || currentJob() !== job || job.thread !== active) {
    notify(tr('当前无法补充，草稿会保留。', 'Cannot send an update now. Your draft will be kept.'))
    return
  }
  const t = job.thread
  const text = input.value.trim()
  if (text.startsWith('/') || terminalInput(text) || t.images?.length || t.files?.length || (followUp && !supports('queue'))) {
    notify(tr('运行中只能补充文字，草稿和附件会保留。', 'Only text updates are supported during a task. Your draft and attachments will be kept.'))
    return
  }
  input.focus()
  if (!text) return
  closeMenu()
  if (followUp) {
    t.followUps ??= []
    t.followUps.push({ text })
  } else {
    const update = { id: crypto.randomUUID().replaceAll('-', ''), text, urgent }
    t.updates ??= []
    t.updates.push(update)
    sendControl(job, update)
  }
  input.value = t.draft = ''
  sizeInput()
  renderSteering()
}

function sendControl(job, item, recall = false) {
  const t = job.thread
  const update = recall ? { op: 'recall', id: item.id } : { op: 'steer', ...item }
  // Tauri commands can finish out of order. Serialize writes only within this job.
  job.outgoing = (job.outgoing || Promise.resolve()).then(async () => {
    if (jobs.get(job.path) !== job || !job.canSteer || job.cancelRequested || !t.updates.includes(item)) return
    try {
      await invoke('steer', { id: job.id, session: t.id, update })
    } catch {
      if (jobs.get(job.path) !== job || !t.updates.includes(item)) return
      // Later queued writes have not reached the pipe. Restore them in submission order.
      job.canSteer = false
      if (!recall) restoreUpdates(t, t.updates.splice(t.updates.indexOf(item)))
      if (active === t) {
        controls()
        notify(recall ? tr('取回未确认，请核对会话。', 'Recall unconfirmed. Check the chat.') : t.steeringNotice)
      }
    }
  })
}

async function exchange(path, request, observe, t) {
  if (jobs.has(path)) throw new Error(tr('此工作区仍有任务在运行。', 'This workspace is busy.'))
  if (path === project?.path) closeMenu()
  const id = ++sequence
  const predicting = request.op === 'live' && request.command.op === 'editor'
  const auxiliary = request.op === 'live' && (request.command.op === 'plugin' ||
    (request.command.op === 'local' && !!request.command.token))
  const job = {
    id,
    path,
    thread: t,
    predicting,
    running: !!observe || auxiliary || predicting,
    message: predicting ? '' : auxiliary ? tr('正在处理，可停止…', 'Working… Stop to cancel.')
      : observe ? tr('正在连接模型…', 'Connecting…') : tr('正在读取工作区…', 'Loading workspace…'),
  }
  jobs.set(path, job)
  controls()
  renderNav()
  if (job === currentJob()) taskStatus()
  const events = new Channel()
  let announced,
    invalidSession = false
  events.onmessage = (event) => {
    if (jobs.get(path) !== job || invalidSession) return
    if (event.type === 'recording' && request.command?.op === 'plugin' &&
        request.command.record && request.command.session === event.session) return recordingStatus(job, event)
    if (event.type === 'session') {
      if (announced || !event.session || (request.session && event.session !== request.session)) {
        invalidSession = true
        return
      }
      announced = event.session
      job.canSteer = job.running && event.can_steer === true
      if (event.permission && job === currentJob()) renderPermission(event.permission)
      // Chat progress is visible in the turn. Other jobs have no speaker row.
      if (!job.cancelRequested) job.message = t?.live ? '' : tr('正在处理…', 'Working…')
      if (job === currentJob()) {
        controls()
        taskStatus()
      }
    }
    observe?.(event)
    if (job.cancelRequested && !job.stopping) cancel(job)
  }
  try {
    const owner = projects.find((p) => p.path === path)
    if (!request.session && ['run', 'plan'].includes(request.op) && owner?.capabilities?.has('generate_title')) {
      const draft = t || (project === owner && active)
      if (draft?.title_source === 'manual') request = { ...request, initial_name: draft.title }
    }
    const wire = workspaceRequest(owner, request, t)
    job.retractable = wire.op === 'live' && request.op === 'run' && !request.images &&
      !request.expected_revision && !request.text.startsWith('/') && t?.mode !== 'coordinator'
    if (job.retractable) job.query = request.text
    const result = await invoke('exchange', { id, path, request: wire, events })
    if (predicting && job.cancelRequested) return null
    if (observe || ['read', 'rename', 'plan', 'rewind', 'compact', 'resolve', 'fork'].includes(request.op)) {
      const fork = request.op === 'fork'
      const expected = fork ? null : request.session || announced
      if (invalidSession || !result?.session || (expected && result.session !== expected) ||
          (fork && (result.session === request.session || result.forked_from !== request.session)) ||
          !Array.isArray(result.turns) || typeof result.status !== 'string')
        throw new Error(tr('会话不匹配或响应不完整，请刷新确认。', 'Unexpected chat response. Refresh to check its state.'))
    }
    if (wire.op === 'live') {
      syncTeam(owner, result)
      if (job.retractable && result.cancelled && !result.retracted && result.status === 'pending')
        job.stoppedAt = result.revision
    }
    if (result.permission && (currentJob() === job || !project)) renderPermission(result.permission)
    if (job.cancelRequested && result?.queue) return { ...result, queue: undefined }
    return result
  } finally {
    jobs.delete(path)
    if (project?.path === path) status()
    controls()
    renderJobs()
    if (closing) finishClose()
    job.onSettled?.()
  }
}

function bottomGap() {
  return flow.scrollHeight - flow.scrollTop - flow.clientHeight
}
function nearBottom() {
  // Once the return arrow appears, even a one-line scroll is a pause.
  return bottomGap() <= 8
}
function scrollEnd() {
  flow.scrollTop = flow.scrollHeight
  $('#jump-end').hidden = true
}
function feedBottom() {
  $('#jump-end').hidden = nearBottom()
}
function visibleTurns(t) {
  if (!t?.live) return t?.turns || []
  return [...t.turns.slice(0, t.liveIndex), t.live]
}

// The host reads the saved first request itself. A disposable transport keeps
// naming independent of foreground work, side questions and the close dialog.
async function nameThread(p, t, { provider, model, thinking }) {
  const request = { op: 'generate_title', session: t.id, provider, model, ...(thinking ? { thinking } : {}) }
  t.naming = request
  const events = new Channel()
  const usage = trackUsage(p)
  events.onmessage = (event) => {
    if (event.type === 'subscription') usage(event.usage)
  }
  let result
  try {
    result = await invoke('exchange', { id: ++sequence, path: p.path, request, events })
  } catch {
    // A missing provider, bad answer or busy background slot leaves the saved fallback intact.
  } finally {
    usage()
  }
  if (t.naming !== request) return
  t.naming = null
  if (t.id !== request.session || !p.threads.includes(t) || t.title_source !== 'fallback') return
  if (result?.session === t.id && Number.isSafeInteger(result.revision) && typeof result.title === 'string' && result.title.trim()) {
    t.title = result.title
    t.title_source = 'generated'
  }
  // Do not replace the timeline or the focused navigation button.
  if (t === active) renderChatTitle()
  const label = nav.querySelector(`[data-thread="${projects.indexOf(p)}-${p.threads.indexOf(t)}"] .thread-title`)
  if (label) label.textContent = threadTitle(t)
}

async function run(command, preserveDraft = false, p = project, t = active) {
  if (!t || jobs.has(p.path)) return
  if (!p.model) return settings('models')
  const sending = command.op === 'run'
  const queued = command.expected_revision !== undefined
  const request = { ...command, session: t.id, provider: p.provider, model: p.model }
  if (p.capabilities?.has('queue')) request.queue = true
  if (t.pendingFor) {
    // A host process exits when it asks for input. Carry unsent messages only
    // on a deliberate reply to this exact request, never on a read or retry.
    if (command.op === 'reply' && command.request === t.pendingFor) request.steering = t.updates.slice()
    else restoreUpdates(t, t.updates.splice(0))
    t.pendingFor = null
  }
  const recordUsage = trackUsage(p)
  if (p.thinking) request.thinking = p.thinking
  const saved = queued ? { draft: command.text } : preserveDraft ? t.retry
    : { draft: input.value, files: t.files, images: t.images, command }
  const previous = t.turns.length
  const last = sending ? null : t.turns.at(-1)
  t.error = t.retry = null
  t.steeringNotice = null
  t.liveIndex = last ? previous - 1 : previous
  t.live = last
    ? { ...last, blocks: (last.blocks || []).map((block) => ({ ...block })) }
    : { question: command.text, images: command.images, blocks: [], text: [] }
  const live = t.live
  live.task = { id: last?.task?.id, status: 'running' }
  if (sending && !preserveDraft) {
    t.draft = input.value = ''
    t.files = []
    t.images = []
    sizeInput()
    renderFiles()
  }
  const firstRequest = sending && !previous && !queued && !t.compacted && command.text?.trim() &&
    p.capabilities?.has('generate_title')
  if (t === active) {
    if ($('#pending').contains(document.activeElement)) input.focus({ preventScroll: true })
    $('#pending').replaceChildren()
    $('#empty')?.remove()
    if (last) replaceTurn(timeline.lastElementChild, live, t.liveIndex)
    else {
      timeline.insertAdjacentHTML('beforeend', turnHTML(live, t.liveIndex))
      observePrompts(timeline.lastElementChild)
    }
    renderChatTitle()
    scrollEnd()
  }
  let frame = 0, announced = false
  function observe(event) {
    if (event.type === 'subscription') return recordUsage(event.usage)
    if (event.type === 'session') {
      announced = true
      t.id = event.session
      return
    }
    if (event.type === 'recalled') {
      const index = t.updates?.findIndex((u) => u.id === event.id) ?? -1
      if (index >= 0) restoreUpdates(t, t.updates.splice(index, 1), true)
      return
    }
    if (event.type === 'steering') {
      for (const id of event.ids) {
        const index = t.updates?.findIndex((update) => update.id === id) ?? -1
        if (index < 0) continue
        const [update] = t.updates.splice(index, 1)
        live.blocks.push({ type: 'steering', id, text: update.text })
      }
      if (active === t) renderSteering()
    } else if (event.type === 'step') {
      const step = live.blocks.find((b) => b.type === 'step' && b.id === event.id)
      if (step) Object.assign(step, event)
      else live.blocks.push(event)
    } else if (event.type === 'delta') {
      const tail = live.blocks.at(-1)
      if (tail?.type === 'text') tail.text += event.text
      else live.blocks.push({ type: 'text', text: event.text })
    }
    if (frame || t !== active || settingsPage) return
    frame = requestAnimationFrame(() => {
      frame = 0
      if (t !== active || t.live !== live || settingsPage) return
      const bottom = nearBottom()
      const view = timeline.querySelector('.turn:last-child')
      if (view) syncLiveTurn(view, live)
      if (bottom) scrollEnd()
      else feedBottom()
    })
  }
  let cancelled = false
  let pending = []
  let queue
  try {
    const result = await exchange(p.path, request, observe, t)
    updateThread(t, result)
    cancelled = result.cancelled
    if (firstRequest && !closing && !cancelled && !result.retracted && t.turns.length === 1 &&
        t.title_source === 'fallback' && t.turns[0].question?.trim())
      void nameThread(p, t, request)
    if (result.retracted && sending && saved?.draft) {
      restoreUpdates(t, [{ text: saved.draft }], true)
      t.steeringNotice = tr('已撤回，原消息已放回草稿。', 'Withdrawn. The message is back in your draft.')
    }
    queue = result.queue
    if (!cancelled && t.request && Array.isArray(result.pending_steering)) pending = result.pending_steering
    t.updated = Date.now() / 1000
    p.threads.splice(p.threads.indexOf(t), 1)
    p.threads.unshift(t)
  } catch (error) {
    // The channel may have failed before delivering the session event. If
    // we know the ID, reconcile with a read even when no progress arrived.
    if (t.id) {
      try {
        updateThread(t, await exchange(p.path, { op: 'read', session: t.id }))
      } catch {
        // Only the saved checkpoint can establish an interrupted tool.
        t.needsRefresh = true
        t.request = null
      }
    }
    t.error = String(error)
    if (sending && !queued && !pendingThread(t) && t.turns.length === previous) t.retry = saved
  } finally {
    cancelAnimationFrame(frame)
    recordUsage()
    t.live = null
  }
  if (t.updates?.length) {
    // The final checkpoint may arrive instead of the last channel event.
    const blocks = t.turns.at(-1)?.blocks || []
    const remaining = t.updates.filter((u) => !blocks.some((b) => b.type === 'steering' && b.id === u.id))
    t.updates = remaining.filter((u) => pending.includes(u.id))
    if (t.updates.length) t.pendingFor = t.request.id
    restoreUpdates(t, remaining.filter((u) => !pending.includes(u.id)))
  }
  // The running host must confirm the checkpoint. Unsent future tasks must
  // never be forwarded as steering, a permission decision or a reply.
  const advance = t.followUps?.length && !closing && !cancelled && !t.error && !t.request &&
    t.status === 'complete' && p.model && p.capabilities?.has('queue') &&
    queue?.action === 'follow_up' && Number.isSafeInteger(queue.revision) && queue.revision >= 0
  if (!advance && t.followUps?.length) restoreUpdates(t, t.followUps.splice(0), true)
  if (queued && (t.error || cancelled) &&
      (!announced || t.needsRefresh || !t.turns.slice(previous).some((turn) => turn.question === command.text)))
    restoreUpdates(t, [{ text: command.text }])
  // Keep the local draft during a failed refresh. Only a confirmed idle chat can offer a retry.
  if (
    sending && !queued &&
    (t.error || cancelled) &&
    (t.needsRefresh || !pendingThread(t)) &&
    t.turns.length === previous &&
    !t.draft &&
    !t.files?.length &&
    !t.images?.length
  ) {
    t.draft = saved.draft
    t.files = saved.files
    t.images = saved.images
    if (t === active) {
      input.value = t.draft
      sizeInput()
      renderFiles()
    }
  }
  t.unread = t !== active && !cancelled
  if (t === active) {
    const bottom = nearBottom()
    let position = flow.scrollTop
    const lastElement = timeline.querySelector('.turn:last-child')
    if (t.turns.length === t.liveIndex + 1 && lastElement) {
      const restore = !bottom && !settingsPage && readingAnchor(lastElement)
      const updated = replaceTurn(lastElement, t.turns.at(-1), t.liveIndex)
      if (restore) position = restore(updated)
      renderChatTitle()
      $('#pending').replaceChildren()
      showRequest(t)
      renderNav()
      controls()
    } else renderThread()
    taskStatus()
    if (!settingsPage) {
      if (bottom) scrollEnd()
      else {
        flow.scrollTop = position
        feedBottom()
      }
    }
  } else renderNav()
  refreshGit(p)
  if (advance) {
    const { text } = t.followUps.shift()
    return run({ op: 'run', text, expected_revision: queue.revision }, true, p, t)
  }
  if (t === active && !cancelled && !t.error && !t.retry && t.outcome === 'complete' && featureEnabled('prediction'))
    predictInput(p, t, request)
  if (!cancelled && !document.hasFocus() && localStorage.getItem('notifications') === 'on') {
    const label = taskState(t)?.[1] || tr('任务已完成', 'Task finished')
    invoke('notify_task', { message: p.name + ' · ' + label }).catch(() => {})
  }
}

const cancel = guard(async (job = currentJob()) => {
  if (!job?.running || job.stopping || jobs.get(job.path) !== job) return
  job.cancelRequested = job.stopping = true
  if (job === currentJob()) controls()
  job.message = tr('正在停止…', 'Stopping…')
  if (job === currentJob()) taskStatus()
  try {
    job.stopping = await invoke('cancel', { id: job.id })
    if (!job.stopping && jobs.get(job.path) === job) setTimeout(() => cancel(job), 250)
  } catch (e) {
    job.stopping = job.cancelRequested = false
    if (job === currentJob()) controls()
    throw e
  }
})

let closing = false
async function finishClose() {
  if (!closing || jobs.size || queries.size || prefsOperation) return
  try {
    await invoke('close_idle')
  } catch {
    closing = false
    dialog.close()
  }
}
function closeWhileBusy() {
  if (closing) return
  if (prefsOperation?.login) {
    dialog.close()
    return
  }
  const waitForHost = queries.size || prefsOperation || [...jobs.values()].some((job) => !job.running)
  const waitNote = waitForHost
    ? tr('需要等待旁问、压缩或其他工作区操作结束后才能退出。', 'Side questions, compaction and other workspace operations must finish before exit.')
    : ''
  modal(
    tr('任务仍在运行', 'Tasks are running'),
    `<p>${tr('最小化后任务会继续运行。停止任务会保留已写入的文件。', 'Minimizing keeps tasks running. Stopping preserves files already written.')}${waitNote}</p>
    <div class="flex confirm-actions"><button class="pref-button" id="stop-exit">${tr('停止并退出', 'Stop and exit')}</button>
    <button class="primary" id="keep-going">${tr('最小化', 'Minimize')}</button></div>`,
  )
  $('#keep-going').onclick = () => {
    dialog.close()
    invoke('minimize_window')
  }
  $('#stop-exit').onclick = () => {
    closing = true
    const stay = () => {
      closing = false
      dialog.close()
    }
    dialog.innerHTML = `<p role="status">${tr('正在等待任务停止…', 'Waiting for tasks to stop…')} ${waitNote}</p>
      <button class="pref-button" id="stay-open">${tr('取消退出', 'Cancel exit')}</button>`
    dialog.oncancel = stay
    dialog.addEventListener('close', () => { dialog.oncancel = null }, { once: true })
    $('#stay-open').onclick = stay
    $('#stay-open').focus()
    for (const job of jobs.values()) if (job.running) cancel(job)
    finishClose()
  }
}

// Side questions use their own model connection and pipe. They can read the
// latest checkpoint while a task runs, but cannot approve or steer that task.
const queries = new Set()
async function actionRequest(p, request) {
  let result
  if (['aside', 'status', 'hints', 'spelling', 'resolve_issue'].includes(request.op)) {
    const id = ++sequence
    const events = new Channel()
    queries.add(id)
    try {
      result = await invoke('exchange', { id, path: p.path, request, events })
    } finally {
      queries.delete(id)
      if (closing) finishClose()
    }
  } else result = await exchange(p.path, request)
  if (request.session && (result?.session !== request.session || !Number.isSafeInteger(result.revision)))
    throw new Error(tr('会话已变化，请刷新。', 'Chat changed. Please refresh.'))
  return result
}
