// Keep account data in memory. Requests for different projects can finish in any order.
const usageCache = new Map()
let accountRevision = 0
function usageKey(p) {
  return JSON.stringify([p?.path, p?.provider, p?.model])
}
function usageOpen() {
  return !menu.hidden && menu.dataset.anchor === 'usage'
}
function usageWindows(data) {
  if (data?.kind !== 'subscription') return []
  return (data?.windows || []).filter((w) => !w.resets_at || w.resets_at * 1000 > Date.now())
}
function windowLabel(minutes) {
  if (minutes === 10080) return tr('每周限额', 'Weekly limit')
  if (minutes === 1440) return tr('每日限额', 'Daily limit')
  if (minutes % 60 === 0) return tr(`${minutes / 60} 小时限额`, `${minutes / 60}-hour limit`)
  return tr(`${minutes} 分钟限额`, `${minutes}-minute limit`)
}
function balanceText({ currency, amount }) {
  return (currency === 'CNY' ? '¥' : '$') + amount
}
function usageMessage(data) {
  if (!data) return tr('正在查询…', 'Checking…')
  const messages = {
    unauthorized: tr('登录已失效', 'Sign in again'),
    unconfigured: tr('尚未登录', 'Not signed in'),
    unavailable: tr('暂时无法获取用量', 'Usage unavailable'),
  }
  return (
    messages[data.status] ||
    (data.kind === 'subscription'
      ? tr('暂无限额数据', 'No quota data yet')
      : tr('无法直接查询余额', 'Balance unavailable'))
  )
}
function displayUsage(data) {
  const button = $('#usage')
  const windows = usageWindows(data)
  const current = windows.find((w) => w.minutes === 10080) || windows[0]
  const amount = current ? Math.max(0, Math.min(100, current.used)) : 0
  $('.quota-used').setAttribute('stroke-dasharray', amount + ' 100')
  button.classList.toggle('measured', !!current)
  button.title = button.ariaLabel = current
    ? windowLabel(current.minutes) + tr(`，已用 ${amount}%`, `, ${amount}% used`)
    : tr('用量与余额', 'Usage and balance')
  if (settingsPage === 'usage') renderAccountUsage(data)
  if (!usageOpen()) return
  const row = (label, value) =>
    `<div class="usage-row"><span>${escapeText(label)}</span><span>${escapeText(value)}</span></div>`
  const subscription = data?.kind === 'subscription'
  let body = ''
  if (subscription) {
    const source = data.plan
      ? tr(`额度来源：你的 ${data.plan} 套餐`, `Included in your ${data.plan} plan`)
      : tr('订阅额度', 'Subscription usage')
    body += `<div class="usage-source">${escapeText(source)}</div>`
    for (const w of windows) {
      const left = Math.round((100 - w.used) * 100) / 100
      body += row(windowLabel(w.minutes), tr(`剩余 ${left}%`, `${left}% left`))
    }
    if (data.unlimited || data.credits != null) {
      body += row(tr('额度', 'Credits'), data.unlimited ? tr('不限', 'Unlimited') : data.credits)
    }
  } else {
    for (const balance of data?.balances || []) body += row(tr('剩余金额', 'Balance'), balanceText(balance))
  }
  const retry = data?.status === 'unavailable'
  const available = subscription
    ? windows.length || data.credits != null || data.unlimited
    : data?.balances?.length
  if (!available) body += `<div class="usage-row">${usageMessage(data)}</div>`
  if (retry) body += `<button id="retry-usage">${tr('重试', 'Retry')}</button>`
  if (data && (subscription || !available)) {
    const label = tr('管理用量', 'Manage usage')
    body += `<button id="manage-usage">${label}</button>`
  }
  menu.innerHTML = body
  if (retry)
    $('#retry-usage').onclick = () => {
      usageCache.delete(usageKey(project))
      refreshUsage()
    }
  const manage = $('#manage-usage')
  if (manage) manage.onclick = () => settings('usage')
  positionMenu(button)
}

async function refreshUsage(reset = false, force = false) {
  if (reset) {
    accountRevision++
    usageCache.clear()
  }
  const key = usageKey(project)
  const cached = usageCache.get(key)
  const data = cached?.data
  displayUsage(data)
  if (cached?.pending) return
  const elapsed = Date.now() - (cached?.time || 0)
  if (!force && data && elapsed < 60000 && usageWindows(data).length === (data.windows?.length || 0)) return
  const provider = project?.provider || prefConfig?.provider
  // API keys have no usage percentage. Only query a balance when the user opens the panel.
  if (!usageOpen() && settingsPage !== 'usage' && provider !== 'openai-codex') return
  const entry = { pending: true, data }
  usageCache.set(key, entry)
  if (settingsPage === 'usage') renderAccountUsage(data)
  let result
  try {
    result = await invoke('account_usage', { path: project?.path || null, provider: provider || null })
  } catch {
    result = { provider, status: 'unavailable' }
  }
  if (usageCache.get(key) !== entry) return
  if (provider === 'anthropic' && result.status === 'unsupported' && data?.windows?.length && !result.custom)
    result = data
  usageCache.set(key, { data: result, time: Date.now() })
  if (key === usageKey(project)) displayUsage(result)
}

function trackUsage(p) {
  const key = usageKey(p)
  const revision = accountRevision
  const provider = p.provider
  return (usage) => {
    if (!usage && settingsPage === 'usage') refreshHistory()
    if (revision !== accountRevision) return
    const previous = usageCache.get(key)?.data
    if (usage) {
      if (usage.provider !== provider || usage.kind !== 'subscription') return
      const data = {
        ...usage,
        plan: usage.plan ?? previous?.plan,
        credits: usage.credits ?? previous?.credits,
        windows: usage.windows?.length ? usage.windows : usageWindows(previous),
      }
      usageCache.set(key, { data, time: Date.now() })
      if (key === usageKey(project)) displayUsage(data)
    } else if (previous?.kind === 'api' || provider === 'deepseek') {
      usageCache.delete(key)
      if (key === usageKey(project) && (usageOpen() || settingsPage === 'usage')) refreshUsage()
    }
  }
}

$('#usage').onclick = () => {
  const open = usageOpen()
  closeMenu()
  if (open) return
  menu.dataset.anchor = 'usage'
  menu.hidden = false
  $('#usage').setAttribute('aria-expanded', 'true')
  refreshUsage()
}
setInterval(() => {
  if (!document.hidden && project && !settingsPage) refreshUsage()
}, 5 * 60000)
