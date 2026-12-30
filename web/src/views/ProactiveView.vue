<script setup>
import { autonomyStatusLabel } from '../autonomyStatus'
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import ProactivePanel from '../components/ProactivePanel.vue'
import { httpsReadingUrl } from '../readingLinks'
import { formatTime } from '../store'
import { useAsync } from '../useAsync'

const { loading, run, notify } = useAsync()
const status = ref(null)
const hourWeights = ref([])
const activities = ref({ items: [], current: '' })
const log = ref([])
const stickers = ref(null)
const preview = ref(null)
const interaction = computed(() => status.value?.interaction)
const report = computed(() => status.value?.activityReport)
const journal = ref('全部')
const journalRows = computed(() => (report.value?.timeline || []).filter(row =>
  journal.value === '全部' || row.group === journal.value ||
  (journal.value === '阅读' && (row.action?.startsWith('read_') || row.options?.includes('read_full') || row.readingBlock)) ||
  (journal.value === '兴趣' && (row.action === 'interest' || row.options?.includes('interest')))))
const trial = ref(null)
const interactionKeys = {
  contact_life_enabled: '饭前和出行前考虑招呼',
  contact_gesture_enabled: '同室时允许安静动作',
  contact_wish_enabled: '暂留想说的事',
}

async function changeInteraction(key, value) {
  await run(() => api.config.save({ [key]: value }), { success: '相处偏好已更新' })
  trial.value = null
  await load()
}

async function tryInteraction() {
  trial.value = await run(() => api.proactive.interactionPreview())
}
const readingStatus = ref(null)
const readingSettings = ref(null)
const readingTopic = ref('')
const readingResult = ref(null)
const triggeringReading = ref(false)
const contactTime = ref('')
const scheduleDraft = ref(null)
const initiativeDraft = ref(null)
async function saveInitiative() {
  const result = await run(() => api.config.save(initiativeDraft.value))
  if (!result?.ok) return
  initiativeDraft.value = null
  await loadProactive()
  notify('已更新自主机会')
}
const panelNames = ['contact', 'autonomy', 'reading', 'followups', 'history', 'stickers']
const expandedPanels = ref(['contact'])
let refreshTimer
let contactRefreshing = false
let readingRefreshTimer

const routineStates = { sent: '已履行', skipped: '当晚已有联系', pending: '投递待核对', unconfirmed: '发送未确认' }
const followupStates = { pending: '待考虑', closed: '已结束', expired: '已过期', considered: '已考虑' }
const reminderStates = { after_sleep: '醒来补发', pending: '待提醒', sent: '已提醒', cancelled: '已取消' }
const autonomyActions = {
  album_keep: '私下收藏', album_recall: '翻看相册', interest: '个人兴趣', close_note: '结束念头', pass: '沉默', defer: '稍后再看', capture_note: '记录念头', read_glance: '浏览', read_full: '阅读',
  post_brief: '发布动态', post_image: '发布图文', contact_brief: '考虑简短联系', contact_full: '考虑联系',
}
const decisionTag = (row) =>
  ({ sent: { type: 'success', label: '已发送' }, pass: { type: 'warning', label: '沉默' }, defer: { type: 'info', label: '推迟' }, blocked: { type: 'default', label: '被拦' } })[
    row.decision
  ] ?? { type: 'default', label: autonomyActions[row.decision] || autonomyStatusLabel(row.decision) || row.decision }

const bars = computed(() => hourWeights.value.map((item) => ({ ...item, height: Math.round(item.weight * 60) })))
const chain = computed(() => status.value?.chain)
const autonomySummary = computed(() => [
  autonomyActions[status.value?.autonomy?.action],
  autonomyStatusLabel(status.value?.autonomy?.status),
].filter(Boolean).join(' · ') || '暂无检定')
const pendingCount = computed(() => (status.value?.followups?.length || 0) + (status.value?.reminders?.length || 0))
const scheduleDirty = computed(() => scheduleDraft.value && (
  scheduleDraft.value.enabled !== status.value?.scheduleEnabled || scheduleDraft.value.times !== status.value?.scheduleTimes
))

function togglePanel(name) {
  expandedPanels.value = expandedPanels.value.includes(name)
    ? expandedPanels.value.filter((item) => item !== name)
    : [...expandedPanels.value, name]
}
const readingSettingsDirty = computed(() => readingSettings.value && Object.entries(settingsFrom(readingStatus.value))
  .some(([key, value]) => readingSettings.value[key] !== value))
const validReadingSettings = computed(() => {
  const hours = readingSettings.value?.schedule_reading_cooldown_hours
  const max = readingSettings.value?.schedule_reading_daily_max
  return Number.isInteger(hours) && hours >= 0 && hours <= 168 && Number.isInteger(max) && max >= 0 && max <= 10
})
const recentReadings = computed(() => (readingStatus.value?.recentReadings || []).map((item) => ({
  ...item,
  sourceLink: httpsReadingUrl(item.url),
  journalLink: `#journal?${new URLSearchParams({ reading: item.id, q: [...(item.query || '')].slice(0, 120).join('') })}`,
})))

function settingsFrom(snapshot) {
  return {
    schedule_reading_enabled: snapshot.enabled,
    schedule_reading_cooldown_hours: snapshot.cooldownHours,
    schedule_reading_daily_max: snapshot.dailyMax,
    schedule_free_moment_enabled: snapshot.freeMomentEnabled,
  }
}

function entryTime(value) {
  if (typeof value === 'number' && value > 0) {
    return new Date(value * 1000).toLocaleString('zh-CN', { hour12: false, timeZone: status.value?.timezone })
  }
  return formatTime(value || '')
}

function previewExcerpt(text) {
  return text?.length > 180 ? `${text.slice(0, 180)}…` : text
}

async function load() {
  await Promise.all([loadProactive(), loadReading()])
}

async function loadProactive({ quiet = false } = {}) {
  await run(async () => {
    const [s, hw, act, lg, st] = await Promise.all([
      api.proactive.status(),
      api.proactive.hourWeights(),
      api.proactive.activities(),
      api.proactive.log(60),
      api.proactive.stickers(),
    ])
    if (!scheduleDirty.value) scheduleDraft.value = { enabled: s.scheduleEnabled, times: s.scheduleTimes }
    if (!initiativeDraft.value && s.initiative) {
      initiativeDraft.value = {
        initiative_enabled: s.initiative.enabled,
        initiative_read_checks: s.initiative.readChecks,
        initiative_post_checks: s.initiative.postChecks,
      }
    }
    status.value = s
    hourWeights.value = hw.items
    activities.value = act
    log.value = lg.items
    stickers.value = st
  }, { quiet })
}

async function loadReading({ quiet = false, resetSettings = false } = {}) {
  await run(async () => {
    const snapshot = await api.proactive.readingStatus()
    const replaceSettings = resetSettings || !readingSettingsDirty.value
    readingStatus.value = snapshot
    if (replaceSettings) readingSettings.value = settingsFrom(snapshot)
  }, { quiet })
}

async function saveReadingSettings() {
  if (!validReadingSettings.value || loading.value) return
  const result = await run(() => api.config.save({ ...readingSettings.value }))
  if (!result) return
  if (result.ok) {
    notify('已保存频次设置')
  } else {
    notify(result.message || '频次设置未全部保存', 'error')
  }
  await loadReading({ resetSettings: result.ok })
}

async function triggerReading() {
  if (triggeringReading.value || loading.value) return
  triggeringReading.value = true
  readingResult.value = null
  try {
    readingResult.value = await run(() => api.proactive.triggerReading(readingTopic.value.trim()))
    await loadReading()
  } finally {
    triggeringReading.value = false
  }
}

async function evaluateOnly() {
  const result = await run(() => api.proactive.evaluate())
  if (result) notify(result.should ? `现在可以开口：${result.reason}` : `现在不该开口：${result.reason}`)
  await load()
}

async function previewRun() {
  const result = await run(() => api.proactive.preview())
  if (!result) return
  preview.value = result
  if (!result.text) notify(result.blockedReason || result.reason || '这次不会开口', 'warning')
}

async function sendNow() {
  const result = await run(() =>
    api.proactive.send({ send: true }),
  )
  if (!result) return
  if (result.ok) notify(`已发出：${result.text}`)
  else notify(result.blockedReason || result.reason || '没有开口', 'warning')
  await load()
}

async function advanceLife() {
  const result = await run(() => api.proactive.advanceLife(), { success: '已推进' })
  if (result) await load()
}

async function saveContactTime() {
  if (!contactTime.value || !status.value?.conversationId) return
  const result = await run(() => api.proactive.setContactTime(contactTime.value, status.value.conversationId))
  if (!result?.ok) return
  contactTime.value = ''
  notify('已设定下次联系时间')
  await loadProactive()
}

async function saveSchedule() {
  const { enabled, times } = scheduleDraft.value
  const result = await run(() => api.config.save({ proactive_schedule_enabled: enabled, proactive_schedule_times: times }))
  if (!result?.ok) {
    if (result) notify(result.message || '定时会话保存失败', 'error')
    return
  }
  scheduleDraft.value = null
  notify('已保存每日定时会话')
  await loadProactive()
}

const care = computed(() => status.value?.care)
async function changeCare(change) {
  const { policy, reflect } = care.value
  await run(() => api.proactive.care({ policy, reflect, ...change }), { success: '关心设置已更新' })
  await loadProactive()
}

async function toggleContact(enabled) {
  await run(() => api.config.save({ proactive_enabled: enabled }), { success: enabled ? '已恢复主动联系' : '已暂停主动联系，保留主链' })
  await load()
}

async function toggleRoutine(key, enabled) {
  await run(() => api.config.save({ [key]: enabled }), { success: enabled ? '已开启约定' : '已暂停约定' })
  await load()
}
async function closeFollowup(id) {
  const result = await run(() => api.proactive.closeFollowup(id, status.value?.conversationId))
  if (result?.ok) notify('已结束这次关心')
  else if (result) notify('这次关心已离开待考虑列表', 'warning')
  await load()
}

async function reloadStickers() {
  await run(() => api.proactive.reloadStickers(), { success: '已重新扫描' })
  await load()
}

async function refreshContact() {
  if (document.hidden || contactRefreshing) return
  contactRefreshing = true
  try {
    const fresh = await api.proactive.status()
    if (!scheduleDirty.value) scheduleDraft.value = { enabled: fresh.scheduleEnabled, times: fresh.scheduleTimes }
    status.value = fresh
    log.value = (await api.proactive.log(60)).items
  } catch {
    // 下一次心跳重试，保留最近一次成功取回的显示。
  } finally {
    contactRefreshing = false
  }
}

onMounted(() => {
  load()
  refreshTimer = window.setInterval(refreshContact, 15_000)
  readingRefreshTimer = window.setInterval(() => {
    if (!document.hidden && !loading.value && expandedPanels.value.includes('reading')) loadReading({ quiet: true })
  }, 60_000)
  document.addEventListener('visibilitychange', refreshContact)
})
onUnmounted(() => {
  window.clearInterval(refreshTimer)
  window.clearInterval(readingRefreshTimer)
  document.removeEventListener('visibilitychange', refreshContact)
})
</script>

<template>
  <div class="page proactive-page">
    <div class="page-head">
      <h2>主动消息</h2>
      <n-space align="center">
        <n-button size="small" @click="expandedPanels = [...panelNames]">全部展开</n-button>
        <n-button size="small" @click="expandedPanels = []">全部收起</n-button>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <ProactivePanel name="contact" title="主动消息与联系主链" :open="expandedPanels.includes('contact')"
                    :summary="status ? (status.enabled ? '已开启' : '已暂停') : ''" @toggle="togglePanel('contact')">
      <div class="contact-toolbar">
        <label class="proactive-actions">
          <n-switch :value="Boolean(status?.enabled)" :disabled="!status || loading"
                    aria-label="主动联系" @update:value="toggleContact" />
          主动联系
        </label>
        <span class="kv-line">今日已发 {{ status?.sentToday ?? 0 }} 次 · {{ status?.initiative?.unlimited ? '不设日上限' : '每日上限 ' + (status?.dailyMax ?? '—') + ' 次' }}</span>
      </div>
      <section v-if="interaction" class="care-view everyday">
        <h3>日常相处 <small>{{ interaction.scope }} {{ interaction.edge }}</small></h3>
        <div class="contact-toolbar">
          <label v-for="(label, key) in interactionKeys" :key="key">
            <n-switch :value="interaction.settings[key]" :aria-label="label" :disabled="loading"
                      @update:value="value => changeInteraction(key, value)" /> {{ label }}
          </label>
        </div>
        <div class="contact-toolbar">
          <label v-for="(label, key) in {contact_near: '同处', contact_remote: '线上'}" :key="key">
            {{ label }}
            <select :value="interaction.settings[key]" :aria-label="label + '主动程度'" :disabled="loading"
                    @change="changeInteraction(key, Number($event.target.value))">
              <option v-for="(level, index) in ['很安静', '偏安静', '自然', '更主动', '很主动']"
                      :key="level" :value="index+1">{{ level }}</option>
            </select>
          </label>
          <span class="muted">只影响她的倾向。安静动作和随口分享不累计待回复。</span>
        </div>
        <p v-if="interaction.wish">{{ interaction.wishKind === 'personal' ? '想了解你的事' : '还想说的事' }} · {{ interaction.wish }}
          <small v-if="interaction.wishWhen">机会 · {{ interaction.wishWhen }}</small> <small>最晚保留到 {{ entryTime(interaction.expires) }}</small></p>
        <p v-if="interaction.returnAt">她想在 {{ entryTime(interaction.returnAt) }} 再考虑一次</p>
        <div class="contact-toolbar">
          <n-button size="small" :loading="loading" @click="tryInteraction">预演此刻的选择</n-button>
          <small class="muted">调用一次模型，只看判断，不发送也不改变安排。</small>
        </div>
        <p v-if="trial" aria-live="polite">
          {{ interaction.forms[trial.form] || autonomyActions[trial.action] || '安静' }} · {{ trial.reason }}
          <span v-if="trial.wish"> · 暂留 {{ trial.wish }}</span>
        </p>
      </section>
      <section v-if="care" class="care-view">
        <h3>近况与关心</h3>
        <p><strong>{{ care.label }}</strong> <span v-if="care.since"> · {{ new Date(care.since * 1000).toLocaleString() }}</span></p>
        <p v-if="care.blocked">
          {{ care.blocked }}<span v-if="care.until"> · {{ new Date(care.until * 1000).toLocaleTimeString() }} 后可再判断</span>
          <n-button size="tiny" :disabled="loading" @click="changeCare({resumeEvidence: care.signalId})">解除本次等待</n-button>
        </p>
        <label>低落时的主动关心
          <select :value="care.policy" :disabled="loading" @change="changeCare({policy: $event.target.value})">
            <option value="gentle">额外考虑一次（推荐）</option>
            <option value="natural">沿用日常节奏</option>
            <option value="extended">连续关心，最多四次</option>
          </select>
        </label>
        <p>只根据明确表达判断。忙碌暂缓 90 分钟，想静静暂缓 3 小时。解除等待不会立即发消息，也不改闹钟和提醒。</p>
        <p>
          睦的感受 · {{ care.feeling || '无临时情绪' }} · 紧绷 {{ care.tension }}/100
          <span v-if="care.feeling"> · 半衰期 {{ care.halfLife }} 分钟 · 最多再保留 {{ care.turns }} 轮</span>
        </p>
        <label><input type="checkbox" :checked="care.reflect" :disabled="loading" @change="changeCare({reflect: $event.target.checked})">空闲时允许私下回想</label>
        <p>只在已有的自主判断中考虑。选择等你再提时，这条线索会退出主动关心，已有决定仍保留。</p>
        <p v-for="r in care.reflections" :key="r.id">
          {{ r.stance === 'wait' ? '等你再提' : '仍记着' }} · {{ r.date }} · {{ r.quote }}
          <n-button size="tiny" :disabled="loading" @click="changeCare({reconsider: [r.id, r.source_message_ids.at(-1)]})">允许重新考虑</n-button>
        </p>
      </section>
      <n-space class="contact-actions">
        <n-button size="small" type="primary" :disabled="!status?.conversationId" :loading="loading" @click="sendNow">现在考虑联系</n-button>
        <n-button size="small" :disabled="!status?.conversationId" :loading="loading" @click="previewRun">预演一条</n-button>
        <n-button size="small" :disabled="!status?.conversationId" :loading="loading" @click="evaluateOnly">试一次决策</n-button>
      </n-space>

      <section v-if="status?.sharedChecks?.length" class="proactive-section">
        <h3>共同安排 · <a href="#life_templates">调整进度</a></h3>
        <div v-for="item in status.sharedChecks" :key="item.title + item.end" class="entry-text">
          {{ item.title }} · {{ item.state }} · {{ item.reason }}
          <span v-if="item.quiet"> · 先别催</span>
          <span v-if="item.check && new Date(item.end) > new Date() && item.check < item.end"> · {{ formatTime(item.check) }} 考虑是否需要联系</span>
        </div>
      </section>
      <section v-if="status && (status.mode === 'contact_chain' || chain?.next_at)" class="proactive-section">
        <h3>下次联系 <small v-if="chain?.source === 'manual'" class="muted">后台设定</small></h3>
        <dl class="summary-grid">
          <div v-if="status.initiative?.eventMode && chain?.source !== 'manual'"><dt>下次判断</dt><dd>{{ report?.trigger || '随新经历或挂念' }} {{ report?.next ? entryTime(report.next) : '' }}</dd></div>
          <div v-else><dt>下次联系时间</dt><dd>{{ chain?.next_at ? entryTime(status.nextAt || chain.next_at) : '等待建立主链' }}</dd></div>
          <div><dt>理由</dt><dd>{{ chain?.reason || status.nextReason || '—' }}</dd></div>
          <div><dt>上次主动发出时间</dt><dd>{{ entryTime(chain?.last_sent) }}</dd></div>
          <div><dt>连续未回</dt><dd>{{ chain?.unanswered ?? status.unanswered ?? 0 }} 次</dd></div>
        </dl>
        <p v-if="status.contactWaiting" class="entry-text muted">{{ status.initiative?.eventMode && chain?.source !== 'manual' ? '联系条件' : '已到点' }} · {{ status.contactWaiting }}</p>
        <p v-if="chain?.last_decision" class="entry-text muted">最近判断 · {{ chain.last_decision }}</p>
        <p v-if="status.mode === 'contact_chain'" class="entry-text muted">联系由她自行决定，仍会顾及睡眠和未回复的消息。</p>
        <p v-else-if="status.minimumIntervalMinutes" class="entry-text muted">两次联系至少间隔 {{ status.minimumIntervalMinutes }} 分钟，未回复会逐渐放缓。</p>
      </section>

      <section v-if="report" class="proactive-section">
        <h3>自主活动记录</h3>
        <div class="contact-toolbar">
          <n-tag v-for="(on, label) in report.settings" :key="label" :type="on ? 'success' : 'default'" size="small">{{ label }} · {{ on ? '开' : '关' }}</n-tag>
        </div>
        <p class="muted">首次问候、晚安和阅读可在本页调整。<a href="#image-gen">生图与现场画面</a> · <a href="#moments">空间动态</a></p>
        <p v-if="report.pause" class="entry-text">{{ report.pause }}</p>
        <p v-if="!report.settings['现场画面'] || !report.settings['生图总开关']" class="muted">现场补图已暂停。生图总开关和主世界现场画面需同时开启。</p>
        <dl class="summary-grid">
          <div><dt>可选阅读</dt><dd>{{ report.readingOffered }}</dd></div>
          <div><dt>决定去读</dt><dd>{{ report.readingSelected }}</dd></div>
          <div><dt>取得资料编号</dt><dd>{{ report.readingSaved }}</dd></div>
          <div><dt>个人活动再看</dt><dd>{{ report.privateReturn ? entryTime(report.privateReturn) : '等新线索' }}</dd></div>
        </dl>
        <small class="muted">阅读数字只统计今日保留的自主判断，旧记录可能缺字段。重新考虑的时间不保证发言。</small>
        <div class="contact-toolbar">
          <n-button v-for="name in ['全部', '联系', '自主生活', '兴趣', '阅读', '空间', '现场补图']" :key="name" size="small"
                    :type="journal === name ? 'primary' : 'default'" @click="journal = name">
            {{ name }}
          </n-button>
        </div>
        <div class="journal-list">
          <template v-if="journal === '现场补图'">
            <p v-if="!report.scenes.length" class="muted">暂无现场补图任务</p>
            <p v-for="(row, i) in report.scenes" :key="i">{{ entryTime(row.at) }} · {{ ({ done: '已附回', waiting: '等待', running: '生成中', cancelled: '已取消', unknown: '待核对', ready: '待附回', failed: '失败' })[row.state] || row.state }} {{ row.reason }}</p>
          </template>
          <template v-else>
            <p v-if="!journalRows.length" class="muted">尚无符合条件的记录</p>
            <article v-for="(row, i) in journalRows" :key="i" class="entry-text">
              <b>{{ entryTime(row.at) }} · {{ row.group }} · {{ row.sent ? '已发出' : autonomyActions[row.action] || row.action || row.status }}</b>
              <small> {{ row.phase }} {{ row.edge }} {{ row.action ? autonomyStatusLabel(row.status) : '' }}</small>
              <div>{{ row.decision || row.reason }}</div>
              <div v-if="row.execution" class="muted">执行 · {{ row.execution }}</div>
              <small v-if="row.readId">阅读记录 #{{ row.readId }}</small>
              <small v-else-if="row.group === '自主生活'"> {{ row.readingBlock || (row.options?.includes('read_full') ? '本次可阅读' : '本次未提供阅读') }}
                {{ row.options?.includes('interest') ? ' · 可发展兴趣' : '' }}</small>
            </article>
          </template>
        </div>
      </section>
      <section v-if="status?.coordination" class="proactive-section">
        <h3>后台发言协调</h3>
        <p class="entry-text">
          {{ status.coordination.sending ? status.coordination.sending + '正在投递' : status.coordination.waiting || '当前没有对话占用' }}
        </p>
        <details v-if="status.coordination.recent.length" class="entry-text">
          <summary>查看最近暂缓原因</summary>
          <p v-for="(event, index) in status.coordination.recent" :key="index" class="muted">
            {{ entryTime(event.at) }} · {{ event.source }} · {{ event.reason }}
            <span v-if="event.count > 1">（连续 {{ event.count }} 次）</span>
          </p>
        </details>
        <p class="page-hint entry-text">优先处理你的消息。场景变化后会放弃旧草稿。这里只显示服务启动后最近 10 组暂缓记录。</p>
        <details v-if="status.events" class="entry-text">
          <summary>事件顺序与中断记录 · {{ status.events.active.length }} 项进行中</summary>
          <p class="muted">{{ Object.keys(status.events.priority).join(' › ') }}</p>
          <p v-for="(row, i) in status.events.history" :key="i">
            {{ entryTime(row.at) }} · #{{ row.id }} {{ row.source }} · {{ row.status }}
            <span v-if="row.parent"> · 来自 #{{ row.parent }}</span>
            <span v-if="row.by"> · 让位给 #{{ row.by }}</span>
            <span v-if="row.resumed"> · 重新判断 #{{ row.resumed }}</span>
          </p>
          <p class="muted">保留重启后的最近 32 条记录。已到期的提醒和约定会按最新场景重新判断。</p>
        </details>
      </section>

      <section v-if="status?.conversationId" class="proactive-section">
        <h3>设定下次联系时间</h3>
        <form class="contact-form" @submit.prevent="saveContactTime">
          <input v-model="contactTime" type="datetime-local" required aria-label="下次联系时间" />
          <n-button attr-type="submit" size="small" :disabled="!contactTime || loading">保存时间</n-button>
        </form>
        <p class="page-hint entry-text">使用 {{ status.timezone }} 时区。到点直接进入联系判断，仍会检查睡眠、对话状态和渠道。</p>
      </section>
      <section class="proactive-section">
        <h3><a href="#desk">事务与自主生活 →</a></h3>
        <p v-if="status?.initiative?.eventMode">随对话、日程和挂念判断，取消每日机会与补检。{{ status.initiative.unlimited ? '不设日上限' : '应急上限已开启' }}。定期约定照常执行。</p>
      </section>
      <section v-if="initiativeDraft && status?.initiative && !status.initiative.eventMode" class="proactive-section">
        <h3>自然亲密与独立探索</h3>
        <form class="contact-form" @submit.prevent="saveInitiative">
          <n-switch v-model:value="initiativeDraft.initiative_enabled" aria-label="自然亲密与独立探索" />
          <label>好奇心机会 / 天 <input v-model.number="initiativeDraft.initiative_read_checks" type="number" min="0" max="16" required /></label>
          <label>动态选材 / 天 <input v-model.number="initiativeDraft.initiative_post_checks" type="number" min="0" max="10" required /></label>
          <n-button attr-type="submit" size="small" :disabled="loading">保存机会设置</n-button>
        </form>
        <p class="page-hint entry-text">复用定期印象和近期对话考虑联系。上个自然日没有阅读时，额外提供两次探索机会。设为零只保留事件触发。实际阅读、配图和发言仍受各自上限约束。</p>
        <template v-if="status.initiative.enabled">
          <dl class="summary-grid">
            <div v-for="w in status.initiative.windows" :key="w.kind">
              <dt>{{ w.label }} · 今日已处理 / 计划</dt>
              <dd>{{ w.checked }} / {{ w.total }}</dd>
              <small>{{ w.next ? '机会开始于 ' + entryTime(w.next) : '今天暂无更多机会' }}</small>
            </div>
          </dl>
          <details>
            <summary>近期机会与执行结果</summary>
            <p v-if="!status.initiative.recent.length" class="muted">尚未到第一次机会。</p>
            <p v-for="(r, i) in status.initiative.recent" :key="i" class="entry-text">
              {{ entryTime(r.at) }} · {{ r.kind }} · {{ r.status }} {{ r.reason }}
            </p>
          </details>
        </template>
      </section>
      <section v-if="scheduleDraft && !status?.initiative?.eventMode" class="proactive-section">
        <h3>{{ status?.initiative?.enabled ? '每日联系机会' : '每日定时会话' }}</h3>
        <form class="contact-form" @submit.prevent="saveSchedule">
          <n-switch v-model:value="scheduleDraft.enabled" aria-label="启用每日定时会话" />
          <input v-model.trim="scheduleDraft.times" type="text" inputmode="text" placeholder="08:00,18:00"
                 aria-label="每日定时会话时间" :required="scheduleDraft.enabled" />
          <n-button attr-type="submit" size="small" :disabled="!scheduleDirty || loading">保存定时会话</n-button>
        </form>
        <p class="page-hint entry-text">按 {{ status.timezone }} 的 24 小时制填写，多个时间用逗号分隔。{{ status?.initiative?.enabled ? '前后浮动 20 分钟，结合日程判断。已主动联系可合并，不额外占用第二次机会。' : '到点后可在 2 小时内补检。' }}</p>
      </section>
      <section v-if="status?.routines" class="proactive-section">
        <h3>重复约定</h3>
        <div class="routine-list">
          <div class="routine-item">
            <div>
              <strong>睡前晚安</strong>
              <div class="kv-line">默认开启。她入睡前 15 分钟检查，当晚你主动找过她就跳过。</div>
              <div v-if="status.routines.bedtimeEnabled" class="routine-status">
                {{ routineStates[status.routines.bedtimeStatus] || `等待 ${formatTime(status.routines.bedtimeWindow[0])}` }}
              </div>
            </div>
            <n-switch :value="status.routines.bedtimeEnabled" aria-label="睡前晚安"
                      @update:value="enabled => toggleRoutine('proactive_bedtime_daily', enabled)" />
          </div>
          <div class="routine-item">
            <div>
              <strong>每日首次上线招呼</strong>
              <div class="kv-line">默认关闭。开启后在当天第一次打开并连上聊天时问候，QQ 以你当天的第一条消息为准。</div>
              <div v-if="status.routines.greetEnabled" class="routine-status">{{ routineStates[status.routines.greetStatus] || '等待今天首次上线' }}</div>
            </div>
            <n-switch :value="status.routines.greetEnabled" aria-label="每日首次上线招呼"
                      @update:value="enabled => toggleRoutine('proactive_greet_daily', enabled)" />
          </div>
        </div>
      </section>
    </ProactivePanel>

    <ProactivePanel name="autonomy" title="统一自主检定概览" :summary="autonomySummary"
                    :open="expandedPanels.includes('autonomy')" scroll @toggle="togglePanel('autonomy')">
      <dl class="summary-grid">
        <div><dt>最近检定</dt><dd>{{ entryTime(status?.autonomy?.at) }}</dd></div>
        <div><dt>约定再看</dt><dd>{{ entryTime(status?.autonomy?.contact_at || status?.autonomy?.defer_until) || '等新线索' }}</dd></div>
        <div><dt>本次取舍</dt><dd>{{ autonomySummary }}</dd></div>
        <div><dt>当前活动</dt><dd>{{ activities.current || '—' }}</dd></div>
      </dl>
      <p v-if="status?.autonomy?.reason" class="entry-text muted">{{ status.autonomy.reason }}</p>
      <p v-if="status?.autonomy?.execution_reason" class="entry-text">{{ status.autonomy.execution_reason }}</p>
      <div class="contact-toolbar">
        <span class="kv-line">今日联系记录 {{ status?.dailyActivity?.decisions ?? 0 }} · 日常发出 {{ status?.sentToday ?? 0 }} · 实时陪伴 {{ status?.dailyActivity?.watch ?? 0 }}</span>
        <n-button size="small" @click="advanceLife">同步当前日程</n-button>
      </div>
      <details v-if="status?.autonomy?.checks?.length">
        <summary>最近的自主判断 · {{ status.autonomy.checks.length }} 次</summary>
        <article v-for="(row, index) in status.autonomy.checks" :key="index" class="entry-text">
          <b>{{ entryTime(row.at) }} · {{ row.sent ? '已发出' : autonomyActions[row.action] || autonomyStatusLabel(row.status) }}</b>
          <small v-if="row.scope"> {{ row.scope }} {{ row.edge }} · {{ row.elapsed == null ? '暂无交流时间' : '距他上次发言 ' + row.elapsed + ' 分钟' }}
            <span v-if="row.form"> · {{ interaction?.forms[row.form] }}{{ row.expectsReply ? '，等回应' : '，不用接话' }}</span>
          </small>
          <small v-if="row.privateCue">这次想起了自己的经历，是否分享由她判断。</small>
          <small v-if="row.practice">{{ row.practice }}</small>
          <div class="muted">{{ row.revisit ? '回看上次约好的时机' : row.offered ? '可主动联系' : row.block || '未进入联系判断' }} · {{ row.reason }}</div>
        </article>
      </details>
      <section v-if="status?.mode === 'legacy'" class="proactive-section">
        <h3>一天的开口倾向</h3>
        <div class="hour-bars">
          <div v-for="item in bars" :key="item.hour" class="hour-bar-col">
            <div
              class="hour-bar-fill"
              :class="{ strong: item.weight > 0.6, mild: item.weight > 0 && item.weight <= 0.6 }"
              :style="{ height: `${Math.max(3, item.height)}px` }"
            />
            <div class="muted hour-bar-label">{{ item.hour }}</div>
          </div>
        </div>
        <n-space size="small">
          <n-tag v-for="item in activities.items" :key="item.text" size="tiny" :bordered="false">
            {{ item.text }} · {{ item.weight }}
          </n-tag>
        </n-space>
      </section>
    </ProactivePanel>

    <ProactivePanel name="reading" title="自主阅读与笔记" :summary="`${recentReadings.length} 条笔记`"
                    :open="expandedPanels.includes('reading')" scroll @toggle="togglePanel('reading')">
      <p class="muted">自主检定会结合当前活动、阅读冷却和每日上限决定何时阅读。</p>
      <template v-if="readingStatus">
        <dl class="summary-grid">
          <div>
            <dt>今日已自主阅读</dt>
            <dd>{{ readingStatus.readToday }} / {{ status?.initiative?.unlimited ? '不限' : readingStatus.dailyMax }} 次</dd>
            <small v-if="!status?.initiative?.unlimited && readingStatus.dailyMax === 0">已暂停自动阅读</small>
          </div>
          <div v-if="!status?.initiative?.eventMode">
            <dt>阅读软冷却剩余</dt>
            <dd>{{ readingStatus.softCooldownMinutes ?? readingStatus.cooldownRemainingMinutes }} 分钟</dd>
            <small v-if="!readingStatus.enabled">总开关已关闭</small>
          </div>
          <div>
            <dt>最近阅读时间</dt>
            <dd>{{ entryTime(readingStatus.lastReadAt) }}</dd>
          </div>
          <div>
            <dt>联网阅读模型</dt>
            <dd>{{ readingStatus.webResearchModel || '未配置' }}</dd>
          </div>
        </dl>

        <section v-if="readingSettings" class="proactive-section">
          <h3>阅读频次与自由时段</h3>
          <n-form class="frequency-form" label-placement="top" @submit.prevent="saveReadingSettings">
            <div class="section-grid">
              <n-form-item label="自动阅读总开关">
                <n-switch v-model:value="readingSettings.schedule_reading_enabled" aria-label="自动阅读总开关" :disabled="loading" />
              </n-form-item>
              <n-form-item label="自由时段小事开关">
                <n-switch v-model:value="readingSettings.schedule_free_moment_enabled" aria-label="自由时段小事开关" :disabled="loading" />
              </n-form-item>
              <n-form-item v-if="!status?.initiative?.eventMode" label="自主阅读软冷却下限（小时，0=无下限）">
                <n-input-number v-model:value="readingSettings.schedule_reading_cooldown_hours" :min="0" :max="168" :precision="0"
                                :input-props="{ 'aria-label': '自主阅读软冷却下限（小时，0=无下限）' }" :disabled="loading" />
              </n-form-item>
              <n-form-item v-if="!status?.initiative?.eventMode" label="每日阅读上限">
                <n-input-number v-model:value="readingSettings.schedule_reading_daily_max" :min="0" :max="10" :precision="0"
                                :input-props="{ 'aria-label': '每日阅读上限' }" :disabled="loading" />
              </n-form-item>
            </div>
            <n-button attr-type="submit" size="small" :disabled="loading || !readingSettingsDirty || !validReadingSettings">保存频次设置</n-button>
          </n-form>
        </section>
      </template>
      <p v-else class="muted">{{ loading ? '正在加载阅读状态…' : '暂时无法读取状态，请刷新重试。' }}</p>

      <section class="proactive-section">
        <form class="reading-trigger" @submit.prevent="triggerReading">
          <n-input v-model:value="readingTopic" placeholder="可选：想让她看看什么主题（留空由她自己选）"
                   :input-props="{ 'aria-label': '阅读主题（可选）' }" :maxlength="180" :disabled="triggeringReading" />
          <n-button attr-type="submit" type="primary" :loading="triggeringReading" :disabled="loading || triggeringReading">立即自主阅读一次</n-button>
        </form>
        <n-alert v-if="readingResult" class="reading-result" :type="readingResult.ok ? 'success' : 'warning'" role="status">
          <strong>{{ readingResult.ok ? '阅读已完成' : '阅读未完成' }}</strong>
          <p v-if="readingResult.reading?.title">{{ readingResult.reading.title }}</p>
          <p v-if="readingResult.reason">{{ readingResult.reason }}</p>
        </n-alert>
      </section>

      <template v-if="readingStatus">
        <section class="proactive-section">
          <div class="entry-head">
            <h3>近期主动阅读笔记</h3>
            <a href="#journal">查看阅读日志 ↗</a>
          </div>
          <ul v-if="recentReadings.length" class="entry-list">
            <li v-for="item in recentReadings" :key="item.id" class="entry">
              <div class="entry-head">
                <h4>{{ item.title || item.query || '未命名阅读' }}</h4>
                <small class="muted">{{ entryTime(item.at) }}</small>
              </div>
              <div v-if="item.mutsumiNote || item.mutsumiFeeling" class="note-preview">
                <p v-if="item.mutsumiNote"><strong>若叶睦的笔记</strong><br>{{ item.mutsumiNote }}</p>
                <p v-if="item.mutsumiFeeling"><strong>她的感受</strong><br>{{ item.mutsumiFeeling }}</p>
              </div>
              <p v-else-if="item.originalText" class="entry-text muted">{{ previewExcerpt(item.originalText) }}</p>
              <div class="entry-links">
                <a v-if="item.sourceLink" :href="item.sourceLink" target="_blank" rel="noopener noreferrer">原文链接 ↗</a>
                <a :href="item.journalLink">查看完整原文 ↗</a>
              </div>
            </li>
          </ul>
          <p v-else class="muted">还没有主动阅读记录</p>
        </section>

        <section class="proactive-section">
          <h3>自由时段自主小事</h3>
          <ul v-if="readingStatus.recentMoments?.length" class="entry-list">
            <li v-for="item in readingStatus.recentMoments" :key="item.id" class="entry">
              <div class="entry-head">
                <small class="muted">{{ entryTime(item.at) }}</small>
                <n-tag size="small" :type="item.shared ? 'success' : item.shareable ? 'info' : 'default'">
                  {{ item.shared ? '已分享' : item.shareable ? '想分享' : '留给自己' }}
                </n-tag>
              </div>
              <p class="entry-text">{{ item.note }}</p>
            </li>
          </ul>
          <p v-else class="muted">还没有自由时段小事</p>
        </section>
      </template>
    </ProactivePanel>

    <ProactivePanel name="followups" title="待跟进事项与提醒" :summary="`${pendingCount} 项`"
                    :open="expandedPanels.includes('followups')" scroll @toggle="togglePanel('followups')">
      <div class="section-grid contact-lists">
        <section class="proactive-section">
          <h3>一次性后续关心</h3>
          <ul v-if="status?.followups?.length" class="entry-list">
            <li v-for="item in status?.followups" :key="item.id" class="entry">
              <div class="entry-head">
                <h4>{{ item.topic }}</h4>
                <n-tag size="small">{{ followupStates[item.status] || item.status }}</n-tag>
              </div>
              <p class="entry-text muted">约定时间 · {{ entryTime(item.at) }}</p>
              <blockquote v-if="item.quote" class="followup-quote"><small class="muted">原话依据</small><br>{{ item.quote }}</blockquote>
              <p v-else class="entry-text muted">暂无原话依据</p>
              <n-button v-if="item.status === 'pending'" size="small" :disabled="loading" @click="closeFollowup(item.id)">结束</n-button>
            </li>
          </ul>
          <p v-else class="muted">目前没有一次性后续关心</p>
        </section>

        <section class="proactive-section">
          <h3>即将到点的约定提醒</h3>
          <ul v-if="status?.reminders?.length" class="entry-list">
            <li v-for="item in status?.reminders" :key="item.id" class="entry">
              <div class="entry-head">
                <small class="muted">{{ entryTime(item.at) }}</small>
                <n-tag size="small">{{ item.wake ? "准时提醒" : reminderStates[item.status] || item.status }}</n-tag>
              </div>
              <p class="entry-text">{{ item.text }}</p>
            </li>
          </ul>
          <p v-else class="muted">目前没有即将到点的提醒</p>
        </section>
      </div>
    </ProactivePanel>

    <ProactivePanel name="history" title="主动联系记录" :summary="`${log.length} 条`"
                    :open="expandedPanels.includes('history')" scroll @toggle="togglePanel('history')">
      <ul v-if="log.length" class="entry-list">
        <li v-for="row in log" :key="row.id" class="entry">
          <div class="entry-head">
            <div class="proactive-actions">
              <n-tag size="small" :type="decisionTag(row).type">{{ decisionTag(row).label }}</n-tag>
              <strong>{{ row.trigger }}</strong>
            </div>
            <small class="muted">{{ entryTime(row.iso) }}</small>
          </div>
          <p v-if="row.intent && row.intent !== row.trigger" class="entry-text muted">{{ row.intent }}</p>
          <p v-if="row.text" class="entry-text">{{ row.text }}</p>
          <p v-if="row.note" class="entry-text muted">{{ row.note }}</p>
          <p v-if="row.replied_within_min != null" class="entry-text muted">{{ row.replied_within_min }} 分钟后收到回应</p>
        </li>
      </ul>
      <n-empty v-else description="还没有联系记录" />
    </ProactivePanel>

    <ProactivePanel name="stickers" title="表情包" :summary="`${stickers?.total ?? 0} 张`"
                    :open="expandedPanels.includes('stickers')" scroll @toggle="togglePanel('stickers')">
      <n-button size="small" @click="reloadStickers">重新扫描</n-button>
      <p class="page-hint" style="margin: 0 0 10px">
        睦可以直接点名，也可以选择一种表达意图。前往 <a href="#/stickers">表情包</a> 管理主动消息配图、单独发图和近期避让。
        同处时的现场画面可在 <a href="#/image-gen">生图工坊</a> 单独设置。
      </p>
      <n-space align="center">
        <n-tag size="small" :type="stickers?.enabled ? 'success' : 'default'">
          {{ stickers?.enabled ? '已启用' : '已关闭' }}
        </n-tag>
        <n-tag size="small" :bordered="false">共 {{ stickers?.total ?? 0 }} 张</n-tag>
        <n-tag size="small" :bordered="false">{{ stickers?.allow_proactive ? '由睦自主选择' : '主动消息配图已关闭' }}</n-tag>
      </n-space>
      <n-space v-if="stickers && Object.keys(stickers.emotions || {}).length" size="small" style="margin-top: 10px">
        <n-tag v-for="(count, name) in stickers.emotions" :key="name" size="tiny" :bordered="false">
          {{ name }} {{ count }}
        </n-tag>
      </n-space>
      <n-empty
        v-else-if="!stickers?.total"
        description="可在表情包页上传图片并设置意图。"
        style="padding: 20px 0"
      />
    </ProactivePanel>

    <n-modal
      :show="Boolean(preview)"
      preset="card"
      title="预演结果（未发送）"
      style="max-width: 560px"
      @update:show="preview = null"
    >
      <n-descriptions v-if="preview" :column="1" size="small" label-placement="left">
        <n-descriptions-item v-if="preview.details?.nextAt" label="下次机会">{{ formatTime(preview.details.nextAt) }} · {{ preview.details.nextReason }}</n-descriptions-item>
        <n-descriptions-item label="决策">{{ preview.reason }}</n-descriptions-item>
        <n-descriptions-item label="意图">{{ preview.intent || '—' }}</n-descriptions-item>
        <n-descriptions-item label="来源">{{ preview.trigger || '—' }}</n-descriptions-item>
        <n-descriptions-item label="拟发内容">
          {{ preview.text || '（这次不会开口）' }}
        </n-descriptions-item>
        <n-descriptions-item v-if="preview.blockedReason" label="拦截原因">
          {{ preview.blockedReason }}
        </n-descriptions-item>
      </n-descriptions>
    </n-modal>
  </div>
</template>

<style scoped>
.proactive-page > .proactive-panel + .proactive-panel { margin-top: 14px; }
.contact-toolbar,
.proactive-actions,
.contact-form {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
}
.contact-toolbar { justify-content: space-between; }
.everyday .contact-toolbar { justify-content: flex-start; gap: 10px 20px; margin-block: 12px; }
.everyday label { display: inline-flex; align-items: center; gap: 7px; }
.everyday select { color: inherit; background: transparent; border: 1px solid var(--border, #abbcad); border-radius: 8px; padding: 4px 8px; }
.everyday small { font-weight: normal; opacity: .8; }
.contact-actions,
.contact-actions + .proactive-section { margin-top: 12px; }
.contact-form input {
  min-width: 0;
  max-width: 100%;
  padding: 6px 8px;
  color: var(--ink);
  background: var(--surface-soft);
  border: 1px solid var(--line-strong);
  border-radius: 6px;
  font-family: inherit;
}
.contact-form input[type='text'] { width: min(14rem, 100%); }
.summary-grid + .entry-text + .contact-toolbar,
.summary-grid + .contact-toolbar { margin-top: 10px; }
.summary-grid,
.section-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
.summary-grid {
  grid-template-columns: repeat(4, minmax(0, 1fr));
  margin: 0;
}
.summary-grid > div,
.entry {
  min-width: 0;
  padding: 12px 14px;
  border: 1px solid var(--line);
  border-radius: 11px;
  background: var(--surface-soft);
}
.summary-grid dt,
.summary-grid small {
  color: var(--muted);
  font-size: 12px;
}
.summary-grid dd {
  color: var(--ink);
  margin: 4px 0 0;
  font-weight: 600;
}
.proactive-section + .proactive-section,
.summary-grid + .proactive-section,
.contact-lists {
  margin-top: 18px;
}
.contact-lists > .proactive-section {
  margin-top: 0;
  min-width: 0;
}
.proactive-section h3,
.entry h4 {
  margin: 0;
  font-size: 14px;
}
.proactive-section h3 {
  margin-bottom: 8px;
}
.entry-head h3 {
  margin-bottom: 0;
}
.frequency-form .section-grid {
  column-gap: 16px;
  row-gap: 0;
}
.frequency-form .n-input-number {
  width: 100%;
}
.reading-trigger {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.reading-trigger .n-input {
  flex: 1 1 280px;
  min-width: 0;
}
.reading-result {
  margin-top: 10px;
}
.reading-result p {
  margin: 4px 0 0;
}
.entry-list {
  display: grid;
  gap: 8px;
  list-style: none;
  padding: 0;
  margin: 8px 0 0;
}
.entry-head,
.entry-links {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  column-gap: 14px;
  row-gap: 4px;
}
.entry-head {
  justify-content: space-between;
}
.entry-head h4 {
  min-width: 0;
}
.entry-links,
.entry-text {
  margin: 8px 0 0;
}
.entry-text,
.note-preview,
.followup-quote {
  white-space: pre-wrap;
}
.entry .n-button {
  margin-top: 8px;
}
.note-preview,
.followup-quote {
  margin: 8px 0 0;
  padding: 8px 12px;
  border-left: 3px solid var(--accent-line);
}
.note-preview {
  background: var(--tint);
  border-radius: 0 8px 8px 0;
}
.note-preview p {
  margin: 0;
}
.note-preview p + p {
  margin-top: 8px;
}
.routine-list {
  display: grid;
  gap: 10px;
}
.routine-item {
  overflow-wrap: anywhere;
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  padding: 12px 14px;
  border-radius: 11px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
}
.routine-status {
  margin-top: 4px;
  font-size: 12px;
  color: var(--accent);
  font-weight: 550;
}
.hour-bars {
  display: flex;
  align-items: flex-end;
  gap: 5px;
  min-height: 82px;
  overflow-x: auto;
}
.hour-bar-col {
  flex: 1 0 18px;
  text-align: center;
}
.hour-bar-fill {
  border-radius: 4px 4px 0 0;
  background: var(--line);
  transition: height 0.2s ease;
}
.hour-bar-fill.mild {
  background: var(--accent-line);
}
.hour-bar-fill.strong {
  background: var(--accent);
}
.hour-bar-label {
  font-size: 10px;
  margin-top: 4px;
  font-variant-numeric: tabular-nums;
}
@media (max-width: 700px) {
  .summary-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .contact-lists {
    grid-template-columns: minmax(0, 1fr);
  }
}
@media (max-width: 480px) {
  .care-view select, .contact-form button { min-height: 40px; }
  .routine-item { flex-wrap: wrap; gap: 8px; }
  .frequency-form .section-grid { grid-template-columns: minmax(0, 1fr); }
  .contact-form input[type='text'] { width: auto; flex: 1 1 115px; }
  .reading-trigger .n-button {
    width: 100%;
  }
}
.care-view {
  margin: 14px 0;
  padding: 12px 16px;
  border-left: 3px solid var(--accent-line);
  border-radius: 0 14px 14px 0;
  background: var(--surface-soft);
  overflow-wrap: anywhere;
}
.care-view h3 { margin: 0 0 8px; font-size: 16px; }
.care-view p { margin: 6px 0; font-size: 14px; line-height: 1.6; }
.care-view label { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.care-view select { max-width: 100%; padding: 5px; }
.care-view input[type="checkbox"] { width: auto; }
</style>

<style scoped>
.journal-list { max-height: 22rem; overflow-y: auto; overscroll-behavior: contain; overflow-wrap: anywhere; }
.journal-list article { padding: 10px 4px; border-bottom: 1px solid #819b8426; }
.journal-list small { opacity: .78; }
</style>
