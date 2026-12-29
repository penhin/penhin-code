// Keep a path once per comparison. A staged edit and a later edit can coexist.
function gitReviewRows(files) {
  const groups = { conflict: [], unstaged: [], staged: [], untracked: [] }
  for (const { path, index, worktree } of files) {
    const xy = index + worktree
    if (xy.includes('U') || ['AA', 'DD'].includes(xy)) {
      groups.conflict.push({ path, group: 'conflict', code: 'U' })
      continue
    }
    if (worktree === '?') groups.untracked.push({ path, group: 'untracked', code: '?' })
    else if (worktree !== ' ') groups.unstaged.push({ path, group: 'unstaged', code: worktree })
    if (index !== '?' && index !== ' ') groups.staged.push({ path, group: 'staged', code: index })
  }
  return Object.values(groups).flat()
}

function reviewLabels() {
  return {
    task: tr('本轮净变化', 'Net changes'),
    staged: tr('已暂存', 'Staged'),
    unstaged: tr('未暂存', 'Unstaged'),
    untracked: tr('未跟踪', 'Untracked'),
    conflict: tr('合并冲突', 'Conflicts'),
    A: tr('新增', 'Added'),
    D: tr('删除', 'Deleted'),
    M: tr('修改', 'Modified'),
    T: tr('类型变更', 'Type changed'),
    U: tr('冲突', 'Conflict'),
    '?': tr('新增', 'New'),
  }
}

function reviewMessage(state, name = '') {
  const messages = {
    loading: tr('正在读取变更…', 'Loading changes…'),
    preview: tr('正在读取差异…', 'Loading diff…'),
    choose: tr('选择文件以查看差异', 'Select a file to view its diff'),
    clean: tr('工作区没有 Git 变更', 'No Git changes in this workspace'),
    hidden: tr('没有可展示的 Git 变更', 'No visible Git changes'),
    empty: tr('本轮没有净变化', 'No net changes this turn'),
    unknown: tr('缺少可核对的任务记录，无法确定本轮净变化。', 'No reliable record of this turn’s changes.'),
    history: tr('记录中缺少可核对的文件版本，无法显示本轮差异。', 'The saved record lacks version evidence for this diff.'),
    unavailable: tr('找不到与记录匹配的文件版本，无法显示差异。', 'Matching file versions are no longer available.'),
    absent: tr(`当前列表中没有 ${name}，可从文件列表选择其他变更。`, `${name} is not in this list. Select another file.`),
    not_git: tr('此工作区无法识别为 Git 仓库。', 'No Git repository found for this workspace.'),
    error: tr('读取失败。请检查工作区是否可访问、Git 是否可用，然后刷新。', 'Could not read changes. Check workspace access and Git, then refresh.'),
    binary: tr('二进制或非 UTF-8 文件，无法显示文本差异。', 'Binary or non-UTF-8 file. No text preview.'),
    large: tr('文件或单行过大，已跳过预览。', 'This file or one of its lines is too large to preview.'),
    unsafe: tr('为保护本地内容，无法预览此文件。', 'This file is protected from preview.'),
    conflict: tr('文件存在合并冲突。请在编辑器中核对冲突内容。', 'Merge conflict. Inspect the file in your editor.'),
    stale: tr('文件状态已变化，请刷新列表。', 'File status changed. Refresh the list.'),
    unchanged: tr('没有可显示的文本差异。文件可能为空，或仅权限、换行符有变化。', 'No text diff. The file may be empty or only its mode or line endings changed.'),
  }
  const retry = ['stale', 'error', 'not_git'].includes(state)
  return `<div class="review-message" role="status">${icon(retry ? 'refresh' : 'diff')}
    <span>${escapeText(Object.hasOwn(messages, state) ? messages[state] : messages.error)}</span>
    ${retry ? `<button class="pref-button" data-retry>${tr('刷新', 'Refresh')}</button>` : ''}</div>`
}

// Only parse the host's unified hunk headers. All file text stays literal.
function reviewPatch(patch) {
  let before, after
  return patch.replace(/\n$/, '').split('\n').map((line) => {
    const header = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/.exec(line)
    if (header) {
      before = Number(header[1])
      after = Number(header[2])
      return `<div class="diff-hunk">${escapeText(line)}</div>`
    }
    if (line.startsWith('\\')) return `<div class="diff-eof">${tr('文件末尾无换行符', 'No newline at end of file')}</div>`
    const sign = line[0]
    const kind = sign === '+' ? 'insert' : sign === '-' ? 'remove' : ''
    return `<div class="diff-row ${kind}"><span>${sign === '+' ? '' : before++}</span><span>${sign === '-' ? '' : after++}</span><b>${escapeText(sign)}</b><code>${escapeText(line.slice(1))}</code></div>`
  }).join('')
}

function openReview(workspace, origin, initialPath) {
  if (!workspace) return
  const task = origin?.turn.task
  const labels = reviewLabels()
  const refresh = tr('刷新', 'Refresh')
  const filter = tr('按路径筛选', 'Filter by path')
  const turnLabel = origin ? tr(`第 ${origin.index + 1} 轮结果`, `Turn ${origin.index + 1}`) : ''
  const git = tr('当前 Git', 'Current Git')
  const title = tr('变更审阅', 'Review changes')
  modal(
    `${title}<span class="review-project ellipsis" title="${escapeText(workspace.path)}">${escapeText(workspace.name)}</span>`,
    `<section id="review">
      <div class="review-toolbar flex">
        ${origin ? `<div class="review-sources flex">
          <button data-source="task">${turnLabel}</button><button data-source="git">${git}</button></div>` : ''}
        <span id="review-context" class="ellipsis"></span>
        <button class="icon" id="review-refresh" title="${refresh}" aria-label="${refresh}">${icon('refresh')}</button>
      </div>
      <div class="review-body">
        <div class="review-rail">
          <label class="review-filter flex">${icon('search','small')}<input type="search" id="review-filter" spellcheck="false" autocomplete="off" placeholder="${filter}" aria-label="${filter}"><kbd>/</kbd></label>
          <div id="review-files" role="group" aria-label="${tr('变更文件', 'Changed files')}"></div>
          <div id="review-limit" hidden></div>
        </div>
        <div id="review-detail"></div>
      </div>
    </section>`,
  )
  const panel = $('#review')
  const field = $('#review-filter')
  const list = $('#review-files')
  const limit = $('#review-limit')
  const detail = $('#review-detail')
  const context = $('#review-context')
  let rows = [], selected, source, ticket = 0, timer, restorePreview
  const current = (id) => id === ticket && panel.isConnected && dialog.open
  const read = (request) => invoke('review', { path: workspace.path, request }).catch(() => ({ state: 'error' }))
  const filename = (item) => item?.path.replaceAll('\\', '/')
  const fileButton = (item) => list.querySelector(`[data-file="${rows.indexOf(item)}"]`)
  const focusFile = () => (list.querySelector('[tabindex="0"]') || field).focus()
  dialog.addEventListener('close', () => {
    clearTimeout(timer)
    if (panel.isConnected && !dialog.open) dialog.replaceChildren()
  }, { once: true })

  function renderList() {
    const query = field.value.trim().toLowerCase().replaceAll('\\', '/')
    let group
    const html = []
    for (const [index, item] of rows.entries()) {
      const path = filename(item)
      if (!path.toLowerCase().includes(query)) continue
      if (item.group !== group) {
        group = item.group
        html.push(`<h3>${labels[group]}</h3>`)
      }
      const cut = path.lastIndexOf('/')
      const change = labels[item.code] || tr('变更', 'Changed')
      html.push(`<button data-file="${index}" aria-current="${item === selected}" tabindex="${item === selected ? 0 : -1}"
        title="${escapeText(path)}" aria-label="${labels[group]} · ${escapeText(path)} · ${change}">
        <span><strong class="ellipsis">${escapeText(path.slice(cut + 1))}</strong>
        ${cut > 0 ? `<small class="ellipsis">${escapeText(path.slice(0, cut))}</small>` : ''}</span>
        <span class="review-code" data-code-type="${escapeText(item.code)}">${change}</span>
      </button>`)
    }
    list.innerHTML = html.join('') || (rows.length ? `<p role="status">${tr('没有匹配的路径', 'No matching paths')}</p>` : '')
    if (!list.querySelector('[tabindex="0"]') && list.querySelector('button')) list.querySelector('button').tabIndex = 0
    list.querySelector('[aria-current=true]')?.scrollIntoView({ block: 'nearest' })
  }

  function filterFiles() {
    renderList()
    if (list.querySelector('[aria-current=true]')) {
      restorePreview?.()
      restorePreview = null
      return
    }

    // Filtering never reads a file. Restore a completed preview only for the
    // same row (including its comparison), and discard pending reads.
    if (selected && !restorePreview) {
      const scroll = detail.querySelector('#review-scroll')
      if (scroll.hasAttribute('aria-busy')) {
        clearTimeout(timer)
        ++ticket
        selected = null
      } else {
        // Reattaching the hunk controls preserves the index, but the browser
        // resets the scroll offsets when the diff leaves the document.
        const nodes = [...detail.childNodes]
        const { scrollLeft, scrollTop } = scroll
        restorePreview = () => {
          detail.replaceChildren(...nodes)
          scroll.scrollTo(scrollLeft, scrollTop)
        }
      }
    }
    detail.innerHTML = list.querySelector('button') ? reviewMessage('choose') :
      `<div class="review-message"><button class="pref-button" data-clear-filter>${tr('清除筛选', 'Clear filter')}</button></div>`
  }

  function renderDiff(result) {
    const scroll = $('#review-scroll')
    scroll.removeAttribute('aria-busy')
    if (result.status && result.status !== selected.code) result = { state: 'stale' }
    if (result.state !== 'ok') {
      scroll.innerHTML = reviewMessage(result.state)
      return
    }
    $('#review-stats').innerHTML = counts(result.added, result.removed)
    scroll.innerHTML = `<div class="diff-lines">${reviewPatch(result.patch)}</div>`
    const hunks = [...scroll.querySelectorAll('.diff-hunk')]
    if (hunks.length < 2) return
    const navigation = $('#review-hunks')
    const up = tr('上一处差异', 'Previous hunk')
    const down = tr('下一处差异', 'Next hunk')
    navigation.innerHTML = `<button class="icon" title="${up}" aria-label="${up}">${icon('down')}</button><span></span>
      <button class="icon" title="${down}" aria-label="${down}">${icon('down')}</button>`
    let index = 0
    const show = () => navigation.querySelector('span').textContent = `${index + 1} / ${hunks.length}`
    navigation.onclick = (event) => {
      const button = event.target.closest('button')
      if (!button) return
      index = (index + (button === navigation.firstElementChild ? -1 : 1) + hunks.length) % hunks.length
      show()
      scroll.querySelector('.current')?.classList.remove('current')
      hunks[index].classList.add('current')
      hunks[index].scrollIntoView({ block: 'start', inline: 'nearest' })
    }
    show()
  }

  function choose(item, defer = false) {
    clearTimeout(timer)
    const id = ++ticket
    const previous = list.querySelector('[tabindex="0"]')
    if (previous) {
      previous.tabIndex = -1
      previous.setAttribute('aria-current', 'false')
    }
    restorePreview = null
    selected = item
    const button = fileButton(item)
    button.tabIndex = 0
    button.setAttribute('aria-current', 'true')
    const scopes = {
      staged: tr('HEAD → 暂存区', 'HEAD → Index'),
      unstaged: tr('暂存区 → 工作区', 'Index → Working tree'),
      untracked: tr('未跟踪 · 当前内容', 'Untracked · Current contents'),
      conflict: tr('合并冲突', 'Merge conflict'),
      task: tr('本轮开始 → 结束', 'Turn start → end'),
    }
    const prior = item.preexisting_change ? tr(' · 开始前已有改动', ' · Previously changed') : ''
    detail.innerHTML = `<div class="review-file-head flex">
      <div><strong>${escapeText(filename(item))}</strong><small>${scopes[item.group]}${prior}</small></div>
      <span id="review-stats"></span><div id="review-hunks" class="flex"></div>
      </div><div id="review-scroll" tabindex="0" role="region" aria-label="${tr('文件差异', 'File diff')}" aria-busy="true">${reviewMessage('preview')}</div>`
    if (item.group === 'conflict') return renderDiff({ state: 'conflict' })
    if (source === 'task' && (!task.id || !origin.session)) return renderDiff({ state: 'history' })
    const request = source === 'task'
      ? { op: 'task', session: origin.session, report: task.id, file: item.path }
      : { op: item.group === 'staged' ? 'staged' : 'unstaged', file: item.path }
    // Holding an arrow key should not spawn a Python process for every repeat.
    timer = setTimeout(async () => {
      const result = await read(request)
      if (current(id)) renderDiff(result)
    }, defer ? 135 : 0)
  }

  async function load(next, path, group) {
    clearTimeout(timer)
    const id = ++ticket
    source = next
    rows = []
    restorePreview = null
    selected = null
    field.value = ''
    field.disabled = true
    list.replaceChildren()
    limit.hidden = true
    panel.querySelectorAll('[data-source]').forEach((button) =>
      button.setAttribute('aria-pressed', button.dataset.source === next))
    let empty
    if (next === 'task') {
      context.textContent = tr('按本轮起止内容比对，可能包含同期其他改动。', 'Compared across this turn, including concurrent changes.')
      const { changes } = turnEvidence(task)
      empty = changes === null ? 'unknown' : 'empty'
      const codes = { modified: 'M', deleted: 'D', created: 'A' }
      if (changes !== null) rows = changes.map((change) => ({ ...change, group: 'task', code: codes[change.operation] }))
    } else {
      context.textContent = git
      detail.innerHTML = reviewMessage('loading')
      const result = await read({ op: 'list' })
      if (!current(id)) return
      if (result.state !== 'ok') {
        detail.innerHTML = reviewMessage(result.state)
        return
      }
      const n = result.files.length
      const count = tr(`${n} 个文件`, n === 1 ? '1 file' : `${n} files`)
      context.textContent = [origin ? '' : git, result.branch, count].filter(Boolean).join('  ·  ')
      const notes = []
      if (result.truncated) notes.push(tr(`仅列出前 ${n} 个文件。`, `Showing the first ${n} files.`))
      if (result.hidden) notes.push(tr(`已隐藏 ${result.hidden} 项受保护或不支持的路径。`, `${result.hidden} protected or unsupported paths hidden.`))
      limit.textContent = notes.join(' ')
      limit.hidden = !notes.length
      empty = result.hidden ? 'hidden' : 'clean'
      rows = gitReviewRows(result.files)
    }
    context.title = context.textContent
    field.disabled = !rows.length
    const match = rows.find((row) => filename(row) === path && row.group === group)
      || rows.find((row) => filename(row) === path)
    selected = path ? match : rows[0]
    renderList()
    if (selected) choose(selected)
    else detail.innerHTML = reviewMessage(rows.length ? 'absent' : empty, path)
    if (id === 1 && document.activeElement === $('#review-refresh')) focusFile()
  }

  function selectFile(button, defer = true) {
    const item = rows[Number(button.dataset.file)]
    if (item !== selected) choose(item, defer)
    button.focus()
  }

  field.oninput = filterFiles
  panel.onclick = (e) => {
    const b = e.target.closest('button')
    if (!b) return
    if (b.hasAttribute('data-clear-filter')) {
      field.value = ''
      field.focus()
      filterFiles()
    }
    if (b.hasAttribute('data-file')) choose(rows[Number(b.dataset.file)])
    if (b.dataset.source && b.dataset.source !== source) load(b.dataset.source, filename(selected))
    if (b.id === 'review-refresh' || b.hasAttribute('data-retry')) {
      if (b.hasAttribute('data-retry')) $('#review-refresh').focus()
      load(source, filename(selected), selected?.group)
    }
  }
  panel.onkeydown = (e) => {
    if (e.isComposing || e.altKey || e.ctrlKey || e.metaKey) return
    if (e.key === '/' && e.target !== field) {
      e.preventDefault()
      field.focus()
      field.select()
    }
    if (e.target === field && e.key === 'Escape') {
      // Search inputs may consume Escape to clear their value. Close the
      // review without also sending Escape to a running task.
      e.preventDefault()
      e.stopPropagation()
      dialog.close()
      return
    }
    if (e.target === field && !e.shiftKey && ['Enter', 'ArrowDown', 'Tab'].includes(e.key)) {
      const button = e.key === 'Tab' ? list.querySelector('[tabindex="0"]') : list.querySelector('button')
      if (!button) return
      e.preventDefault()
      selectFile(button, e.key !== 'Enter')
    } else if (list.contains(e.target)) {
      const buttons = [...list.querySelectorAll('button')]
      const index = buttons.indexOf(e.target)
      const dest = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: buttons.length - 1 }
      if (Object.hasOwn(dest, e.key)) {
        e.preventDefault()
        const button = buttons[dest[e.key]]
        if (button) selectFile(button)
      }
    } else if (e.key === 'ArrowLeft' && e.target.matches('#review-scroll, [data-clear-filter]') && !e.target.scrollLeft) {
      e.preventDefault()
      focusFile()
    }
  }
  load(origin ? 'task' : 'git', initialPath?.replaceAll('\\', '/'))
  if (origin && selected) focusFile()
  else $('#review-refresh').focus()
}
