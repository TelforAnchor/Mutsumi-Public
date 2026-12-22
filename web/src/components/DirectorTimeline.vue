<script setup>
import { computed, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'
import { autonomyStatusLabel } from '../autonomyStatus'

const props = defineProps({ plan: { type: Object, default: null } })
const emit = defineEmits(['updated'])
const { loading, run } = useAsync()
const expanded = ref(false)
const domains = {
  music: '音乐', garden: '园艺', school: '校园', neighborhood: '街区', home: '家中', quiet_thought: '随想',
}
const episodes = computed(() => props.plan?.daily_episodes || [])
const stages = { frozen: '已冻结', current: '进行中', future: '待发生' }
const availability = { sleeping: '熟睡', busy: '专注中', break: '休息', free: '空闲' }
const actions = {
  album_keep: '私下收藏', album_recall: '翻看相册', interest: '个人兴趣', pass: '跳过', defer: '稍后再看', capture_note: '记下小事', read_glance: '浏览资料',
  read_full: '完整阅读', post_brief: '发布短动态', post_image: '发布图文',
  contact_brief: '简短联系', contact_full: '主动联系',
}
const rows = computed(() => props.plan?.timeline || [])
const past = computed(() => rows.value.filter(phase => phase.stage === 'frozen').length)
const visibleRows = computed(() => expanded.value ? rows.value : rows.value.filter(phase => phase.stage !== 'frozen'))
const canRegenerate = computed(() => props.plan?.director_enabled && props.plan.director_status !== 'manual'
  && rows.value.some(phase => phase.stage === 'future'))
const decision = computed(() => props.plan?.last_autonomy)
const decisionLabel = computed(() => [
  actions[decision.value?.action],
  autonomyStatusLabel(decision.value?.status),
].filter(Boolean).join(' · '))

async function regenerate() {
  if (!canRegenerate.value || loading.value) return
  if (await run(() => api.lifeTemplates.regenerate(props.plan.date))) emit('updated')
}
</script>

<template>
  <n-card v-if="plan" class="director-card" size="small" title="今日生活导演">
    <template #header-extra>
      <n-button size="small" :loading="loading" :disabled="!canRegenerate" @click="regenerate">重排未开始时段</n-button>
    </template>
    <p class="muted">
      {{ plan.date }} · {{ { drafted: '导演已起草', fallback: '采用本地日程', manual: '今日已手动编辑' }[plan.director_status] ||
        (plan.director_enabled ? '等待导演起草' : '生活导演已关闭') }}
    </p>
    <section v-if="episodes.length" class="episodes" aria-label="近期连载日常">
      <strong>近期连载日常</strong>
      <div class="episode-list">
        <article v-for="item in episodes" :key="item.id">
          <small>{{ domains[item.domain] || item.domain }} · 第 {{ item.days_active }} 天</small>
          <strong>{{ item.title }}</strong>
          <p>{{ item.current_beat || item.premise }}</p>
          <p v-if="item.open_thread" class="muted">接下来 · {{ item.open_thread }}</p>
          <p v-if="item.user_influence" class="influence">聊天影响 · {{ item.user_influence }}</p>
        </article>
      </div>
    </section>
    <div v-if="plan.day_theme" class="day-theme">
      <strong>当日基调</strong>
      <p>{{ plan.day_theme }}</p>
    </div>
    <n-alert type="info" :show-icon="false" title="统一自主检定">
      无固定 12h 强制阅读。LLM 权衡阅读、发动态、延后或跳过，课中采取软克制。配图优先使用已发生的生活瞬间。
      <div class="autonomy-line">
        <span v-if="decision">最近检定 · {{ decisionLabel }}<template v-if="decision.at"> · {{ decision.at.slice(0, 16).replace('T', ' ') }}</template></span>
        <span v-else>暂无检定记录</span>
        <span>阅读冷却 {{ plan.cooldowns?.reading_minutes ?? '—' }} 分钟 · 动态冷却 {{ plan.cooldowns?.moments_minutes ?? '—' }} 分钟</span>
      </div>
      <div v-if="decision?.reason" class="muted">{{ decision.reason }}</div>
      <div v-if="decision?.execution_reason">{{ decision.execution_reason }}</div>
    </n-alert>
    <dl class="director-context">
      <div><dt>天气与时令种子</dt><dd>{{ [plan.seasonal_seeds?.weather, plan.seasonal_seeds?.seasonal?.detail].filter(Boolean).join(' · ') || '暂无种子' }}</dd></div>
      <div><dt>近 7 天去重</dt><dd>{{ Object.entries(plan.repeated_categories || {}).map(([category, days]) => `${category} ${days} 天`).join(' · ') || '暂无重复类别' }}</dd></div>
      <div><dt>未结线索</dt><dd>{{ plan.carryover_threads?.map(item => item.hook).join(' · ') || '暂无' }}</dd></div>
    </dl>
    <n-button v-if="past" size="small" quaternary :aria-expanded="expanded" @click="expanded = !expanded">
      {{ expanded ? '收起' : '展开' }} {{ past }} 个已冻结时段
    </n-button>
    <n-empty v-if="!rows.length" description="暂无生效日程" />
    <ol v-else class="director-timeline">
      <li v-for="phase in visibleRows" :key="phase.id" :data-stage="phase.stage" :class="{ highlight: phase.highlight }">
        <time>{{ phase.start }}–{{ phase.end }}</time>
        <div>
          <strong>{{ phase.activity }}</strong>
          <n-space size="small" class="phase-tags">
            <n-tag size="small" :type="phase.stage === 'current' ? 'success' : 'default'">{{ stages[phase.stage] }}</n-tag>
            <n-tag v-if="phase.location?.name" size="small">{{ phase.location.name }}</n-tag>
            <n-tag size="small">{{ availability[phase.availability] }}</n-tag>
            <n-tag v-if="phase.highlight" size="small" type="success">今日亮点</n-tag>
            <n-tag v-if="phase.photo_worthy && !phase.photo_cue" size="small" type="warning">适合配图</n-tag>
          </n-space>
          <p v-if="phase.detail">{{ phase.detail }}</p>
          <p v-if="phase.photo_cue" class="influence">可拍镜头 · {{ phase.photo_cue }}</p>
          <div v-if="phase.expanded_details?.length" class="details">
            <strong>已展开细节</strong>
            <p v-for="detail in phase.expanded_details" :key="detail">{{ detail }}</p>
          </div>
          <p v-if="phase.micro_hook" class="muted">小钩子 · {{ phase.micro_hook }}</p>
          <p v-if="!phase.director_drafted && (phase.outcome || phase.feeling)" class="muted">{{ [phase.outcome, phase.feeling].filter(Boolean).join(' · ') }}</p>
        </div>
      </li>
    </ol>
  </n-card>
</template>

<style scoped>
.director-card { margin-bottom: 16px; }
.episodes { margin-bottom: 16px; }
.episode-list { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 200px), 1fr)); gap: 10px; margin-top: 6px; }
.episode-list article, .details { border-radius: 8px; padding: 10px 12px; background: rgba(75, 138, 102, .08); overflow-wrap: anywhere; }
.episode-list small { display: block; color: var(--muted); }
.episode-list p { margin: 4px 0 0; }
.influence { color: #418463; }
.details { margin-top: 8px; font-size: .94em; }
.director-timeline li:not(.highlight) { padding-block: 7px; }
.director-timeline li.highlight { border-left-color: #65a781; }
.day-theme { margin-bottom: 12px; padding: 10px 12px; border-left: 3px solid #4b8a66; background: rgba(75, 138, 102, .10); border-radius: 0 8px 8px 0; }
.day-theme p, .director-timeline p { white-space: pre-wrap; overflow-wrap: anywhere; }
.day-theme p { margin: 4px 0 0; }
.autonomy-line { display: flex; flex-wrap: wrap; gap: 4px 16px; margin-top: 6px; font-weight: 600; }
.director-context { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 180px), 1fr)); gap: 12px; }
.director-context dt { font-weight: 600; }
.director-context dd { margin: 4px 0 0; overflow-wrap: anywhere; }
.director-timeline { list-style: none; padding: 0; margin: 8px 0 0; }
.director-timeline li { display: grid; grid-template-columns: 92px minmax(0, 1fr); gap: 8px; border-left: 3px solid var(--line); padding: 12px; }
.director-timeline li[data-stage="current"] { border-left-color: #4b8a66; background: rgba(75, 138, 102, .10); border-radius: 0 8px 8px 0; }
.director-timeline li[data-stage="frozen"] { color: var(--muted); }
.director-timeline time { font-variant-numeric: tabular-nums; }
.director-timeline p { margin: 6px 0 0; }
.phase-tags { margin-top: 4px; }
.muted { color: var(--muted); }
@media (max-width: 480px) { .director-timeline li { grid-template-columns: 1fr; gap: 4px; } }
</style>
