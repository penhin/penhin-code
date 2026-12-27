// Read only the turn snapshot. A stopped turn can belong to a resumable session.
function turnEvidence(task) {
  const status = task?.status
  const complete = status === 'complete'
  const ended = complete || ['failed', 'cancelled', 'limit'].includes(status)
  return {
    // Interrupted and legacy turns are neither open nor known to have ended.
    open: ['running', 'waiting', 'pending'].includes(status),
    ended,
    complete,
    // Command comparisons can survive a missing file list. Only [] means no net changes.
    changes: ended && Array.isArray(task.changes) ? task.changes : null,
  }
}
