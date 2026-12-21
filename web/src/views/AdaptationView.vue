<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import {
  NAlert, NButton, NCard, NEmpty, NForm, NFormItem, NInput, NModal,
  NPopconfirm, NSelect, NSpace, NSwitch, NTag,
} from 'naive-ui'
import { api } from '../api'
import { formatTime } from '../store'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const snapshot = ref({ items: [], history: [], frozen: false, domains: {} })
const notice = ref('')
const filter = ref('all')
const editorOpen = ref(false)
const editingId = ref('')
const form = reactive({ domain: 'communication', trigger: '', behavior: '', reason: '', activate: false, expected_revision: 1 })
const plan = ref(null)
const tiers = [{ value: 'habit', label: '相处习惯' }, { value: 'milestone', label: '阶段印记' }]
const items = computed(() => [...snapshot.value.items].reverse().filter((item) => filter.value === 'all' || item.status === filter.value ||
  item.tier === filter.value || (filter.value === 'history' && ['lost', 'faded'].includes(item.status))))
const history = computed(() => snapshot.value.history.slice(-12).reverse())
const activeCount = computed(() => snapshot.value.items.filter((item) => item.status === 'active').length)
const effectiveCount = computed(() => snapshot.value.items.filter((item) => item.effective).length)
const domains = computed(() => Object.entries(snapshot.value.domains).map(([value, label]) => ({ value, label })))
const statusNames = { lost: '已失去', faded: '已淡出', pending: '待审核', candidate: '待确认', active: '已启用', rejected: '已拒绝', revoked: '已停用' }
const reviewNames = { applied: '新习惯已生效', maintained: '已完成维护', running: '正在复盘', candidate: '已生成候选', unchanged: '未发现新习惯', error: '复盘失败', skipped: '暂未复盘' }
const actionNames = { organize: '整理习惯', auto_apply: '自动启用', decay: '自然淡出', restore: '恢复', delete: '删除', lock: '加锁', unlock: '解锁', main_arc: '主线结算', rollback: '主线回滚', corroborate: '补充依据', maintenance: '有据维护', undo_maintenance: '撤销维护', candidate: '产生候选', manual_create: '手动新增', apply: '启用', reject: '拒绝', revoke: '停用', edit: '编辑', undo_edit: '撤销编辑', freeze: '冻结复盘', unfreeze: '恢复复盘' }
const filters = [{ label: '全部', value: 'all' }, ...tiers, { value: 'history', label: '已失去与淡出历史' }, ...Object.entries(statusNames).map(([value, label]) => ({ value, label }))]
const validForm = computed(() => form.domain && form.trigger.trim() && form.behavior.trim() && form.reason.trim())

function epochTime(value) {
  return value ? new Date(value * 1000).toLocaleString('zh-CN', { hour12: false }) : '尚无记录'
}

async function fetchSnapshot() {
  snapshot.value = await api.adaptation.list()
}

async function load() {
  await run(fetchSnapshot)
}

async function setFrozen(value) {
  await run(async () => {
    await api.adaptation.freeze(value)
    await fetchSnapshot()
  })
}

async function review(scope) {
  await run(async () => {
    const result = await api.adaptation.review(scope)
    notice.value = result.reason || (result.status === 'candidate' ? '生成了一项候选，请查看依据后决定是否启用。' : '这次没有需要新增的习惯。')
    await fetchSnapshot()
  })
}

async function act(item, action) {
  await run(async () => {
    await api.adaptation.action(item.id, action, item.revision)
    await fetchSnapshot()
  })
}

function openEditor(item = null) {
  editingId.value = item?.id || ''
  Object.assign(form, {
    tier: item?.tier || 'habit', locked: item?.locked || false,
    domain: item?.domain || 'communication', trigger: item?.trigger || '', behavior: item?.behavior || '',
    reason: item?.reason || '由我在网页中指定的相处方式。', activate: false, expected_revision: item?.revision || 1,
  })
  editorOpen.value = true
}

async function save() {
  await run(async () => {
    const payload = { ...form, trigger: form.trigger.trim(), behavior: form.behavior.trim(), reason: form.reason.trim() }
    if (editingId.value) await api.adaptation.edit(editingId.value, payload)
    else await api.adaptation.create(payload)
    editorOpen.value = false
    notice.value = editingId.value ? '修改已保存。已启用的习惯会从下一轮对话起使用新内容。' : '新习惯已保存。'
    await fetchSnapshot()
  })
}

async function undoEdit(item) {
  await run(async () => {
    await api.adaptation.undoEdit(item.id, item.revision)
    notice.value = '已撤销这项习惯的上一次文字编辑，原始记忆保持完整。'
    await fetchSnapshot()
  })
}

async function maintain(action) {
  await run(async () => {
    await api.adaptation.maintain(action, snapshot.value.version)
    await fetchSnapshot()
  })
}

async function organize(apply = false) {
  await run(async () => {
    if (!apply) {
      plan.value = await api.adaptation.organize({ dry_run: true })
      return
    }
    const result = await api.adaptation.organize({ dry_run: false, expected_version: plan.value.version, operations: plan.value.operations })
    plan.value = null
    notice.value = `已整理 ${result.applied} 项，可在近期变更撤销。`
    await fetchSnapshot()
  })
}

onMounted(load)
</script>

<template>
  <section class="page habits">
    <NSpace vertical size="large">
      <div>
        <div class="page-head"><h2>相处习惯</h2></div>
        <p class="muted">共同经历形成候选，你也可以在这里直接修改相处方式。</p>
        <p class="muted">阶段印记随长期认识呈现，不占本轮习惯名额。{{ snapshot.auto_apply ? '新习惯通过复核后自动启用。' : '新习惯需要手动启用。' }}加锁后不参与自动维护、整理与淡出。</p>
      </div>
      <NSpace align="center" wrap>
        <NButton type="primary" :disabled="loading" @click="openEditor()">新增习惯</NButton>
        <NButton :loading="loading" :disabled="snapshot.frozen" @click="review('recent')">复盘近期经历</NButton>
        <NButton :disabled="loading || snapshot.frozen" @click="review('history')">从往期记忆复盘</NButton>
        <NButton :disabled="loading || snapshot.frozen" @click="organize()">整理习惯</NButton>
        <NButton :disabled="loading" @click="load">刷新</NButton>
        <span>冻结自动复盘</span>
        <NSwitch :value="snapshot.frozen" :disabled="loading" @update:value="setFrozen" />
      </NSpace>
      <NAlert v-if="notice" type="info" closable @close="notice = ''">{{ notice }}</NAlert>
      <NCard title="生效与复盘状态" size="small">
        <p>已养成 {{ activeCount }} 项，其中 {{ effectiveCount }} 项可供选取。回复和主动联系按本轮情境选取<span v-if="snapshot.max_per_turn"> 0～{{ snapshot.max_per_turn }} 项</span>，没有匹配就不使用。</p>
        <p class="muted">上次尝试：{{ epochTime(snapshot.last_attempt_epoch) }}；上次成功：{{ epochTime(snapshot.last_success_epoch) }}。</p>
        <p v-if="snapshot.last_review_status">{{ reviewNames[snapshot.last_review_status] || snapshot.last_review_status }}：{{ snapshot.last_review_reason }}</p>
        <NAlert v-if="snapshot.last_error" type="warning" title="上次复盘未完成">
          {{ snapshot.last_error }}
          <p>自动重试时间：{{ epochTime(snapshot.retry_after_epoch) }}。也可手动复盘，至少间隔 5 分钟。</p>
          <details v-if="snapshot.last_rejected">
            <summary>查看未通过的文字</summary>
            <p>情境：{{ snapshot.last_rejected.trigger }}</p>
            <p>倾向：{{ snapshot.last_rejected.behavior }}</p>
            <p>依据：{{ snapshot.last_rejected.reason }}</p>
          </details>
        </NAlert>
        <p class="muted">冻结会暂停复盘、整理与自然淡出，已启用习惯仍有效。停用会停止后续使用，保留共同记忆和变更记录。</p>
      </NCard>
      <NSelect v-model:value="filter" :options="filters" style="max-width: 220px" aria-label="筛选习惯状态" />
      <NEmpty v-if="!items.length" description="当前没有对应习惯。可以复盘往期记忆，或直接新增。" />
      <NCard v-for="item in items" :key="item.id" :title="snapshot.domains[item.domain] || item.domain" size="small">
        <template #header-extra>
          <NSpace size="small">
            <NTag size="small">{{ item.origin === 'manual' ? '你手动指定' : item.origin === 'main_arc' ? '主线结算' : '从记忆形成' }}{{ item.edited_by_user ? ' · 已编辑' : '' }}</NTag>
            <NTag :type="item.effective ? 'success' : item.status === 'active' ? 'warning' : 'default'">{{ item.effective ? '可供选取' : statusNames[item.status] || item.status }}</NTag>
          </NSpace>
        </template>
        <NSpace align="center">
          <NTag :type="item.tier === 'milestone' ? 'info' : 'default'">{{ item.tier === 'milestone' ? '阶段印记 · 高权重' : '相处习惯' }}</NTag>
          <NTag v-if="item.locked" type="warning">已锁定</NTag>
          <span v-if="item.last_triggered_at" class="muted">最近触发或印证 {{ formatTime(item.last_triggered_at) }}</span>
        </NSpace>
        <p v-if="item.maintenance_reason">{{ item.maintenance_reason }}</p>
        <p><strong>适用情境：</strong>{{ item.trigger }}</p>
        <p><strong>行为倾向：</strong>{{ item.behavior }}</p>
        <p><strong>形成依据：</strong>{{ item.reason }}</p>
        <NAlert v-if="item.inactive_reason" type="warning">{{ item.inactive_reason }}</NAlert>
        <details v-if="item.evidence?.length">
          <summary>查看共同经历依据（{{ item.evidence.length }} 条）</summary>
          <p v-for="evidence in item.evidence" :key="evidence.episode_id">
            {{ evidence.day }} · 记忆 #{{ evidence.episode_id }}<br>
            用户原话：“{{ evidence.user_quote }}”
          </p>
        </details>
        <p v-else-if="item.origin === 'manual'" class="muted">这是你直接指定的习惯。</p>
        <details v-if="item.corroboration?.length">
          <summary>后续相同习惯的佐证（{{ item.corroboration.length }} 条）</summary>
          <p v-for="e in item.corroboration" :key="e.source_fingerprint">{{ e.day }} · 记忆 #{{ e.episode_id }}：{{ e.user_quote }}</p>
        </details>
        <NSpace style="margin-top: 12px" wrap>
          <NButton size="small" :disabled="loading" @click="openEditor(item)">编辑文字</NButton>
          <NButton size="small" :disabled="loading" @click="act(item, item.locked ? 'unlock' : 'lock')">{{ item.locked ? '解锁' : '加锁' }}</NButton>
          <NPopconfirm @positive-click="act(item, 'delete')">
            <template #trigger><NButton size="small" :disabled="loading || item.locked">删除</NButton></template>
            确认删除这条记录？变更历史仍会保留。
          </NPopconfirm>
          <NButton v-if="['lost', 'faded'].includes(item.status)" size="small" type="primary" :disabled="loading" @click="act(item, 'restore')">恢复</NButton>
          <NButton v-else-if="item.status !== 'active'" size="small" type="primary" :disabled="loading" @click="act(item, 'apply')">启用习惯</NButton>
          <NButton v-if="['candidate', 'pending'].includes(item.status)" size="small" :disabled="loading" @click="act(item, 'reject')">拒绝候选</NButton>
          <NButton v-if="item.status === 'active'" size="small" :disabled="loading" @click="act(item, 'revoke')">停用习惯</NButton>
          <NPopconfirm v-if="item.can_undo_edit" positive-text="确认撤销" negative-text="取消" @positive-click="undoEdit(item)">
            <template #trigger><NButton size="small" :disabled="loading">撤销上次编辑</NButton></template>
            恢复上一次文字编辑前的内容；启停状态保持当前设置。
          </NPopconfirm>
        </NSpace>
      </NCard>
      <NCard v-if="history.length" title="近期变更" size="small">
        <NButton v-if="snapshot.can_undo_maintenance" size="small" :disabled="loading" @click="maintain('undo')">撤销最近一批变更</NButton>
        <p v-for="event in history" :key="event.version">{{ formatTime(event.at) }} · {{ actionNames[event.action] || event.action }} · 版本 {{ event.version }}</p>
      </NCard>
      <NCard v-if="snapshot.maintenance_proposals?.length" title="人工习惯的维护建议" size="small">
        <p v-for="(proposal, index) in snapshot.maintenance_proposals" :key="index">
          {{ proposal.action }} · {{ proposal.reason }} · {{ proposal.fields?.behavior || '保留支持依据或停用建议' }}
        </p>
        <NPopconfirm @positive-click="maintain('apply')">
          <template #trigger><NButton :disabled="loading">确认这批建议</NButton></template>
          按这些依据更新人工习惯，原版本会保留，可撤销最近一批维护。
        </NPopconfirm>
      </NCard>
    </NSpace>
    <NModal :show="!!plan" preset="card" title="整理预览" style="width: min(680px, 94vw)" @close="plan = null" @mask-click="plan = null">
      <NAlert v-if="plan?.notice" type="info">{{ plan.notice }}</NAlert>
      <NEmpty v-if="!plan?.changes.length" description="暂未发现需要整理的习惯" />
      <NCard v-for="(change, n) in plan?.changes" :key="n" size="small" :title="change.reason">
        <p v-for="line in change.before" :key="line">{{ line }}</p>
        <strong>{{ change.after ? change.after.trigger + ' · ' + change.after.behavior : '移入已失去历史' }}</strong>
      </NCard>
      <template #footer>
<NSpace justify="end">
        <NButton @click="plan = null">取消</NButton>
        <NButton :loading="loading" type="primary" :disabled="!plan?.changes.length" @click="organize(true)">应用本批整理</NButton>
      </NSpace>
</template>
    </NModal>
    <NModal v-model:show="editorOpen" preset="card" :title="editingId ? '编辑习惯' : '新增习惯'" style="width: min(680px, 94vw)">
      <NForm label-placement="top" @submit.prevent="save">
        <NAlert type="info" style="margin-bottom: 16px">
          {{ editingId ? '可修改类型与文字，保留原有来源与原话。已启用项保存后从下一轮生效，可撤销编辑。' : '新增项会标注为你手动指定。无需填写代码或历史证据，不会改写基础人设。' }}
        </NAlert>
        <NFormItem label="类型"><NSelect v-model:value="form.tier" :options="tiers" /></NFormItem>
        <NFormItem v-if="!editingId" label="加锁"><NSwitch v-model:value="form.locked" /></NFormItem>
        <NFormItem label="类别"><NSelect v-model:value="form.domain" :options="domains" /></NFormItem>
        <NFormItem label="适用情境"><NInput v-model:value="form.trigger" :maxlength="60" show-count placeholder="例如：我忙着做课设，希望她陪在旁边" /></NFormItem>
        <NFormItem label="行为倾向"><NInput v-model:value="form.behavior" type="textarea" :maxlength="120" show-count :autosize="{ minRows: 3, maxRows: 5 }" placeholder="希望她在这种情境下怎样表达或陪伴" /></NFormItem>
        <NFormItem label="形成依据或你的说明"><NInput v-model:value="form.reason" type="textarea" :maxlength="200" show-count :autosize="{ minRows: 2, maxRows: 4 }" /></NFormItem>
        <NFormItem v-if="!editingId" label="保存后立即启用"><NSwitch v-model:value="form.activate" /></NFormItem>
        <NSpace justify="end">
          <NButton :disabled="loading" @click="editorOpen = false">取消</NButton>
          <NButton type="primary" :loading="loading" :disabled="!validForm" @click="save">{{ editingId ? '保存修改' : form.activate ? '保存并启用' : '保存为候选' }}</NButton>
        </NSpace>
      </NForm>
    </NModal>
  </section>
</template>

<style scoped>
.habits .page-head { margin-bottom: 12px; }
.habits p { margin: 5px 0; line-height: 1.75; overflow-wrap: anywhere; }
.habits .muted { font-size: 13px; }
</style>
