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
  if (t.needsRefresh) return ['error', tr('需刷新会话', 'Refresh chat')]
  if (t.status === 'interrupted') return ['error', tr('结果未知', 'Outcome unknown')]
  const outcome = t.outcome ?? t.turns?.at(-1)?.task?.status
  if (outcome === 'failed' && t.status === 'pending') return ['error', tr('执行失败', 'Failed')]
  if (t.error) return ['error', tr('需处理', 'Check task')]
  if (t.request || t.status === 'waiting') return ['waiting', tr('等待确认', 'Needs input')]
  if (outcome === 'cancelled' && t.status === 'pending') return ['paused', tr('已取消', 'Cancelled')]
  if (t.status === 'pending') return ['paused', tr('已暂停', 'Paused')]
  if (t.unread) return ['ready', tr('已完成', 'Finished')]
  return null
}
function taskBadge(t) {
  const state = taskState(t)
  return state
    ? `<span class="task-badge ${state[0]}" title="${state[1]}">${state[1]}</span>`
    : `<time>${age(t.updated)}</time>`
}
function renderJobs() {
  const button = $('#jobs')
  const count = [...jobs.values()].filter((j) => j.running).length
  const pending = projects.some((p) =>
    p.threads.some((t) => t.request || t.error || ['waiting', 'interrupted'].includes(t.status)),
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
function taskRows() {
  const panel = $('#task-list')
  if (!panel) return
  panel.replaceChildren()
  for (const p of projects)
    for (const t of p.threads) {
      if (!taskState(t)) continue
      const row = document.createElement('div')
      row.className = 'job-row flex'
      row.innerHTML = `<button class="item"><span class="ellipsis">${escapeText(p.name)} · ${escapeText(threadTitle(t))}</span><span class="spacer"></span>${taskBadge(t)}</button>`
      row.firstChild.onclick = () => {
        dialog.close()
        openThread(p, t)
      }
      if (t.live) {
        const b = document.createElement('button')
        b.className = 'icon'
        b.title = b.ariaLabel = tr('停止任务', 'Stop task')
        b.innerHTML = '<span class="stop"></span>'
        b.onclick = () => cancel(jobs.get(p.path))
        row.append(b)
      }
      panel.append(row)
    }
  if (!panel.children.length)
    panel.innerHTML = `<p class="note">${tr('没有后台任务', 'No background tasks')}</p>`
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
  const job = currentJob()
  const canRecall = job ? job.canSteer && !job.cancelRequested && job.thread === active : active?.pendingFor
  panel.hidden = !pending.length
  panel.innerHTML = pending.map((update, index) => {
    const label = active.pendingFor
      ? tr('答复后补充', 'After your reply')
      : update.urgent ? tr('优先纠偏', 'Priority') : tr('待送达', 'Pending')
    const recall = canRecall
      ? `<button data-recall="${index}">${tr('取回', 'Recall')}</button>` : ''
    const text = escapeText(update.text)
    return `<div class="flex"><span class="label">${label}</span><span class="ellipsis" title="${text}">${text}</span>${recall}</div>`
  }).join('')
  panel.onclick = (event) => {
    const button = event.target.closest('[data-recall]')
    if (!button || currentJob() !== job) return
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

function steer(urgent = false, job = currentJob()) {
  if (!job?.canSteer || job.cancelRequested || currentJob() !== job || job.thread !== active) {
    notify(tr('当前无法补充，草稿会保留。', 'Cannot send an update now. Your draft will be kept.'))
    return
  }
  const t = job.thread
  const text = input.value.trim()
  if (t.images?.length || t.files?.length || commands().some(([key]) => key === text)) {
    notify(tr('运行中只能补充文字，草稿和附件会保留。', 'Only text updates are supported during a task. Your draft and attachments will be kept.'))
    return
  }
  input.focus()
  if (!text) return
  closeMenu()
  const update = { id: crypto.randomUUID().replaceAll('-', ''), text, urgent }
  t.updates ??= []
  t.updates.push(update)
  input.value = t.draft = ''
  sizeInput()
  renderSteering()
  sendControl(job, update)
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
  closeMenu()
  const id = ++sequence
  const job = {
    id,
    path,
    thread: t,
    running: !!observe,
    message: observe ? tr('正在连接模型…', 'Connecting…') : tr('正在读取工作区…', 'Loading workspace…'),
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
    if (event.type === 'session') {
      if (announced || !event.session || (request.session && event.session !== request.session)) {
        invalidSession = true
        return
      }
      announced = event.session
      job.canSteer = job.running && event.can_steer === true
      if (event.permission && job === currentJob()) renderPermission(event.permission)
      if (!job.cancelRequested) job.message = tr('正在处理…', 'Working…')
      if (job === currentJob()) {
        controls()
        taskStatus()
      }
    }
    observe?.(event)
    if (job.cancelRequested && !job.stopping) cancel(job)
  }
  try {
    const result = await invoke('exchange', { id, path, request, events })
    if (observe || request.op === 'read' || request.op === 'rename') {
      const expected = request.session || announced
      if (invalidSession || !result?.session || (expected && result.session !== expected) ||
          !Array.isArray(result.turns) || typeof result.status !== 'string')
        throw new Error(tr('会话不匹配或响应不完整，请刷新确认。', 'Unexpected chat response. Refresh to check its state.'))
    }
    if (result.permission && (currentJob() === job || !project)) renderPermission(result.permission)
    return result
  } finally {
    jobs.delete(path)
    if (project?.path === path) status()
    controls()
    renderJobs()
    if (closing) finishClose()
  }
}

function nearBottom() {
  return flow.scrollHeight - flow.scrollTop - flow.clientHeight < 65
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

async function run(command, preserveDraft = false) {
  if (!active || currentJob()) return
  if (!project.model) return settings('models')
  const p = project,
    t = active
  const sending = command.op === 'run'
  const request = { ...command, session: t.id, provider: p.provider, model: p.model }
  if (t.pendingFor) {
    // A host process exits when it asks for input. Carry unsent messages only
    // on a deliberate reply to this exact request, never on a read or retry.
    if (command.op === 'reply' && command.request === t.pendingFor) request.steering = t.updates.slice()
    else restoreUpdates(t, t.updates.splice(0))
    t.pendingFor = null
  }
  const recordUsage = trackUsage(p)
  if (p.thinking) request.thinking = p.thinking
  const saved = preserveDraft ? t.retry : { draft: input.value, files: t.files, images: t.images, command }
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
  if (!t.title && sending) t.title = (saved.draft || command.text || tr('图片', 'Image')).trim().slice(0, 56)
  $('#pending').replaceChildren()
  $('#empty')?.remove()
  if (last) timeline.lastElementChild.outerHTML = turnHTML(live, t.liveIndex)
  else timeline.insertAdjacentHTML('beforeend', turnHTML(live, t.liveIndex))
  scrollEnd()
  let frame = 0
  function observe(event) {
    if (event.type === 'subscription') return recordUsage(event.usage)
    if (event.type === 'session') {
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
  try {
    const result = await exchange(p.path, request, observe, t)
    updateThread(t, result)
    cancelled = result.cancelled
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
    if (sending && !pendingThread(t) && t.turns.length === previous) t.retry = saved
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
  // Keep the local draft during a failed refresh. Only a confirmed idle chat can offer a retry.
  if (
    sending &&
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
    const old = flow.scrollTop
    const lastElement = timeline.querySelector('.turn:last-child')
    const expanded = [...(lastElement?.querySelectorAll('.steps') || [])].map((el) => el.open)
    if (t.turns.length === t.liveIndex + 1 && lastElement) {
      lastElement.outerHTML = turnHTML(t.turns.at(-1), t.liveIndex)
      timeline.querySelectorAll('.turn:last-child .steps').forEach((el, i) => {
        if (expanded[i] !== undefined) el.open = expanded[i]
      })
      $('h1').textContent = threadTitle(t)
      $('#pending').replaceChildren()
      showRequest(t)
      renderNav()
      controls()
    } else renderThread()
    taskStatus()
    if (!settingsPage) {
      if (bottom) scrollEnd()
      else {
        flow.scrollTop = old
        feedBottom()
      }
    }
  } else renderNav()
  refreshGit(p)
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
  if (jobs.size || prefsOperation) return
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
  modal(
    tr('任务仍在运行', 'Tasks are running'),
    `<p>${tr('最小化后任务会继续运行。停止任务会保留已写入的文件。', 'Minimizing keeps tasks running. Stopping preserves files already written.')}</p>
    <div class="flex confirm-actions"><button class="pref-button" id="stop-exit">${tr('停止并退出', 'Stop and exit')}</button>
    <button class="primary" id="keep-going">${tr('最小化', 'Minimize')}</button></div>`,
  )
  $('#keep-going').onclick = () => {
    dialog.close()
    invoke('minimize_window')
  }
  $('#stop-exit').onclick = () => {
    closing = true
    dialog.innerHTML = `<p>${tr('正在等待任务停止…', 'Waiting for tasks to stop…')}</p>`
    for (const job of jobs.values()) if (job.running) cancel(job)
    finishClose()
  }
}
