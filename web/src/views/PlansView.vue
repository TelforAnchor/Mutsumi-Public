<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'
import { useUnsavedChanges } from '../useUnsavedChanges'

const { loading, run, notify } = useAsync()
const plans = ref([])
const reminders = ref([])
const historicalReminders = ref([])
const form = reactive({ title: '', steps: '', cadence_hours: 24 })
const reminderForm = reactive({ text: '', at: '', wake: false })
const reminderPlan = ref(null)
const statusFilter = ref('active')
const historyPlan = ref(null)
const changes = ref([])
const semantic = ref(null)
const reviewBusy = ref(false)
const semanticSelected = ref([])
function reviewResult(id) { return semantic.value?.results?.find((item) => item.plan_id === id) }
async function previewSemantic() {
  reviewBusy.value = true
  try {
    const result = await run(() => api.plans.reviewPreview(true))
    if (result) { semantic.value = result; semanticSelected.value = [] }
  } finally { reviewBusy.value = false }
}
async function applySemantic() {
  const result = await run(() => api.plans.reviewApply(semantic.value.review_id, semanticSelected.value), { success: '已核对所选建议；变更依据可在历史中查看' })
  if (result) { semanticSelected.value = []; await load() }
}
const showDuplicates = ref(false)
const duplicates = ref([])
const selectedPlans = ref([])
const editing = ref(null)
const editForm = reactive({ title: '', steps: '', cadence_hours: 24 })
const editBaseline = ref('')
useUnsavedChanges(() => Boolean(form.title || form.steps || reminderForm.text || reminderForm.at
  || (editing.value && JSON.stringify(editForm) !== editBaseline.value)))

const STATUS = { active: '进行中', done: '已完成', paused: '已暂停', cancelled: '已取消' }
const visiblePlans = computed(() => plans.value.filter((p) => statusFilter.value === 'all' || p.status === statusFilter.value))
const planOptions = computed(() => plans.value.filter((p) => p.status === 'active' && p.check_enabled).map((p) => ({ label: p.title, value: p.id })))

const activeCount = computed(() => plans.value.filter((plan) => plan.status === 'active').length)

async function load() {
  await run(async () => {
    const payload = await api.plans.list(true)
    plans.value = payload.items
    semantic.value = await api.plans.reviewState()
    reminders.value = payload.reminders
    historicalReminders.value = payload.historicalReminders || []
  })
}

async function createPlan() {
  if (!form.title.trim()) {
    notify('先写计划内容', 'warning')
    return
  }
  const steps = form.steps
    .split('\n')
    .map((line) => line.trim())
    .filter(Boolean)
  const result = await run(
    () => api.plans.create({ title: form.title.trim(), steps, cadence_hours: form.cadence_hours }),
    { success: '计划已记下' },
  )
  if (result === undefined) return
  if (result.existing) {
    notify('已有同名计划，未重复新建。请查看全部历史后重新开始，或修改新计划名称。', 'warning')
    await load()
    return
  }
  form.title = ''
  form.steps = ''
  await load()
}

async function toggleStatus(plan) {
  const next = plan.status === 'active' ? 'done' : 'active'
  await run(() => api.plans.update(plan.id, { status: next, check_enabled: next === 'active', expected_revision: plan.revision }), {
    success: next === 'done' ? '已完成' : '重新进行',
  })
  await load()
}

function openEdit(plan) {
  editing.value = plan
  editForm.title = plan.title
  editForm.steps = plan.steps.join('\n')
  editForm.cadence_hours = plan.cadence_hours
  editBaseline.value = JSON.stringify(editForm)
}

async function saveEdit() {
  if (!editing.value) return
  const steps = editForm.steps.split('\n').map((line) => line.trim()).filter(Boolean)
  const result = await run(
    () =>
      api.plans.update(editing.value.id, {
        title: editForm.title.trim(),
        steps,
        cadence_hours: editForm.cadence_hours,
        expected_revision: editing.value.revision,
      }),
    { success: '已保存' },
  )
  if (result === undefined) return
  editing.value = null
  await load()
}

async function removePlan(plan) {
  await run(() => api.plans.update(plan.id, { status: 'cancelled', expected_revision: plan.revision }), { success: '已取消，历史保留' })
  await load()
}

async function toggleCheck(plan) {
  await run(() => api.plans.update(plan.id, { check_enabled: !plan.check_enabled, expected_revision: plan.revision }), { success: '提醒偏好已更新' })
  await load()
}

async function openHistory(plan) {
  const data = await run(() => api.plans.history(plan.id))
  if (!data) return
  changes.value = data.items
  historyPlan.value = plan
}

async function undoLast() {
  if (!historyPlan.value) return
  const result = await run(() => api.plans.undo(historyPlan.value.id, historyPlan.value.revision), { success: '已撤销最近一次修改' })
  if (result === undefined) return
  historyPlan.value = null
  await load()
}

async function openDuplicates() {
  const data = await run(() => api.plans.duplicates())
  if (!data) return
  duplicates.value = data.items
  selectedPlans.value = []
  showDuplicates.value = true
}

function selectCandidate(id, checked) {
  selectedPlans.value = checked ? [...selectedPlans.value, id] : selectedPlans.value.filter((v) => v !== id)
}

async function finishSelected() {
  const selected = duplicates.value.flatMap((g) => g.plans).filter((p) => selectedPlans.value.includes(p.id))
  if (!selected.length) return
  const result = await run(() => api.plans.reconcile(selected.map((p) => ({ id: p.id, expected_revision: p.revision }))), { success: '已完成所选事项，历史记录保留' })
  if (result === undefined) return
  showDuplicates.value = false
  await load()
}

async function addReminder() {
  if (!reminderForm.text.trim() || !reminderForm.at) {
    notify('请填写提醒内容和时间', 'warning')
    return
  }
  const result = await run(
    () =>
      api.plans.addReminder({
        text: reminderForm.text.trim(),
        at: new Date(reminderForm.at).toISOString(),
        plan_id: reminderPlan.value,
        wake: reminderForm.wake,
      }),
    { success: '提醒已加入' },
  )
  if (result === undefined) return
  reminderForm.text = ''
  reminderForm.at = ''
  reminderForm.wake = false
  reminderPlan.value = null
  await load()
}

async function removeReminder(item) {
  await run(() => api.plans.removeReminder(item.id), { success: '已删除提醒' })
  await load()
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>计划</h2>
      <n-space align="center">
        <n-tag :bordered="false">进行中 {{ activeCount }}</n-tag>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0">
      到期计划会作为主动关心的话题；她会遵守空闲、冷却与未回应限制，发送成功后更新检查时间。聊天里说“明天下午三点提醒我交稿”会自动进提醒队列。
    </p>

    <div class="plan-editors" style="margin-bottom: 16px">
      <n-card size="small" title="新计划">
        <n-space vertical size="small">
          <n-input v-model:value="form.title" placeholder="计划内容，如：这周把设计稿画完" />
          <n-input
            v-model:value="form.steps"
            type="textarea"
            :rows="3"
            placeholder="拆分步骤，一行一步（可留空）"
          />
          <n-space align="center">
            <n-text depth="3">每</n-text>
            <n-input-number v-model:value="form.cadence_hours" :min="1" :max="720" style="width: 120px" />
            <n-text depth="3">小时问一次进度</n-text>
            <n-button type="primary" size="small" @click="createPlan">记下</n-button>
          </n-space>
        </n-space>
      </n-card>

      <n-card size="small" title="提醒">
        <n-space vertical size="small">
          <n-input v-model:value="reminderForm.text" placeholder="提醒内容，如：交稿" />
          <input
            v-model="reminderForm.at"
            type="datetime-local"
            class="datetime-field"
          />
          <label><input type="checkbox" v-model="reminderForm.wake" /> 睡眠中也准时提醒（默认醒来补发）</label>
          <n-space><n-button size="small" type="primary" @click="addReminder">加入提醒</n-button></n-space>
          <n-select v-model:value="reminderPlan" :options="planOptions" clearable placeholder="可选：关联计划，完成后自动停止提醒" />
          <n-divider style="margin: 4px 0" />
          <n-empty v-if="!reminders.length" description="没有待发的提醒" style="padding: 8px 0" />
          <n-space v-for="item in reminders" :key="item.id" justify="space-between" align="center">
            <n-text style="font-size: 13px">{{ item.at.slice(5, 16) }} · {{ item.text }}{{ item.wake ? " · 睡眠中也提醒" : "" }}</n-text>
            <n-button size="tiny" quaternary type="error" @click="removeReminder(item)">删</n-button>
          </n-space>
          <details v-if="historicalReminders.length">
            <summary>历史私聊提醒（{{ historicalReminders.length }}）</summary>
            <p v-for="(item, i) in historicalReminders" :key="i">{{ item.at }} · {{ item.text }}</p>
          </details>
        </n-space>
      </n-card>
    </div>

    <n-card size="small" title="计划与对话核对" style="margin-bottom:16px">
      <n-space vertical>
        <n-text depth="3">新对话的可靠证据会自动核对。历史积压先给建议，确认后才更新；循环事项只记录本次完成。</n-text>
        <n-space>
          <n-button :loading="reviewBusy" @click="previewSemantic">复盘历史（只生成建议）</n-button>
          <n-button v-if="semanticSelected.length" type="primary" @click="applySemantic">确认所选建议</n-button>
          <n-text depth="3">{{ semantic?.error || semantic?.skipped || (semantic?.success_at ? `最近核对：${semantic.success_at}` : semantic?.status === 'reviewed' ? '已有核对建议' : semantic?.status === 'running' ? '正在核对' : '尚未运行') }}</n-text>
        </n-space>
        <div v-for="item in semantic?.updates || []" :key="item.plan_id">
          <n-checkbox :checked="semanticSelected.includes(item.plan_id)" :disabled="reviewResult(item.plan_id)?.applied || ['uncertain', 'subtask'].includes(item.scope)" @update:checked="(checked) => { semanticSelected = checked ? [...semanticSelected, item.plan_id] : semanticSelected.filter((id) => id !== item.plan_id) }">
            {{ plans.find((plan) => plan.id === item.plan_id)?.title || `计划 #${item.plan_id}` }} · {{ reviewResult(item.plan_id)?.applied ? '已应用' : '建议' }}：{{ item.scope === 'occurrence' ? '本次完成' : item.status === 'done' ? '完成' : STATUS[item.status] }} · {{ item.occurred_on }}
          </n-checkbox>
          <div>{{ item.reason }} {{ item.requires_confirmation ? '（需要确认）' : '' }}</div>
          <div v-if="reviewResult(item.plan_id)" class="muted">{{ reviewResult(item.plan_id).reason }}</div>
          <div v-if="['uncertain', 'subtask'].includes(item.scope)" class="muted">范围尚不明确，请通过对话澄清或在下方手动处理。</div>
          <div v-for="quote in item.evidence" :key="quote.message_id" class="muted">#{{ quote.message_id }}：{{ quote.quote }}</div>
        </div>
      </n-space>
    </n-card>
    <n-card size="small" title="我的计划">
      <n-button size="small" style="margin-bottom:12px;margin-right:12px" @click="openDuplicates">核对重复事项</n-button>
      <n-radio-group v-model:value="statusFilter" size="small" style="margin-bottom:12px">
        <n-radio-button value="active">进行中</n-radio-button>
        <n-radio-button value="done">已完成</n-radio-button>
        <n-radio-button value="all">全部历史</n-radio-button>
      </n-radio-group>
      <n-empty v-if="!plans.length" description="还没有计划，上面加一条" style="padding: 20px 0" />
      <n-table v-else :single-line="false" size="small">
        <thead>
          <tr>
            <th>计划</th>
            <th style="width: 140px">步骤</th>
            <th style="width: 110px">状态</th>
            <th style="width: 150px">下次检查</th>
            <th style="width: 210px">操作</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="plan in visiblePlans" :key="plan.id">
            <td>{{ plan.title }}</td>
            <td>
              <n-text depth="3" style="font-size: 12.5px">{{ plan.steps.length }} 步</n-text>
            </td>
            <td>{{ STATUS[plan.status] || plan.status }}<div v-if="!plan.check_enabled" class="muted">不主动提醒</div></td>
            <td>{{ plan.check_at.slice(5, 16) }}</td>
            <td>
              <n-space size="small">
                <n-button size="tiny" @click="openEdit(plan)">改</n-button>
                <n-button size="tiny" @click="toggleStatus(plan)">
                  {{ plan.status === 'active' ? '完成' : '重新开始' }}
                </n-button>
                <n-button v-if="plan.status === 'active'" size="tiny" @click="toggleCheck(plan)">{{ plan.check_enabled ? '停止提醒' : '恢复提醒' }}</n-button>
                <n-button size="tiny" @click="openHistory(plan)">依据与撤销</n-button>
                <n-popconfirm @positive-click="removePlan(plan)">
                  <template #trigger>
                    <n-button size="tiny" quaternary type="error">取消</n-button>
                  </template>
                  取消这条计划？关联提醒会停止，历史记录保留。
                </n-popconfirm>
              </n-space>
            </td>
          </tr>
        </tbody>
      </n-table>
    </n-card>

    <n-drawer :show="Boolean(historyPlan)" :width="560" @update:show="(v) => { if (!v) historyPlan = null }">
      <n-drawer-content title="计划变更依据" closable>
        <n-button v-if="changes.length" size="small" :loading="loading" @click="undoLast">撤销最近一次修改</n-button>
        <n-empty v-if="!changes.length" description="此计划尚无新版变更记录，旧数据仍保留" />
        <div v-for="change in changes" :key="change.id" class="log-entry">
          <div class="muted">{{ change.created_at }} · {{ change.source_ref }}</div>
          <div>{{ change.quote || '网页手动修改' }}</div>
          <div>{{ STATUS[JSON.parse(change.before_json).status] }} → {{ STATUS[JSON.parse(change.after_json).status] }}</div>
        </div>
      </n-drawer-content>
    </n-drawer>

    <n-drawer v-model:show="showDuplicates" :width="620">
      <n-drawer-content title="历史计划核对" closable>
        <p class="page-hint">下面是主题相似的候选，并非已确认重复。请核对事件范围，再勾选确实已完成的事项。不会自动合并或删除。</p>
        <n-empty v-if="!duplicates.length" description="暂无需要核对的候选" />
        <n-card v-for="group in duplicates" :key="group.topic" :title="group.topic" size="small" style="margin-bottom:14px">
          <div v-for="plan in group.plans" :key="plan.id" style="margin-bottom:8px">
            <n-checkbox v-if="plan.status === 'active'" :checked="selectedPlans.includes(plan.id)" @update:checked="(checked) => selectCandidate(plan.id, checked)">{{ plan.title }}</n-checkbox>
            <n-text v-else>{{ plan.title }}</n-text>
            <span class="muted"> · {{ STATUS[plan.status] }}</span>
          </div>
          <div v-for="evidence in group.evidence" :key="evidence.id" class="log-entry">
            <div class="muted">{{ evidence.iso }} · 用户原话线索</div>{{ evidence.content }}
          </div>
        </n-card>
        <n-popconfirm @positive-click="finishSelected">
          <template #trigger><n-button type="primary" :disabled="!selectedPlans.length" :loading="loading">将所选 {{ selectedPlans.length }} 项标为完成</n-button></template>
          确认这些事项均已完成？关联提醒将停止，可在变更历史撤销。
        </n-popconfirm>
      </n-drawer-content>
    </n-drawer>

    <n-modal
      :show="Boolean(editing)"
      preset="card"
      title="修改计划"
      style="max-width: 560px"
      @update:show="(value) => { if (!value) editing = null }"
    >
      <n-space vertical size="small">
        <n-input v-model:value="editForm.title" placeholder="计划内容" />
        <n-input v-model:value="editForm.steps" type="textarea" :rows="4" placeholder="一行一步" />
        <n-space align="center">
          <n-text depth="3">每</n-text>
          <n-input-number v-model:value="editForm.cadence_hours" :min="1" :max="720" style="width: 120px" />
          <n-text depth="3">小时问一次</n-text>
        </n-space>
        <n-space justify="end">
          <n-button @click="editing = null">取消</n-button>
          <n-button type="primary" @click="saveEdit">保存</n-button>
        </n-space>
      </n-space>
    </n-modal>
  </div>
</template>

<style scoped>
.plan-editors { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.datetime-field {
  padding: 7px 11px;
  border-radius: 10px;
  border: 1px solid var(--line-strong);
  background: var(--surface);
  color: var(--ink);
  font: inherit;
}
@media (max-width: 900px) { .plan-editors { grid-template-columns: minmax(0, 1fr); } }
</style>
