<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'
import { useUnsavedChanges } from '../useUnsavedChanges'

const { loading, run } = useAsync()
const items = ref([])
const labels = { pending: '待核对', applied: '已自动更正', matched: '核对一致', suggested: '更正建议', reverted: '已撤销' }
const reviewOptions = Object.entries({ all: '全部记录', ...labels }).map(([value, label]) => ({ value, label }))
const modes = [{ value: 'off', label: '关闭' }, { value: 'suggest', label: '只给建议' }, { value: 'auto', label: '自动更正' }]
const reviews = ref(null)
const reviewMode = ref('off')
const reviewModel = ref('')
const filter = ref('all')
const offset = ref(0)
const revision = computed(() => detail.value?.review)
let requestNo = 0

async function fetchReviews(start = 0, sync = false) {
  const current = ++requestNo
  const data = await run(() => api.packets.reviews({ status: filter.value, offset: start }))
  if (!data || current !== requestNo) return
  offset.value = start
  reviews.value = data
  if (sync) {
    reviewMode.value = data.policy.mode
    reviewModel.value = data.policy.model
  }
}

async function saveReview() {
  const saved = await run(() => api.config.save({
    summary_review_mode: reviewMode.value, summary_review_model: reviewModel.value.trim(),
  }))
  if (saved) await fetchReviews(0, true)
}

async function undoReview() {
  const id = detail.value.id
  if (!window.confirm('恢复核验前的摘要？原话和当时感受保持不变。')) return
  const ok = await run(() => api.packets.undoReview(id), { success: '已恢复原摘要' })
  if (!ok) return
  if (detail.value?.id === id) await open({ id }, false)
  await loadPage(page.value)
  if (reviews.value) await fetchReviews()
}

const recallQuery = ref('')
const preview = ref(null)
async function previewRecall(mode) {
  const query = recallQuery.value.trim()
  if (!query) return
  preview.value = null
  const result = await run(() => api.recall(query, mode))
  if (result && query === recallQuery.value.trim()) preview.value = result
}
const packetList = ref(null)
const total = ref(0)
const keyword = ref('')
const showPinned = ref(false)
const archiveState = ref('active')
const sortBy = ref('recent')
const indexIds = ref([])
const page = ref(1)
const pageSize = 50
const snapshotAt = ref('')
const archivePage = ref(1)
const archiveTotal = ref(0)
const archiveReason = ref('')
const previous = ref([])
let loadVersion = 0
let detailVersion = 0
let pageVersion = 0
let editId = null
const sortOptions = [
  { label: '进入聊天上下文次数', value: 'reference' }, { label: '重要度', value: 'importance' },
  { label: '最近参考', value: 'last_reference' }, { label: '最新生成', value: 'recent' },
  { label: '最早记忆', value: 'oldest' }, { label: '检索命中次数', value: 'retrieved' },
]
const archiveOptions = [
  { label: '未归档', value: 'active' }, { label: '已归档', value: 'archived' }, { label: '全部', value: 'all' },
]
const detail = ref(null)
const detailNotes = computed(() => {
  if (!detail.value) return []
  const { quotes, unresolved, sensory } = detail.value
  return [
    { label: '原话', text: quotes.filter(text => text.trim()).join(' / ') },
    { label: '没说完', text: unresolved.filter(text => text.trim()).join(' / ') },
    { label: '细节', text: sensory.trim() },
  ].filter(note => note.text)
})
const archive = ref([])
const bench = ref(null)
const showEditor = ref(false)
const editForm = ref({})
const editReflection = ref(false)
const editBaseline = ref('')
useUnsavedChanges(() => showEditor.value && JSON.stringify(editForm.value) !== editBaseline.value)

async function load() {
  const version = ++loadVersion
  await run(async () => {
    const payload = await api.packets.index({
      q: keyword.value.trim(),
      pinned: showPinned.value ? true : undefined,
      archive_state: archiveState.value,
      sort_by: sortBy.value,
    })
    if (version !== loadVersion) return
    indexIds.value = payload.ids
    total.value = payload.total
    snapshotAt.value = payload.snapshotAt
    page.value = 1
    await loadPage(1, version, true)
  })
}

async function loadPage(value, version = loadVersion, resetScroll = value !== page.value) {
  const request = ++pageVersion
  const ids = indexIds.value.slice((value - 1) * pageSize, value * pageSize)
  if (!ids.length) { items.value = []; return }
  await run(async () => {
    const data = await api.packets.list({ ids: ids.join(',') })
    if (version !== loadVersion || request !== pageVersion) return
    items.value = data.items
    page.value = value
    if (resetScroll) {
      await nextTick()
      if (request === pageVersion && packetList.value) packetList.value.scrollTop = 0
    }
  })
}

async function open(item, remember = true) {
  const version = ++detailVersion
  await run(async () => {
    const data = await api.packets.get(item.id)
    if (version !== detailVersion) return
    if (remember && detail.value && detail.value.id !== item.id) previous.value.push(detail.value.id)
    detail.value = data
    archive.value = []
    archiveTotal.value = 0
    archivePage.value = 1
    archiveReason.value = ''
    window.history.replaceState(null, '', `#packets?id=${item.id}`)
  })
}

async function loadArchive(value = 1) {
  if (!detail.value) return
  const id = detail.value.id
  const version = detailVersion
  await run(async () => {
    const payload = await api.packets.archive(id, { limit: 30, offset: (value - 1) * 30 })
    if (version !== detailVersion || detail.value?.id !== id) return
    archive.value = payload.items ?? []
    archiveTotal.value = payload.total
    archivePage.value = value
    archiveReason.value = payload.reason || ''
  })
}

function back() {
  const id = previous.value.pop()
  if (id) open({ id }, false)
}

async function loadBenchmark(event) {
  if (!event.target.open || bench.value) return
  const data = await run(() => api.packets.benchmark(30))
  if (data) bench.value = data
}

function openEdit(item) {
  editId = item.id
  editReflection.value = !!item.compressionLevel
  editForm.value = {
    title: item.title,
    summary: item.summary,
    thoughts: item.thoughts || '',
    tags: (item.tags || []).join(', '),
    importance: item.importance,
  }
  showEditor.value = true
  editBaseline.value = JSON.stringify(editForm.value)
}

async function saveEdit() {
  const payload = {
    ...editForm.value,
    tags: editForm.value.tags
      ? editForm.value.tags.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean)
      : [],
  }
  const baseline = JSON.parse(editBaseline.value)
  for (const field of Object.keys(payload)) {
    if (editForm.value[field] === baseline[field]) delete payload[field]
  }
  const ok = await run(() => api.packets.update(editId, payload), { success: '已保存' })
  if (ok !== undefined) {
    showEditor.value = false
    await loadPage(page.value)
    await open({ id: editId }, false)
  }
}

async function togglePin(item) {
  await run(() => api.packets.pin(item.id, !item.pinned), { success: '已更新' })
  await loadPage(page.value)
  if (detail.value?.id === item.id) await open(item, false)
}

const levelText = computed(() => ({ 0: '原始', 1: '模糊', 2: '周汇总', 3: '月汇总' }))

function openFromLocation() {
  const hash = window.location.hash.replace(/^#\/?/, '')
  if (!['packets', 'episodes'].includes(hash.split('?')[0])) return
  const id = Number(new URLSearchParams(hash.split('?')[1] || '').get('id'))
  if (Number.isSafeInteger(id) && id > 0) {
    if (detail.value?.id !== id) open({ id })
  } else if (items.value.length && !detail.value) open(items.value[0], false)
}
onMounted(async () => { window.addEventListener('hashchange', openFromLocation); await load(); openFromLocation() })
onUnmounted(() => { loadVersion += 1; detailVersion += 1; pageVersion += 1; window.removeEventListener('hashchange', openFromLocation) })
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>记忆索引</h2>
      <n-space align="center">
        <n-input v-model:value="keyword" size="small" placeholder="搜索标题、经过或感受" clearable style="width: 240px" @keyup.enter="load" />
        <n-checkbox v-model:checked="showPinned" @update:checked="load">只看固定</n-checkbox>
        <n-select v-model:value="sortBy" :options="sortOptions" size="small" style="width:200px" @update:value="load" />
        <n-select v-model:value="archiveState" :options="archiveOptions" size="small" style="width:110px" @update:value="load" />
        <n-button size="small" :loading="loading" @click="load">搜索 / 刷新</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top:0">共 {{ total }} 个包。参考次数表示已进入聊天上下文，不保证每次都用于回复。排序更新于 {{ snapshotAt || '加载中' }}，刷新后重排。</p>

    <details class="review" @toggle="event => event.target.open && fetchReviews(0, true)">
      <summary>新增摘要核验与撤销</summary>
      <div v-if="reviews">
        <p>先读原话，再独立对照摘要。只更正证据明确的局部细节。每个新增对话包最多额外调用两次模型，原始消息与历史包保持不变。</p>
        <n-space align="center">
          <n-select v-model:value="reviewMode" :options="modes" size="small" style="width:130px" />
          <n-input v-model:value="reviewModel" size="small" placeholder="核验模型 · 使用聊天接口" style="width:210px" />
          <n-button size="small" :loading="loading" @click="saveReview">保存设置</n-button>
        </n-space>
        <p class="muted">
          当前 {{ modes.find(m => m.value === reviews.policy.mode)?.label }} · 归纳 {{ reviews.policy.writer }} · 核验 {{ reviews.policy.model || '未指定' }}
          <span v-if="!reviews.policy.ready && reviews.policy.mode !== 'off'"> · 请配置不同的可用模型，否则只记录待核</span>
        </p>
        <n-space align="center">
          <n-select v-model:value="filter" :options="reviewOptions" size="small" style="width:140px" @update:value="() => fetchReviews()" />
          <n-button size="tiny" :disabled="!offset" @click="fetchReviews(offset - 10)">上一页</n-button>
          <n-button size="tiny" :disabled="!reviews.more" @click="fetchReviews(offset + 10)">下一页</n-button>
          <n-button size="tiny" @click="fetchReviews()">刷新</n-button>
        </n-space>
        <p v-if="!reviews.items.length" class="muted">暂无核验记录</p>
        <div v-for="entry in reviews.items" :key="entry.id">
          <n-button text @click="open(entry)">{{ entry.day }} · {{ labels[entry.status] }} · {{ entry.title }}</n-button>
        </div>
      </div>
    </details>
    <details style="margin-bottom:16px" @toggle="loadBenchmark">
      <summary class="muted" style="cursor:pointer">检索诊断</summary>
      <n-card size="small" title="回忆预览" style="margin-top:8px">
        <p class="page-hint" style="margin-top:0">使用近期对话线索模拟混合召回或主动回想。可能调用向量 API，不发送消息，不增加记忆包参考次数。</p>
        <n-input v-model:value="recallQuery" maxlength="500" placeholder="输入一句日常对话或追问" @update:value="preview = null" @keyup.enter="!loading && previewRecall('hybrid')" />
        <n-space style="margin-top:10px">
          <n-button size="small" :disabled="loading || !recallQuery.trim()" @click="previewRecall('hybrid')">自然想起</n-button>
          <n-button size="small" :disabled="loading || !recallQuery.trim()" @click="previewRecall('deliberate')">仔细回想</n-button>
        </n-space>
        <template v-if="preview">
          <p>{{ preview.debug.reason }} · {{ preview.debug.semantic == null ? '无需向量' : preview.debug.semantic ? '向量已参与' : '未用向量' }} · 候选 {{ preview.debug.candidate_ids.length }} 包 · {{ preview.debug.elapsedMs }} ms</p>
          <div v-if="preview.block" style="white-space:pre-wrap;overflow-wrap:anywhere">{{ preview.block }}</div>
          <p v-if="preview.debug.refs.length" class="muted">引用 {{ preview.debug.refs.map(r => (r.kind === 'episode' ? '记忆包' : '事实') + ' #' + r.id).join('、') }}</p>
        </template>
      </n-card>
    <n-card v-if="bench && bench.items.length" size="small" title="最近检索效能" style="margin-top:8px">
      <n-text depth="3" style="font-size: 12.5px">
        平均检索 {{ bench.averages.recallMs }}ms · 平均总耗时 {{ bench.averages.totalMs }}ms ·
        平均注入 {{ bench.averages.packets }} 包 · tokens {{ bench.averages.promptTokens }}+{{ bench.averages.completionTokens }}
      </n-text>
      <n-table :single-line="false" size="small" style="margin-top: 8px">
        <thead>
          <tr>
            <th>时间</th>
            <th>检索</th>
            <th>总耗时</th>
            <th>包数</th>
            <th>W</th>
            <th>tokens</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="(row, index) in bench.items.slice(0, 8)" :key="index">
            <td>{{ row.created_at.slice(5, 16) }}</td>
            <td>{{ row.recall_ms }}ms</td>
            <td>{{ row.total_ms }}ms</td>
            <td>{{ row.packets_injected }}</td>
            <td>{{ row.read_width }}</td>
            <td>{{ row.prompt_tokens }}+{{ row.completion_tokens }}</td>
          </tr>
        </tbody>
      </n-table>
    </n-card>
    </details>
    <div class="memory-browser">
      <div ref="packetList" class="packet-list-scroll" role="region" aria-label="记忆包列表" tabindex="0">
        <n-card size="small" title="记忆包">
          <n-spin v-if="loading && !items.length" :show="true" style="padding:30px" />
          <n-empty v-else-if="!items.length" description="没有匹配的记忆，可调整筛选或查看分区" style="padding:30px 0" />
          <n-space v-else vertical size="small">
            <div
              v-for="item in items"
              :key="item.id"
              class="packet-row"
              :class="{ active: detail && detail.id === item.id }"
              role="button" tabindex="0" @click="open(item)" @keydown.enter="open(item)"
            >
              <n-space align="center" justify="space-between">
                <n-text strong style="font-size: 13.5px">{{ item.title }}</n-text>
                <n-space size="small">
                  <n-tag size="tiny" :bordered="false">{{ item.day }}</n-tag>
                  <n-tag size="tiny" :type="item.compressionLevel ? 'warning' : 'default'" :bordered="false">
                    {{ levelText[item.compressionLevel] || item.compressionLevel }}
                  </n-tag>
                  <n-tag v-if="item.pinned" size="tiny" type="success" :bordered="false">固定</n-tag>
                  <n-tag size="tiny" :bordered="false">参考 {{ item.injectedCount }}</n-tag>
                </n-space>
              </n-space>
              <div class="memory-excerpt muted">{{ item.summary }}</div>
              <div v-if="item.thoughts" class="experience-preview">{{ item.compressionLevel ? '回想' : '当时' }} · {{ item.thoughts }}</div>
            </div>
          </n-space>
          <template #action>
            <n-pagination :page="page" :item-count="total" :page-size="pageSize" :page-slot="5" size="small" @update:page="loadPage" />
          </template>
        </n-card>
      </div>

      <n-card size="small" title="详情">
        <n-empty v-if="!detail" description="点左边一条查看" style="padding: 30px 0" />
        <div v-else :key="detail.id" class="packet-detail">
            <n-space align="center" justify="space-between">
              <n-h3 style="margin: 0">{{ detail.title }}</n-h3>
              <n-space size="small">
                <n-button v-if="previous.length" size="tiny" @click="back">返回上一条</n-button>
                <n-button size="tiny" @click="openEdit(detail)">编辑</n-button>
                <n-button size="tiny" @click="togglePin(detail)">
                  {{ detail.pinned ? '取消固定' : '固定' }}
                </n-button>
              </n-space>
            </n-space>
            <n-space v-if="detail.tags.length" size="small">
              <n-tag v-for="tag in detail.tags" :key="tag" size="tiny" :bordered="false">{{ tag }}</n-tag>
            </n-space>
            <section class="episode-section">
              <n-text strong>{{ detail.compressionLevel ? '往事概括' : '事情经过' }}</n-text>
              <p>{{ detail.summary }}</p>
            </section>
            <section v-if="revision" class="review">
              <strong>{{ labels[revision.status] }}</strong> · {{ revision.reason }}
              <p v-if="revision.after">原摘要 · {{ revision.before }}</p>
              <p v-if="revision.after">核验建议 · {{ revision.after }}</p>
              <p v-if="revision.quote">依据 #{{ revision.source }} · {{ revision.quote }}</p>
              <p v-if="revision.reverted" class="muted">撤销于 {{ revision.reverted }}</p>
              <n-button v-if="revision.canUndo" size="small" :loading="loading" @click="undoReview">撤销自动更正</n-button>
              <p v-else-if="revision.status === 'applied'">已固定、归档、压缩或摘要有后续编辑，无法直接撤销。</p>
              <details>
                <summary>原话依据与分段</summary>
                <p>{{ revision.created }} · {{ revision.writer }} → {{ revision.model || '无独立模型' }}</p>
                <p v-for="group in revision.segments" :key="group[0]">消息 #{{ group.join('、#') }}</p>
                <p v-for="(e, i) in revision.evidence" :key="i">#{{ e.id }} {{ e.certain ? '' : '（存疑）' }}{{ e.quote }}</p>
                <p v-for="(f, i) in revision.facts" :key="'fact' + i">事实候选 · {{ f.text }} · #{{ f.id }} {{ f.quote }}</p>
              </details>
            </section>
            <section v-if="detail.thoughts" class="episode-section episode-experience">
              <n-text strong>{{ detail.compressionLevel ? '合并时的回想' : '当时的我' }}</n-text>
              <p>{{ detail.thoughts }}</p>
            </section>
            <details class="packet-diagnostics">
              <summary>召回记录</summary>
            <n-text depth="3" style="font-size: 12.5px">
              检索命中 {{ detail.retrievedCount || 0 }} · 进入上下文 {{ detail.injectedCount || 0 }} · 实际回复引用尚未测量
              <template v-if="detail.lockReason"> · 锁定：{{ detail.lockReason }}</template>
            </n-text>
            </details>
            <div v-if="detailNotes.length" class="packet-detail-notes">
              <n-text v-for="note in detailNotes" :key="note.label" depth="3">{{ note.label }}：{{ note.text }}</n-text>
            </div>

            <n-divider style="margin: 6px 0" />
            <n-text strong style="font-size: 13px">链邻居</n-text>
            <n-space v-if="detail.neighbours.length" size="small">
              <n-button v-for="neighbour in detail.neighbours" :key="neighbour.id" size="tiny" secondary @click="open(neighbour)">
                {{ neighbour.day }} · {{ neighbour.title }}
              </n-button>
            </n-space>
            <n-text v-else depth="3">没有邻居</n-text>

            <n-space>
              <n-button size="tiny" :loading="loading" @click="loadArchive(1)">展开原始对话</n-button>
            </n-space>
            <n-space v-if="archive.length" vertical size="small">
              <n-text v-for="(row, index) in archive" :key="index" depth="3" style="font-size:12.5px;white-space:pre-wrap">
                {{ row.role === 'user' ? '他' : '她' }}：{{ row.content }}
              </n-text>
            </n-space>
            <n-text v-if="archiveReason" depth="3">{{ archiveReason }}</n-text>
            <n-pagination v-if="archiveTotal > 30" :page="archivePage" :item-count="archiveTotal" :page-size="30" size="small" @update:page="loadArchive" />
        </div>
      </n-card>
    </div>

    <n-modal v-model:show="showEditor" preset="card" title="编辑记忆包" style="max-width: 680px">
      <n-form label-placement="top">
        <n-form-item label="标题">
          <n-input v-model:value="editForm.title" />
        </n-form-item>
        <n-form-item label="事情经过">
          <n-input v-model:value="editForm.summary" type="textarea" :autosize="{ minRows: 4, maxRows: 12 }" />
        </n-form-item>
        <n-form-item :label="editReflection ? '合并时的回想' : '当时的我 · 感受和想法'">
          <n-input v-model:value="editForm.thoughts" type="textarea" placeholder="没有留下感受时可以留空" :autosize="{ minRows: 2, maxRows: 6 }" />
        </n-form-item>
        <n-form-item label="标签（逗号分隔）">
          <n-input v-model:value="editForm.tags" />
        </n-form-item>
        <n-form-item label="重要度">
          <n-input-number v-model:value="editForm.importance" :min="0" :max="1" :step="0.05" style="width: 160px" />
        </n-form-item>
      </n-form>
      <template #footer>
        <n-space justify="end">
          <n-button @click="showEditor = false">取消</n-button>
          <n-button type="primary" :loading="loading" @click="saveEdit">保存</n-button>
        </n-space>
      </template>
    </n-modal>
  </div>
</template>

<style scoped>
.packet-detail,
.packet-detail-notes {
  display: flex;
  flex-direction: column;
  gap: 10px;
  min-width: 0;
}
.packet-detail-notes {
  border-top: 1px solid var(--line);
  background: var(--surface-soft);
  border-radius: 10px;
  padding: 10px 12px;
}
.packet-list-scroll {
  max-block-size: max(18rem, calc(100dvh - 15rem));
  overflow: auto;
  overscroll-behavior-y: contain;
  scrollbar-color: var(--line-strong) transparent;
  border-radius: 14px;
}
.packet-list-scroll :deep(.n-card-header),
.packet-list-scroll :deep(.n-card__action) {
  position: sticky;
  z-index: 1;
  background: var(--n-color);
}
.packet-list-scroll :deep(.n-card-header) {
  top: 0;
  border-bottom: 1px solid var(--line);
}
.packet-list-scroll :deep(.n-card__action) {
  bottom: 0;
  border-top: 1px solid var(--line);
}
@media (max-width: 1000px) and (pointer: coarse) {
  .packet-list-scroll {
    overscroll-behavior-y: auto;
  }
}
.packet-row {
  padding: 10px 12px;
  border-radius: 10px;
  cursor: pointer;
  border: 1px solid var(--line);
  background: var(--surface);
  transition: background 0.14s ease, border-color 0.14s ease, box-shadow 0.14s ease;
}
.packet-row:hover {
  background: var(--surface-soft);
  border-color: var(--line-strong);
}
.packet-row.active {
  border-color: var(--accent);
  background: var(--tint);
  box-shadow: inset 3px 0 0 var(--amber);
}
.experience-preview { color: var(--n-text-color-3, currentColor); opacity: .76; text-overflow: ellipsis; overflow: hidden; white-space: nowrap; font-size: .92em; margin-top: 5px; }
.episode-section p { margin: 5px 0 0; line-height: 1.9; white-space: pre-wrap; overflow-wrap: anywhere; }
.episode-experience { border-inline-start: 3px solid #86a98d; background: rgba(118, 159, 125, .09); padding: 12px 16px; border-radius: 3px 10px 10px 3px; }
.review { padding: 10px 14px; margin: 12px 0; background: rgba(100, 145, 112, .08); border-radius: 10px; overflow-wrap: anywhere; }
.review summary { cursor: pointer; font-weight: 500; }
.review p { margin: 6px 0; }
.review :deep(.n-button__content) { white-space: normal; text-align: left; }
.packet-diagnostics summary { cursor: pointer; font-size: 13px; opacity: .75; }
</style>
