const labels = {
  skipped: '模型选择跳过',
  deferred: '模型选择延后',
  decision_failed: '未取得有效判断',
  completed: '已执行',
  execution_skipped: '执行未开始',
  execution_failed: '执行失败',
  execution_partial: '部分完成',
}

export function autonomyStatusLabel(status) {
  return labels[status] || ''
}
