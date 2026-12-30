Object.assign(lines, {
  archive: '<rect x="3" y="4" width="18" height="5" rx="1"/><path d="M5 9v11h14V9m-9 4h4"/>',
  trash: '<path d="M3 6h18M9 3h6M6 6l1 15h10l1-15M10 10v7m4-7v7"/>',
  activity: '<path d="M2 12h5l3-8 4 16 3-8h5"/>',
  image:
    '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8" cy="9" r="1.5"/><path d="m4 17 5-4 3 2 4-5 5 6"/>',
})
function folderBadge(p) {
  const t = jobs.get(p.path)?.thread || p.threads.find(taskState)
  return t ? taskBadge(t) : ''
}

function chooseWorkspace() {
  const searchLabel = tr('搜索工作区名称或路径', 'Search by name or path')
  const home = tr('不选择工作区，返回首页', 'No workspace · Return home')
  modal(tr('切换工作区', 'Switch workspace'), `
    <section id="workspace-picker">
      <label class="workspace-query">${icon('search')}
        <input type="search" placeholder="${searchLabel}" aria-label="${searchLabel}" aria-controls="workspace-results">
      </label>
      <h3 id="recent-label">${tr('最近工作区', 'Recent workspaces')}</h3>
      <div id="workspace-results" role="group" aria-labelledby="recent-label"></div>
      <div class="workspace-actions">
        <button class="item" id="browse-workspace">${icon('folderPlus')}${tr('打开项目文件夹', 'Open project folder')}</button>
        ${project ? `<button class="item" id="workspace-home">${icon('back')}${home}</button>` : ''}
      </div>
    </section>
    <div id="workspace-loading" role="status" hidden></div>
    <div id="workspace-error" class="flex" hidden>
      <span role="alert"></span><button>${tr('重试', 'Retry')}</button>
    </div>`)
  const picker = $('#workspace-picker'), field = picker.querySelector('input')
  const list = $('#workspace-results'), error = $('#workspace-error'), loading = $('#workspace-loading')
  const current = () => dialog.open && picker.isConnected
  // Searching the recent list is local. Only an explicit choice may read a workspace.
  const byPath = new Map(projects.map((p) => [p.path, p]))
  const recent = recentPaths.map((path) => byPath.get(path)).filter(Boolean)
  list.style.setProperty('--recent-count', Math.max(1, recent.length))
  const normalize = (value) => value.toLowerCase().replaceAll('\\', '/')
  function filter() {
    const query = normalize(field.value.trim())
    error.hidden = true
    list.replaceChildren()
    for (const p of recent) {
      if (!normalize(p.name).includes(query) && !normalize(p.path).includes(query)) continue
      const row = document.createElement('button')
      row.className = 'item'
      row.title = p.path
      row.setAttribute('aria-current', String(p === project))
      row.innerHTML = `${icon('folder')}<span class="workspace-path">
        <span class="ellipsis">${escapeText(p.name)}</span><small class="ellipsis">${escapeText(p.path)}</small>
        </span>${p === project ? icon('check') : folderBadge(p)}`
      row.onclick = () => choose(row, p)
      list.append(row)
    }
    if (!list.childElementCount) {
      const message = recent.length ? tr('没有匹配的工作区', 'No matching workspaces') : tr('暂无最近工作区', 'No recent workspaces')
      list.innerHTML = `<p class="note" role="status">${message}</p>`
    }
  }
  async function choose(button, p) {
    if (picker.inert) return
    if (p === project) return dialog.close()
    error.hidden = true
    loading.textContent = p ? tr(`正在打开 ${p.name}…`, `Opening ${p.name}…`) : tr('正在选择文件夹…', 'Choosing folder…')
    loading.hidden = false
    picker.inert = true
    picker.setAttribute('aria-busy', 'true')
    $('#dismiss').focus({ preventScroll: true })
    try {
      const path = p?.path || await selectFolder(current)
      if (!path || !current()) return
      if (!p) loading.textContent = tr(`正在打开 ${path}…`, `Opening ${path}…`)
      await visitProject(path, { current })
      if (!current()) return
      dialog.close()
      sidebarDismiss()
      input.focus({ preventScroll: true })
    } catch (reason) {
      error.querySelector('span').textContent = String(reason)
      error.querySelector('button').onclick = () => choose(button, p)
      error.hidden = false
    } finally {
      picker.inert = false
      picker.removeAttribute('aria-busy')
      loading.hidden = true
      if (current()) button.focus()
    }
  }
  field.oninput = filter
  field.onkeydown = (e) => {
    if (e.key === 'Escape' && !e.isComposing) {
      e.preventDefault()
      e.stopPropagation()
      dialog.close()
    }
  }
  bindSearchKeys(field, list)
  $('#browse-workspace').onclick = (event) => choose(event.currentTarget)
  if (project) $('#workspace-home').onclick = () => {
    dialog.close()
    showHome()
  }
  filter()
}

function renderFiles() {
  if (active.files?.length || active.images?.length) clearDraftHelp()
  const remove = tr('移除引用', 'Remove reference')
  const files = (active.files || []).map(
    (name, i) =>
      `<button data-remove="${i}" title="${remove}">${icon(name.endsWith('/') ? 'folder' : 'note', 'small')}<span class="ellipsis">${escapeText(name)}</span>${icon('close', 'small')}</button>`,
  )
  const images = (active.images || []).map(
    (url, i) =>
      `<span class="thumbnail"><button data-preview="${i}"><img alt="${tr('查看图片', 'Show image')}" src="${escapeText(url)}"></button><button data-remove-image="${i}" title="${remove}" aria-label="${remove}">${icon('close', 'small')}</button></span>`,
  )
  $('#files').innerHTML = images.join('') + files.join('')
}
function openImage(url) {
  if (!/^data:image\/(?:png|jpeg|webp);base64,/i.test(url)) return
  modal(tr('图片', 'Image'), '<img id="preview-image" alt="">')
  $('#preview-image').src = url
}
function openChangedFile(name) {
  if (project) invoke('open_file', { path: project.path, name }).catch((e) => notify(String(e)))
}
function addFiles(t, { files = [], images = [] }) {
  const urls = [...new Set([...(t.images || []), ...images])]
  const sizes = urls.map((url) => Math.floor((url.split(',')[1].replace(/=+$/, '').length * 3) / 4))
  if (urls.length > 4 || sizes.some((n) => n > 5242880) || sizes.reduce((a, b) => a + b, 0) > 12582912) {
    throw new Error(
      tr(
        '最多 4 张图片，单张不超过 5 MiB，总计不超过 12 MiB。',
        'Up to 4 images, 5 MiB each and 12 MiB total.',
      ),
    )
  }
  t.images = urls
  t.files = [...new Set([...(t.files || []), ...files])]
  if (t === active) renderFiles()
}
function readPastedImage(file) {
  return new Promise((resolve, reject) => {
    if (!/^image\/(png|jpeg|webp)$/.test(file.type) || file.size > 5242880) {
      reject(
        new Error(tr('请粘贴不超过 5 MiB 的 PNG、JPEG 或 WebP。', 'Paste a PNG, JPEG or WebP up to 5 MiB.')),
      )
      return
    }
    const reader = new FileReader()
    reader.onload = () => resolve(reader.result)
    reader.onerror = () => reject(reader.error)
    reader.readAsDataURL(file)
  })
}
let referenceTimer,
  referenceToken = 0
function suggestReferences() {
  closeMenu()
  if (!featureEnabled('paths')) return
  const ticket = referenceToken
  const t = active
  const path = project?.path
  const end = input.selectionStart
  const prefix = input.value.slice(0, end)
  const hit = /(?:^|[\s，。；（(])@([^@\s]*)$/.exec(prefix)
  if (!hit || !path || end !== input.selectionEnd) return
  referenceTimer = setTimeout(async () => {
    try {
      const results = await invoke('suggest_files', { path, query: hit[1] })
      if (ticket !== referenceToken || t !== active || !results.length || input.selectionStart !== end) return
      popup(
        input,
        results.map((name) => [
          name,
          () => {
            if (t !== active || input.value.slice(0, end) !== prefix) return
            input.setRangeText('', end - hit[1].length - 1, end, 'end')
            t.draft = input.value
            sizeInput()
            addFiles(t, { files: [name] })
            input.focus()
          },
          name.endsWith('/') ? 'folder' : 'note',
        ]),
      )
      menu.dataset.anchor = 'references'
      menu.firstElementChild.classList.add('chosen')
      positionMenu(input)
    } catch (e) {
      if (ticket === referenceToken) notify(String(e))
    }
  }, 120)
}
function acceptReference(e) {
  if (e.isComposing || menu.hidden || menu.dataset.anchor !== 'references') return false
  if (!['ArrowDown', 'ArrowUp', 'Tab', 'Enter', 'Escape'].includes(e.key)) return false
  e.preventDefault()
  e.stopPropagation()
  const old = menu.querySelector('.chosen')
  if (e.key === 'Escape') closeMenu()
  else if (e.key === 'Enter' || e.key === 'Tab') old.click()
  else {
    const next =
      e.key === 'ArrowDown'
        ? old.nextElementSibling || menu.firstElementChild
        : old.previousElementSibling || menu.lastElementChild
    old.classList.remove('chosen')
    next.classList.add('chosen')
    next.scrollIntoView({ block: 'nearest' })
  }
  return true
}

let pickingFiles = false
async function selectAttachments() {
  if (!active || $('#attach').disabled || dialog.open || settingsPage) return
  closeMenu()
  closeComposerPanel(false)
  const t = active, ticket = navigation
  const current = () => active === t && navigation === ticket && !currentJob() && !t.request
  input.focus({ preventScroll: true })
  pickingFiles = true
  controls()
  try {
    const files = await invoke('select_files', { path: project.path })
    if (current() && (files?.files?.length || files?.images?.length)) addFiles(t, files)
  } catch (error) {
    if (current()) notify(String(error))
  } finally {
    pickingFiles = false
    controls()
  }
}

// Search the same workspace paths as @ without inserting a temporary token into the draft.
function referencePanel() {
  const t = active, path = project.path
  const title = tr('引用文件或目录', 'Reference a file or folder')
  const panel = composerPanel(title, `
    <input type="search" aria-label="${title}" placeholder="${tr('搜索工作区路径', 'Search workspace paths')}">
    <div id="reference-results" aria-live="polite"></div>`)
  const field = panel.querySelector('input'), results = panel.querySelector('#reference-results')
  let timer, version = 0
  function search(delay = 0) {
    clearTimeout(timer)
    const ticket = ++version
    const current = () => panel.isConnected && t === active && !$('#attach').disabled && ticket === version
    results.setAttribute('aria-busy', 'true')
    results.innerHTML = `<p class="note" role="status">${tr('正在搜索…', 'Searching…')}</p>`
    timer = setTimeout(async () => {
      if (!current()) return
      try {
        const names = await invoke('suggest_files', { path, query: field.value })
        if (!current()) return
        results.replaceChildren()
        for (const name of names) {
          const row = document.createElement('button')
          row.className = 'item'
          row.title = name
          row.innerHTML = icon(name.endsWith('/') ? 'folder' : 'note', 'small') +
            '<span class="ellipsis">' + escapeText(name) + '</span>'
          row.onclick = () => {
            if (!current()) return
            addFiles(t, { files: [name] })
            closeComposerPanel(false)
            input.focus({ preventScroll: true })
          }
          results.append(row)
        }
        if (!names.length) results.innerHTML = `<p class="note">${tr('没有匹配的路径', 'No matching paths')}</p>`
      } catch (error) {
        if (!current()) return
        results.innerHTML = `<p role="alert">${escapeText(error)}</p><button class="pref-button">${tr('重试', 'Retry')}</button>`
        results.querySelector('button').onclick = () => { field.focus(); search() }
      } finally {
        if (current()) results.removeAttribute('aria-busy')
      }
    }, delay)
  }
  field.oninput = () => search(120)
  bindSearchKeys(field, results)
  search()
}

function attachmentMenu() {
  const mac = /Mac/.test(navigator.platform)
  const actions = new Map(discoverableActions().map(([key, label, action, glyph]) =>
    [key, [label, action, glyph, false, key]]))
  const draft = input.value.trim()
  if (terminalInput(draft) || isActionText(draft)) actions.delete('/skill:')
  popup($('#attach'), [
    [tr('选择文件或图片', 'Choose files or images'), selectAttachments, 'attach', false, mac ? '⌘+U' : 'Ctrl+U'],
    [tr('引用文件或目录', 'Reference a file or folder'), referencePanel, 'folder', false, '@'],
    null,
    ...['/skill:', '/plan', '/settings editor', '/help'].map((key) => actions.get(key)).filter(Boolean),
  ])
}

function renderGit() {
  const branch = project?.branch
  const count = project?.dirty || 0
  $('.branch').hidden = !branch
  $('#review-changes').hidden = !project
  $('#branch').textContent = branch || ''
  $('#dirty').hidden = !count
  $('#dirty').textContent = count
  $('.branch').title = tr(
    `${branch} · ${count} 项改动，点击查看分支`,
    `${branch} · ${count} changes, click for branches`,
  )
}
async function refreshGit(p) {
  const ticket = (p.gitTicket = (p.gitTicket || 0) + 1)
  let result
  try {
    result = await invoke('git_state', { path: p.path, details: false })
  } catch {
    result = { branch: '', dirty: 0 }
  }
  if (p.gitTicket !== ticket) return
  Object.assign(p, result)
  if (project === p) renderGit()
}
const showBranches = guard(async (p) => {
  if (!p) return
  const details = await invoke('git_state', { path: p.path, details: true })
  if (p !== project || settingsPage) return
  Object.assign(p, details)
  renderGit()
  const blocked = jobs.has(p.path) || !!p.dirty || p.threads.some(pendingThread)
  const reason = p.dirty
    ? tr('有未提交的改动，请先提交或放入 stash。', 'Commit or stash local changes before switching.')
    : tr('请先处理工作区中的未完成任务。', 'Finish pending tasks before switching.')
  modal(
    tr('本地分支', 'Local branches'),
    `<button id="branch-review" class="item">${icon('diff')}${tr('审阅工作区变更', 'Review workspace changes')}<span class="spacer"></span>${icon('right','small')}</button>
  <p class="note">${blocked ? reason : tr('选择分支以切换当前工作区。', 'Select a branch to switch this workspace.')}</p>
  <div class="branch-list">${p.branches.map((name, i) => `<button class="item" data-ref="${i}" ${blocked || name === p.branch ? 'disabled' : ''}>${icon('branch', 'small')}<span class="ellipsis">${escapeText(name)}</span>${name === p.branch ? icon('check', 'small') : ''}</button>`).join('')}</div><p role="alert" hidden></p>`,
  )
  $('#branch-review').onclick = () => openReview(p)
  const list = $('.branch-list')
  list.onclick = async (e) => {
    const row = e.target.closest('[data-ref]')
    if (!row || blocked || row.disabled || jobs.has(p.path)) return
    const name = p.branches[row.dataset.ref]
    const id = ++sequence
    jobs.set(p.path, { id, path: p.path, message: tr('正在切换分支…', 'Switching branch…') })
    controls()
    taskStatus()
    list.inert = true
    try {
      const result = await invoke('switch_branch', { id, path: p.path, name })
      if (list.isConnected) dialog.close()
      ++p.gitTicket
      Object.assign(p, result)
      if (project === p) renderGit()
    } catch (error) {
      const message = list.nextElementSibling
      if (list.isConnected) {
        message.hidden = false
        message.textContent = String(error)
      } else notify(String(error))
    } finally {
      jobs.delete(p.path)
      list.inert = false
      controls()
      taskStatus()
      if (closing) finishClose()
    }
  }
})

function renameThread(p, t, initial = threadTitle(t)) {
  entry(
    tr('重命名会话', 'Rename chat'),
    initial,
    tr('会话名称', 'Chat name'),
    guard(async (name) => {
      if (t.id) updateThread(t, await exchange(p.path, { op: 'rename', session: t.id, text: name }))
      else {
        t.title = name
        t.title_source = 'manual'
      }
      if (t === active) renderChatTitle()
      renderNav()
    }),
  )
}
const changeArchive = guard(async (p, t, op) => {
  if (jobs.has(p.path)) return
  if (op === 'archive' && (t.draft || t.files?.length || t.images?.length)) {
    notify(tr('此会话还有草稿，请先发送或清空。', 'Send or clear this draft before archiving.'))
    return
  }
  dialog.close()
  mergeCatalog(p, await exchange(p.path, { op, session: t.id }))
  if (op === 'archive' && t === active) newThread(p)
  else if (op === 'restore')
    await openThread(
      p,
      p.threads.find((x) => x.id === t.id),
    )
  else renderNav()
})
function showArchived(p) {
  modal(tr('已归档会话', 'Archived chats'), '<div id="archived-chats"></div>')
  for (const t of p.archived) {
    const row = document.createElement('div')
    row.className = 'flex archived-chat'
    row.innerHTML = `<span class="ellipsis">${escapeText(t.title)}</span><span class="spacer"></span>
      <button class="pref-button">${tr('恢复', 'Restore')}</button><button class="icon" title="${tr('永久删除', 'Delete permanently')}" aria-label="${tr('永久删除', 'Delete permanently')}">${icon('trash')}</button>`
    row.querySelector('button').onclick = () => changeArchive(p, t, 'restore')
    row.lastElementChild.onclick = () => {
      modal(
        tr('永久删除会话？', 'Delete chat permanently?'),
        `<p class="archive-warning">${escapeText(t.title)}</p>
      <p>${tr('会话、附件和报告将被永久删除。项目文件会保留。', 'This deletes the chat, attachments and reports permanently. Project files are kept.')}</p>
      <div class="flex confirm-actions"><button id="keep-archive" class="pref-button">${tr('取消', 'Cancel')}</button><button id="delete-chat" class="primary">${tr('永久删除', 'Delete permanently')}</button></div>`,
      )
      $('#keep-archive').onclick = () => showArchived(p)
      $('#delete-chat').onclick = () => changeArchive(p, t, 'delete')
    }
    $('#archived-chats').append(row)
  }
  $('#archived-chats')
    .querySelectorAll('button')
    .forEach((button) => (button.disabled = jobs.has(p.path)))
}
function navMenu(row) {
  const main = row.firstElementChild
  const [i, j] = (main.dataset.thread || main.dataset.folder).split('-')
  const p = projects[i]
  if (!p.models) return loadProject(p.path)
  // Keep the folder's expansion state separate from the menu's.
  const more = row.querySelector('.nav-more')
  if (more) threadMenu(more, p, p.threads[j])
}
function threadMenu(anchor, p, t) {
  const job = jobs.get(p.path)
  const items = []
  if (job?.running && (!t || t === job.thread || (!job.thread && t === active)))
    items.push([tr('停止任务', 'Stop task'), () => cancel(job), 'activity'])
  if (t && t === active && p === project && job?.running)
    items.push(...chatActions())
  if (t && !job) {
    items.push([tr('重命名会话', 'Rename chat'), () => renameThread(p, t), 'edit'])
    if (t.id) {
      items.push([
        tr('复制对话', 'Copy conversation'),
        guard(async () => {
          const turns = t.turns || (await exchange(p.path, { op: 'read', session: t.id })).turns
          copy(turns.map((turn) => [turn.question, ...turn.text].join('\n\n')).join('\n\n'))
        }),
        'copy',
      ])
      if (p === project && t === active) items.push(...chatActions())
      items.push([tr('刷新会话', 'Refresh chat'), () => openThread(p, t), 'play'])
      if (!pendingThread(t) && t.mode !== 'coordinator')
        items.push([tr('归档会话', 'Archive chat'), () => changeArchive(p, t, 'archive'), 'archive'])
    }
  }
  if (t) {
    if (items.length) popup(anchor, items)
    else if (job) notify(tr('此工作区仍有任务在运行。', 'This workspace is busy.'))
    return
  }
  if (!job)
    items.push(
      [tr('新建会话', 'New chat'), () => newThread(p), 'plus'],
      [tr('刷新工作区', 'Refresh workspace'), () => loadProject(p.path), 'folder'],
    )
  if (p === project && !job) {
    if (supports('workers')) items.push([tr('协作记录与子任务模型', 'Workers and model'), workersPanel, 'team'])
    if (supports('project')) items.push(
      [tr('项目记忆', 'Project memory'), () => projectPanel('memory'), 'note'],
      [tr('专属输入', 'Private inputs'), () => projectPanel('access'), 'shield'],
    )
  }
  if (p.archived?.length) items.push([tr('已归档会话', 'Archived chats'), () => showArchived(p), 'archive'])
  items.push([tr('后台任务', 'Background tasks'), showTasks, 'activity'])
  popup(anchor, items)
}
let pasteSequence = 0
function enableGtkPaste() {
  input.addEventListener('keydown', (e) => {
    if (!e.isTrusted || !e.ctrlKey || e.key.toLowerCase() !== 'v' || e.repeat) return
    const ticket = ++pasteSequence
    const t = active
    setTimeout(
      guard(async () => {
        if (ticket !== pasteSequence || !t || t !== active || document.activeElement !== input) return
        const image = await invoke('clipboard_image')
        if (image && ticket === pasteSequence && t === active) addFiles(t, { images: [image] })
      }),
      75,
    )
  })
}
function bindWorkspace() {
  $('#jump-end').onclick = () => {
    scrollEnd()
    const next = $('#pending textarea, #pending button') || input
    // The pending preview has its own scroll area. Reveal the focused control there.
    next.focus()
  }
  flow.addEventListener('scroll', feedBottom)
  const layout = new ResizeObserver(feedBottom)
  layout.observe(flow)
  layout.observe(timeline)
  $('#jobs').onclick = showTasks
  $('.branch').onclick = () => {
    sidebarDismiss()
    showBranches(project)
  }
  $('#review-changes').onclick = () => {
    sidebarDismiss()
    openReview(project)
  }
  window.addEventListener('focus', () => {
    if (project && !settingsPage) refreshGit(project)
  })
  nav.oncontextmenu = (e) => {
    const row = e.target.closest('.nav-row')
    if (!row) return
    e.preventDefault()
    navMenu(row)
  }
  $('#attach').onclick = attachmentMenu
  input.addEventListener('keydown', (event) => {
    if (event.isComposing || event.altKey || event.shiftKey || !(event.ctrlKey || event.metaKey) ||
        event.key.toLowerCase() !== 'u') return
    event.preventDefault()
    if (!event.repeat) selectAttachments()
  })
  $('#files').onclick = (e) => {
    const b = e.target.closest('button')
    if (!b) return
    if (b.dataset.preview != null) return openImage(active.images[b.dataset.preview])
    if (b.dataset.remove != null) active.files = active.files.filter((_, i) => i !== +b.dataset.remove)
    else active.images = active.images.filter((_, i) => i !== +b.dataset.removeImage)
    renderFiles()
  }
  input.addEventListener(
    'paste',
    guard(async (e) => {
      const files = [...e.clipboardData.files].filter((f) => f.type.startsWith('image/'))
      if (files.length || e.clipboardData.getData('text/plain')) ++pasteSequence
      if (!files.length) return
      e.preventDefault()
      if (files.length > 4) throw new Error(tr('最多 4 张图片。', 'Up to four images.'))
      const t = active
      addFiles(t, { images: await Promise.all(files.map(readPastedImage)) })
    }),
  )
  const listen = window.__TAURI__.event?.listen
  if (!listen) return
  listen('penhin-close', closeWhileBusy)
  listen('penhin-hover', ({ payload }) =>
    $('#composer').classList.toggle('dragging', payload && !!active && !settingsPage && !dialog.open),
  )
  listen(
    'penhin-drop',
    guard(async () => {
      $('#composer').classList.remove('dragging')
      if (!active || settingsPage || dialog.open) return
      const t = active
      addFiles(t, await invoke('consume_drop', { path: project.path }))
      if (active === t) input.focus()
    }),
  )
}
