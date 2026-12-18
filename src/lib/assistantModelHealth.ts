import type { ChatModelHealth } from '@/api/assistant'

export function modelOption(health?: ChatModelHealth) {
  if (!health) {
    return { label: '待更新', description: '等待获取模型状态', disabled: true }
  }
  if (health.status === 'checking') {
    return { label: '检测中', description: '首次检测中，可尝试使用', disabled: false }
  }
  if (health.status === 'unconfigured') {
    return { label: '不可用', description: '当前链路缺少模型配置', disabled: true }
  }
  if (health.status === 'busy' || health.status === 'unavailable') {
    const busy = health.status === 'busy'
    return {
      label: busy ? '繁忙' : '不可用',
      description: health.refreshing ? '正在重新检测，恢复后可选' : busy ? '请稍后重试' : '最近一次检测失败',
      disabled: true,
    }
  }
  if (health.stale || health.refreshing || health.latencyMs === null) {
    return { label: '检测中', description: '上次检测健康，正在刷新', disabled: false }
  }
  return {
    label: health.latencyMs <= 1500 ? '极速' : health.latencyMs <= 4000 ? '标准' : '较慢',
    description: `健康 · 最近响应 ${health.latencyMs} ms`,
    disabled: false,
  }
}
