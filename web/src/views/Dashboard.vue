<script setup>
import { computed, h, onMounted, onUnmounted, ref } from 'vue'
import { NTag } from 'naive-ui'
import NavIcon from '../components/NavIcon.vue'
import portrait from '../assets/companion-app.png'
import { api } from '../api'
import { formatBytes, formatDuration, formatTime, refreshStatus, setWorkspaceMode, store } from '../store'
import { useAsync } from '../useAsync'
import { deskHash } from '../deskTabs'

const dailyLinks = [
  [deskHash('today'), 'life', '今日生活', '睡眠、精力与邀请'],
  [deskHash('tasks'), 'plans', '事务与提醒', '待办、闹钟与待续问题'],
  [deskHash('album'), 'moments', '共同相册', '回忆日历与珍藏'],
  ['life?section=interests', 'life', '个人兴趣', '动机、阅读与尝试'],
  [deskHash('objects'), 'desk', '物品与环境', '上次位置与更正'],
  ['packets', 'packets', '记忆核验', '查看依据与撤销'],
]

const { loading, run } = useAsync()
const shuttingDown = ref(false)
const memory = ref(null)

const db = computed(() => memory.value?.db ?? {})
const health = computed(() => memory.value?.health ?? {})
const jobs = computed(() => memory.value?.jobs ?? [])
const roleState = ref({})
const state = computed(() => roleState.value)
let stateTimer = null
let stateLoading = false
async function refreshRoleState() {
  if (stateLoading) return
  stateLoading = true
  try {
    const result = await api.state.get({ light: true })
    roleState.value = result.state ?? {}
  } catch { /* 全局连接提示负责展示，保留最后一次快照。 */ }
  finally { stateLoading = false }
}
const status = computed(() => store.status ?? {})
const usage = computed(() => status.value.usage ?? {})
const sender = computed(() => status.value.sender ?? {})
const pipeline = computed(() => status.value.pipeline ?? {})
const onebot = computed(() => status.value.onebot ?? {})
const access = computed(() => status.value.access ?? {})
const voice = ref(null)
const resources = computed(() => status.value.resources ?? {})
const effective = computed(() => resources.value.effective)
const binding = ref(0)
const pinned = computed(() => status.value.localCapture?.target?.startsWith('window:'))
let bindTimer
function cancelBinding() {
  clearInterval(bindTimer)
  binding.value = 0
}
function bindWindow() {
  if (binding.value) return
  const initial = status.value.localCapture.target
  const deadline = Date.now() + 5000
  binding.value = 5
  bindTimer = setInterval(() => {
    binding.value = Math.ceil((deadline - Date.now()) / 1000)
    if (binding.value > 0) return
    cancelBinding()
    if (Date.now() - deadline > 2000 || status.value.localCapture?.target !== initial || document.hasFocus()) {
      void run(() => { throw new Error('未及时切换到目标窗口，绑定已取消') })
      return
    }
    void setCapture('target', 'pin', true)
  }, 250)
}
const displays = computed(() => [
  ...(pinned.value ? [{ label: '仅看绑定窗口的可见区域', value: status.value.localCapture.target }] : []),
  { label: '始终看主屏', value: 'primary' },
  { label: '跟随前台窗口所在屏幕', value: 'foreground' },
  ...(status.value.localCapture?.displays || []),
])
const backupTime = stamp => stamp ? new Date(stamp * 1000).toLocaleString('zh-CN', { hour12: false }) : '未发现'
const gameObservationResult = computed(() => {
  const result = resources.value.gameObservation?.result ?? ''
  const delivery = {
    confirmed: '已发出游戏发言', partial: '部分发出', failed: '发言投递失败',
    unknown: '发言投递待确认', cancelled: '发言已取消', empty: '无可发出的游戏台词',
  }
  return delivery[result.replace('游戏观察发言：', '')] ?? result
})
const settings = ref(null)
const templatesEnabled = computed(() => Boolean(settings.value?.life_schedule_templates_enabled))
const screenAllowed = computed(() => Boolean(settings.value?.screen_watch_enabled && settings.value?.screen_capture_enabled))
const screenStatus = computed(() => {
  if (!settings.value || !status.value.vision) return '正在读取'
  if (!screenAllowed.value) return '已关闭'
  if (status.value.localCapture?.warning) return '选屏暂不可用'
  if (status.value.localCapture?.screen === false) return '本机未授权'
  if (resources.value.capture && !resources.value.capture.screen) return '等待已授权电脑'
  if (!status.value.vision.enabled || !status.value.vision.available) return '视觉模型不可用'
  return resources.value.gameMode ? `每 ${resources.value.gameIntervalMinutes} 分钟查看` : '仅受邀时查看'
})
const sleepWindow = computed(() => {
  const { sleep_start: start, sleep_end: end } = settings.value ?? {}
  return start && end ? `${start.slice(0, 5)}–${end.slice(0, 5)}` : ''
})
const desktop = ref(null)
const desktopBusy = ref(false)

const factTags = computed(() => {
  const byCategory = health.value.profile?.byCategory ?? {}
  return Object.entries(byCategory).map(([key, value]) => ({ key, value }))
})

async function load() {
  await run(async () => {
    memory.value = await api.memoryStatus()
    await refreshRoleState()
    await refreshStatus()
    desktop.value = await api.desktop.status()
    voice.value = await api.life.voice()
    const cfg = await api.config.get()
    const overviewFields = new Set(['media_invited_enabled', 'media_listen_enabled', 'life_schedule_templates_enabled', 'screen_watch_enabled', 'screen_capture_enabled', 'sleep_start', 'sleep_end'])
    settings.value = Object.fromEntries((cfg.sections || []).flatMap(section => section.fields || [])
      .filter(field => overviewFields.has(field.key)).map(field => [field.key, field.value]))
  })
}

const checkingMirror = ref(false)
async function localContinuity(action) {
  if (checkingMirror.value) return
  if (action !== 'check' && !window.confirm('仅停止本机首条消息的重试并移除暂存附件。云端可能已经接收，无法撤回。确定继续？')) return
  checkingMirror.value = true
  try {
    await run(async () => {
      const response = await fetch('/api/desktop/continuity/' + action, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}'
      })
      const result = await response.json()
      await refreshStatus()
      if (!response.ok) throw Error(result.detail || '本机操作未完成')
    })
  } finally {
    checkingMirror.value = false
  }
}

const qqBusy = ref(false)
async function toggleQQ(enabled) {
  qqBusy.value = true
  try {
    await run(async () => {
      await api.config.save({ qq_channel_enabled: enabled })
      await refreshStatus()
    }, { success: enabled ? 'QQ 收发已开启' : 'QQ 收发与补发已暂停' })
  } finally {
    qqBusy.value = false
  }
}

async function toggleDesktop(enabled) {
  desktopBusy.value = true
  try {
    const next = await run(() => api.desktop.command(enabled ? 'start' : 'stop'), {
      success: enabled ? '桌宠正在启动' : '桌宠已关闭',
    })
    if (next) desktop.value = next
  } finally {
    desktopBusy.value = false
  }
}

async function startTts() {
  await run(() => api.life.startTts(), { success: '语音服务已启动' })
  await load()
}

async function stopTts() {
  await run(() => api.life.stopTts(), { success: '语音服务已停止' })
  await load()
}

async function toggleVoiceReply() {
  await run(() => api.life.setVoice(!voice.value?.voiceMode), { success: '已切换语音回复' })
  await load()
}

function openLifeTemplates() {
  window.location.hash = 'life_templates'
}

async function toggleTemplates() {
  await run(() => api.config.save({
    life_schedule_templates_enabled: !templatesEnabled.value,
  }), { success: '每日生活导演开关已保存' })
  await load()
}

async function setCapture(key, enabled, local = false) {
  await run(() => local ? api.desktop.capturePermission(key, enabled) : api.config.save(
    key === 'screen_watch_enabled' && enabled ? { screen_watch_enabled: true, screen_capture_enabled: true } : { [key]: enabled }
  ), { success: '采录设置已保存' })
  await load()
}

async function setGameSpeech(value) {
  await run(() => api.config.save({ game_voice_input: value }), { success: '游戏语音设置已保存' })
  await refreshStatus()
}

async function gameFrequency(value) {
  await run(() => api.config.save({ game_screen_frequency: value }), { success: '游戏观察频率已更新' })
  await refreshStatus()
}

async function toggleGameMode() {
  await run(() => api.config.save({ resource_game_mode: !resources.value.gameMode }), {
    success: '游戏模式设置已保存',
  })
  await load()
}

async function releaseModels() {
  await run(() => api.resources.release(), { success: '已释放空闲自管模型' })
  await load()
}

const daily = computed(() => store.workspaceMode === 'companion')
const online = computed(() => store.status && !store.lastError)
const presence = computed(() => !online.value ? (store.lastError ? '连接中断' : '正在读取')
  : status.value.sleeping ? '休息中' : status.value.watch?.enabled ? '陪伴模式中' : '清醒在线')
const voiceLive = computed(() => voice.value?.serverRunning || voice.value?.portOpen)
const captureSummary = computed(() => {
  const capture = status.value.localCapture ?? resources.value.capture
  if (!capture) return '电脑接口未接入'
  if (resources.value.capture?.online === false || capture.online === false) return '电脑接口离线'
  const grants = [capture.screen && '屏幕', capture.audio && '声音'].filter(Boolean)
  return '接口在线 · ' + (grants.length === 2 ? '音画已授权' : grants.length ? grants[0] + '已授权' : '待授权')
})
const meta = computed(() => [
  ['location', '所在位置', state.value.location], ['stickers', '心情', state.value.moodLabel],
  ['heart', '关系阶段', state.value.relationship_stage], ['moon', '睡眠时段', sleepWindow.value],
].filter(item => item[2]))
const notes = computed(() => [
  ['心情', state.value.moodLabel], ['正在做', state.value.activity], ['位置', state.value.location],
  ['态度', state.value.attitude], ['关键词', Array.isArray(state.value.keywords) ? state.value.keywords.join('、') : state.value.keywords],
  ['近况', state.value.recent_note],
])
const shortcuts = [
  ['watch', '沉浸陪伴（一起看 / 玩）'], ['moments', '空间动态'], ['main-arcs', '主线与世界底账'],
  ['proactive', '主动消息与阅读'], ['image-gen', '生图工坊'],
]
function renderFailures(row) {
  return row.failures > 0 ? h(NTag, { type: 'error', size: 'small' }, () => String(row.failures)) : 0
}

const CATEGORY_LABEL = {
  stable: '稳定',
  habit: '习惯',
  recent: '最近',
  relationship: '关系',
  boundary: '边界',
}

onMounted(load)
onMounted(() => { stateTimer = setInterval(() => { if (!document.hidden) refreshRoleState() }, 5000) })
onUnmounted(() => {
  clearInterval(stateTimer)
  cancelBinding()
})
async function shutdownBot() {
  if (shuttingDown.value) return
  shuttingDown.value = true
  const result = await run(() => api.shutdown(), { success: '机器人正在保存并退出，可以关闭此页面。' })
  if (!result?.ok) shuttingDown.value = false
}

async function openConsole() {
  await run(() => api.system.openConsole(), { success: 'PowerShell 日志窗口已打开，关闭窗口不会停止机器人' })
}

</script>

<template>
  <div class="page dashboard">
    <div class="page-head">
      <h2>{{ daily ? '今日总览' : '运行与运维总览' }}</h2>
      <div class="head-actions">
        <a v-if="daily" class="soft-link" href="/companion" target="_blank" rel="noopener">打开伴侣聊天 <NavIcon name="external" :size="16" /></a>
        <template v-else>
          <n-button size="small" @click="openConsole"><NavIcon name="logs" :size="16" />打开 PowerShell 日志</n-button>
          <n-button size="small" type="error" secondary :disabled="shuttingDown" @click="shutdownBot">{{ shuttingDown ? '正在关闭…' : '关闭程序' }}</n-button>
        </template>
        <n-button size="small" :loading="loading" @click="load"><NavIcon name="refresh" :size="16" />刷新</n-button>
      </div>
    </div>
    <n-alert v-if="store.lastError" type="error" style="margin-bottom: 16px">{{ store.lastError }}</n-alert>
    <n-alert v-if="!daily && status.qqEnabled !== false && access.total === 0" type="warning" style="margin-bottom: 16px" title="尚未绑定本人 QQ">
      前往<a href="#setup">开始使用</a>绑定私人伴侣使用的 QQ 账号。
    </n-alert>

    <template v-if="daily">
      <section class="overview-lead">
        <div class="snapshot">
          <div class="snapshot-copy">
            <div class="snapshot-top">
              <span class="snapshot-label" :class="{ resting: status.sleeping || !online }"><i />{{ presence }}</span>
              <time>{{ status.now?.match(/\d\d:\d\d/)?.[0] }}</time>
            </div>
            <h3>{{ state.activity || (status.sleeping ? '休息中' : '若叶睦') }}</h3>
            <div class="snapshot-meta">
              <span v-for="[icon, label, value] in meta" :key="icon" :title="label"><NavIcon :name="icon" :size="16" />{{ value }}</span>
            </div>
            <p v-if="state.recent_note || state.attitude" class="clamp-2">{{ state.recent_note || state.attitude }}</p>
          </div>
          <div class="portrait-frame">
            <svg viewBox="0 0 260 240" fill="none" aria-hidden="true">
              <g stroke="currentColor" stroke-width="1.2">
                <circle cx="130" cy="120" r="95" opacity=".5" />
                <circle cx="130" cy="120" r="111" opacity=".25" stroke-dasharray="2 5" />
                <path d="M100 225Q19 204 20 115M19 141Q-2 124 8 104Q23 117 19 141M26 164Q20 140 39 128Q41 151 26 164M43 192Q14 184 9 165Q34 171 43 192M63 208Q43 187 54 168Q70 186 63 208M84 220Q53 232 36 216Q55 207 84 220" fill="currentColor" fill-opacity=".16" />
                <path d="M180 219Q246 182 240 110M232 168Q229 143 213 135Q210 155 232 168M212 193Q237 187 249 166Q225 166 212 193M191 213Q208 193 196 177Q180 189 191 213" fill="currentColor" fill-opacity=".2" />
              </g>
              <path fill="var(--amber)" d="M53 21q1 11 10 12-9 1-10 12-1-11-10-12 9-1 10-12M217 38q2 16 14 17-12 1-14 17-2-16-14-17 12-1 14-17M233 26l2 6 5 2-5 2-2 6-2-6-5-2 5-2z" />
            </svg>
            <img :src="portrait" alt="若叶睦" />
          </div>
          <div class="snapshot-actions">
            <a href="/companion" target="_blank" rel="noopener">打开伴侣聊天<NavIcon name="external" :size="16" /></a>
            <a href="#watch">进入陪伴模式</a>
            <a href="#state">查看详细状态<NavIcon name="arrow-right" :size="16" /></a>
          </div>
        </div>
        <div class="quick-panel">
          <h3><NavIcon name="sparkles" />常用入口</h3>
          <a v-for="[key, label] in shortcuts" :key="key" :href="'#' + key">
            <NavIcon :name="key" />{{ label }}
            <small v-if="key === 'watch' && status.watch?.enabled">运行中</small>
            <NavIcon name="arrow-right" :size="16" />
          </a>
        </div>
      </section>

      <nav class="daily-links" aria-label="生活与记忆">
        <a v-for="[href, icon, label, hint] in dailyLinks" :key="href" :href="'#' + href">
          <NavIcon :name="icon" :size="20" />
          <span>{{ label }}<small>{{ hint }}</small></span>
        </a>
      </nav>
      <section class="pulse-grid" aria-label="此刻概况">
        <a href="#conversation">
          <h3><NavIcon name="conversation" />今日陪伴与互动</h3>
          <strong>{{ access.todayReplies ?? '—' }} <small>次回复</small></strong>
          <span>已发 {{ sender.sent ?? '—' }} 条 · 对话 {{ pipeline.turns ?? '—' }} 轮</span>
        </a>
        <a href="#watch">
          <h3><NavIcon name="watch" />陪伴模式与本机感知</h3>
          <strong>{{ status.watch?.enabled ? (status.watch.activity === 'game' ? '已开启 · 一起玩' : '已开启 · 一起看') : '待机' }}</strong>
          <span>{{ captureSummary }}</span>
        </a>
        <a href="#life">
          <h3><NavIcon name="life" />生活导演与作息</h3>
          <strong>{{ !settings ? '读取中' : templatesEnabled ? '已开启' : '已关闭' }}</strong>
          <span>睡眠时段 · {{ sleepWindow || '未设置' }}</span>
        </a>
        <a href="#packets">
          <h3><NavIcon name="packets" />记忆与档案</h3>
          <strong>{{ memory ? (db.episodes ?? 0) + (db.facts ?? 0) + (db.pinned ?? 0) : '—' }} <small>条记录</small></strong>
          <span>情景 {{ db.episodes ?? '—' }} · 事实 {{ db.facts ?? '—' }} · 固定 {{ db.pinned ?? '—' }}</span>
        </a>
      </section>
    </template>
    <template v-else>
      <section class="ops-summary">
        <img :src="portrait" alt="" />
        <div><b>{{ state.activity || '若叶睦' }}</b><span>{{ [presence, state.location, state.moodLabel].filter(Boolean).join(' · ') }}</span></div>
        <a href="#state">查看状态<NavIcon name="arrow-right" :size="16" /></a>
      </section>
      <div class="subheading"><h3>运行与通道指标</h3><a href="#monitor">运行监测 <NavIcon name="arrow-right" :size="16" /></a></div>
      <div class="stat-grid">
        <n-card size="small">
          <template #header><NavIcon name="qq" />QQ 通道</template>
          <div class="setting-row">
            QQ 收发
            <n-switch size="small" aria-label="QQ 收发" :value="status.qqEnabled" :loading="qqBusy"
              :disabled="status.qqEnabled == null || (status.qqEnabled && !status.clientEnabled)"
              @update:value="toggleQQ" />
          </div>
          <n-statistic :value="status.qqEnabled === false ? '已关闭' : onebot.connected ? '在线' : '离线'">
            <template #suffix>
              <span class="muted" style="font-size: 12px">
                {{ onebot.mode === 'reverse' ? '反向 WS' : '正向 WS' }}
              </span>
            </template>
          </n-statistic>
          <div v-if="status.qqEnabled === false" class="kv-line">伴侣独立收发。重新连接 QQ 后会补发待发送的文字。</div>
          <div v-else class="kv-line">QQ：{{ onebot.selfId || '未登录' }}</div>
          <div class="kv-line">运行：{{ formatDuration(status.uptimeSeconds) }}</div>
        </n-card>

        <n-card size="small">
          <template #header><NavIcon name="proactive" />消息与配额</template>
          <n-statistic label="已发送" :value="sender.sent ?? 0" />
          <div class="kv-line">
            今日配额：{{ sender.budget?.used ?? 0 }} / {{ sender.budget?.limit ?? 0 }}
          </div>
          <div class="kv-line">收到 {{ status.gateway?.received ?? 0 }}，放行 {{ status.gateway?.accepted ?? 0 }}</div>
        </n-card>

        <n-card size="small">
          <template #header><NavIcon name="conversation" />对话质量</template>
          <n-statistic label="累计轮次" :value="pipeline.turns ?? 0" />
          <div class="kv-line">
            重生成 {{ pipeline.regenerated ?? 0 }} · 兜底 {{ pipeline.fallbacks ?? 0 }} · 沉默 {{ pipeline.silent ?? 0 }}
          </div>
          <div class="kv-line">人设 {{ pipeline.personaChars ?? 0 }} 字</div>
        </n-card>

        <n-card size="small">
          <template #header><NavIcon name="models" />今日模型用量</template>
          <n-statistic label="模型调用" :value="usage.calls ?? 0" />
          <div class="kv-line">tokens：{{ usage.totalTokens ?? 0 }}</div>
          <div class="kv-line">平均耗时：{{ usage.avgLatencyMs ?? 0 }} ms</div>
        </n-card>

        <n-card size="small">
          <template #header><NavIcon name="key" />接入绑定</template>
          <n-tag>{{ access.enabled ? '本人私聊已绑定' : '等待绑定本人 QQ' }}</n-tag>
          <div class="kv-line">
            今日回复 {{ access.todayReplies ?? 0 }} · 被拦 {{ access.todayBlocked ?? 0 }}
          </div>
        </n-card>
      </div>
    </template>
    <div class="subheading">
      <h3>{{ daily ? '日常快捷控制' : '服务、采录与底层资源控制' }}</h3>
      <n-space v-if="!daily">
        <a href="/companion" target="_blank" rel="noopener">伴侣窗口与手机配对 <NavIcon name="external" :size="16" /></a>
        <a href="#config">所有设置 <NavIcon name="arrow-right" :size="16" /></a>
      </n-space>
    </div>
    <section :class="daily ? 'companion-controls' : 'control-grid'">
      <n-card size="small" class="voice-control">
        <template #header><NavIcon name="voice" />桌宠与角色语音</template>
        <div class="control-stack">
          <div class="setting-row">
            Live2D 桌宠
            <n-switch size="small" aria-label="Live2D 桌宠" :value="Boolean(desktop?.running)" :loading="desktopBusy" :disabled="!desktop || desktopBusy" @update:value="toggleDesktop" />
          </div>
          <n-text v-if="desktop?.error" type="error">{{ desktop.error }}</n-text>
          <n-text v-if="!daily" depth="3">游戏模式下，发言会在可见的桌宠旁显示气泡，并播放提示音。</n-text>
          <div class="setting-row">
            <span class="voice-light" :class="{ running: voiceLive }">语音服务 · {{ voiceLive ? '运行中' : '未启动' }}</span>
            <span v-if="!daily" class="muted">端口 {{ voice?.port ?? 9880 }}</span>
          </div>
          <div class="button-pair">
            <n-button size="small" :loading="loading" :disabled="resources.gameMode" @click="startTts">启动服务</n-button>
            <n-button size="small" :disabled="loading" @click="stopTts">停止服务</n-button>
          </div>
          <n-button size="small" type="primary" :secondary="!voice?.voiceMode" :disabled="resources.gameMode || loading" @click="toggleVoiceReply">
            {{ resources.gameMode ? '游戏模式下语音暂停' : voice?.voiceMode ? '接下来发语音（点击停用）' : '接下来 3 条用语音' }}
          </n-button>
          <div class="control-links"><a href="#desktop">桌宠设置</a><a href="#voice">角色语音</a></div>
        </div>
      </n-card>
      <n-card size="small" class="capture-control">
        <template #header><NavIcon name="desktop" />{{ daily ? '桌面采录与生活导演' : '电脑采录与游戏模式' }}</template>
        <div class="control-stack">
          <template v-if="!daily">
            <div class="setting-row">
              <span>{{ status.watch?.enabled ? (status.watch.activity === 'game' ? '一起玩游戏' : '一起看视频') : '陪伴未开启' }}</span>
              <a href="#watch">沉浸陪伴模式 <NavIcon name="arrow-right" :size="16" /></a>
            </div>
            <n-button size="small" :type="resources.gameMode ? 'primary' : 'default'" :disabled="!status.resources || loading || status.watch?.enabled" @click="toggleGameMode">
              独立游戏模式：{{ status.watch?.enabled ? '陪伴结束后恢复' : resources.gameMode ? '开' : '关' }}
            </n-button>
            <n-select size="small" aria-label="游戏观察频率" :value="resources.gameFrequency || 'low'"
              :disabled="!status.resources || loading || status.watch?.enabled"
              :options="[{ label: '低频 · 每 15 分钟', value: 'low' }, { label: '高频 · 每 1 分钟', value: 'high' }]"
              @update:value="gameFrequency" />
            <div class="kv-line">屏幕查看 · {{ screenStatus }}</div>
            <div v-if="!status.watch?.enabled && resources.gameMode && resources.gameNextSeconds != null" class="kv-line">
              {{ resources.gameNextSeconds > 0 ? `距下次观察约 ${Math.ceil(resources.gameNextSeconds / 60)} 分钟` : '等待空闲时观察' }}
            </div>
            <n-text v-if="status.watch?.enabled" depth="3">已由实时陪伴模式接管读屏。</n-text>
            <n-text v-else depth="3">平时只在收到邀请后看屏幕。游戏中按所选频率查看指定屏幕，画面没变时保持安静。高频会增加视觉用量。</n-text>
            <div v-if="resources.capture" class="kv-line">电脑接口 · {{ resources.capture.online ? '在线' : '离线' }}</div>
          </template>
          <template v-if="status.localCapture">
            <div v-for="[key, label] in [['screen', '允许截取本机屏幕'], ['audio', '允许采集播放设备']]" :key="key" class="setting-row">
              {{ label }}<n-switch size="small" :aria-label="label" :value="status.localCapture[key]" :disabled="loading" @update:value="v => setCapture(key, v, true)" />
            </div>
            <template v-if="status.localCapture.target">
              <span v-if="!daily" class="kv-line">受邀读屏与游戏共用屏幕</span>
              <div class="capture-target">
                <n-select size="small" aria-label="采录显示器" :value="status.localCapture.target"
                  :options="displays" :disabled="loading || binding > 0" :fallback-option="false" placeholder="请重新选择显示器"
                  @update:value="value => setCapture('target', value, true)" />
                <n-button v-if="!binding" size="small" title="点击后 5 秒内切至目标窗口" :disabled="loading" @click="bindWindow">绑定窗口 · 5 秒</n-button>
                <n-button v-else size="small" @click="cancelBinding">请切换窗口 · {{ binding }} 秒 · 取消</n-button>
              </div>
              <n-text v-if="pinned" depth="3">随窗口移动，仅查看所在屏内的可见区域，切到其他窗口时暂停。请留意覆盖在游戏上的浮窗。</n-text>
              <n-text v-if="status.localCapture.warning" type="warning">{{ status.localCapture.warning }}。本次不采录。</n-text>
              <n-text v-else-if="!daily" depth="3">当前 · {{ status.localCapture.resolved }}</n-text>
              <n-text v-if="status.localCapture.target === 'foreground'" depth="3">每次查看前台窗口所在的整块屏幕，切换应用时可能换屏。</n-text>
            </template>
            <n-text v-if="status.localCapture.activity">{{ status.localCapture.activity }}</n-text>
          </template>
          <n-text v-else-if="resources.capture" depth="3">本机授权请在 Windows 接口程序打开的控制台设置。屏幕{{ resources.capture.screen ? '已授权' : '未就绪' }}，声音{{ resources.capture.audio ? '已授权' : '未就绪' }}。</n-text>
          <template v-if="!daily">
            <n-space align="center" v-for="item in [['screen_watch_enabled', '受邀及游戏读屏'], ['media_invited_enabled', '受邀听一次'], ['media_listen_enabled', '定时听电脑声音']]" :key="item[0]">
              <n-switch :aria-label="item[1]" :value="item[0] === 'screen_watch_enabled' ? screenAllowed : Boolean(settings?.[item[0]])" :disabled="!settings || loading" @update:value="v => setCapture(item[0], v)" />{{ item[1] }}
            </n-space>
            <n-text v-if="resources.capture?.last?.at" depth="3">最近采录 · {{ formatTime(resources.capture.last.at) }} · {{ resources.capture.last.detail }}</n-text>
            <n-text v-if="resources.gameObservation?.at" depth="3">
              最近游戏观察 · {{ formatTime(resources.gameObservation.at) }} · {{ gameObservationResult }}
            </n-text>
            <a href="#config?field=media_listen_seconds">设置采样时长与间隔 <NavIcon name="arrow-right" :size="16" /></a>
          </template>
          <template v-else>
            <div class="setting-row">每日生活导演<n-switch size="small" aria-label="每日生活导演" :value="templatesEnabled" :disabled="!settings || loading" @update:value="toggleTemplates" /></div>
            <div class="control-links"><a href="#watch">陪伴模式</a><a href="#life_templates">日程模板</a></div>
          </template>
        </div>
      </n-card>
      <n-card v-if="daily" size="small" class="state-control">
        <template #header><NavIcon name="persona" />若叶睦近况速记</template>
        <dl>
          <div v-for="[label, value] in notes" :key="label">
            <dt>{{ label }}</dt><dd class="clamp-2" :title="value">{{ value || '—' }}</dd>
          </div>
        </dl>
        <div class="control-links"><a href="#state">编辑状态<NavIcon name="arrow-right" :size="16" /></a></div>
      </n-card>
      <template v-else>
        <n-card size="small">
          <template #header><NavIcon name="life" />每日生活导演与结构化日程</template>
          <n-space vertical size="small">
            <n-space align="center">
              <n-switch aria-label="每日生活导演" :value="templatesEnabled" :disabled="!settings || loading" @update:value="toggleTemplates" />
              <n-text>{{ templatesEnabled ? '已开启' : '已关闭' }}</n-text>
            </n-space>
            <n-text depth="3" style="font-size: 12.5px">
              按当天的日期与状态安排活动，供角色回复和主动消息读取。
            </n-text>
            <n-button size="tiny" quaternary @click="openLifeTemplates">
              查看日程模板
            </n-button>
          </n-space>
        </n-card>

        <n-card size="small">
          <template #header><NavIcon name="moon" />夜间留言</template>
          <n-space vertical size="small">
            <div class="kv-line">{{ status.sleeping === undefined ? '正在读取' : status.sleeping ? '睡眠中' : (status.rest?.stage || '已醒来') }}<span v-if="sleepWindow"> · {{ sleepWindow }}</span></div>
            <n-text depth="3">这是通常作息。交谈或陪看时可以晚些睡，真正睡着后静默收信，醒后按顺序回复。</n-text>
            <a href="#config?field=night_grace_minutes">延后入睡上限</a>
            <a href="#config?field=sleep_start">设置睡眠时间 <NavIcon name="arrow-right" :size="16" /></a>
          </n-space>
        </n-card>

        <n-card v-if="effective" size="small">
          <template #header><NavIcon name="config" />当前生效参数</template>
          <n-space vertical size="small">
            <a href="#config?field=max_bubbles">普通回复最多 {{ effective.bubbles }} 条气泡 <NavIcon name="arrow-right" :size="16" /></a>
            <div>回忆方式 · {{ ({ hybrid: '自然联想与按需查阅', legacy: '原有召回', ondemand: '按需查阅' })[effective.mode] }}</div>
            <n-text v-if="effective.mode !== effective.configured" depth="3">游戏期间或工具不可用时，普通对话使用原有召回。</n-text>
            <div v-if="effective.mode === 'hybrid'">联想 · 最多 {{ Math.min(3, effective.normal.episodes) }} 个相关片段，深查最多 {{ effective.tool.episodes }} 个情景</div>
            <div v-else-if="effective.mode === 'legacy'">最多 {{ effective.normal.episodes }} 个锚点，含邻居共 {{ effective.normal.packets }} 个情景</div>
            <div v-else>按需深查 · 最多 {{ effective.tool.episodes }} 个情景</div>
            <div>召回预算（估算 token）· 对话 {{ effective.normal.tokens }}，主动 {{ effective.configured === 'ondemand' ? '不预取' : effective.proactive.tokens }}</div>
            <div>游戏观察 · 最多 {{ effective.game.episodes }} 个情景，{{ effective.game.tokens }} token</div>
            <a href="#config?field=recall_budget_tokens">调整召回范围 <NavIcon name="arrow-right" :size="16" /></a>
          </n-space>
        </n-card>

        <n-card v-if="status.continuity" size="small">
          <template #header><NavIcon name="backups" />云端与本机备份</template>
          <n-space vertical size="small">
            <div>云端主控 · 本机待确认 {{ status.continuity.pending }} 条</div>
            <n-text v-if="status.continuity.reason" type="warning">{{ status.continuity.reason }}</n-text>
            <div>最近数据库快照 · {{ backupTime(status.continuity.backupAt) }}</div>
            <div>镜像数据库更新 · {{ backupTime(status.continuity.mirrorAt) }}</div>
            <n-text v-if="status.continuity.stale !== false" type="warning">请检查电脑备份接口及最近备份时间。</n-text>
            <n-text depth="3">断线时保留文字、图片、合照、文档与影音，握手后依次补交。队列最多 100 条，附件共 1 GiB。</n-text>
            <div v-if="status.continuity.pending">
              含附件 {{ status.continuity.attachments }} 条 · 最早 {{ backupTime(status.continuity.oldest) }}
              <n-button size="tiny" :disabled="checkingMirror" @click="localContinuity(status.continuity.head + '/withdraw')">停止首条重试</n-button>
            </div>
            <n-button size="small" :loading="checkingMirror || status.continuity.checking" @click="localContinuity('check')">隔离恢复演练</n-button>
            <div v-if="status.continuity.drill?.at">
              <n-text v-if="status.continuity.drill.error" type="warning">{{ status.continuity.drill.error }}</n-text>
              <template v-else>
                {{ backupTime(status.continuity.drill.at) }} · 已校验 {{ status.continuity.drill.files }} 个文件
                <div>{{ status.continuity.drill.sealed ? '创建时摘要一致' : '旧镜像仅验证本次复制' }} · 交接待核对 {{ status.continuity.drill.pair.unsettled }} 条</div>
              </template>
            </div>
            <n-text depth="3">只在本机临时目录验证，完成后清除副本。不会切换主控。</n-text>
            <a href="/companion" target="_blank" rel="noopener">打开电脑伴侣 <NavIcon name="arrow-right" :size="16" /></a>
          </n-space>
        </n-card>

        <n-card size="small">
          <template #header><NavIcon name="wrench" />语音与资源</template>
          <n-space vertical size="small">
            <n-text depth="3">一起玩游戏时暂停语音回复。一起看视频时预热已开启的合成服务。</n-text>
            <div v-if="resources.voiceInput?.cloudOnly" class="kv-line">
              <a href="#watch">全部云端转写 · 更改</a>
              <span>{{ resources.voiceInput.model }} · 标准接口按量计费</span>
            </div>
            <div v-else-if="resources.voiceInput" class="kv-line">
              独立游戏模式语音
              <n-select size="small" aria-label="游戏时语音" style="width: 176px" :value="resources.voiceInput.game"
                :options="[{label:'暂停',value:'pause'},{label:'临时用电脑 · 可能掉帧',value:'local'},{label:'云模型 · 可能计费',value:'cloud'}]"
                @update:value="setGameSpeech" />
            </div>
            <div v-if="!resources.capture && !resources.voiceInput?.cloudOnly" class="kv-line">
              本机独立转写：{{ resources.gameMode ? '游戏中暂停' : !resources.asr?.enabled ? '已关闭' : !resources.asr.available ? '模型不可用' : resources.asr.worker ? '已加载' : '按需加载' }}
              <span v-if="resources.asr?.pid"> · PID {{ resources.asr.pid }}</span>
              <span v-if="resources.asr?.busy"> · 处理中</span>
            </div>
            <div v-if="resources.voiceInput" class="kv-line">
              <a href="#config?field=companion_voice_enabled">伴侣语音输入 <NavIcon name="arrow-right" :size="16" /></a>
              {{ !resources.voiceInput.enabled ? '已关闭' : resources.voiceInput.busy ? '转写中' :
              resources.voiceInput.route === 'pause' ? '游戏中暂停' :
              resources.voiceInput.route === 'cloud' ? (resources.voiceInput.ready ? '云端转写' : '缺少百炼标准接口') :
              resources.voiceInput.ready ? '电脑识别就绪' : resources.voiceInput.online ? '电脑在线，识别未就绪' :
              resources.gameMode ? '等待电脑连接' :
              resources.voiceInput.fallback ? '电脑离线，使用云模型（可能计费）' : '电脑离线，暂停转写' }}
            </div>
            <div class="kv-line">
              语音合成：{{ resources.gameMode ? '游戏中暂停' : !resources.tts?.enabled ? '已关闭' :
              resources.tts.remoteBridgeEnabled ? (resources.tts.remoteWorkerOnline ? '电脑工作端在线' : '等待电脑工作端') :
              resources.tts.serverRunning ? '本机已启动' : resources.tts.portOpen ? '外部服务' : '未启动' }}
            </div>
            <div class="kv-line" v-if="resources.audioTags?.busy">音频分析处理中</div>
            <n-button size="small" :loading="loading" @click="releaseModels">释放空闲模型</n-button>
          </n-space>
        </n-card>
      </template>
    </section>
    <div v-if="daily" class="mode-callout">
      <NavIcon name="ops" />底层运行参数、QQ 网关、内存/模型释放、云端备份校验与定时任务表已自动隐藏
      <button @click="setWorkspaceMode('ops')">切换至开发者运维模式 <NavIcon name="arrow-right" :size="16" /></button>
    </div>
    <template v-else>
      <n-card size="small" title="私人记忆库与存储健康" style="margin-bottom: 18px">
        <template #header-extra>
          <n-text depth="3" class="mono" style="font-size: 12px">
            rev {{ db.revision ?? 0 }} · {{ formatBytes(db.sizeBytes) }}
          </n-text>
        </template>
        <div v-if="resources.storage?.free != null" style="margin-bottom:12px">
          主控可用空间 {{ formatBytes(resources.storage.free) }} · 当前数据库快照至少预留 {{ formatBytes(resources.storage.reserve) }}
          <n-alert v-if="resources.storage.shortfall" type="warning" :show-icon="false" style="margin-top:8px">
            若主库增长到 {{ resources.storage.budget }} GiB，并同时生成完整快照，预计还需
            {{ formatBytes(resources.storage.shortfall) }} 以上。估算未包含新增附件和多份历史备份。
          </n-alert>
        </div>
        <div class="memory-metrics">
          <div class="metric-pill"><b>{{ db.facts ?? 0 }}</b><span>事实</span></div>
          <div class="metric-pill"><b>{{ db.episodes ?? 0 }}</b><span>情景</span></div>
          <div class="metric-pill"><b>{{ db.claims ?? 0 }}</b><span>画像</span></div>
          <div class="metric-pill"><b>{{ db.evidence ?? 0 }}</b><span>证据</span></div>
          <div class="metric-pill"><b>{{ db.candidates ?? 0 }}</b><span>候选</span></div>
          <div class="metric-pill"><b>{{ db.pinned ?? 0 }}</b><span>固定</span></div>
          <div class="metric-pill"><b>{{ db.messages ?? 0 }}</b><span>对话</span></div>
        </div>

        <n-divider style="margin: 14px 0" />

        <n-space vertical size="small">
          <div class="kv-line">
            归档事实 <b>{{ health.factsArchived ?? 0 }}</b> 条 ·
            缺向量 <b>{{ health.factsWithoutEmbedding ?? 0 }}</b> 条 ·
            待归纳消息 <b>{{ health.messagesPendingConsolidation ?? 0 }}</b> 条
          </div>
          <n-space v-if="factTags.length" size="small">
            <n-tag v-for="item in factTags" :key="item.key" size="small" :bordered="false">
              {{ CATEGORY_LABEL[item.key] ?? item.key }} {{ item.value }}
            </n-tag>
          </n-space>
        </n-space>
      </n-card>

      <n-space vertical size="large">
        <n-card size="small" title="角色状态">
          <template #header-extra>
            <a href="#state">编辑状态 <NavIcon name="arrow-right" :size="16" /></a>
          </template>
          <n-descriptions :column="3" size="small" label-placement="left">
            <n-descriptions-item label="心情">{{ state.moodLabel }}（{{ state.mood }}）</n-descriptions-item>
            <n-descriptions-item label="正在做">{{ state.activity || '发呆' }}</n-descriptions-item>
            <n-descriptions-item label="所在位置">{{ state.location || '—' }}</n-descriptions-item>
            <n-descriptions-item label="状态更新">{{ formatTime(state.updated_at) }}</n-descriptions-item>
            <n-descriptions-item label="态度">{{ state.attitude || '—' }}</n-descriptions-item>
            <n-descriptions-item label="关键词">{{ state.keywords || '—' }}</n-descriptions-item>
            <n-descriptions-item label="关系阶段">{{ state.relationship_stage }}</n-descriptions-item>
            <n-descriptions-item label="近况">{{ state.recent_note || '—' }}</n-descriptions-item>
          </n-descriptions>
        </n-card>

        <n-card size="small" title="定时任务调度表">
          <n-data-table :scroll-x="880"
            :data="jobs"
            :bordered="false"
            size="small"
            :row-key="(row) => row.name"
            :columns="[
              { title: '任务', key: 'title', width: 260 },
              { title: '周期', key: 'schedule', width: 130 },
              { title: '运行', key: 'runs', width: 70 },
              { title: '失败', key: 'failures', width: 70, render: renderFailures },
              { title: '上次结果', key: 'lastResult', ellipsis: { tooltip: true } },
              { title: '下次调度检查', key: 'nextRun', width: 170, render: (row) => formatTime(row.nextRun) },
            ]"
          />
        </n-card>
      </n-space>
    </template>
  </div>
</template>

<style scoped>
.dashboard { font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
.dashboard a { text-decoration: none; }
.dashboard a:hover { color: var(--accent-hover); }
.head-actions, .snapshot-top, .snapshot-meta, .snapshot-actions, .control-links, .mode-callout, .ops-summary,
.soft-link, .snapshot-label, .snapshot-meta span, .snapshot-actions a, .quick-panel h3, .quick-panel a, .pulse-grid h3 {
  display: flex;
  align-items: center;
  gap: 8px;
}
.head-actions, .snapshot-actions, .snapshot-meta { flex-wrap: wrap; }
.head-actions :deep(.n-button__content) { gap: 6px; }
.soft-link { font-size: 13px; font-weight: 600; background: var(--tint); padding: 6px 12px; border-radius: 9px; }
.soft-link:hover { box-shadow: inset 0 0 0 1px var(--accent-line); }
.overview-lead, .pulse-grid, .companion-controls, .stat-grid, .control-grid {
  display: grid;
  gap: 16px;
  grid-template-columns: repeat(3, minmax(0, 1fr));
}
.overview-lead { grid-template-columns: minmax(0, 2fr) minmax(285px, 1fr); }
.snapshot, .quick-panel, .pulse-grid a, .ops-summary {
  background: var(--surface);
  border: 1px solid var(--line);
  border-radius: 16px;
  box-shadow: var(--card-shadow);
}
.snapshot {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 31%;
  grid-template-rows: auto auto;
  gap: 20px 0;
  align-content: center;
  overflow: hidden;
  padding: 24px 0 24px clamp(18px, 2.1vw, 32px);
  background: linear-gradient(112deg, var(--tint), color-mix(in srgb, var(--tint) 56%, var(--surface)) 52%, var(--surface-warm));
  border-color: color-mix(in srgb, var(--accent-line) 52%, var(--line));
}
.snapshot-top { color: var(--muted); font-size: 13px; gap: 12px; }
.snapshot-label {
  border-radius: 99px;
  font-size: 12px;
  font-weight: 600;
  padding: 4px 11px;
  color: var(--ok);
  background: color-mix(in srgb, var(--surface) 78%, transparent);
}
.snapshot-label i, .voice-light::before {
  display: inline-block;
  content: '';
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: currentColor;
  box-shadow: 0 0 0 3px var(--ok-soft);
}
.snapshot-label.resting { color: var(--warn); }
.snapshot-label.resting i { box-shadow: 0 0 0 3px var(--warn-soft); }
.snapshot h3 {
  font: 650 clamp(24px, 2.2vw, 34px)/1.35 var(--display-font);
  margin: 13px 0 11px;
  letter-spacing: .03em; text-wrap: balance;
}
.snapshot-meta { gap: 6px; }
.snapshot-meta span {
  gap: 5px;
  font-size: 12px;
  color: var(--ink-soft);
  background: color-mix(in srgb, var(--surface) 64%, transparent);
  border: 1px solid color-mix(in srgb, var(--accent-line) 35%, transparent);
  padding: 4px 8px;
  border-radius: 8px;
}
.snapshot-meta svg { color: var(--accent); }
.snapshot p { font-size: 14px; margin: 14px 0 0; line-height: 1.7; color: var(--muted); }
.portrait-frame {
  grid-area: 1 / 2 / 3 / 3;
  position: relative;
  align-self: center;
  justify-self: center;
  width: 72%;
  max-width: 174px;
  aspect-ratio: 1;
  margin-right: 12%;
}
.portrait-frame img, .portrait-frame svg {
  position: absolute;
  inset: 50% auto auto 50%;
  transform: translate(-50%,-50%);
  width: 100%;
}
.portrait-frame svg { width: 163%; color: var(--accent); opacity: .56; }
.portrait-frame img {
  border-radius: 50%;
  border: 4px solid var(--surface);
  box-shadow: 0 0 0 1px var(--amber), 0 8px 24px #18291e24;
}
.snapshot-actions a { padding: 8px 13px; font-size: 13px; font-weight: 550; border-radius: 10px; }
.snapshot-actions a:first-child { background: var(--accent); color: var(--paper); }
.snapshot-actions a:nth-child(2) { background: var(--surface); border: 1px solid var(--line-strong); }
.snapshot-actions a:hover { box-shadow: 0 0 0 1px var(--accent-line); }
.quick-panel { padding: 17px 22px 12px; display: grid; grid-template-rows: auto repeat(5, minmax(38px, 1fr)); }
.quick-panel h3 { margin: 0 0 8px; font-size: 16px; }
.quick-panel h3 svg { color: var(--amber); }
.quick-panel a { gap: 11px; font-size: 14px; color: var(--ink-soft); padding: 6px 0; }
.quick-panel a + a { border-top: 1px solid var(--line); }
.quick-panel a svg:first-child { color: var(--accent); }
.quick-panel a svg:last-child { margin-left: auto; color: var(--muted); transition: transform .15s; }
.quick-panel a:hover svg:last-child { transform: translateX(3px); color: var(--accent); }
.quick-panel small { border-radius: 99px; padding: 2px 8px; color: var(--ok); background: var(--ok-soft); }
.daily-links {
  margin-top: 16px; display: grid; grid-template-columns: repeat(3, minmax(0,1fr)); gap: 1px;
  background: var(--line); border: 1px solid var(--line); border-radius: 16px; overflow: hidden;
}
.daily-links a {
  display: flex; align-items: center; gap: 12px; background: var(--surface);
  padding: 14px clamp(10px,1.2vw,20px); font-weight: 600; color: var(--ink); text-decoration: none;
}
.daily-links a:hover, .daily-links a:focus-visible { background: color-mix(in srgb, var(--accent) 9%, var(--surface)); }
.daily-links svg { color: var(--accent); flex-shrink: 0; }
.daily-links small { display: block; margin-top: 2px; font-weight: 400; color: var(--muted); font-size: 12px; }
@media (max-width: 1120px) { .daily-links { grid-template-columns: repeat(2,minmax(0,1fr)); } }
@media (max-width: 540px) {
  .daily-links a { font-size: 14px; padding: 12px 10px; gap: 7px; }
  .daily-links svg { display: none; }
}
.pulse-grid { grid-template-columns: repeat(4, minmax(0, 1fr)); margin-top: 16px; }
.pulse-grid a { padding: 16px 19px; color: var(--ink); transition: box-shadow .16s, border-color .16s; }
.pulse-grid h3 { margin: 0; font-size: 14px; font-weight: 550; }
.pulse-grid h3 svg { color: var(--accent); }
.pulse-grid a:nth-child(3) svg { color: var(--warn); }
.pulse-grid strong { display: block; margin: 10px 0 5px; color: var(--accent); font-size: 23px; line-height: 1.4; }
.pulse-grid small, .pulse-grid span { font-size: 13px; font-weight: normal; color: var(--muted); }
.control-stack { display: flex; flex-direction: column; gap: 12px; height: 100%; font-size: 13px; }
.stat-grid :deep(.n-card-header__main), .companion-controls :deep(.n-card-header__main), .control-grid :deep(.n-card-header__main) {
  display: flex; gap: 9px; align-items: center; font-size: 15px;
}
.dashboard :deep(.n-card-header__main .nav-icon) { color: var(--accent); }
.setting-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; min-height: 24px; }
.voice-light::before { margin: 0 9px 2px 3px; background: var(--line-strong); box-shadow: none; }
.running::before { background: var(--ok); box-shadow: 0 0 0 3px var(--ok-soft); }
.button-pair, .capture-target { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.capture-target { grid-template-columns: minmax(0, 1fr) auto; }
.control-links { margin-top: auto; padding-top: 10px; gap: 18px; border-top: 1px solid var(--line); font-size: 13px; }
.control-links a:hover { text-decoration: underline; }
.control-links svg { margin-left: 5px; }
.state-control :deep(.n-card__content) { display: flex; flex-direction: column; }
.state-control dl { display: grid; grid-template-columns: repeat(2,minmax(0, 1fr)); gap: 9px 18px; margin: 0 0 12px; }
.state-control dt { color: var(--muted); font-size: 12px; }
.state-control dd { margin: 3px 0 0; font-size: 13px; line-height: 1.45; }
.mode-callout { flex-wrap: wrap; margin-top: 16px; font-size: 13px; color: var(--muted); padding: 12px 16px; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 12px; }
.mode-callout button, .ops-summary a { margin-left: auto; }
.ops-summary { padding: 14px 20px; gap: 16px; background: linear-gradient(110deg, var(--tint), var(--surface)); }
.ops-summary img { width: 48px; border-radius: 50%; }
.ops-summary span { display: block; margin-top: 3px; color: var(--muted); font-size: 13px; }
.ops-summary a { white-space: nowrap; font-size: 13px; }
.stat-grid { grid-template-columns: repeat(5, minmax(0, 1fr)); gap: 12px; }
.stat-grid :deep(.n-statistic-value) { color: var(--accent); }
.stat-grid .kv-line { font-size: 12.5px; }
.control-grid { margin-bottom: 20px; grid-auto-flow: dense; }
.control-grid .capture-control { grid-row: span 3; }
.control-grid .capture-control .control-stack { gap: 10px; }
.control-grid :deep(.n-space > div) { min-width: 0; max-width: 100%; }
.control-grid .kv-line :deep(.n-select) { max-width: 100%; }
@media (max-width: 1230px) and (min-width: 981px), (max-width: 960px) {
  .stat-grid { grid-template-columns: repeat(auto-fit,minmax(min(190px,100%),1fr)); }
  .control-grid, .companion-controls, .pulse-grid { grid-template-columns: repeat(2,minmax(0,1fr)); }
  .state-control { grid-column: 1 / -1; }
  .snapshot-actions { grid-column: 1 / -1; }
  .portrait-frame { grid-row: 1; }
  .overview-lead { grid-template-columns: minmax(0, 1fr) 274px; }
}
@media (max-width: 760px) {
  .overview-lead, .control-grid, .companion-controls { grid-template-columns: minmax(0, 1fr); }
  .snapshot { padding: 20px; grid-template-columns: minmax(0, 1fr) 27%; gap: 15px 0; }
  .portrait-frame { align-self: start; margin: 19px 0 0 20%; }
  .snapshot-actions a { padding: 7px 9px; font-size: 12px; gap: 4px; }
  .snapshot-actions { gap: 4px; }
  .pulse-grid { gap: 10px; }
  .pulse-grid a { padding: 13px; }
  .pulse-grid strong { font-size: 18px; }
  .pulse-grid h3 { font-size: 13px; gap: 5px; text-wrap: balance; }
  .pulse-grid span { font-size: 12px; text-wrap: balance; }
  .ops-summary { padding: 12px; gap: 10px; }
}
@media (max-width: 480px) {
  .snapshot { padding: 17px 14px; }
  .snapshot-copy { grid-column: 1 / -1; grid-row: 1; }
  .snapshot-top, .snapshot h3 { max-width: 67%; }
  .snapshot h3 { min-height: 56px; font-size: clamp(19px, 5.6vw, 24px); display: flex; align-items: center; margin: 7px 0 12px; }
  .portrait-frame { margin: 6px 9px 0 0; width: 88%; }
  .snapshot-meta { gap: 5px; }
  .snapshot-actions a { padding-inline: 7px; }
  .snapshot-meta span { font-size: 11.5px; padding: 3px 5px; gap: 3px; }
  .head-actions { gap: 6px; }
  .head-actions a { padding-inline: 8px; }
  .mode-callout { display: block; line-height: 1.8; }
  .mode-callout button { display: block; margin: 6px 0 0; }
}
@media (max-width: 365px) {
  .pulse-grid { grid-template-columns: 1fr; }
}
.memory-metrics {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(92px, 1fr));
  gap: 10px;
}
.metric-pill {
  display: flex;
  flex-direction: column;
  gap: 2px;
  padding: 10px 12px;
  border-radius: 11px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  font-variant-numeric: tabular-nums;
}
.metric-pill b {
  font-size: 19px;
  font-weight: 650;
  color: var(--ink);
  line-height: 1.2;
}
.metric-pill span {
  font-size: 12px;
  color: var(--muted);
}
</style>
