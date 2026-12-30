let signedUpdates = false
let availableRelease = null
let updatePhase = 'idle'
let downloadPercent = null

function autoCheckEnabled() {
  const saved = localStorage.getItem('autoCheck')
  return signedUpdates ? saved !== 'off' : saved === 'on'
}

async function initUpdates(signed) {
  signedUpdates = !!signed
  $('#update-now').onclick = installUpdate
  if (signedUpdates) {
    // Restore a verified package even if the network is unavailable this time.
    await checkVersion('cached')
  }
  function scheduled() {
    if (!autoCheckEnabled()) return
    if (!signedUpdates && (prefsOperation || jobs.size || settingsPage)) return
    checkVersion()
  }
  if (!availableRelease) setTimeout(scheduled, 5000)
  setInterval(scheduled, (signedUpdates ? 4 : 12) * 3600000)
}

function checkingUpdate() {
  return ['cached', 'checking', 'downloading', 'verifying', 'installing'].includes(updatePhase)
}

async function checkVersion(action = 'prepare') {
  if (checkingUpdate()) return
  updatePhase = action === 'cached' ? 'cached' : 'checking'
  renderUpdate()
  try {
    if (signedUpdates) {
      const events = new Channel()
      events.onmessage = ({ percent, verifying }) => {
        if (updatePhase !== 'checking' && updatePhase !== 'downloading') return
        updatePhase = verifying ? 'verifying' : 'downloading'
        downloadPercent = percent
        renderUpdate()
      }
      availableRelease = await invoke('desktop_update', { action, events })
    } else {
      const { latest } = await preferencesRequest({ op: 'release' })
      availableRelease = latest.localeCompare(desktopVersion, 'en', { numeric: true }) > 0 ? latest : null
    }
    updatePhase = action === 'cached' ? 'idle' : 'checked'
  } catch {
    // A failed refresh does not invalidate an already verified offline installer.
    updatePhase = 'failed'
  }
  renderUpdate()
}

function updateMessage() {
  switch (updatePhase) {
    case 'checking':
      return tr('正在检查更新…', 'Checking for updates…')
    case 'downloading':
      return (
        tr('正在下载更新', 'Downloading update') + (downloadPercent == null ? '…' : ` ${downloadPercent}%`)
      )
    case 'verifying':
      return tr('正在验证签名…', 'Verifying signature…')
    case 'failed':
      if (!availableRelease)
        return tr('未能获取更新，请稍后重试。', 'Unable to get updates. Try again later.')
      break
    case 'checked':
      if (!availableRelease) return tr('当前已是最新发布版本。', 'You have the latest release.')
  }
  if (!availableRelease) return ''
  return signedUpdates
    ? tr(`版本 ${availableRelease} 已就绪`, `Version ${availableRelease} is ready`)
    : tr('最新发布版本为 ', 'Latest release is ') + availableRelease
}

function renderUpdate() {
  const ready = signedUpdates && !!availableRelease
  const restart = $('#update-now')
  restart.hidden = !ready
  restart.disabled = checkingUpdate()
  restart.ariaLabel = tr('更新并重启', 'Update and restart')
  restart.title = ready ? `${restart.ariaLabel} · ${availableRelease}` : ''
  $('#settings').classList.toggle('has-update', !signedUpdates && !!availableRelease)
  const status = $('#release-status')
  if (!status) return
  $('#check-release').disabled = checkingUpdate()
  status.textContent = updateMessage()
  status.hidden = !status.textContent
  if (ready && !checkingUpdate()) {
    const install = document.createElement('button')
    install.className = 'icon'
    install.ariaLabel = restart.ariaLabel
    install.title = restart.title
    install.innerHTML = icon('update')
    install.onclick = installUpdate
    status.append(install)
  }
}

function bindUpdates() {
  renderUpdate()
  bindPreference(
    'auto-check',
    (el) => {
      localStorage.setItem('autoCheck', el.checked ? 'on' : 'off')
      if (el.checked) return checkVersion()
    },
    'change',
  )
  bindPreference('check-release', () => checkVersion())
}

async function installUpdate() {
  if (!signedUpdates || !availableRelease || checkingUpdate() || dialog.open) return
  const report = settingsPage ? prefError : notify
  if (jobs.size || queries.size || prefsOperation) {
    return report(tr('请等待任务结束后再更新。', 'Wait for current tasks to finish before updating.'))
  }
  if (
    $('#pending textarea')?.value ||
    projects.some((p) =>
      p.threads.some((t) => t.draft || t.updates?.length || t.files?.length || t.images?.length || (t !== active && t.answer)),
    )
  ) {
    return report(tr('请先处理未发送的草稿和附件。', 'Finish unsent drafts and attachments first.'))
  }
  updatePhase = 'installing'
  renderUpdate()
  const hold = (e) => e.preventDefault()
  dialog.addEventListener('cancel', hold)
  dialog.textContent = tr('正在安装更新并重启…', 'Installing update and restarting…')
  dialog.showModal()
  try {
    await invoke('desktop_update', { action: 'install', version: availableRelease, events: new Channel() })
  } catch (error) {
    if (error === 'cancelled') return
    availableRelease = null
    report(
      tr('安装失败，请在「设置 → 关于」重新检查更新。', 'Install failed. Check again in Settings → About.'),
    )
  } finally {
    dialog.removeEventListener('cancel', hold)
    dialog.close()
    updatePhase = 'idle'
    renderUpdate()
  }
}
