// Shared by the workspace, command palette and companion deep links.
export const deskTabs = [
  ['today', '今日生活', '生活节奏 精力 睡眠校正 活动负荷 长空档 最近的邀请 邀约'],
  ['tasks', '事务与提醒', '待办 关联 闹钟 倒计时 计划 草稿 被打断的问题 放下'],
  ['objects', '物品与环境', '位置 使用 摆放 更正'],
  ['preferences', '自主偏好', '相处节奏 好奇 自主阅读 自主生活 念头 关心频率 自主安排 空闲 私人活动'],
  ['album', '共同相册', '照片 合照 留影 构图 私人相册 回忆日历 珍藏 经历'],
]
export const deskHash = key => 'desk?tab=' + key
