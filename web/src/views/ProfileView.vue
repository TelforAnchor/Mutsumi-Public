<script setup>
import { computed, h, onMounted, ref } from 'vue'
import { NButton, NList, NListItem, NPopconfirm, NSpace, NTag } from 'naive-ui'
import { api } from '../api'
import { formatTime } from '../store'
import { useAsync } from '../useAsync'
import { useUnsavedChanges } from '../useUnsavedChanges'

const { loading, run, notify } = useAsync()
const working = ref(null)
const current = computed(() => working.value?.current)
const frozen = computed(() => current.value?.status === 'frozen')
const labels = { active: '记着', mentioned: '提过了', resolved: '已解决', rejected: '不再提', expired: '已淡出', frozen: '已冻结' }
const modes = { incremental: '增量', nightly: '夜间', manual: '手动', rollback: '回滚' }
const stamp = seconds => new Date(seconds * 1000).toLocaleString('zh-CN')
async function refreshWorking(action) {
  if (action) {
    const result = await run(action)
    if (result?.status === 'yielded') notify('收到新消息或版本已变，本次编译让路', 'warning')
  }
  const data = await run(() => api.workingCard.get())
  if (data) working.value = data
}
const tab = ref('active')
const claims = ref([])
const candidates = ref([])
const counts = ref({})
const includeSuperseded = ref(false)

const evidence = ref([])
const showDetail = ref(false)
const detailClaim = ref(null)

const editing = ref(null)
const showEditor = ref(false)
const form = ref({ category: 'stable', slot_key: '', text: '', evidence_quote: '' })
const editBaseline = ref('')
useUnsavedChanges(() => showEditor.value && JSON.stringify(form.value) !== editBaseline.value)

const categoryOptions = ref([])

const grouped = computed(() => {
  const order = ['stable', 'habit', 'recent', 'relationship', 'boundary']
  const buckets = {}
  for (const key of order) buckets[key] = []
  for (const claim of claims.value) {
    if (!buckets[claim.category]) buckets[claim.category] = []
    buckets[claim.category].push(claim)
  }
  return order
    .map((key) => ({
      key,
      label: categoryOptions.value.find((item) => item.key === key)?.label ?? key,
      items: buckets[key],
    }))
    .filter((group) => group.items.length)
})

async function load() {
  await run(async () => {
    const [categories, listing, candidateListing] = await Promise.all([
      api.categories(),
      api.claims.list({ limit: 500, include_superseded: includeSuperseded.value }),
      api.candidates.list(),
    ])
    categoryOptions.value = categories.categories
    claims.value = listing.items
    counts.value = listing.counts
    candidates.value = candidateListing.items
    await refreshWorking()
  })
}

async function openDetail(claim) {
  const payload = await run(() => api.claims.get(claim.claim_id))
  if (!payload) return
  detailClaim.value = payload.claim
  evidence.value = payload.evidence
  showDetail.value = true
}

function openCreate() {
  editing.value = null
  form.value = { category: 'stable', slot_key: '', text: '', evidence_quote: '' }
  editBaseline.value = JSON.stringify(form.value)
  showEditor.value = true
}

function openEdit(claim) {
  editing.value = claim
  form.value = {
    category: claim.category,
    slot_key: claim.slot_key,
    text: claim.text,
    evidence_quote: '',
  }
  editBaseline.value = JSON.stringify(form.value)
  showEditor.value = true
}

async function submit() {
  const payload = { ...form.value }
  const ok = editing.value
    ? await run(() => api.claims.update(editing.value.claim_id, payload), { success: '已保存' })
    : await run(() => api.claims.create(payload), { success: '已添加' })
  if (ok !== undefined) {
    showEditor.value = false
    await load()
  }
}

async function setStatus(claim, status) {
  const ok = await run(() => api.claims.update(claim.claim_id, { status }), { success: '已更新' })
  if (ok !== undefined) await load()
}

async function vote(claim, support, dispute) {
  await run(() => api.claims.update(claim.claim_id, { support, dispute }), { quiet: true })
  await load()
}

async function togglePin(claim) {
  await run(() => api.claims.update(claim.claim_id, { pinned: !claim.pinned }), { quiet: true })
  await load()
}

async function remove(claim) {
  const ok = await run(() => api.claims.remove(claim.claim_id), { success: '已删除' })
  if (ok !== undefined) await load()
}

async function promote(threshold) {
  const result = await run(() => api.candidates.promote(threshold), {
    success: '已转正',
  })
  if (result) await load()
}

const statusMeta = {
  confirmed: { label: '已确认', type: 'success' },
  candidate: { label: '待确认', type: 'warning' },
  superseded: { label: '已被取代', type: 'default' },
  forgotten: { label: '已遗忘', type: 'error' },
}

function renderClaimCard(claim) {
  const meta = statusMeta[claim.status] ?? { label: claim.status, type: 'default' }
  return h('div', { style: 'padding: 12px 0; border-bottom: 1px solid var(--line)' }, [
    h(NSpace, { align: 'center', size: 6, style: 'margin-bottom: 4px' }, {
      default: () => [
        h(NTag, { size: 'tiny', type: 'info', bordered: false }, { default: () => claim.slot_key }),
        h(NTag, { size: 'tiny', type: meta.type, bordered: false }, { default: () => meta.label }),
        claim.pinned ? h(NTag, { size: 'tiny', type: 'success', bordered: false }, { default: () => '固定' }) : null,
        claim.persona_scope !== 'shared'
          ? h(NTag, { size: 'tiny', bordered: false }, { default: () => claim.persona_scope })
          : null,
      ],
    }),
    h('div', { style: 'font-size: 13.5px; line-height: 1.75' }, claim.text),
    h('div', { class: 'muted', style: 'font-size: 12px; margin-top: 4px' },
      `支持 ${claim.support_score} · 反驳 ${claim.dispute_score} · 最后更新 ${formatTime(claim.last_seen)}`),
    h(NSpace, { size: 2, style: 'margin-top: 6px' }, {
      default: () => [
        h(NButton, { size: 'tiny', quaternary: true, onClick: () => openDetail(claim) }, { default: () => '证据' }),
        h(NButton, { size: 'tiny', quaternary: true, onClick: () => openEdit(claim) }, { default: () => '编辑' }),
        claim.status !== 'confirmed'
          ? h(NButton, { size: 'tiny', quaternary: true, type: 'primary', onClick: () => setStatus(claim, 'confirmed') },
              { default: () => '确认' })
          : null,
        h(NButton, { size: 'tiny', quaternary: true, onClick: () => togglePin(claim) },
          { default: () => (claim.pinned ? '取消固定' : '固定') }),
        h(NButton, { size: 'tiny', quaternary: true, onClick: () => vote(claim, 1, 0) }, { default: () => '+1' }),
        claim.status !== 'superseded'
          ? h(NButton, { size: 'tiny', quaternary: true, onClick: () => setStatus(claim, 'forgotten') },
              { default: () => '遗忘' })
          : null,
        h(
          NPopconfirm,
          { onPositiveClick: () => remove(claim) },
          {
            trigger: () => h(NButton, { size: 'tiny', quaternary: true, type: 'error' }, { default: () => '删除' }),
            default: () => '连同证据一起删除，无法恢复。确定？',
          },
        ),
      ],
    }),
  ])
}

// 函数式组件：<script setup> 里的顶层绑定可以直接在模板里当组件用
const ClaimCard = (props) => renderClaimCard(props.claim)

const preview = ref(null)
const selected = ref([])
const batches = ref([])
const outcome = ref('')
const clue = ref('')
const trace = ref(null)
async function refreshAudit() {
  const result = await run(() => api.audit.list())
  batches.value = (result?.items || []).filter(b => b.operation === 'hygiene' && b.status === 'applied' && b.changed)
}
async function inspect() {
  selected.value = []
  preview.value = await run(() => api.audit.preview())
}
async function execute(tiers, undo) {
  const result = await run(() => undo ? api.audit.rollback(undo) : api.audit.apply(preview.value.batch_id, {
    expected_hash: preview.value.input_hash, tiers, item_ids: tiers.includes('A') ? null : selected.value,
  }))
  if (!result) return
  outcome.value = `已${undo ? '回滚' : '处理'} ${result.applied} 条，跳过已变更的 ${result.skipped} 条`
  preview.value = null
  await load()
  await refreshAudit()
}
async function lookup() {
  trace.value = await run(() => api.audit.trace(clue.value))
}
onMounted(async () => {
  await load()
  await refreshAudit()
})
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>用户画像</h2>
      <n-space>
        <n-text depth="3" style="font-size: 13px">
          已确认 {{ counts.byStatus?.confirmed ?? 0 }} · 待确认 {{ counts.byStatus?.candidate ?? 0 }} ·
          已取代 {{ counts.byStatus?.superseded ?? 0 }} · 证据 {{ counts.evidence ?? 0 }}
        </n-text>
        <n-button size="small" type="primary" @click="openCreate">新增断言</n-button>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <n-card title="误会与澄清" size="small" style="margin-bottom: 16px">
      <label>
        <input type="checkbox" :disabled="loading || !working" :checked="working?.understandingEnabled"
          @change="refreshWorking(() => api.config.save({ misunderstanding_enabled: $event.target.checked }))">
        允许导演留下疑虑，并在听到解释时核对原话
      </label>
      <p class="page-hint">只在双阶段对话中新增。可能澄清时额外调用一次模型。关闭后保留已核对的解释。停用单条可让这条记录退出后续判断，原始对话不变。</p>
      <details v-if="working?.understandings?.length">
        <summary style="cursor:pointer">查看记录（{{ working.understandings.length }}）</summary>
        <div style="max-height:26rem;overflow:auto;overscroll-behavior:contain;overflow-wrap:anywhere">
          <n-list>
            <n-list-item v-for="item in working.understandings" :key="item.revision">
              <n-space align="center">
                <n-tag size="small" :type="item.hidden ? 'default' : item.explanation ? 'success' : 'warning'">
                  {{ item.hidden ? '已停用' : item.explanation ? '已澄清' : '未核实' }}
                </n-tag>
                <span>当时的疑虑 · {{ item.question }}</span>
                <n-button size="tiny" :disabled="loading"
                  @click="refreshWorking(() => api.workingCard.understanding(item.revision, item.hidden))">
                  {{ item.hidden ? '恢复这条记录' : '停用这条记录' }}
                </n-button>
              </n-space>
              <div class="muted">{{ item.opened.slice(0,16).replace('T',' ') }} · 触发原话「{{ item.original }}」</div>
              <div v-if="item.explanation">{{ item.clarified.slice(0,16).replace('T',' ') }} · 解释原话「{{ item.explanation }}」</div>
            </n-list-item>
          </n-list>
        </div>
      </details>
      <small v-else class="muted">还没有记录。单纯没回消息不会形成疑虑。</small>
    </n-card>

    <n-card title="工作记忆卡与心底挂念" size="small" style="margin-bottom: 16px">
      <n-space align="center">
        <n-tag v-if="current" :type="frozen ? 'warning' : 'success'" round>
          v{{ current.version }} · {{ frozen ? '已冻结' : '使用中' }}
        </n-tag>
        <n-text depth="3">{{ current ? stamp(current.compiled_at) : '尚未编译' }}</n-text>
        <n-button size="small" :disabled="loading || frozen" @click="refreshWorking(() => api.workingCard.compile('incremental'))">增量编译</n-button>
        <n-button size="small" :disabled="loading || frozen" @click="refreshWorking(() => api.workingCard.compile('nightly'))">夜间复核</n-button>
        <n-button v-if="current" size="small" :disabled="loading" @click="refreshWorking(() => api.workingCard.freeze(!frozen))">{{ frozen ? '解冻' : '冻结' }}</n-button>
      </n-space>
      <n-p v-if="frozen">暂停编译和使用。到期与拒绝仍然生效。</n-p>
      <n-list v-if="working?.concerns.length">
        <n-list-item v-for="item in working.concerns" :key="item.id">
          <n-space align="center">
            <strong>{{ item.topic }}</strong>
            <n-tag v-if="item.resume_at" size="small" type="info">有新进展 · {{ new Date(item.resume_at * 1000).toLocaleString() }} 后可再次考虑</n-tag>
            <n-tag size="small">{{ item.status === 'active' && !item.in_card ? '不在当前卡' : labels[item.status] }}</n-tag>
            <n-text depth="3">提过 {{ item.mention_count }} 次{{ ['active', 'mentioned'].includes(item.status) ? ' · 剩余 ' + Math.ceil(item.remaining_seconds / 3600) + ' 小时' : '' }}</n-text>
            <template v-if="['active', 'mentioned', 'frozen'].includes(item.status)">
              <n-button text type="primary" :disabled="loading" @click="refreshWorking(() => api.workingCard.close(item.id, false))">已解决</n-button>
              <n-button text :disabled="loading" @click="refreshWorking(() => api.workingCard.close(item.id, true))">不再提</n-button>
            </template>
          </n-space>
          <div v-for="(quote, i) in item.evidence_quotes" :key="item.evidence_ids[i]">
            <n-text depth="3">#{{ item.evidence_ids[i] }}</n-text> 「{{ quote }}」
          </div>
        </n-list-item>
      </n-list>
      <n-p v-else>暂无挂念。</n-p>
      <n-collapse v-if="current">
        <n-collapse-item title="卡片与来源">
          <n-text depth="3">来源编号 {{ current.root_source_ids.join('、') || '无' }}</n-text>
          <div v-for="(item, i) in [...current.card.open_loops, ...current.card.signals]" :key="i">
            {{ item.date }} · #{{ item.source_message_ids.join('、') }} · {{ item.quote }}
          </div>
          <div v-for="hint in current.card.habit_hints" :key="hint.id">习惯 · {{ hint.trigger }}</div>
        </n-collapse-item>
        <n-collapse-item :title="'被拦截的提案 · ' + current.rejected.length">
          <div v-for="(item, i) in current.rejected" :key="i" style="overflow-wrap:anywhere">{{ item.reason }} {{ item.proposal }}</div>
        </n-collapse-item>
        <n-collapse-item title="版本历史">
          <n-space v-for="row in working.history" :key="row.version" align="center">
            <n-text>v{{ row.version }} · {{ stamp(row.compiled_at) }} · {{ modes[row.mode] }} {{ row.reason }}</n-text>
            <n-popconfirm v-if="row.version !== current.version" @positive-click="refreshWorking(() => api.workingCard.rollback(row.version))">
              <template #trigger><n-button size="tiny" :disabled="loading || frozen">回滚</n-button></template>
              恢复为新版本？已结束的挂念不会重新开启。
            </n-popconfirm>
          </n-space>
        </n-collapse-item>
      </n-collapse>
    </n-card>

    <n-card title="画像分级治理" size="small" style="margin-bottom: 16px">
      <n-space align="center">
        <n-button :loading="loading" @click="inspect">生成预览</n-button>
        <span class="muted">仅标记历史或对齐槽位。回滚会跳过后续修改。</span>
        <span>{{ outcome }}</span>
      </n-space>
      <template v-if="preview">
        <p>A 可自动处理 {{ preview.counts.A }} · B 槽位对齐 {{ preview.counts.B }} · C 人工核对 {{ preview.counts.C }} · D 历史保护 {{ preview.counts.D }}</p>
        <div style="max-height: 310px; overflow: auto; margin-bottom: 12px">
          <label v-for="item in preview.items.filter(i => i.tier !== 'D')" :key="item.id" style="display: block; padding: 6px 0">
            <input v-if="item.tier !== 'A'" v-model="selected" type="checkbox" :value="item.id">
            <n-tag size="small">{{ item.tier }}</n-tag>
            {{ item.before.slot_key }} · {{ item.before.persona_scope }} · {{ item.before.text }}
            <span class="muted">（{{ item.reason }}） → {{ item.changes.canonical_slot || '标为已取代' }}</span>
          </label>
        </div>
        <n-space>
          <n-button :disabled="loading || !preview.counts.A" @click="execute(['A'])">仅执行 A 级</n-button>
          <n-popconfirm @positive-click="execute(['B', 'C'])">
            <template #trigger><n-button :disabled="loading || !selected.length">确认勾选的 B·C 级（{{ selected.length }}）</n-button></template>
            确认执行勾选的变更？C 级断言将退出当前画像。
          </n-popconfirm>
        </n-space>
      </template>
      <div v-for="batch in batches" :key="batch.batch_id" style="margin-top: 10px">
        {{ new Date(batch.applied_at * 1000).toLocaleString() }} · {{ batch.changed }} 条
        <n-popconfirm @positive-click="execute([], batch.batch_id)">
          <template #trigger><n-button size="tiny" :disabled="loading">回滚</n-button></template>
          恢复这批断言的原始状态？
        </n-popconfirm>
      </div>
      <details style="margin-top: 12px">
        <summary>查看回忆路径</summary>
        <n-input v-model:value="clue" placeholder="输入具体线索" @keyup.enter="lookup" />
        <n-button size="small" :disabled="!clue.trim()" @click="lookup">查询</n-button>
        <p v-if="trace">{{ trace.reason }}</p>
        <div v-for="entry in trace?.entries" :key="entry.kind + entry.id">
          {{ entry.date }} · {{ entry.text }}
          <small>{{ entry.graph_link?.path.join(' → ') }}</small>
        </div>
      </details>
    </n-card>

    <n-tabs v-model:value="tab" type="line">
      <n-tab-pane name="active" :tab="`断言（${claims.length}）`">
        <n-space align="center" style="margin-bottom: 12px">
          <span class="muted" style="font-size: 13px">显示已被取代的</span>
          <n-switch v-model:value="includeSuperseded" size="small" @update:value="load" />
        </n-space>
        <n-spin :show="loading">
          <n-card v-for="group in grouped" :key="group.key" size="small" :title="group.label" style="margin-bottom: 12px">
            <template #header-extra>
              <n-tag size="tiny" :bordered="false">{{ group.items.length }}</n-tag>
            </template>
            <claim-card v-for="claim in group.items" :key="claim.claim_id" :claim="claim" />
          </n-card>
          <n-empty v-if="!grouped.length && !loading" description="还没有画像断言" style="padding: 60px 0" />
        </n-spin>
      </n-tab-pane>

      <n-tab-pane name="candidates" :tab="`候选（${candidates.length}）`">
        <n-space style="margin-bottom: 12px">
          <n-button size="small" @click="promote(2)">转正（出现 ≥2 次）</n-button>
          <n-button size="small" @click="promote(1)">全部转正</n-button>
        </n-space>
        <n-card size="small">
          <n-data-table
            :data="candidates"
            :bordered="false"
            size="small"
            :row-key="(row) => row.id"
            :columns="[
              { title: '类别', key: 'category', width: 110 },
              { title: '槽位', key: 'slot_key', width: 160, ellipsis: { tooltip: true } },
              { title: '内容', key: 'text' },
              { title: '强化', key: 'reinforcement', width: 70 },
              { title: '来源', key: 'source', width: 110 },
            ]"
          />
          <n-empty v-if="!candidates.length" description="候选池是空的" style="padding: 40px 0" />
        </n-card>
      </n-tab-pane>
    </n-tabs>

    <n-drawer v-model:show="showDetail" :width="520" placement="right">
      <n-drawer-content title="证据账本" closable>
        <n-descriptions v-if="detailClaim" :column="1" size="small" label-placement="left">
          <n-descriptions-item label="槽位">{{ detailClaim.slot_key }}</n-descriptions-item>
          <n-descriptions-item label="内容">{{ detailClaim.text }}</n-descriptions-item>
          <n-descriptions-item label="状态">{{ detailClaim.status }}</n-descriptions-item>
          <n-descriptions-item label="确认原因">{{ detailClaim.confirmed_reason || '—' }}</n-descriptions-item>
          <n-descriptions-item label="首次出现">{{ formatTime(detailClaim.first_seen) }}</n-descriptions-item>
          <n-descriptions-item label="最后更新">{{ formatTime(detailClaim.last_seen) }}</n-descriptions-item>
        </n-descriptions>

        <n-divider>支撑这条断言的原话</n-divider>
        <n-empty v-if="!evidence.length" description="没有关联证据" />
        <div v-for="item in evidence" :key="item.evidence_id" class="log-entry">
          <div class="log-head">
            {{ formatTime(item.occurred_at) }} · {{ item.evidence_kind }}
          </div>
          <div style="font-size: 13.5px; line-height: 1.75">{{ item.evidence_quote || item.value }}</div>
        </div>
      </n-drawer-content>
    </n-drawer>

    <n-modal v-model:show="showEditor" preset="card" :title="editing ? '编辑断言' : '新增断言'" style="max-width: 620px">
      <n-form label-placement="top">
        <n-space>
          <n-form-item label="类别" style="width: 200px">
            <n-select
              v-model:value="form.category"
              :options="categoryOptions.map((item) => ({ label: item.label, value: item.key }))"
            />
          </n-form-item>
          <n-form-item label="槽位（同类信息用同一个槽位名）" style="flex: 1">
            <n-input v-model:value="form.slot_key" placeholder="例如：作息 / 实习安排 / 称呼偏好" />
          </n-form-item>
        </n-space>
        <n-form-item label="内容">
          <n-input v-model:value="form.text" type="textarea" :autosize="{ minRows: 2, maxRows: 5 }" />
        </n-form-item>
        <n-form-item v-if="!editing" label="证据原话（手工录入会记为「用户明确说过」）">
          <n-input v-model:value="form.evidence_quote" />
        </n-form-item>
      </n-form>
      <template #footer>
        <n-space justify="end">
          <n-button @click="showEditor = false">取消</n-button>
          <n-button type="primary" :loading="loading" @click="submit">保存</n-button>
        </n-space>
      </template>
    </n-modal>
  </div>
</template>
