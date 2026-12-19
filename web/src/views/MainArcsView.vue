<script setup>
import { computed, onMounted, ref } from 'vue'
import { NButton, NCard, NEmpty, NFormItem, NInput, NModal, NPopconfirm, NSelect, NSpace, NTag } from 'naive-ui'
import { api } from '../api'
import { formatTime } from '../store'
import { useAsync } from '../useAsync'

const { run, loading, notify } = useAsync()
const arcs = ref([])
const entries = ref([])
const history = ref([])
const dialog = ref('')
const form = ref({})
const preview = ref(null)
const edits = ref({})
const tags = ref([])
const actions = { add: '新增', revise: '原地修订', retire: '失去', update: '更新', archive: '归档' }

function describe(key) {
  try {
    const value = JSON.parse(edits.value[key])
    if (key === 'milestone_memory') return [value.title + ' · ' + value.summary]
    if (key === 'relationship_delta') {
      return [Object.entries(axes).map(([axis, label]) => label + ' ' + (value[axis + '_delta'] ?? 0)).join('　')]
    }
    const rows = value.map(change => {
      const old = (key === 'tag_changes' ? tags.value : entries.value).find(row => row.id === change.id)
      const before = old ? (old.trigger || old.title) + ' · ' + (old.behavior || old.detail) : ''
      const after = change.trigger || change.title || change.behavior || change.detail
        ? [change.trigger || change.title, change.behavior || change.detail].filter(Boolean).join(' · ') : ''
      return [actions[change.action], before, after, change.reason].filter(Boolean).join(' · ')
    })
    return rows.length ? rows : ['本次没有变更']
  } catch { return ['请检查下方 JSON 格式'] }
}
const titles = { arc: '主线资料', ledger: '背景底账', beats: '追加进展', preview: '预演高潮影响' }
const categories = { relationship: '关系', person: '人物', item: '物品', promise: '约定', environment: '环境', identity_note: '身份备注' }
const options = Object.entries(categories).map(([value, label]) => ({ value, label }))
const outlets = {
  tag_changes: '阶段印记与旧习惯', ledger_changes: '世界与生活背景',
  relationship_delta: '关系与主动行为', milestone_memory: '置顶里程碑',
}
const axes = { intimacy: '亲近', trust: '信任', proactive_warmth: '主动温度', mood_baseline: '心情基线' }
const byStatus = (status) => computed(() => arcs.value.filter(a => a.status === status))
const drafts = byStatus('draft')
const active = byStatus('active')
const settled = computed(() => arcs.value.filter(a => a.status === 'settled')
  .sort((a, b) => b.settlement_receipt.sequence - a.settlement_receipt.sequence))
const audit = computed(() => history.value.filter(e => ['settle', 'rollback'].includes(e.action)).reverse())

async function refresh() {
  const [data, book] = await Promise.all([api.mainArcs.list(), api.mainArcs.ledger()])
  arcs.value = data.arcs.reverse()
  history.value = data.history
  entries.value = book.entries.reverse()
}

function change(fn) {
  return run(async () => {
    await fn()
    dialog.value = ''
    await refresh()
  })
}

function scan() {
  return change(async () => {
    const { draft } = await api.mainArcs.scan()
    notify(draft ? '发现一条新线索，请审阅。' : '近期没有新的重大线索。', 'info')
  })
}

function open(kind, item = {}) {
  form.value = { id: item.id, title: item.title || '', premise: item.premise || '', notes: item.notes || '',
    category: item.category || 'relationship', detail: item.detail || '', note: '' }
  preview.value = null
  dialog.value = kind
}

function save() {
  const { id, title, premise, notes, note, category, detail } = form.value
  if (dialog.value === 'ledger') return change(() => api.mainArcs.entry(id, id ? 'PUT' : 'POST', { title, category, detail }))
  if (dialog.value === 'beats') return change(() => api.mainArcs.action(id, 'beats', { note }))
  if (dialog.value === 'arc') {
    const body = { title, premise, notes }
    return change(() => id ? api.mainArcs.edit(id, body) : api.mainArcs.create(body))
  }
  return run(async () => {
    const [plan, list] = await Promise.all([
      api.mainArcs.action(id, 'preview', { climax_summary: note }), api.adaptation.list(),
    ])
    tags.value = list.items.filter(t => t.effective && !t.locked)
    edits.value = Object.fromEntries(Object.keys(outlets).map(k => [k, JSON.stringify(plan[k], null, 2)]))
    preview.value = plan
  })
}

function settle() {
  return change(async () => {
    const proposal = { ...preview.value }
    for (const key of Object.keys(outlets)) {
      try { proposal[key] = JSON.parse(edits.value[key]) }
      catch { throw new Error(outlets[key] + ' 的 JSON 格式有误，请检查引号和逗号。') }
    }
    await api.mainArcs.action(form.value.id, 'settle', { proposal })
  })
}

onMounted(() => run(refresh))
</script>

<template>
  <section class="page arcs">
    <div class="page-head">
      <h2>主线与世界底账</h2>
      <NButton :disabled="loading" @click="run(refresh)">刷新</NButton>
    </div>
    <p class="muted">扫描只生成草稿。由你决定何时开启、推进和确认影响，聊天中不会出现管理提示。</p>
    <NSpace vertical size="large">
      <NCard title="待确认草稿" size="small">
        <template #header-extra><NButton :loading="loading" @click="scan">扫描近期对话 · 48 小时</NButton></template>
        <NEmpty v-if="!drafts.length" description="没有待确认的线索" />
        <article v-for="a in drafts" :key="a.id">
          <h3>{{ a.title }}</h3><p>{{ a.premise }}</p>
          <p class="muted">信号 · {{ a.signal_summary }}</p><p>建议关注 · {{ a.suggested_focus }}</p>
          <NSpace>
            <NButton type="primary" :disabled="loading" @click="change(() => api.mainArcs.action(a.id, 'confirm'))">确认开启</NButton>
            <NButton @click="open('arc', a)">编辑</NButton>
            <NButton :disabled="loading" @click="change(() => api.mainArcs.action(a.id, 'dismiss'))">忽略</NButton>
          </NSpace>
        </article>
      </NCard>
      <NCard title="进行中主线" size="small">
        <template #header-extra><NButton type="primary" @click="open('arc')">新建主线</NButton></template>
        <NEmpty v-if="!active.length" description="还没有开启的主线" />
        <article v-for="a in active" :key="a.id">
          <h3>{{ a.title }} <NTag v-if="a.paused" size="small">暂停中</NTag></h3>
          <p>{{ a.premise }}</p><p v-if="a.notes" class="muted">{{ a.notes }}</p>
          <ol><li v-for="(beat, n) in a.beats" :key="n"><small>{{ formatTime(beat.at) }}</small> {{ beat.note }}</li></ol>
          <NSpace>
            <NButton :disabled="loading || a.paused" @click="open('beats', a)">记录进展</NButton>
            <NButton @click="open('arc', a)">编辑</NButton>
            <NButton :disabled="loading" @click="change(() => api.mainArcs.edit(a.id, { paused: !a.paused }))">{{ a.paused ? '恢复' : '暂停' }}</NButton>
            <NButton type="primary" :disabled="loading || a.paused" @click="open('preview', a)">预演高潮影响</NButton>
          </NSpace>
        </article>
      </NCard>
      <NCard title="已结算主线与变更审计" size="small">
        <NEmpty v-if="!settled.length" description="暂无生效中的结算" />
        <p v-if="settled.length > 1" class="muted">各次结算共用关系基线，回滚请从最近一次开始。</p>
        <article v-for="a in settled" :key="a.id">
          <h3>{{ a.title }}</h3><p>{{ a.settlement_receipt.climax_summary }}</p>
          <p v-for="t in a.settlement_receipt.tags" :key="t.id">Tag · {{ t.status === 'lost' ? '失去' : '生效' }} · {{ t.trigger }} · {{ t.behavior }}</p>
          <p v-for="e in a.settlement_receipt.entries" :key="e.id">底账 · {{ e.status === 'active' ? '生效' : '归档' }} · {{ e.title }} · {{ e.detail }}</p>
          <NSpace><NTag v-for="(label, key) in axes" :key="key">{{ label }} {{ a.settlement_receipt.relationship_delta[key + '_delta'] }}</NTag></NSpace>
          <p>置顶 #{{ a.settlement_receipt.pinned_id }} · 情景包 #{{ a.settlement_receipt.episode_id }} · {{ a.settlement_receipt.milestone_memory.summary }}</p>
          <NPopconfirm @positive-click="change(() => api.mainArcs.action(a.id, 'rollback'))">
            <template #trigger><NButton type="warning" :disabled="loading || settled[0].id !== a.id">回滚本次结算</NButton></template>
            撤回四类影响，移除对应置顶和情景包，主线返回进行中。
          </NPopconfirm>
        </article>
        <details v-if="audit.length">
<summary>审计历史 · {{ audit.length }} 条</summary>
          <div v-for="h in audit" :key="h.version">
            <p>{{ formatTime(h.at) }} · {{ h.action === 'settle' ? '确认结算' : '完整回滚' }} · {{ arcs.find(a => a.id === h.arc_id)?.title }}</p>
            <details v-if="h.receipt"><summary>查看变更清单</summary><pre>{{ JSON.stringify(h.receipt, null, 2) }}</pre></details>
          </div>
        </details>
      </NCard>
      <NCard title="世界与生活背景底账" size="small">
        <template #header-extra><NButton @click="open('ledger')">新增背景</NButton></template>
        <NEmpty v-if="!entries.length" description="尚未记录长期背景" />
        <article v-for="e in entries" :key="e.id">
          <NSpace align="center">
<NTag>{{ categories[e.category] }}</NTag><strong>{{ e.title }}</strong>
            <small>{{ e.source === 'manual' ? '手动维护' : '主线结算' }} · {{ e.status === 'active' ? '生效中' : '已归档' }}</small>
          </NSpace>
          <p>{{ e.detail }}</p>
          <NSpace>
            <NButton size="small" @click="open('ledger', e)">编辑</NButton>
            <NButton size="small" :disabled="loading" @click="change(() => api.mainArcs.archive(e.id, e.status === 'active' ? 'archive' : 'restore'))">{{ e.status === 'active' ? '归档' : '恢复' }}</NButton>
            <NPopconfirm @positive-click="change(() => api.mainArcs.entry(e.id, 'DELETE'))">
              <template #trigger><NButton size="small" :disabled="loading">删除</NButton></template>确认删除这条背景？
            </NPopconfirm>
          </NSpace>
        </article>
      </NCard>
    </NSpace>
    <NModal :show="!!dialog" preset="card" :title="titles[dialog]" style="width:min(740px,94vw)" :mask-closable="false" @close="dialog = ''">
      <template v-if="dialog === 'arc' || dialog === 'ledger'">
        <NFormItem label="标题"><NInput v-model:value="form.title" :maxlength="80" /></NFormItem>
        <template v-if="dialog === 'arc'">
          <NFormItem label="故事前提"><NInput v-model:value="form.premise" type="textarea" :maxlength="1200" /></NFormItem>
          <NFormItem label="备注（选填）"><NInput v-model:value="form.notes" type="textarea" :maxlength="2000" /></NFormItem>
        </template>
        <template v-else>
          <NFormItem label="分类"><NSelect v-model:value="form.category" :options="options" /></NFormItem>
          <NFormItem label="背景事实"><NInput v-model:value="form.detail" type="textarea" :maxlength="600" /></NFormItem>
        </template>
      </template>
      <template v-else-if="preview">
        <p>{{ preview.climax_summary }}</p>
        <p class="muted">核对四类影响，展开即可微调。无需改变 Tag 或底账时可将相应列表改为 []。亲近和信任每次限 ±10，主动温度 ±5，心情基线 ±3。</p>
        <NSpace vertical>
          <NCard v-for="(label, key) in outlets" :key="key" :title="label" size="small">
            <p v-for="(line, n) in describe(key)" :key="n">{{ line }}</p>
            <details>
              <summary>微调 JSON</summary>
              <NInput v-model:value="edits[key]" type="textarea" :autosize="{ minRows: 2, maxRows: 12 }" />
              <template v-if="key === 'tag_changes'">
                <p>新增用 add，修订用 revise，失去用 retire。修订和失去需要原编号 id。</p>
                <p v-for="t in tags" :key="t.id">{{ t.trigger }} · <code>{{ t.id }}</code></p>
              </template>
              <template v-if="key === 'ledger_changes'">
                <p>新增用 add，更新用 update，归档用 archive。更新和归档需要原编号 id。</p>
                <p v-for="e in entries" :key="e.id">{{ e.title }} · <code>{{ e.id }}</code></p>
              </template>
            </details>
          </NCard>
        </NSpace>
      </template>
      <NFormItem v-else :label="dialog === 'preview' ? '高潮经过与转折' : '发生了什么'">
        <NInput v-model:value="form.note" type="textarea" :maxlength="1200" />
      </NFormItem>
      <template #footer>
        <NSpace justify="end">
          <NButton :disabled="loading" @click="dialog = ''">取消</NButton>
          <NButton v-if="preview" type="primary" :loading="loading" @click="settle">确认结算并写入</NButton>
          <NButton v-else type="primary" :loading="loading" @click="save">{{ dialog === 'preview' ? '生成四项预演' : '保存' }}</NButton>
        </NSpace>
      </template>
    </NModal>
  </section>
</template>

<style scoped>
.arcs article { padding: 12px 0; overflow-wrap: anywhere; }
.arcs article + article { border-top: 1px solid var(--line); }
.arcs h3 { color: var(--ink); font-size: 16px; margin: 0 0 8px; }
.arcs p, .arcs pre { white-space: pre-wrap; overflow-wrap: anywhere; }
.arcs small { color: var(--muted); }
.arcs details { margin-top: 14px; }
.arcs summary { cursor: pointer; }
</style>
