<script setup>
import { computed, onMounted, ref } from 'vue'
import { NCheckboxGroup } from 'naive-ui'
import { api } from '../api'
import SchoolJourney from '../components/SchoolJourney.vue'
import DirectorTimeline from '../components/DirectorTimeline.vue'
import { useAsync } from '../useAsync'

const { loading, run, notify } = useAsync()
const items = ref([])
const selected = ref('')
const draft = ref(null)
const dayPlan = ref(null)
const options = ref({ moods: {}, families: {} })
const versions = ref([])
const creating = ref(false)
const inheritedOutcomes = ref({})
const editingToday = ref(false)
const todayDraft = ref([])
const todayRevision = ref('')
const todayEditable = ref([])
const clone = (value) => JSON.parse(JSON.stringify(value))
const uid = () => `custom_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`
const weekdays = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'].map((value, i) => ({ value, label: ['一', '二', '三', '四', '五', '六', '日'][i] }))
const moodOptions = computed(() => Object.entries(options.value.moods).map(([value, item]) => ({ value, label: item.label })))
const current = computed(() => items.value.find((item) => item.id === selected.value))
const adjustments = computed(() => (dayPlan.value?.adjustments || []).map((item) => ({ ...item, detail: JSON.parse(item.payload) })))

function edit(payload) {
  draft.value = clone(payload)
  inheritedOutcomes.value = {}
  for (const phase of draft.value.phases || []) {
    // 展开现有结果库供编辑，保留所有其他扩展字段及稳定阶段标识。
    if (!phase.outcomes) {
      phase.outcomes = clone(options.value.families[phase.family]?.results || [{ id: uid(), text: '{event}结束了。', moods: ['calm'] }])
      inheritedOutcomes.value[phase.id] = JSON.stringify(phase.outcomes)
    }
  }
}
async function choose(id) {
  selected.value = id
  creating.value = false
  const item = items.value.find((entry) => entry.id === id)
  if (!item) return
  edit(item.draft || item.published)
  versions.value = (await api.lifeTemplates.versions(id)).items || []
}
async function load({ reloadEditor = false } = {}) {
  await run(async () => {
    const [templates, settings, plan] = await Promise.all([api.lifeTemplates.list(), api.lifeTemplates.options(), api.lifeTemplates.dayPlan()])
    items.value = templates.items || []
    options.value = settings
    dayPlan.value = plan
    if (!selected.value && !creating.value && items.value.length) await choose(items.value[0].id)
    else if (reloadEditor && current.value) await choose(selected.value)
  })
}
function toPayload() {
  const value = clone(draft.value)
  for (const phase of value.phases) {
    if (inheritedOutcomes.value[phase.id] === JSON.stringify(phase.outcomes)) delete phase.outcomes
  }
  return value
}
async function saveDraft() {
  const result = await run(() => creating.value ? api.lifeTemplates.create(toPayload()) : api.lifeTemplates.draft(selected.value, toPayload()), { success: creating.value ? '已建立模板' : '已保存草稿，尚未发布' })
  if (!result?.ok) return
  selected.value = draft.value.id
  creating.value = false
  await load({ reloadEditor: true })
}
async function publish() {
  const saved = await run(() => api.lifeTemplates.draft(selected.value, toPayload()))
  if (!saved?.ok) return
  const result = await run(() => api.lifeTemplates.publish(selected.value), { success: '已发布；之后尚未生成的日期生效，今日经历保留' })
  if (result?.ok) await load({ reloadEditor: true })
}
async function restore(version) {
  const result = await run(() => api.lifeTemplates.restore(selected.value, version), { success: '已恢复为草稿；确认后可发布' })
  if (result?.ok) await load({ reloadEditor: true })
}
async function toggle() {
  await run(() => api.lifeTemplates.enabled(selected.value, !current.value.enabled), { success: '已更新' })
  await load()
}
async function remove() {
  const result = await run(() => api.lifeTemplates.remove(selected.value), { success: '已删除，历史日程与修改记录保留' })
  if (!result?.ok) return
  selected.value = ''
  draft.value = null
  await load()
}
function addPhase() {
  draft.value.phases.push({ id: uid(), start: '09:00', end: '10:00', label: '', events: [''], outcomes: [{ id: uid(), text: '', moods: ['calm'] }] })
}
function create() {
  creating.value = true
  selected.value = ''
  versions.value = []
  draft.value = { id: uid(), name: '新日程', days: ['mon', 'tue', 'wed', 'thu', 'fri'], weight: 1, phases: [] }
  addPhase()
}
function movePhase(index, offset) {
  const target = index + offset
  if (target < 0 || target >= draft.value.phases.length) return
  const phase = draft.value.phases.splice(index, 1)[0]
  draft.value.phases.splice(target, 0, phase)
}
function copyPhase(index) {
  const phase = clone(draft.value.phases[index])
  const inherited = inheritedOutcomes.value[phase.id]
  phase.id = uid()
  if (inherited) inheritedOutcomes.value[phase.id] = inherited
  draft.value.phases.splice(index + 1, 0, phase)
}
function share(item) {
  const todayKey = ['sun', 'mon', 'tue', 'wed', 'thu', 'fri', 'sat'][new Date(`${dayPlan.value?.date}T00:00:00Z`).getUTCDay()]
  const eligible = (entry) => entry.enabled && (!entry.days?.length || entry.days.includes(todayKey))
  if (!eligible(item)) return '今天不参与抽取'
  const total = items.value.filter(eligible).reduce((sum, entry) => sum + entry.weight, 0)
  return `今天候选中约 ${(item.weight / total * 100).toFixed(1)}%`
}
function removePhase(index) {
  if (draft.value.phases.length === 1) return notify('至少保留一个阶段', 'warning')
  draft.value.phases.splice(index, 1)
}
function editToday() {
  todayDraft.value = clone(dayPlan.value.plan.phases)
  todayRevision.value = dayPlan.value.revision
  todayEditable.value = todayDraft.value.filter((phase) => phase.start > dayPlan.value.now.slice(11, 16)).map((phase) => phase.phase_id)
  editingToday.value = true
}
const futurePhases = computed(() => todayDraft.value.filter((phase) => todayEditable.value.includes(phase.phase_id)))
async function saveToday() {
  const phases = [...todayDraft.value].sort((a, b) => a.start.localeCompare(b.start))
  const result = await run(() => api.lifeTemplates.editToday(phases, todayRevision.value), { success: '仅今天的未来安排已修改，模板和已发生经历保留' })
  if (result?.ok) { editingToday.value = false; await load() }
}
function addTodayPhase() {
  const id = uid()
  todayEditable.value.push(id)
  todayDraft.value.push({ phase_id: id, start: '23:00', end: '24:00', label: '', event: '', result_text: '', mood_label: '', mood_text: '' })
}
const bookings = computed(() => {
  const byGroup = new Map()
  for (const item of dayPlan.value?.appointments?.active || []) {
    if (!byGroup.has(item.group)) byGroup.set(item.group, [])
    byGroup.get(item.group).push(item)
  }
  return Array.from(byGroup.entries())
})
async function changeSync(value) {
  await run(() => api.config.save({ life_appointments_enabled: value }))
  await load()
}
async function cancelBooking(group) {
  await run(() => api.lifeTemplates.cancelAppointment(group), { success: '后续时段已恢复' })
  await load()
}
const selectedThread = ref(null)
const change = ref({})
function openThread(item, action) {
  selectedThread.value = item
  change.value = { action, progress: item.progress, remaining: item.remaining, activity: item.title,
    start: item.start.slice(0, 16), end: item.end.slice(0, 16), place: '' }
}
async function updateThread(item, action) {
  const result = await run(() => api.lifeTemplates.editShared(item.id, { ...change.value, rev: item.rev, action }),
    { success: '共同事项已更新' })
  if (result?.ok) { selectedThread.value = null; await load() }
}
onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head"><h2>日程模板</h2><n-space><n-button size="small" @click="load()">刷新</n-button><n-button size="small" type="primary" @click="create">新建模板</n-button></n-space></div>
    <p class="page-hint">导演在作息锚点和校历上起草未来生活细节。模板权重影响当天采用哪组锚点。</p>
    <SchoolJourney :plan="dayPlan" @updated="load()" />
    <div class="schedule-layout">
      <n-card size="small" title="模板">
        <n-space vertical>
          <n-button v-for="item in items" :key="item.id" block :type="selected === item.id ? 'primary' : 'default'" @click="choose(item.id)">{{ item.name }} · 权重 {{ item.weight }}{{ item.enabled ? '' : '（停用）' }}{{ item.draftDirty ? ' · 草稿' : '' }} · {{ share(item) }}</n-button>
        </n-space>
      </n-card>
      <n-card size="small" :title="creating ? '建立日程' : '编辑日程'">
        <n-empty v-if="!draft" description="选择或新建一份日程" />
        <template v-else>
          <n-space style="margin-bottom: 16px" align="center">
            <n-button :loading="loading" @click="saveDraft">{{ creating ? '建立模板' : '保存草稿' }}</n-button>
            <n-button v-if="!creating" type="primary" :loading="loading" @click="publish">保存并发布</n-button>
            <n-button v-if="current" @click="toggle">{{ current.enabled ? '停用' : '启用' }}</n-button>
            <n-popconfirm v-if="current" @positive-click="remove"><template #trigger><n-button type="error" quaternary>删除</n-button></template>删除此模板？已有的日程经历会保留。</n-popconfirm>
          </n-space>
          <n-form label-placement="top">
            <div class="schedule-fields"><n-form-item label="名称"><n-input v-model:value="draft.name" /></n-form-item><n-form-item label="选中概率权重"><n-input-number v-model:value="draft.weight" :min="1" :max="10000" /></n-form-item></div>
            <n-form-item label="适用星期（不选表示每天）"><n-checkbox-group v-model:value="draft.days"><n-space><n-checkbox v-for="day in weekdays" :key="day.value" :value="day.value">星期{{ day.label }}</n-checkbox></n-space></n-checkbox-group></n-form-item>
            <n-collapse accordion>
              <n-collapse-item v-for="(phase, index) in draft.phases" :key="phase.id" :name="phase.id" :title="`${phase.start}–${phase.end} · ${phase.label || `阶段 ${index + 1}`}${phase.enabled === false ? '（停用）' : ''}`">
              <template #header-extra><n-space size="small" @click.stop><n-switch :value="phase.enabled !== false" size="small" @update:value="phase.enabled = $event" /><n-button size="tiny" @click="movePhase(index, -1)">上移</n-button><n-button size="tiny" @click="movePhase(index, 1)">下移</n-button><n-button size="tiny" @click="copyPhase(index)">复制</n-button><n-button size="tiny" quaternary type="error" @click="removePhase(index)">移除</n-button></n-space></template>
              <div class="schedule-fields"><n-form-item label="开始"><input v-model="phase.start" type="time" class="schedule-time" /></n-form-item><n-form-item label="结束"><input v-if="phase.end !== '24:00'" v-model="phase.end" type="time" class="schedule-time" /><n-checkbox :checked="phase.end === '24:00'" @update:checked="phase.end = $event ? '24:00' : '23:00'">至当天结束</n-checkbox></n-form-item></div>
              <n-form-item label="阶段名称"><n-input v-model:value="phase.label" placeholder="例如放学后、练琴" /></n-form-item>
              <n-form-item label="日程内容（多条时当天选取其中一条）"><n-space vertical style="width: 100%"><n-input v-for="(_, i) in phase.events" :key="i" v-model:value="phase.events[i]" placeholder="例如照料阳台上的黄瓜"><template #suffix><n-button size="tiny" quaternary :disabled="phase.events.length < 2" @click="phase.events.splice(i, 1)">移除</n-button></template></n-input><n-button size="tiny" @click="phase.events.push('')">添加备选内容</n-button></n-space></n-form-item>
              <n-collapse v-if="phase.experiences"><n-collapse-item title="阶段经历（每日抽一条）"><n-input v-for="(_, i) in phase.experiences" :key="i" v-model:value="phase.experiences[i]" /></n-collapse-item></n-collapse>
              <n-collapse v-if="phase.feelings"><n-collapse-item title="独立抽取的阶段心情"><div v-for="item in phase.feelings" :key="item.id" class="schedule-fields"><n-input v-model:value="item.label" /><n-input v-model:value="item.text" /></div></n-collapse-item></n-collapse>
              <n-divider>可能结果与结束后的心情</n-divider><p v-if="inheritedOutcomes[phase.id]" class="page-hint">内置结果会按实际活动类型选择。修改下方结果或心情后，将优先采用你定制的这一组。</p>
              <n-collapse accordion>
              <n-collapse-item v-for="(outcome, i) in phase.outcomes" :key="outcome.id || i" :name="outcome.id || i" :title="`结果 ${i + 1} · ${outcome.text || '待填写'}`" class="schedule-outcome">
                <n-form-item label="结果"><n-input v-model:value="outcome.text" placeholder="例如练习比昨天顺利（可用 {event} 代指当天内容）" /></n-form-item>
                <n-form-item label="可能心情"><n-select v-model:value="outcome.moods" multiple :options="moodOptions" /></n-form-item>
                <div class="schedule-fields"><n-form-item label="自定义心情（选填，优先于上方标签）"><n-input v-model:value="outcome.mood_label" placeholder="例如松了一口气" /></n-form-item><n-form-item label="感受描述（选填）"><n-input v-model:value="outcome.mood_text" placeholder="例如终于把那一小节弹顺了" /></n-form-item></div>
                <n-button size="tiny" quaternary type="error" :disabled="phase.outcomes.length < 2" @click="phase.outcomes.splice(i, 1)">移除此结果</n-button>
              </n-collapse-item>
            </n-collapse>
              <n-button size="tiny" @click="phase.outcomes.push({ id: uid(), text: '', moods: ['calm'] })">添加可能结果</n-button>
            </n-collapse-item>
            </n-collapse>
            <n-button dashed block style="margin-top: 16px" @click="addPhase">添加时间阶段（按开始时间排列）</n-button>
          </n-form>
          <n-collapse style="margin-top: 18px">
<n-collapse-item title="恢复之前的编辑"><n-space vertical><n-button v-for="version in versions" :key="version.id" size="small" @click="restore(version.id)">{{ version.at }} · {{ version.reason }} · 恢复为草稿</n-button><n-empty v-if="!versions.length" description="保存后会保留历史版本" /></n-space></n-collapse-item>
            </n-collapse>
        </template>
      </n-card>
    </div>
    <n-card v-if="dayPlan?.appointments" title="共同约定" size="small" style="margin: 16px 0">
      <template #header-extra>
        <n-space align="center">
          <span>自动调整日程</span>
          <n-switch aria-label="共同约定自动调整日程" :value="dayPlan.appointments.enabled" :disabled="loading" @update:value="changeSync" />
        </n-space>
      </template>
      <p class="page-hint">可协调未来七天的活动。暂停释放后续时段，进度仍保留。关闭同步会保留已有日程并停用自动续接。</p>
      <n-alert v-if="dayPlan.current?.shared?.duty?.at" :show-icon="false" style="margin-bottom:12px">
        下项责任 · {{ dayPlan.current.shared.duty.event }} · {{ dayPlan.current.shared.duty.at.slice(11,16) }} 开始
        · 建议 {{ dayPlan.current.shared.duty.prepare.slice(11,16) }} 开始准备
      </n-alert>
      <div v-for="item in dayPlan.appointments.threads" :key="item.id" class="shared-entry">
        <n-space align="center">
          <strong>{{ item.title }}</strong><n-tag size="small">{{ item.state }}</n-tag>
          <n-text depth="3">{{ item.at.slice(5,16).replace('T',' ') }} 更新</n-text>
        </n-space>
        <div v-if="item.progress">进度 · {{ item.progress }}</div>
        <div v-if="item.remaining && !['完成','结束','取消'].includes(item.state)">待续 · {{ item.remaining }}</div>
        <n-text v-if="item.quote" depth="3">依据 · {{ item.quote.slice(0,90) }}</n-text>
        <div>{{ item.reason }} <span v-if="item.check && item.check < item.end && item.end > dayPlan.now"> · 下次考虑 {{ item.check.slice(5,16).replace('T',' ') }}</span></div>
        <n-space v-if="!['完成','结束','取消'].includes(item.state)" size="small">
          <n-button size="tiny" @click="openThread(item,'edit')">更正进度</n-button>
          <n-button v-if="item.undo" size="tiny" @click="updateThread(item,'undo')">撤销更正</n-button>
          <n-button size="tiny" @click="updateThread(item,'quiet')">{{ item.quiet ? '允许询问' : '先别催' }}</n-button>
          <n-button v-if="item.state !== '暂停'" size="tiny" @click="updateThread(item,'pause')">暂停</n-button>
          <n-button size="tiny" @click="openThread(item,'resume')">继续 / 改约</n-button>
          <n-popconfirm @positive-click="updateThread(item,'end')">
            <template #trigger><n-button size="tiny">结束</n-button></template>
            释放剩余时段，保留已经发生的记录？
          </n-popconfirm>
        </n-space>
      </div>
      <n-modal :show="!!selectedThread" preset="card" title="调整共同事项" style="width:min(480px,94vw)" @close="selectedThread=null" @mask-click="selectedThread=null">
        <n-space v-if="selectedThread" vertical>
          <template v-if="change.action === 'edit'">
            <n-input v-model:value="change.progress" placeholder="已经做到哪一步" :maxlength="180" />
            <n-input v-model:value="change.remaining" placeholder="剩下的事情" :maxlength="180" />
          </template>
          <template v-else>
            <n-text>用以下时段替换这件事剩余的安排，按服务器当地时间填写。</n-text>
            <n-input v-model:value="change.activity" placeholder="接下来要做什么" />
            <n-input v-model:value="change.place" placeholder="地点" />
            <label>开始 <input v-model="change.start" type="datetime-local"></label>
            <label>结束 <input v-model="change.end" type="datetime-local"></label>
          </template>
          <n-button type="primary" :loading="loading" @click="updateThread(selectedThread,change.action)">保存</n-button>
        </n-space>
      </n-modal>
      <p v-if="dayPlan.current?.scene_source === 'web'" class="page-hint">目前有后台场景覆盖。日程变动不会自动解除锁定，实际位置请在「角色状态」检查。</p>
      <div v-for="[group, slots] in bookings" :key="group" class="booking">
        <div>
          <div v-for="slot in slots" :key="slot.start" class="booking-line">
            <time>{{ slot.start.slice(5).replace('T', ' ') }}–{{ slot.end.slice(11) }}</time>
            <span>{{ slot.activity }} · {{ slot.location }}</span>
          </div>
        </div>
        <n-popconfirm @positive-click="cancelBooking(group)">
          <template #trigger><n-button size="small" :disabled="loading">撤销这组安排</n-button></template>
          仅撤销这组日程的剩余时段，保留过去的记录。待办和提醒不变。
        </n-popconfirm>
      </div>
      <p v-if="!bookings.length">暂无待赴的约定</p>
      <n-text v-if="dayPlan.appointments.last?.at" depth="3">最近处理 · {{ dayPlan.appointments.last.at.slice(5, 16).replace('T',' ') }} · {{ dayPlan.appointments.last.note }}</n-text>
    </n-card>
    <DirectorTimeline :plan="dayPlan" @updated="load()" />
    <n-card title="今日日程调整记录" size="small" style="margin-top: 16px">
      <div v-for="item in adjustments" :key="item.id" style="margin-bottom: 8px">
        {{ item.detail.start.slice(11, 16) }}–{{ item.detail.end.slice(11, 16) }} · {{ item.detail.activity }} · {{ item.detail.reason }}
        {{ item.status === 'active' ? '' : item.status === 'cancelled' ? '（已撤销或改期）' : '（已被后续编辑替代）' }}
      </div>
      <template #header-extra><n-button v-if="dayPlan?.plan" size="small" @click="editToday">仅修改今天的未来安排</n-button></template>
      <p v-if="!adjustments.length" class="page-hint">暂无调整记录。</p>
    </n-card>
    <n-modal v-model:show="editingToday" preset="card" title="仅修改今天 · 尚未开始的安排" style="max-width: 820px">
      <p class="page-hint">正在进行与已经结束的阶段已锁定。这里保存后立即影响今天后续生活；日程模板保留原样。</p>
      <n-form label-placement="top">
        <n-card v-for="phase in futurePhases" :key="phase.phase_id" size="small" style="margin-bottom: 12px">
          <div class="schedule-fields"><n-form-item label="开始"><input v-model="phase.start" type="time" class="schedule-time" /></n-form-item><n-form-item label="结束"><input v-if="phase.end !== '24:00'" v-model="phase.end" type="time" class="schedule-time" /><n-checkbox :checked="phase.end === '24:00'" @update:checked="phase.end = $event ? '24:00' : '23:00'">至当天结束</n-checkbox></n-form-item></div>
          <n-form-item label="阶段名称"><n-input v-model:value="phase.label" /></n-form-item>
          <n-form-item label="日程内容"><n-input v-model:value="phase.event" /></n-form-item>
          <n-form-item label="结束结果（模拟候选，未到时间不会生效）"><n-input v-model:value="phase.result_text" /></n-form-item>
          <div class="schedule-fields"><n-form-item label="结束后心情"><n-input v-model:value="phase.mood_label" /></n-form-item><n-form-item label="感受"><n-input v-model:value="phase.mood_text" /></n-form-item></div>
          <n-button size="tiny" type="error" quaternary @click="todayDraft.splice(todayDraft.indexOf(phase), 1)">移除此未来安排</n-button>
        </n-card>
        <n-space><n-button @click="addTodayPhase">添加未来安排</n-button><n-button :loading="loading" type="primary" @click="saveToday">保存到今天</n-button></n-space>
      </n-form>
    </n-modal>
  </div>
</template>

<style scoped>
.schedule-layout { display: grid; grid-template-columns: minmax(190px, 260px) minmax(0, 1fr); gap: 16px; align-items: start; }
.schedule-fields { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.schedule-time { padding: 7px 10px; border: 1px solid #aaa5; border-radius: 4px; background: transparent; color: inherit; width: 120px; }
.schedule-outcome { border: 1px solid #aaa3; border-radius: 6px; padding: 12px; margin-bottom: 10px; }
.schedule-layout :deep(.n-button__content) { white-space: normal; text-align: left; }
.schedule-layout :deep(.n-button--block) { height: auto; min-height: 38px; padding: 7px; }
@media (max-width: 900px) { .schedule-layout, .schedule-fields { grid-template-columns: 1fr; } }
</style>

<style scoped>
.shared-entry { display:grid; gap:7px; padding:14px 0; border-top:1px solid var(--border-color,#8883); overflow-wrap:anywhere; }
.shared-entry strong { font-size:16px; }
.booking, .booking-line { display: flex; gap: 8px 16px; align-items: baseline; flex-wrap: wrap; }
.booking { justify-content: space-between; padding: 12px 0; border-top: 1px solid var(--border-color, #8883); }
.booking-line { padding: 4px 0; }
.booking-line time { font-variant-numeric: tabular-nums; color: var(--accent); }
</style>
