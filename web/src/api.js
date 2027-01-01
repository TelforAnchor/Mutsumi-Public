/**
 * 后端接口封装。
 *
 * 约定：
 *   · 所有写操作失败都抛 Error，由调用方弹提示 —— 不做静默降级。
 *   · 管理令牌存在 localStorage，请求时带上 X-Admin-Token。
 */

const TOKEN_KEY = 'mutsumi.admin.token'

export function getToken() {
  return localStorage.getItem(TOKEN_KEY) || ''
}

export function setToken(value) {
  if (value) localStorage.setItem(TOKEN_KEY, value)
  else localStorage.removeItem(TOKEN_KEY)
}

class ApiError extends Error {
  constructor(message, status) {
    super(message)
    this.name = 'ApiError'
    this.status = status
  }
}

async function request(path, { method = 'GET', body, query, blob = false, signal } = {}) {
  const url = new URL(path, window.location.origin)
  const params = { ...(query || {}) }
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== '') {
      url.searchParams.set(key, value)
    }
  }

  const headers = {}
  const token = getToken()
  if (token) headers['X-Admin-Token'] = token
  if (body !== undefined) headers['Content-Type'] = 'application/json'

  const response = await fetch(url, {
    method,
    headers,
    signal,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (blob && response.ok) return response.blob()

  if (response.status === 204) return null

  const text = await response.text()
  let payload = null
  if (text) {
    try {
      payload = JSON.parse(text)
    } catch {
      payload = { detail: text }
    }
  }

  if (!response.ok) {
    const detail = payload?.detail
    const message =
      typeof detail === 'string'
        ? detail
        : Array.isArray(detail)
          ? detail.map((item) => item.msg || JSON.stringify(item)).join('；')
          : `HTTP ${response.status}`
    throw new ApiError(message, response.status)
  }
  return payload
}

const q = (params) => ({ query: params })

export const api = {
  cognition: {
    read: () => request('/api/memory/cognition'),
    write: body => request('/api/memory/cognition', { method:'POST', body }),
    evidence: key => request('/api/memory/cognition/evidence', q({ key })),
    history: before => request('/api/memory/cognition/history', q({ before })),
    preview: text => request('/api/memory/cognition/preview', { method:'POST', body:{ text } }),
  },
  requirements: {
    read: () => request('/api/system/audit'),
    save: body => request('/api/system/audit', { method: 'PUT', body }),
  },
  desk: {
    calendar: month => request('/api/desk/calendar?month=' + encodeURIComponent(month)),
    mark: body => request('/api/desk/calendar', { method: 'PUT', body }),
    pace: body => request('/api/desk/pace', { method: 'PUT', body }),
    link: body => request('/api/desk/link', { method: 'POST', body }),
    acknowledgeDelivery: id => request(`/api/desk/deliveries/${id}/ack`, { method: 'POST' }),
    dismiss: id => request(`/api/desk/questions/${id}/dismiss`, { method: 'POST' }),
    objects: history => request('/api/desk/objects?history=' + Boolean(history)),
    object: body => request('/api/desk/objects', { method: 'POST', body }),
    get: () => request('/api/desk'),
    update: body => request('/api/desk', { method: 'POST', body }),
    device: body => request('/api/desk/device', { method: 'POST', body }),
  },
  watch: {
    player: body => request('/api/watch/player', { method:'POST', body }),
    status: () => request('/api/watch/status'),
    history: () => request('/api/watch/history-preview'),
    update: (body) => request('/api/watch/config', { method: 'PUT', body }),
    tick: () => request('/api/watch/tick', { method: 'POST' }),
    clear: () => request('/api/watch/clear', { method: 'POST' }),
  },
  desktopPtt: {
    status: () => request('/api/desktop/ptt'),
    update: (body) => request('/api/desktop/ptt', { method: 'PUT', body }),
    stopPlayback: () => request('/api/desktop/ptt/stop-playback', { method: 'POST', body: {} }),
    toggle: () => request('/api/desktop/ptt/toggle', { method: 'POST', body: {} }),
  },
  voiceInput: (pcm) => request('/api/clients/voice-input', { method: 'POST', body: { pcm } }),
  clientInput: (body) => request('/api/clients/input', { method: 'POST', body }),
  sceneJobs: () => request('/api/image-gen/scenes'),
  cancelScene: (event) => request('/api/image-gen/scenes/' + encodeURIComponent(event) + '/cancel', { method: 'POST' }),
  imageGenStatus: () => request('/api/image-gen/status'),
  translateImageIdea: (payload) => request('/api/image-gen/translate', { method: 'POST', body: payload }),
  testImageGen: (payload) => request('/api/image-gen/test', { method: 'POST', body: payload }),
  deleteImageGenRecord: (id) => request(`/api/image-gen/records/${id}`, { method: 'DELETE' }),
  uploadImageGenRef: (name, data) => request(`/api/image-gen/refs/${encodeURIComponent(name)}`, { method: 'POST', body: { data } }),
  imageGenAsset: (path, signal) => request(path, { blob: true, signal }),

  momentsStatus: () => request('/api/moments/status'),
  momentsPosts: (params) => request('/api/moments/posts', q(params)),
  createMomentPost: (body) => request('/api/moments/posts', { method: 'POST', body }),
  toggleMomentLike: (id) => request(`/api/moments/posts/${id}/like`, { method: 'POST' }),
  addMomentComment: (id, body) => request(`/api/moments/posts/${id}/comments`, { method: 'POST', body }),
  deleteMomentPost: (id) => request(`/api/moments/posts/${id}`, { method: 'DELETE' }),
  deleteMomentComment: (id) => request(`/api/moments/comments/${id}`, { method: 'DELETE' }),
  triggerMoment: (body = { kind: 'auto', topic: '' }) => request('/api/moments/trigger', { method: 'POST', body }),
  replanMoment: () => request('/api/moments/replan', { method: 'POST' }),
  momentAsset: (path, signal) => request(path, { blob: true, signal }),

  journal: {
    records: (params) => request('/api/journal/records', q(params)),
    original: async (id, signal) => {
      const token = getToken()
      const response = await fetch('/api/journal/screenshots/' + encodeURIComponent(id) + '/original', {
        headers: token ? { 'X-Admin-Token': token } : {}, signal,
      })
      if (!response.ok) throw new Error('原图读取失败（' + response.status + '）')
      return response.blob()
    },
    validation: () => request('/api/journal/validation'),
    trial: (url, focus) => request('/api/journal/trial', { method: 'POST', body: { url, focus } }),
  },
  opening: {
    status: () => request("/api/config/opening"),
    save: (values) => request("/api/config/opening", { method: "PUT", body: values }),
  },
  desktop: {
    capturePreview: target => request('/api/desktop/capture-preview', { method: 'POST', body: { target }, blob: true }),
    capturePermission: (key, enabled) => request('/api/desktop/capture-permission', { method: 'PUT', body: { values: { [key]: enabled } } }),
    status: () => request('/api/desktop'),
    update: (values) => request('/api/desktop', { method: 'PUT', body: { values } }),
    command: (action, values = {}) => request('/api/desktop/command', { method: 'POST', body: { action, ...values } }),
  },
  shutdown: () => request('/api/system/shutdown', { method: 'POST' }),
  mainArcs: {
    list: () => request('/api/main-arcs'),
    detail: (id) => request(`/api/main-arcs/${id}`),
    scan: () => request('/api/main-arcs/scan', { method: 'POST' }),
    create: (body) => request('/api/main-arcs', { method: 'POST', body }),
    edit: (id, body) => request(`/api/main-arcs/${id}`, { method: 'PUT', body }),
    action: (id, action, body) => request(`/api/main-arcs/${id}/${action}`, { method: 'POST', body }),
    ledger: () => request('/api/main-arcs/ledger'),
    entry: (id, method, body) => request('/api/main-arcs/ledger' + (id ? '/' + id : ''), { method, body }),
    archive: (id, action) => request(`/api/main-arcs/ledger/${id}/${action}`, { method: 'POST' }),
  },
  adaptation: {
    organize: (body) => request('/api/adaptation/organize', { method: 'POST', body }),
    maintain: (action, expected_version) => request(`/api/memory/adaptation/maintenance/${action}`, { method: 'POST', body: { expected_version } }),
    list: () => request('/api/memory/adaptation'),
    freeze: (frozen) => request('/api/memory/adaptation/freeze', { method: 'POST', body: { frozen } }),
    review: (scope = 'recent') => request('/api/memory/adaptation/review', { method: 'POST', query: { scope } }),
    create: (body) => request('/api/memory/adaptation', { method: 'POST', body }),
    edit: (id, body) => request(`/api/memory/adaptation/${id}`, { method: 'PUT', body }),
    undoEdit: (id, expected_revision) => request(`/api/memory/adaptation/${id}/undo-edit`, { method: 'POST', body: { expected_revision } }),
    action: (id, action, expected_revision) => request(`/api/memory/adaptation/${id}/action`, { method: 'POST', body: { action, expected_revision } }),
  },
  resources: {
    status: () => request('/api/config/resources'),
    release: () => request('/api/config/resources/release', { method: 'POST' }),
  },
  inbox: () => request('/api/memory/inbox'),
  // -------------------------------------------------------- 接入控制（白名单）
  access: {
    status: () => request('/api/access/status'),
    contacts: () => request('/api/access/contacts'),
  },

  // -------------------------------------------------------- 配置（图形化）
  config: {
    get: () => request('/api/config'),
    save: (values) => request('/api/config', { method: 'PUT', body: { values } }),
    check: () => request('/api/config/check'),
    reset: (keys = null) => request('/api/config/reset', { method: 'POST', body: { keys } }),
    export: () => request('/api/config/export'),
    test: (payload) => request('/api/config/test', { method: 'POST', body: payload }),
  },

  // -------------------------------------------------------- NapCat 引导
  napcat: {
    status: () => request('/api/napcat/status'),
    guide: () => request('/api/napcat/guide'),
    setPath: (path) => request('/api/napcat/path', { method: 'POST', body: { path } }),
    launch: (payload = {}) => request('/api/napcat/launch', { method: 'POST', body: payload }),
    // 结束现有的 NapCat（连同它拉起来的 QQ）再干净启动一个
    restart: (payload = {}) => request('/api/napcat/restart', { method: 'POST', body: payload }),
    // 二维码是图片，直接给 img.src 用。带上时间戳避免浏览器拿旧图。
    qrcodeUrl: (stamp = 0) => `/api/napcat/qrcode?t=${stamp || Date.now()}`,
    stop: () => request('/api/napcat/stop', { method: 'POST' }),
    openWebui: () => request('/api/napcat/open-webui', { method: 'POST' }),
    openFolder: (path = '') => request('/api/napcat/open-folder', { method: 'POST', body: { path } }),
  },

  // ------------------------------------------------------------ 表情包
  stickers: {
    list: () => request('/api/stickers'),
    rename: (name, tag) =>
      request('/api/stickers/rename', { method: 'POST', body: { name, tag, optional_new_file: '' } }),
    remove: (name) => request('/api/stickers/delete', { method: 'POST', body: { name } }),
    test: (tag, options = {}) => request('/api/stickers/test', { method: 'POST', body: { tag, ...options } }),
    options: (body) => request('/api/stickers/options', { method: 'PUT', body }),
    edit: (body) => request('/api/stickers/entry', { method: 'PUT', body }),
    reload: () => request('/api/proactive/stickers/reload', { method: 'POST' }),
    openFolder: () => request('/api/stickers/open-folder', { method: 'POST' }),
    // 上传是 multipart，不能走 JSON 那条路
    upload: async (formData) => {
      const headers = {}
      const token = getToken()
      if (token) headers['X-Admin-Token'] = token
      const response = await fetch('/api/stickers/upload', { method: 'POST', headers, body: formData })
      const text = await response.text()
      let payload = null
      if (text) {
        try {
          payload = JSON.parse(text)
        } catch {
          payload = { detail: text }
        }
      }
      if (!response.ok) throw new ApiError(payload?.detail || `HTTP ${response.status}`, response.status)
      return payload
    },
  },

  // ---------------------------------------------------------------- 基础
  health: () => request('/health').catch((error) => ({ status: 'down', error: error.message })),
  status: () => request('/api/status'),
  perspective: (limit = 80) => request('/api/perspective/recent', q({ limit })),
  testSend: (payload) => request('/api/test/send', { method: 'POST', body: payload }),
  onebotCall: (action, params) =>
    request('/api/onebot/call', { method: 'POST', body: { action, params } }),

  // ------------------------------------------------------------ 记忆 · 概览
  memoryStatus: () => request('/api/memory/status'),
  categories: () => request('/api/memory/categories'),
  blindRecall: (query, mode) => request('/api/memory/recall/blind', { method: 'POST', body: { query, mode } }),
  recall: (query, mode) => request('/api/memory/recall', { method: 'POST', body: { query, mode } }),
  consolidate: () => request('/api/memory/consolidate', { method: 'POST' }),
  maintenance: () => request('/api/memory/maintenance', { method: 'POST' }),
  gcStatus: (world = '') => request('/api/memory/gc', q({ world })),
  gcConfirm: (world = '') => request('/api/memory/gc/confirm', { method: 'POST' }),

  // ------------------------------------------------------------ 记忆 · 固定
  pinned: {
    list: () => request('/api/memory/pinned'),
    create: (payload) => request('/api/memory/pinned', { method: 'POST', body: payload }),
    update: (id, payload) => request(`/api/memory/pinned/${id}`, { method: 'PATCH', body: payload }),
    remove: (id) => request(`/api/memory/pinned/${id}`, { method: 'DELETE' }),
  },
  workingCard: {
    understanding: (revision, restore, world) => request('/api/memory/working-card/understandings/' + revision + '/' + (restore ? 'restore' : 'dismiss'), { method: 'POST', query: { world } }),
    get: (world) => request('/api/memory/working-card', { query: { world } }),
    compile: (mode, world) => request('/api/memory/working-card/compile', { method: 'POST', body: { mode }, query: { world } }),
    freeze: (frozen, world) => request('/api/memory/working-card/' + (frozen ? 'freeze' : 'unfreeze'), { method: 'POST', query: { world } }),
    rollback: (version, world) => request('/api/memory/working-card/rollback/' + version, { method: 'POST', query: { world } }),
    close: (id, reject, world) => request('/api/memory/concerns/' + id + (reject ? '/reject' : '/resolve'), { method: 'POST', query: { world } }),
  },
  systemSummary: {
    get: () => request('/api/memory/system-summary'),
    refresh: () => request('/api/memory/system-summary/refresh', { method: 'POST' }),
    freeze: (frozen) => request('/api/memory/system-summary', { method: 'PATCH', body: { frozen } }),
    restore: (revision, expected_revision) => request('/api/memory/system-summary/restore', { method: 'POST', body: { revision, expected_revision } }),
  },

  // ------------------------------------------------------------ 记忆 · 事实
  facts: {
    list: (params) => request('/api/memory/facts', q(params)),
    create: (payload) => request('/api/memory/facts', { method: 'POST', body: payload }),
    update: (id, payload) => request(`/api/memory/facts/${id}`, { method: 'PATCH', body: payload }),
    remove: (id) => request(`/api/memory/facts/${id}`, { method: 'DELETE' }),
  },

  // ------------------------------------------------------------ 记忆 · 情景
  episodes: {
    list: (params) => request('/api/memory/episodes', q(params)),
    get: (id) => request(`/api/memory/episodes/${id}`),
    update: (id, payload) => request(`/api/memory/episodes/${id}`, { method: 'PATCH', body: payload }),
    remove: (id) => request(`/api/memory/episodes/${id}`, { method: 'DELETE' }),
  },

  // ------------------------------------------------------------ 记忆 · 画像
  audit: {
    list: () => request('/api/memory/audit-batches'),
    preview: () => request('/api/memory/audit-batches/preview', { method: 'POST' }),
    apply: (id, body) => request(`/api/memory/audit-batches/${id}/apply`, { method: 'POST', body }),
    rollback: (id) => request(`/api/memory/audit-batches/${id}/rollback`, { method: 'POST' }),
    trace: (query) => request('/api/memory/graph/trace', q({ query })),
  },
  claims: {
    list: (params) => request('/api/memory/claims', q(params)),
    get: (id) => request(`/api/memory/claims/${id}`),
    create: (payload) => request('/api/memory/claims', { method: 'POST', body: payload }),
    update: (id, payload) => request(`/api/memory/claims/${id}`, { method: 'PATCH', body: payload }),
    remove: (id) => request(`/api/memory/claims/${id}`, { method: 'DELETE' }),
    confirm: (id) => request(`/api/memory/claims/${id}/confirm`, { method: 'POST' }),
  },
  candidates: {
    list: () => request('/api/memory/candidates'),
    promote: (threshold = 2) =>
      request('/api/memory/candidates/promote', { method: 'POST', query: { threshold } }),
  },

  // -------------------------------------------------------- 记忆 · 对话/状态
  conversations: () => request('/api/memory/conversations'),
  context: (params) => request('/api/memory/context', q(params)),
  messages: (params) => request('/api/memory/messages', q(params)),
  state: {
    previewPortrait: (text) => request('/api/memory/state/portrait/preview', { method: 'POST', body: { text } }),
    reflect: (automatic = false) => request('/api/memory/state/portrait/refresh', { method: 'POST', timeout: 210000, query: { automatic } }),
    get: (params) => request('/api/memory/state', q(params)),
    update: (payload) => request('/api/memory/state', { method: 'PATCH', body: payload }),
  },

  // ------------------------------------------------------------ 记忆 · 人设
  persona: {
    list: () => request('/api/memory/persona'),
    get: (slug) => request(`/api/memory/persona/${slug}`),
    save: (slug, body) => request(`/api/memory/persona/${slug}`, { method: 'PUT', body: { body } }),
    preview: () => request('/api/memory/persona/preview', { method: 'POST', body: {} }),
  },

  // ------------------------------------------------------------ 主动消息
  proactive: {
    care: body => request('/api/proactive/care', { method: 'PUT', body }),
    status: (conversationId = '') =>
      request('/api/proactive/status', { query: conversationId ? { conversationId } : undefined }),
    setContactTime: (nextAt, conversationId) => request('/api/proactive/contact-time', {
      method: 'PUT', body: { nextAt, conversationId },
    }),
    readingStatus: () => request('/api/proactive/reading/status'),
    replanReading: () => request('/api/proactive/reading/replan', { method: 'POST' }),
    triggerReading: (topic = '') => request('/api/proactive/reading/trigger', { method: 'POST', body: { topic } }),
    hourWeights: () => request('/api/proactive/hour-weights'),
    activities: () => request('/api/proactive/activities'),
    log: (limit = 50, conversationId = '') => request('/api/proactive/log', q({ limit, conversationId })),
    evaluate: (conversationId = '') =>
      request('/api/proactive/evaluate', {
        method: 'POST',
        query: conversationId ? { conversationId } : undefined,
      }),
    preview: (conversationId = '') =>
      request('/api/proactive/preview', {
        method: 'POST',
        query: conversationId ? { conversationId } : undefined,
      }),
    interactionPreview: () => request('/api/proactive/interaction-preview', { method: 'POST', timeout: 45000 }),
    send: (payload) => request('/api/proactive/send', { method: 'POST', body: payload }),
    advanceLife: () => request('/api/proactive/advance-life', { method: 'POST' }),
    closeFollowup: (id, conversationId = '') => request(`/api/proactive/followups/${id}/close`, { method: 'POST', query: { conversationId } }),
    stickers: () => request('/api/proactive/stickers'),
    reloadStickers: () => request('/api/proactive/stickers/reload', { method: 'POST' }),
    testSticker: (emotion = 'calm') => request('/api/proactive/stickers/test', { method: 'POST', query: { emotion } }),
  },

  vision: {
    status: () => request('/api/vision/status'),
    describeUrl: (url) => request('/api/vision/describe-url', { method: 'POST', body: { url } }),
    clearCache: () => request('/api/vision/cache/clear', { method: 'POST' }),
    pruneCache: (keepMb = 256) => request('/api/vision/cache/prune', { method: 'POST', query: { keepMb } }),
  },

  system: {
    openConsole: () => request('/api/system/console', { method: 'POST' }),
    backups: () => request('/api/system/backups'),
    createBackup: () => request('/api/system/backups', { method: 'POST' }),
    restore: (name, databaseOnly = false) => request('/api/system/backups/restore', { method: 'POST', body: { name, databaseOnly } }),
    mirror: () => request('/api/system/mirror', { method: 'POST' }),
    jobs: () => request('/api/system/jobs'),
    health: () => request('/api/system/monitor/health'),
    monitor: () => request('/api/system/monitor'),
    runJob: (name) => request(`/api/system/jobs/${name}/run`, { method: 'POST' }),
    usage: () => request('/api/system/usage'),
    models: () => request('/api/system/models'),
    testModels: () => request('/api/system/models/test', { method: 'POST' }),
    migration: () => request('/api/system/migration'),
  },

  // ------------------------------------------------------- 生活线与意愿底线
  life: {
    companion: () => request('/api/life/companion'),
    scene: (body) => request('/api/life/companion/scene', { method: 'POST', body }),
    undoScene: (revision) => request('/api/life/companion/scene/undo', { method: 'POST', body: { revision } }),
    cancelIntention: (id) => request(`/api/life/companion/tasks/${id}/cancel`, { method: 'POST' }),
    overview: () => request('/api/life/overview'),
    interest: (body) => request('/api/life/interests', { method: 'POST', body }),
    reviewPlan: (id, body) => request(`/api/life/plans/${id}/review`, { method: 'POST', body }),
    threads: (includeDone = false) => request('/api/life/threads', { query: { includeDone } }),
    advance: (id) => request(`/api/life/threads/${id}/advance`, { method: 'POST' }),
    removeThread: (id) => request(`/api/life/threads/${id}`, { method: 'DELETE' }),
    restoreThreads: () => request('/api/life/threads/restore', { method: 'POST' }),
    pause: (id, paused) => request(`/api/life/threads/${id}/pause`, { method: 'POST', body: { paused } }),
    addAnchor: (id, payload) => request(`/api/life/threads/${id}/anchors`, { method: 'POST', body: payload }),
    events: (limit = 50) => request('/api/life/events', { query: { limit } }),
    share: (eventIds) => request('/api/life/share', { method: 'POST', body: { eventIds } }),
    weather: () => request('/api/life/weather'),
    voice: () => request('/api/life/voice'),
    setVoice: (enabled) => request('/api/life/voice', { method: 'POST', body: { enabled } }),
    voiceSetup: () => request('/api/life/tts/setup'),
    previewTts: () => request('/api/life/tts/preview', { method: 'POST', blob: true }),
    startTts: () => request('/api/life/tts/start', { method: 'POST' }),
    stopTts: () => request('/api/life/tts/stop', { method: 'POST' }),
    refreshWeather: () => request('/api/life/weather/refresh', { method: 'POST' }),
    boundaries: () => request('/api/life/boundaries'),
    addBoundary: (payload) => request('/api/life/boundaries', { method: 'POST', body: payload }),
    updateBoundary: (id, payload) => request(`/api/life/boundaries/${id}`, { method: 'PATCH', body: payload }),
    removeBoundary: (id) => request(`/api/life/boundaries/${id}`, { method: 'DELETE' }),
    restoreBoundaries: () => request('/api/life/boundaries/restore', { method: 'POST' }),
  },

  // -------------------------------------------------------------- 计划/提醒
  plans: {
    reviewState: () => request('/api/plans/semantic-review'),
    reviewPreview: (history = true) => request('/api/plans/semantic-review', { method: 'POST', body: { history } }),
    reviewApply: (review_id, plan_ids) => request('/api/plans/semantic-review/apply', { method: 'POST', body: { review_id, plan_ids } }),
    duplicates: () => request('/api/plans/duplicates'),
    reconcile: (items) => request('/api/plans/reconcile', { method: 'POST', body: { items } }),
    list: (includeDone = false) => request('/api/plans', q({ includeDone })),
    create: (payload) => request('/api/plans', { method: 'POST', body: payload }),
    update: (id, payload) => request(`/api/plans/${id}`, { method: 'PATCH', body: payload }),
    history: (id) => request(`/api/plans/${id}/history`),
    undo: (id, revision) => request(`/api/plans/${id}/undo`, { method: 'POST', body: { expected_revision: revision } }),
    remove: (id) => request(`/api/plans/${id}`, { method: 'DELETE' }),
    addReminder: (payload) => request('/api/plans/reminders', { method: 'POST', body: payload }),
    removeReminder: (id) => request(`/api/plans/reminders/${id}`, { method: 'DELETE' }),
  },

  // ----------------------------------------------------------- 日程模板
  lifeTemplates: {
    school: year => request(year ? `/api/life/school?year=${year}` : '/api/life/school'),
    saveSchool: body => request('/api/life/school', { method: 'PUT', body }),
    journey: (body, preview = false) => request(`/api/life/journey?preview=${preview}`, { method: 'POST', body }),
    options: () => request('/api/life/template-editor-options'),
    versions: (id) => request(`/api/life/templates/${id}/versions`),
    restore: (id, version) => request(`/api/life/templates/${id}/restore-draft`, { method: 'POST', body: { version } }),
    list: () => request('/api/life/templates'),
    get: (id) => request(`/api/life/templates/${id}`),
    create: (payload) => request('/api/life/templates', { method: 'POST', body: { payload } }),
    draft: (id, payload) =>
      request(`/api/life/templates/${id}/draft`, { method: 'PUT', body: { payload } }),
    publish: (id) => request(`/api/life/templates/${id}/publish`, { method: 'POST' }),
    enabled: (id, enabled) =>
      request(`/api/life/templates/${id}/enabled`, { method: 'POST', body: { enabled } }),
    remove: (id) => request(`/api/life/templates/${id}`, { method: 'DELETE' }),
    dayPlan: (date) => request('/api/life/day-plan', q({ date })),
    editShared: (id, body) => request('/api/life/day-plan/shared/' + encodeURIComponent(id), { method: 'POST', body }),
    cancelAppointment: group => request('/api/life/day-plan/appointment/' + encodeURIComponent(group) + '/cancel', { method: 'POST' }),
    editToday: (phases, revision) => request('/api/life/day-plan', { method: 'PUT', body: { phases, revision } }),
    regenerate: (date) =>
      request('/api/life/day-plan/regenerate', { method: 'POST', query: { date } }),
  },

  // ----------------------------------------------------------- 记忆包图谱
  nouns: {
    list: (params) => request('/api/memory/nouns', q(params)),
    create: (payload) => request('/api/memory/nouns', { method: 'POST', body: payload }),
    update: (id, payload) => request(`/api/memory/nouns/${id}`, { method: 'PATCH', body: payload }),
    remove: (id) => request(`/api/memory/nouns/${id}`, { method: 'DELETE' }),
  },

  packets: {
    reviews: (params) => request('/api/memory/packets/reviews/recent', q(params)),
    organize: (body) => request('/api/memory/packets/reviews/organize', { method: 'POST', body }),
    restore: (body) => request('/api/memory/packets/reviews/restore', { method: 'POST', body }),
    unlinkReview: (id) => request(`/api/memory/packets/${id}/review/unlink`, { method: 'POST' }),
    confirmReview: (id, data) => request(`/api/memory/packets/${id}/review/confirm`, { method: 'POST', body: data }),
    undoReview: (id) => request(`/api/memory/packets/${id}/review/undo`, { method: 'POST' }),
    index: (params) => request('/api/memory/packets/index', q(params)),
    list: (params) => request('/api/memory/packets', q(params)),
    get: (id, params = {}) => request(`/api/memory/packets/${id}`, q(params)),
    archive: (id, params = {}) => request(`/api/memory/packets/${id}/archive`, q(params)),
    pin: (id, pinned, params = {}) => request(`/api/memory/packets/${id}/pin`, { method: 'POST', body: { pinned }, query: params }),
    update: (id, payload, params = {}) => request(`/api/memory/packets/${id}`, { method: 'PATCH', body: payload, query: params }),
    benchmark: (limit = 30) => request('/api/memory/benchmark', q({ limit })),
  },
}

export { ApiError }
