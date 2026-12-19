import { reactive } from 'vue'
import { api, getToken, setToken } from './api'

export const store = reactive({
  workspaceMode: localStorage.getItem('mutsumi.workspaceMode') === 'ops' ? 'ops' : 'companion',
  token: getToken(),
  status: null,
  lastError: '',
  loading: false,
})

export function setWorkspaceMode(mode) {
  store.workspaceMode = mode === 'ops' ? 'ops' : 'companion'
  localStorage.setItem('mutsumi.workspaceMode', store.workspaceMode)
}

export function saveToken(value) {
  setToken(value)
  store.token = value
}

export async function refreshStatus() {
  try {
    store.status = await api.status()
    store.lastError = ''
  } catch (error) {
    store.lastError = error.message
  }
}

export function formatBytes(bytes) {
  if (!bytes) return '0 B'
  const units = ['B', 'KB', 'MB', 'GB']
  let value = bytes
  let index = 0
  while (value >= 1024 && index < units.length - 1) {
    value /= 1024
    index += 1
  }
  return `${value.toFixed(index === 0 ? 0 : 1)} ${units[index]}`
}

export function formatDuration(seconds) {
  if (seconds === null || seconds === undefined) return '—'
  const total = Math.max(0, Math.floor(seconds))
  const days = Math.floor(total / 86400)
  const hours = Math.floor((total % 86400) / 3600)
  const minutes = Math.floor((total % 3600) / 60)
  if (days) return `${days} 天 ${hours} 小时`
  if (hours) return `${hours} 小时 ${minutes} 分`
  if (minutes) return `${minutes} 分`
  return `${total} 秒`
}

export function formatTime(iso) {
  if (!iso) return '—'
  return String(iso).replace('T', ' ').slice(0, 19)
}

export const MOOD_MIN = -100
export const MOOD_MAX = 100
