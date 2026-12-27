function tr(zh, en) {
  return localStorage.getItem('language') === 'en' ? en : zh
}

function useModifiedEnter() {
  return localStorage.getItem('sendKey') === 'mod'
}

function applyChatLanguage() {
  document.documentElement.lang = tr('zh-CN', 'en')
  renderUpdate()
  $('#new .spacer').previousSibling.textContent = tr('新建会话', 'New chat')
  $('.navTitle').firstChild.textContent = tr('工作区', 'Workspaces')
  $('.branch').title = tr('当前分支', 'Current branch')
  $('#review-changes span').textContent = tr('审阅', 'Review')
  $('#mode').title = tr('单会话', 'Solo session')
  const labels = {
    'hide-nav': tr('收起侧栏', 'Hide sidebar'),
    'show-nav': tr('显示侧栏', 'Show sidebar'),
    veil: tr('关闭侧栏', 'Close sidebar'),
    search: tr('搜索会话 (Ctrl K)', 'Search chats (Ctrl K)'),
    'add-project': tr('添加工作区', 'Add workspace'),
    projects: tr('工作区和会话', 'Workspaces and chats'),
    settings: tr('设置', 'Settings'),
    more: tr('会话选项', 'Chat options'),
    'review-changes': tr('变更审阅 (Ctrl+Shift+G)', 'Review changes (Ctrl+Shift+G)'),
    flow: tr('对话', 'Conversation'),
    input: tr('输入消息', 'Message'),
    attach: tr('引用工作区文件', 'Reference workspace files'),
  }
  for (const [id, label] of Object.entries(labels)) {
    const element = document.getElementById(id)
    element.setAttribute('aria-label', label)
    if (element.tagName === 'BUTTON') element.title = label
  }
  const mode = $('#permission').dataset.mode
  if (mode) renderPermission(mode)
  if (project) renderModel()
  if (active) renderFiles()
  if (currentJob()?.running) {
    // Keep the live stream attached until its final snapshot arrives.
    renderNav()
    controls()
    return
  }
  const answer = $('#pending textarea')?.value
  const expanded = $('#request-preview')?.hidden === false
  renderThread()
  if (answer) $('#pending textarea').value = answer
  if (expanded) $('#pending [aria-controls="request-preview"]').click()
}
