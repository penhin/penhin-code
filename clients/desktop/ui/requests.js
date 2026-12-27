// Keep the saved message intact. Only older approvals need counts from the header.
function filePreview(message, saved) {
  const header = /^(\d+) file\(s\), \+(\d+) \/ -(\d+): ([^\n]+)\n\n/.exec(message)
  if (!saved && !header) return { content: message }
  const { files: count, added, removed } = saved ?? {
    files: Number(header[1]), added: Number(header[2]), removed: Number(header[3]),
  }
  const stats = [
    added && tr(`新增 ${added} 行`, added === 1 ? '1 line added' : `${added} lines added`),
    removed && tr(`删除 ${removed} 行`, removed === 1 ? '1 line deleted' : `${removed} lines deleted`),
  ]
    .filter(Boolean)
    .join(tr('，', ', '))
  const body = header ? message.slice(header[0].length) : message
  return {
    stats: stats || (!body ? tr('无内容变化', 'No changes') : ''),
    targets: header?.[4],
    content: body,
    count,
  }
}

// Format only the saved, redacted preview. Unknown formats remain visible verbatim.
function showFileContents(container, text, count) {
  const rows = text.split('\n')
  let creating = false
  for (let i = 0; i < rows.length; i++) {
    const row = document.createElement('span')
    const line = rows[i]
    const range = /^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@$/.exec(line)
    if ((!i || !rows[i - 1]) && line.startsWith('--- ') && rows[i + 1]?.startsWith('+++ b/')) {
      creating = line === '--- /dev/null'
      const path = rows[++i].slice(6)
      if (count === 1) continue
      row.className = 'preview-path'
      row.textContent = (creating ? tr('新建 ', 'Create ') : tr('修改 ', 'Edit ')) + path
    } else if (range) {
      if (creating) continue
      row.className = 'preview-location'
      row.textContent = tr(`第 ${range[1]} 行附近`, `Near line ${range[1]}`)
    } else if (line === '\\ No newline at end of file') {
      row.className = 'preview-location'
      row.textContent = tr('文件末尾没有换行', 'No newline at end of file')
    } else if (line.startsWith('Full diff: ')) {
      row.textContent = tr('预览已截断，完整记录见 ', 'Preview truncated. Full diff in ') + line.slice(11)
    } else if (line) {
      const addition = line.startsWith('+')
      if (!creating && (addition || line.startsWith('-'))) row.className = addition ? 'add' : 'del'
      row.textContent = creating && addition ? line.slice(1) : line
    } else continue
    container.append(row)
  }
}

function approvalCard(section, request) {
  const { action, paths, command, tool, message } = request
  const isFile = ['create', 'edit', 'replace'].includes(action)
  const isCommand = action === 'command'
  const glyph = isFile ? (action === 'create' ? 'note' : 'edit') : isCommand ? 'terminal' : 'shield'
  section.classList.add('approval')
  section.innerHTML = `
    <div class="approval-icon">${icon(glyph)}</div>
    <div class="approval-copy">
      <strong id="request-title"></strong>
      <div class="approval-info"></div>
    </div>
    <div class="choices flex"></div>`
  const title = section.querySelector('strong')
  const info = section.querySelector('.approval-info')
  let fileCount
  let preview = message
  let toggleLabel = tr('查看详情', 'View details')
  if (isFile) {
    const verb = { create: tr('新建', 'create'), replace: tr('覆盖', 'overwrite'), edit: tr('修改', 'edit') }[
      action
    ]
    const { stats, targets, content, count } = filePreview(message, request.preview_stats)
    if (targets) fileCount = count
    const single = (count ?? paths.length) === 1
    const target = single
      ? tr(`文件 ${targets || paths[0]} `, targets || paths[0])
      : tr(` ${count ?? paths.length} 个文件`, `${count ?? paths.length} files`)
    title.textContent = tr(`允许${verb}${target}吗？`, `Allow Penhin to ${verb} ${target}?`)
    title.title = paths.join('\n')
    const summary = document.createElement('span')
    summary.className = 'ellipsis'
    summary.textContent = single
      ? !content && action === 'create'
        ? tr('空文件', 'Empty file')
        : stats || ''
      : targets || paths.join(tr('、', ', '))
    summary.title = summary.textContent
    if (summary.textContent) info.append(summary)
    preview = content
    toggleLabel = action === 'create' ? tr('查看内容', 'View contents') : tr('查看改动', 'View changes')
  } else if (isCommand) {
    title.textContent = tr(
      `允许在 ${project.name} 中运行这条命令吗？`,
      `Run this command in ${project.name}?`,
    )
    title.title = project.path
    info.classList.add('command')
    info.textContent = command || message
    preview = ''
  } else {
    title.textContent = tr(`允许调用工具 ${tool} 吗？`, `Allow Penhin to use ${tool}?`)
  }
  if (!preview) return
  const toggle = document.createElement('button')
  const body = document.createElement('pre')
  body.id = 'request-preview'
  body.hidden = true
  if (fileCount) showFileContents(body, preview, fileCount)
  else body.textContent = preview
  body.tabIndex = 0
  toggle.setAttribute('aria-controls', body.id)
  function update() {
    toggle.setAttribute('aria-expanded', String(!body.hidden))
    toggle.innerHTML = (body.hidden ? toggleLabel : tr('收起', 'Collapse')) + icon('down', 'small')
  }
  toggle.onclick = () => {
    const follow = nearBottom()
    body.hidden = !body.hidden
    update()
    if (follow) flow.scrollTop = flow.scrollHeight
  }
  update()
  info.append(toggle)
  section.append(body)
}

function showRequest(thread) {
  const { request, status, id } = thread
  if (!pendingThread(thread)) return
  const section = document.createElement('section')
  section.className = 'request'
  section.setAttribute('aria-labelledby', 'request-title')
  $('#pending').append(section)

  function choice(label, command, primary = false) {
    const button = document.createElement('button')
    button.textContent = label
    if (primary) button.className = 'primary'
    button.onclick = () => {
      if (!currentJob() && active === thread && section.isConnected) run(command)
    }
    section.querySelector('.choices').append(button)
  }
  if (request?.kind === 'tool_approval') {
    approvalCard(section, request)
    const reply = { op: 'reply', request: request.id }
    choice(tr('拒绝', 'Deny'), { ...reply, decision: 'deny' })
    choice(tr('允许一次', 'Allow once'), { ...reply, decision: 'approve' }, true)
    return
  }
  section.innerHTML =
    '<strong id="request-title"></strong><div class="request-message"></div><div class="choices flex"></div>'
  const title = section.querySelector('strong')
  const detail = section.querySelector('.request-message')
  if (thread.needsRefresh || (!request && ['waiting', 'running'].includes(status))) {
    title.textContent = tr('请刷新会话以确认当前状态', 'Refresh the chat to check its status')
    const refresh = document.createElement('button')
    refresh.textContent = tr('刷新会话', 'Refresh chat')
    refresh.onclick = () => {
      if (!currentJob() && active === thread && section.isConnected) openThread(project, thread)
    }
    section.querySelector('.choices').append(refresh)
  } else if (request) {
    const reply = { op: 'reply', request: request.id }
    const plan = request.kind === 'plan_review'
    title.textContent = plan
      ? tr('确认计划', 'Review plan')
      : request.message || tr('需要你的回答', 'Your answer is needed')
    if (plan) detail.textContent = request.message
    for (const [key, label] of request.options || []) choice(label, { ...reply, text: key })
    if (!request.options?.length) {
      const field = document.createElement('textarea')
      field.placeholder = tr('输入回答…', 'Type your answer…')
      field.rows = 2
      const submit = document.createElement('button')
      submit.className = 'primary'
      submit.textContent = tr('提交回答', 'Submit answer')
      submit.onclick = () => {
        if (field.value.trim() && !currentJob()) run({ ...reply, text: field.value })
      }
      section.querySelector('.choices').append(field, submit)
    }
  } else if (status === 'interrupted') {
    title.textContent = tr('上次工具执行结果未知', 'The previous tool result is unknown')
    detail.textContent =
      tr('请先在这个工作区用终端核对结果。', 'Check the result in a terminal in this workspace first.') +
      '\npenhin --resume ' +
      id
  } else {
    const outcome = thread.turns?.at(-1)?.task?.status
    title.textContent = outcome === 'failed'
      ? tr('执行失败，可继续此任务', 'Run failed. You can resume this task.')
      : outcome === 'cancelled'
        ? tr('已取消本次执行', 'Run cancelled')
        : tr('任务已暂停', 'Task paused')
    choice(tr('继续任务', 'Resume task'), { op: 'continue' }, true)
  }
}
