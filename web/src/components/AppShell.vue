<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref, watch } from 'vue'
import appIcon from '../assets/companion-app.png'
import { configGroups, fieldMatches } from '../configIndex'
import JournalView from '../views/JournalView.vue'
import ImageGenView from '../views/ImageGenView.vue'
import MomentsView from '../views/MomentsView.vue'
import AuditView from '../views/AuditView.vue'
import NavIcon from './NavIcon.vue'
import { store, saveToken, setWorkspaceMode } from '../store'
import { api } from '../api'
import EpisodesView from '../views/EpisodesView.vue'
import Dashboard from '../views/Dashboard.vue'
import SetupView from '../views/SetupView.vue'
import VoiceSetupView from '../views/VoiceSetupView.vue'
import ConfigView from '../views/ConfigView.vue'
import NapCatView from '../views/NapCatView.vue'
import StickerView from '../views/StickerView.vue'
import PinnedView from '../views/PinnedView.vue'
import CognitionView from '../views/CognitionView.vue'
import FactsView from '../views/FactsView.vue'
import ProfileView from '../views/ProfileView.vue'
import ConversationView from '../views/ConversationView.vue'
import StateView from '../views/StateView.vue'
import WatchView from '../views/WatchView.vue'
import MainArcsView from '../views/MainArcsView.vue'
import AdaptationView from '../views/AdaptationView.vue'
import PersonaView from '../views/PersonaView.vue'
import RecallView from '../views/RecallView.vue'
import DeskView from '../views/DeskView.vue'
import ProactiveView from '../views/ProactiveView.vue'
import { deskTabs, deskHash } from '../deskTabs'
import ModelsView from '../views/ModelsView.vue'
import BackupsView from '../views/BackupsView.vue'
import MonitorView from '../views/MonitorView.vue'
import LogsView from '../views/LogsView.vue'
import LifeView from '../views/LifeView.vue'
import LifeTemplatesView from '../views/LifeTemplatesView.vue'
import PacketsView from '../views/PacketsView.vue'
import NounsView from '../views/NounsView.vue'
import PlansView from '../views/PlansView.vue'
import DesktopView from '../views/DesktopView.vue'

const props = defineProps({ dark: Boolean, entryView: { type: String, default: 'dashboard' } })
defineEmits(['toggle-theme'])

const VIEWS = {
  cognition: { label: '认识与记忆', comp: CognitionView },
  media: { label: '音乐与视频', comp: JournalView },
  reading: { label: '阅读与实践', comp: JournalView },
  'image-gen': { label: '生图工坊', comp: ImageGenView },
  moments: { label: '空间动态', comp: MomentsView },
  voice: { label: '角色语音', comp: VoiceSetupView },
  desktop: { label: 'Live2D 桌宠', comp: DesktopView },
  setup: { label: '开始使用', comp: SetupView },
  config: { label: '全局设置', comp: ConfigView },
  qq: { label: 'QQ 连接', comp: NapCatView },
  dashboard: { label: '运行总览', comp: Dashboard },
  state: { label: '角色状态', comp: StateView },
  'watch': { label: '陪伴模式', comp: WatchView },
  'main-arcs': { label: '主线与世界底账', comp: MainArcsView },
  adaptation: { label: '相处习惯', comp: AdaptationView },
  desk: { label: '事务与自主生活', comp: DeskView },
  proactive: { label: '主动消息', comp: ProactiveView },
  stickers: { label: '表情包', comp: StickerView },
  pinned: { label: '固定记忆', comp: PinnedView },
  facts: { label: '事实库', comp: FactsView },
  profile: { label: '用户画像', comp: ProfileView },
  conversation: { label: '对话记录', comp: ConversationView },
  persona: { label: '人设提示词', comp: PersonaView },
  recall: { label: '记忆检索', comp: RecallView },
  models: { label: '模型详情', comp: ModelsView },
  backups: { label: '备份与迁移', comp: BackupsView },
  audit: { label: '需求自查', comp: AuditView },
  monitor: { label: '运行监测', comp: MonitorView },
  logs: { label: '数据透视日志', comp: LogsView },
  life: { label: '生活与底线', comp: LifeView },
  life_templates: { label: '日程模板', comp: LifeTemplatesView },
  episode_library: { label: '情景记忆', comp: EpisodesView },
  packets: { label: '记忆索引', comp: PacketsView },
  nouns: { label: '专名库', comp: NounsView },
  plans: { label: '计划与提醒', comp: PlansView },
}

const modes = [
  { key: 'companion', label: '日常陪伴' },
  { key: 'ops', label: '开发者运维' },
]
const ops = computed(() => store.workspaceMode === 'ops')
const memoryPages = ['cognition', 'packets', 'pinned', 'episode_library', 'facts', 'profile', 'nouns', 'recall']
const systemPages = ['config', 'models', 'qq', 'monitor', 'audit', 'logs', 'backups', 'setup']
const clusters = [
  { label: '认识与记忆', items: memoryPages },
  { label: '日程与生活', items: ['life', 'life_templates', 'plans', 'main-arcs'] },
  { label: '人设与习惯', items: ['adaptation', 'persona'] },
  { label: '影音与阅读', items: ['media', 'reading'] },
  { label: '桌宠与表达', items: ['desktop', 'voice', 'stickers'] },
  { label: '系统与运维', items: systemPages },
]
const tabLabels = { backups: '备份迁移', setup: '初始化', logs: '透视日志' }
const companionLabels = { dashboard: '首页总览', life: '日程与生活', packets: '私人记忆', media: '影音与阅读', desktop: '桌宠与表达', adaptation: '人设与习惯' }
const dailyGroups = [
  { key: 'now', label: '此刻与相处', items: ['dashboard', 'conversation', 'watch', 'moments'] },
  { key: 'story', label: '她的生活', items: ['life', 'desk', 'proactive', 'state', 'adaptation'] },
  { key: 'create', label: '认识与回忆', items: ['cognition', 'packets', 'profile', 'facts'] },
  { key: 'expression', label: '感知与表达', items: ['media', 'desktop', 'stickers', 'image-gen'] },
]
const GROUPS = [
  { key: 'overview', label: '工作台', items: ['dashboard', 'state', 'conversation'] },
  { key: 'life', label: '日常与互动', items: ['moments', 'life', 'life_templates', 'main-arcs', 'plans', 'desk', 'proactive', 'adaptation', 'persona'] },
  { key: 'memory', label: '认知与记忆', items: memoryPages },
  { key: 'senses', label: '感知与表达', items: ['watch', 'media', 'reading', 'image-gen', 'desktop', 'voice', 'stickers'] },
  { key: 'system', label: '系统与运维', items: systemPages },
]
const groups = computed(() => ops.value ? GROUPS : dailyGroups)
const pageLabel = key => (!ops.value && companionLabels[key]) || VIEWS[key].label

const valid = Object.keys(VIEWS)
function hashView(hash) {
  const key = hash.replace(/^#\/?/, '').split('?')[0]
  return ({ journal: 'reading', episodes: 'packets' })[key] ?? key
}
const initialKey = hashView(window.location.hash)
const initial = valid.includes(initialKey) ? initialKey : props.entryView
const current = ref(initial)
const cluster = computed(() => clusters.find(item => item.items.includes(current.value)))
const opsOnly = computed(() => systemPages.includes(current.value))
const activeLink = computed(() => ops.value || dailyGroups.some(g => g.items.includes(current.value)) ? current.value : cluster.value?.items[0] ?? current.value)
const activeGroup = computed(() => groups.value.find(group => group.items.includes(activeLink.value)))
const expandedKeys = ref(new Set([...dailyGroups, ...GROUPS].map(group => group.key)))
function switchMode(mode) {
  setWorkspaceMode(mode)
  mobileOpen.value = false
}
function stepMode(event) {
  const mode = ops.value ? 'companion' : 'ops'
  switchMode(mode)
  event.currentTarget.querySelector('[data-mode="' + mode + '"]').focus()
}
watch([current, ops], async () => {
  if (activeGroup.value) expandedKeys.value.add(activeGroup.value.key)
  await nextTick()
  for (const selector of ['.rail-links', '.subnav-bar']) {
    document.querySelector(selector + ' [aria-current]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' })
  }
}, { immediate: true })
function toggleGroup(key) {
  if (expandedKeys.value.has(key)) expandedKeys.value.delete(key)
  else expandedKeys.value.add(key)
}
const pageScroll = ref(null)
watch(ops, () => {
  if (current.value === 'dashboard') pageScroll.value?.scrollTo(0, 0)
})
const mobileOpen = ref(false)
const showSearch = ref(false)
const searchInput = ref(null)
const searchText = ref('')
const catalog = ref([])
const searchBusy = ref(false)
const searchError = ref('')
const selectedResult = ref(0)
const aliases = { cognition: '概念库 印象库 偏好 观点 认知 证据 认识 RAG 纠正 撤销', stickers: '我的表情 私人图库 收藏 贴纸', moments: '睡眠 待看 空间 评论 分享', config: '北京时间 UTC+8 生活时区 ASR 转写 热词', life: '个人兴趣 进展 长期兴趣', desk: '待办 闹钟 倒计时 关心 好奇 私人相册 主动阅读 自主生活', watch: '陪伴 一起看 视频 游戏 按键开麦 PTT 内录', dashboard: '控制台 首页 PowerShell 关闭程序', packets: '记忆包 episodes 核验 撤销 自动更正', media: 'QQ音乐 网易云 哔哩哔哩 B站 Bilibili 音频附件 Omni 时间点 试听 回执', reading: 'journal 联网 搜索 实践 园艺 查资料', desktop: '桌宠 Live2D 帧率 拖动', monitor: '健康检查', audit: '核对台 需求验收 自查程序 审计 回填 复测', proactive: '主动联系 近况与关心 心情 低落 私下回想 解除等待 安静' }
const results = computed(() => {
  const q = searchText.value.trim().toLowerCase()
  const pages = GROUPS.flatMap(group => group.items
    .filter(key => [VIEWS[key].label, key, group.label, companionLabels[key], tabLabels[key], aliases[key]].join(' ').toLowerCase().includes(q))
    .map(key => ({ href: key, label: VIEWS[key].label, trail: group.label })))
  const fields = q ? catalog.value.flatMap(group => group.fields.filter(field => fieldMatches(field, q))
    .map(field => ({ href: 'config?field=' + field.key, label: field.label, trail: '设置 / ' + group.title }))) : []
  const sections = q ? deskTabs.filter(([, label, words]) => (label + ' ' + words).includes(q))
    .map(([key, label]) => ({ href: deskHash(key), label, trail: '事务与自主生活' })) : []
  return [...sections, ...pages, ...fields]
})
async function openSearch() {
  showSearch.value = true
  mobileOpen.value = false
  searchText.value = ''
  searchError.value = ''
  selectedResult.value = 0
  if (!searchBusy.value) {
    searchBusy.value = true
    try { catalog.value = configGroups((await api.config.get()).sections) }
    catch (error) { searchError.value = error.message }
    finally { searchBusy.value = false }
  }
}
function focusSearch() { searchInput.value?.focus() }
function choose(hit) {
  if (!hit) return
  showSearch.value = false
  if (window.location.hash.slice(1) === hit.href) window.dispatchEvent(new Event('hashchange'))
  else window.location.hash = hit.href
}
function stepResult(by) {
  selectedResult.value = Math.max(0, Math.min(results.value.length - 1, selectedResult.value + by))
  nextTick(() => document.getElementById('hit-' + selectedResult.value)?.scrollIntoView({block:'nearest'}))
}
watch(searchText, () => { selectedResult.value = 0 })
function hotkeys(event) {
  if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === 'k') {
    event.preventDefault()
    if (showSearch.value) showSearch.value = false
    else openSearch()
  }
  if (event.key === 'Escape') mobileOpen.value = false
}
const tokenInput = ref(store.token)
const showToken = ref(false)
const showLeaveConfirm = ref(false)
let leaveAction = null
let acceptedLocation = window.location.hash
const gcPending = ref(null)
const showGc = ref(false)
const gcBusy = ref(false)
const gcDismissedKey = ref('')
let gcTimer = null

watch(current, (value) => {
  if (hashView(window.location.hash) !== value) window.location.hash = value
  acceptedLocation = window.location.hash
})

function canLeave(action) {
  const clean = window.dispatchEvent(new Event('mutsumi:before-navigate', { cancelable: true }))
  if (clean) return true
  leaveAction = action
  showLeaveConfirm.value = true
  return false
}

function resolveLeave(allowed) {
  showLeaveConfirm.value = false
  const action = leaveAction
  leaveAction = null
  if (allowed && action) action()
}

function navigate(value) {
  mobileOpen.value = false
  if (value === current.value) return
  if (canLeave(() => { current.value = value })) current.value = value
}

function syncLocation(event) {
  const requested = window.location.hash
  const key = hashView(requested)
  const destination = valid.includes(key) ? key : props.entryView
  if (destination !== current.value && !canLeave(() => {
    window.history.replaceState(null, '', requested)
    current.value = destination
    acceptedLocation = requested
  })) {
    const previous = event?.oldURL ? new URL(event.oldURL).hash : acceptedLocation
    window.history.replaceState(null, '', previous || '#dashboard')
    return
  }
  if (window.location.hash !== requested) return
  current.value = destination
  acceptedLocation = window.location.hash
}

const activeComponent = computed(() => VIEWS[current.value]?.comp ?? Dashboard)

const connection = computed(() => {
  const status = store.status
  if (store.lastError) return { tone: 'error', text: '无法连接后端' }
  if (status?.onebot?.connected) {
    const id = status.onebot.selfId
    return { tone: 'online', text: id ? '在线 · QQ ' + id : '云端与 QQ 在线' }
  }
  if (status?.cloudGateway || status?.clientEnabled) {
    return { tone: 'online', text: status.cloudGateway ? '云端大脑在线' : '私人伴侣在线', solo: status.qqEnabled === false }
  }
  return { tone: 'waiting', text: '等待连接' }
})

function applyToken() {
  saveToken(tokenInput.value.trim())
  showToken.value = false
  window.location.reload()
}

onMounted(async () => {
  window.addEventListener('hashchange', syncLocation)
  window.addEventListener('keydown', hotkeys)
  checkGc()
  gcTimer = window.setInterval(checkGc, 5 * 60 * 1000)
})

onUnmounted(() => {
  window.removeEventListener('hashchange', syncLocation)
  window.removeEventListener('keydown', hotkeys)
  if (gcTimer) window.clearInterval(gcTimer)
})

async function checkGc() {
  try {
    const status = await api.gcStatus()
    gcPending.value = status
    const key = status?.pending?.created_at || ''
    if (status?.pending && key !== gcDismissedKey.value) showGc.value = true
  } catch {
    // 记忆压缩确认是附加提示，后端不可用时不打扰使用
  }
}

function formatBytes(value) {
  const bytes = Number(value || 0)
  if (!bytes) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let size = bytes
  let index = 0
  while (size >= 1024 && index < units.length - 1) {
    size /= 1024
    index += 1
  }
  return `${size.toFixed(index >= 3 ? 2 : 1)} ${units[index]}`
}

function dismissGc() {
  gcDismissedKey.value = gcPending.value?.pending?.created_at || ''
  showGc.value = false
}

async function confirmGc() {
  gcBusy.value = true
  try {
    const result = await api.gcConfirm()
    if (result?.ok) {
      showGc.value = false
      gcPending.value = result
    }
  } finally {
    gcBusy.value = false
  }
}


</script>

<template>
  <div class="workspace" :class="{ night: dark }">
    <button v-if="mobileOpen" class="nav-scrim" aria-label="关闭导航" @click="mobileOpen = false" />
    <aside class="rail" :class="{ 'rail-open': mobileOpen }" aria-label="主导航">
      <button class="brand" @click="navigate('dashboard')">
        <img :src="appIcon" class="brand-mark" alt="" />
        <span>若叶睦<small>{{ ops ? '开发者运维台' : '静谧陪伴台' }}</small></span>
      </button>
      <button class="finder" @click="openSearch"><NavIcon name="search" :size="16" />查找功能与设置 <kbd>Ctrl K</kbd></button>
      <nav class="rail-links">
        <div v-for="group in groups" :key="group.key" class="rail-group">
          <button class="group-toggle" :aria-expanded="expandedKeys.has(group.key)" @click="toggleGroup(group.key)">
            {{ group.label }}<NavIcon name="chevron-down" :size="16" />
          </button>
          <div v-if="expandedKeys.has(group.key)">
            <a v-for="key in group.items" :key="key" :href="'#' + key" class="rail-link"
              :aria-current="activeLink === key ? 'page' : undefined" @click.prevent="navigate(key)">
              <NavIcon :name="key" />{{ pageLabel(key) }}
            </a>
          </div>
        </div>
      </nav>
      <a href="/companion" target="_blank" rel="noopener" class="rail-companion">
        打开伴侣聊天<NavIcon name="external" :size="16" />
      </a>
      <div class="rail-footer" role="status"><i :class="connection.tone" />{{ connection.text }}<span v-if="connection.solo">· 仅伴侣</span></div>
    </aside>
    <main class="workpane">
      <header class="topbar">
        <button class="tool mobile-menu" aria-label="展开导航" @click="mobileOpen = true"><NavIcon name="menu" /></button>
        <div class="breadcrumb"><span>{{ activeGroup?.label || cluster?.label }}</span><i>/</i><b>{{ pageLabel(current) }}</b></div>
        <div class="mode-switch" role="tablist" aria-label="工作区模式" @keydown.left.prevent="stepMode" @keydown.right.prevent="stepMode">
          <button v-for="mode in modes" :key="mode.key" role="tab" :data-mode="mode.key"
            :aria-pressed="store.workspaceMode === mode.key" :aria-selected="store.workspaceMode === mode.key"
            :tabindex="store.workspaceMode === mode.key ? 0 : -1" :title="mode.label + '模式'" :aria-label="mode.label + '模式'"
            @click="switchMode(mode.key)">
            <NavIcon :name="mode.key" :size="16" />{{ mode.label }}
          </button>
        </div>
        <div class="tools">
          <span v-if="store.status?.sleeping" class="sleep-label">睡眠中</span>
          <span v-if="store.status?.now" class="utility-meta">{{ store.status.now }}<template v-if="ops && store.status.memory?.db"> · rev {{ store.status.memory.db.revision }}</template></span>
          <button class="tool" title="查找功能与设置 (Ctrl K)" aria-label="查找功能与设置" @click="openSearch"><NavIcon name="search" /></button>
          <button class="tool" :title="dark ? '切换浅色模式' : '切换深色模式'" :aria-label="dark ? '切换浅色模式' : '切换深色模式'" @click="$emit('toggle-theme')"><NavIcon :name="dark ? 'sun' : 'moon'" /></button>
          <button class="tool token-button" :class="{ 'needs-token': store.lastError }" title="后台访问令牌" aria-label="后台访问令牌" @click="showToken = true">
            <NavIcon name="key" /><span v-if="ops || store.lastError">令牌</span>
          </button>
        </div>
      </header>
      <div ref="pageScroll" :key="current" class="page-scroll">
        <div v-if="!ops && opsOnly" class="ops-notice">
          当前正在查看运维页面 · 完整运维菜单可在右上角切换「开发者运维」
          <button @click="switchMode('ops')">切换至运维模式</button>
        </div>
        <nav v-if="cluster" class="subnav-bar" :aria-label="cluster.label">
          <a v-for="key in cluster.items" :key="key" :href="'#' + key" :aria-current="current === key ? 'page' : undefined"
            @click.prevent="navigate(key)"><NavIcon :name="key" :size="16" />{{ tabLabels[key] || VIEWS[key].label }}</a>
        </nav>
        <component :is="activeComponent" :key="current" v-bind="activeComponent === JournalView ? { mode: current } : {}" @finished="navigate('dashboard')" />
      </div>
    </main>
  </div>
  <n-modal v-model:show="showSearch" preset="card" title="查找功能与设置" :class="['search-dialog', { night: dark }]" @after-enter="focusSearch">
    <input ref="searchInput" v-model="searchText" class="search-input" placeholder="输入页面名称、功能或配置键"
      aria-label="查找功能与设置" @keydown.down.prevent="stepResult(1)" @keydown.up.prevent="stepResult(-1)" @keydown.enter.prevent="choose(results[selectedResult])" />
    <p v-if="searchError" role="alert">设置索引加载失败：{{ searchError }} <n-button text @click="openSearch">重试</n-button></p>
    <div class="command-list">
      <button v-for="(hit, index) in results" :id="'hit-' + index" :key="hit.href" :class="{ picked: index === selectedResult }" @click="choose(hit)">
        <span>{{ hit.label }}</span><small>{{ hit.trail }}</small>
      </button>
      <n-empty v-if="!results.length" :description="searchBusy ? '正在读取设置索引' : '没有匹配的功能或设置'" />
    </div>
  </n-modal>

  <n-modal v-model:show="showToken" preset="card" title="后台访问令牌" style="max-width: 460px">
    <n-p>
      如果 <span class="mono">.env</span> 里设置了 <span class="mono">MUTSUMI_ADMIN_TOKEN</span>，
      这里需要填同样的值。留空表示后端未启用鉴权。
    </n-p>
    <n-input
      v-model:value="tokenInput"
      type="password"
      show-password-on="click"
      placeholder="X-Admin-Token"
      @keyup.enter="applyToken"
    />
    <template #footer>
      <n-space justify="end">
        <n-button @click="showToken = false">取消</n-button>
        <n-button type="primary" @click="applyToken">保存并刷新</n-button>
      </n-space>
    </template>
  </n-modal>

  <n-modal
    v-model:show="showGc"
    preset="card"
    title="记忆包已超过上限，需要确认压缩"
    style="max-width: 560px"
  >
    <n-space vertical size="medium">
      <n-alert type="warning" :show-icon="true">
        当前活跃记忆包 {{ gcPending?.active ?? '—' }} 个；
        数据库 {{ formatBytes(gcPending?.storageBytes) }} / 预算 {{ formatBytes(gcPending?.budgetBytes) }}。
        在你确认之前，新记忆包会继续保存，不会因为超过预算被丢弃。
      </n-alert>
      <n-text depth="3" style="font-size: 13px; line-height: 1.8">
        确认后，系统会按语义分组，把很久以前、低重要度、未被固定且很少被使用的记忆包
        交给归纳模型逐组重读。原包只归档、不删除，原始对话冷库也会保留；
        被合并的细节不会再参与日常检索。
      </n-text>
      <n-space v-if="gcPending?.pending?.groups?.length" vertical size="small">
        <n-text strong style="font-size: 13px">计划压缩 {{ gcPending.pending.groups.length }} 组</n-text>
        <n-card v-for="(group, index) in gcPending.pending.groups" :key="index" size="small">
          <n-text style="font-size: 12.5px">
            第 {{ index + 1 }} 组（{{ group.size }} 条）：
            {{ (group.titles || []).join('、') }}
          </n-text>
        </n-card>
      </n-space>
      <n-space justify="end">
        <n-button @click="dismissGc">稍后再说</n-button>
        <n-button type="primary" :loading="gcBusy" @click="confirmGc">
          确认整理并压缩
        </n-button>
      </n-space>
    </n-space>
  </n-modal>
  <n-modal :show="showLeaveConfirm" preset="card" title="有未保存的内容" style="max-width:440px" :mask-closable="false" @update:show="(v) => { if (!v) resolveLeave(false) }">
    当前输入尚未保存。离开会放弃这些改动。
    <template #footer><n-space justify="end"><n-button @click="resolveLeave(false)">留下继续编辑</n-button><n-button type="warning" @click="resolveLeave(true)">放弃改动并离开</n-button></n-space></template>
  </n-modal>
</template>
