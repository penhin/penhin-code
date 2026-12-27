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
function renderFiles() {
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

function renderGit() {
  const branch = project?.branch
  const count = project?.dirty || 0
  $('.branch').hidden = !branch
  $('#review-changes').hidden = $('header .divider').hidden = !project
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

function renameThread(p, t) {
  entry(
    tr('重命名会话', 'Rename chat'),
    threadTitle(t),
    tr('会话名称', 'Chat name'),
    guard(async (name) => {
      if (t.id) updateThread(t, await exchange(p.path, { op: 'rename', session: t.id, text: name }))
      else t.title = name
      if (t === active) $('h1').textContent = threadTitle(t)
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
function threadMenu(anchor, p, t) {
  const job = jobs.get(p.path)
  const items = []
  if (job?.running) items.push([tr('停止任务', 'Stop task'), () => cancel(job), 'activity'])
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
      items.push([tr('刷新会话', 'Refresh chat'), () => openThread(p, t), 'play'])
      if (!pendingThread(t))
        items.push([tr('归档会话', 'Archive chat'), () => changeArchive(p, t, 'archive'), 'archive'])
    }
  }
  if (!job)
    items.push(
      [tr('新建会话', 'New chat'), () => newThread(p), 'plus'],
      [tr('刷新工作区', 'Refresh workspace'), () => loadProject(p.path), 'folder'],
    )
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
  $('#jump-end').onclick = scrollEnd
  flow.addEventListener('scroll', feedBottom)
  $('#jobs').onclick = showTasks
  $('.branch').onclick = () => showBranches(project)
  $('#review-changes').onclick = () => openReview(project)
  window.addEventListener('focus', () => {
    if (project && !settingsPage) refreshGit(project)
  })
  nav.oncontextmenu = (e) => {
    const button = e.target.closest('[data-thread],[data-folder]')
    if (!button) return
    e.preventDefault()
    const [i, j] = (button.dataset.thread || button.dataset.folder).split('-')
    const p = projects[i]
    if (!p.models) return loadProject(p.path)
    threadMenu(button, p, p.threads[j])
  }
  $('#attach').onclick = guard(async () => {
    const t = active
    addFiles(t, await invoke('select_files', { path: project.path }))
    if (t === active) input.focus()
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
