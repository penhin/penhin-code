// A local command never enters the conversation or the automatic retry path.
async function confirmLocalCommand(text) {
  const p = project, t = active, draft = input.value, ticket = navigation
  if (!p || !liveEnabled(p)) {
    notify(tr('当前宿主不支持本地命令。草稿已保留。', 'Local commands are unavailable. Draft kept.'))
    return
  }
  if (!t?.id) {
    notify(tr('请先打开已保存的会话。', 'Open a saved chat first.'))
    return
  }
  const id = t.id, mode = t.mode || 'solo'
  const sameDraft = () => project === p && active === t && t.id === id && (t.mode || 'solo') === mode &&
    navigation === ticket && input.value === draft && !settingsPage && !t.files?.length && !t.images?.length
  if (!sameDraft() || currentJob() || pendingThread(t) || t.planning) {
    notify(tr('请先完成当前任务并移除附件。草稿已保留。', 'Finish the current task and remove attachments first. Draft kept.'))
    return
  }
  if (draft.trim() !== text || !/^[!$][ \t]+\S/.test(draft) || /[\r\n]/.test(draft)) {
    notify(tr('请输入单行命令。交互式 Shell 仅在终端可用。', 'Enter a single command. Interactive shells require a terminal.'))
    return
  }
  const quote = draft.startsWith('$')
  const local = (fields) => actionRequest(p, { op: 'live', command: { op: 'local', ...fields } })
  let prepared
  try {
    prepared = await local({ session: id, mode, text: draft, language: tr('zh', 'en') })
  } catch (error) {
    if (sameDraft()) notify(String(error))
    return
  }
  if (!sameDraft() || dialog.open || currentJob() || pendingThread(t) || t.planning) return
  if (typeof prepared?.token !== 'string' || !prepared.token || typeof prepared.preview !== 'string' || !prepared.preview) {
    notify(tr('未收到完整的命令预览，未执行。', 'Incomplete preview. Nothing was run.'))
    return
  }
  composerPanel(tr('在本机运行命令', 'Run a local command'), `
    <p class="note">${tr('命令以你的本机权限执行，可更改文件，无沙箱隔离。', 'Runs with your local permissions, without a sandbox. Files may change.')}</p>
    <p id="local-root"></p>
    <textarea id="local-preview" readonly rows="4" dir="ltr" aria-label="${tr('待执行的命令', 'Command to run')}"></textarea>
    <p id="local-status" class="note" role="status">${quote
      ? tr('核对输出后可放入草稿，仍需手动发送。', 'Review the output before adding it to your draft. Sending is separate.')
      : tr('输出仅在这里显示，不会发送给模型。', 'Output appears here only and stays out of model requests.')}</p>
    <div class="flex confirm-actions">
      <button class="pref-button" id="local-cancel">${tr('取消', 'Cancel')}</button>
      <button class="primary" id="local-run">${tr('确认运行', 'Run command')}</button>
    </div>`)
  $('#local-root').textContent = p.path
  const preview = $('#local-preview'), message = $('#local-status')
  const cancel = $('#local-cancel'), runButton = $('#local-run')
  preview.value = prepared.preview
  cancel.onclick = () => closeComposerPanel()
  cancel.focus()
  const current = () => sameDraft() && preview.isConnected
  runButton.onclick = async () => {
    if (!current() || currentJob() || pendingThread(t) || t.planning || runButton.disabled) return
    runButton.disabled = true
    cancel.textContent = tr('关闭', 'Close')
    message.textContent = tr('正在本机运行…', 'Running locally…')
    try {
      const result = await local({ token: prepared.token })
      refreshGit(p)
      if (!current()) return
      if (typeof result?.display !== 'string') throw new Error(tr('未收到执行结果，请核对工作区。', 'No result. Check the workspace.'))
      input.value = t.draft = ''
      sizeInput()
      preview.value = result.display
      preview.rows = 10
      preview.setAttribute('aria-label', tr('本地输出', 'Local output'))
      message.textContent = tr('输出未经信任，未写入对话。', 'Untrusted output. Nothing was added to the chat.')
      if (quote && typeof result.evidence === 'string' && result.evidence) {
        runButton.textContent = tr('放入草稿', 'Add to draft')
        runButton.disabled = false
        runButton.onclick = () => {
          if (project !== p || active !== t || t.id !== id || ticket !== navigation ||
              input.value || currentJob() || !preview.isConnected) return
          input.value = t.draft = result.evidence
          sizeInput()
          closeComposerPanel()
          input.focus()
        }
      } else runButton.remove()
      cancel.focus()
    } catch (error) {
      if (current()) {
        message.textContent = String(error)
        runButton.remove()
        cancel.focus()
      }
    }
  }
}
