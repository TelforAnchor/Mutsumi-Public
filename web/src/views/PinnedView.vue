<script setup>
import { h, onMounted, ref } from 'vue'
import { NButton, NPopconfirm, NSpace, NTag } from 'naive-ui'
import { api } from '../api'
import { formatTime } from '../store'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const items = ref([])
const summary = ref(null)
async function refreshSummary() {
  const result = await run(() => api.systemSummary.refresh(), { success: '摘要核对完成' })
  if (result) await load()
}
async function freezeSummary() {
  await run(() => api.systemSummary.freeze(!summary.value?.frozen))
  await load()
}
async function restoreSummary(revision) {
  await run(() => api.systemSummary.restore(revision, summary.value.revision), { success: '已恢复此版本并暂停自动更新' })
  await load()
}
const editing = ref(null)
const showEditor = ref(false)
const form = ref({ title: '', body: '', priority: 100 })

async function load() {
  await run(async () => {
    items.value = (await api.pinned.list()).items
    summary.value = await api.systemSummary.get()
  })
}

function openCreate() {
  editing.value = null
  form.value = { title: '', body: '', priority: 100 }
  showEditor.value = true
}

function openEdit(row) {
  editing.value = row
  form.value = { title: row.title, body: row.body, priority: row.priority }
  showEditor.value = true
}

async function submit() {
  const payload = { ...form.value }
  const ok = editing.value
    ? await run(() => api.pinned.update(editing.value.id, payload), { success: '已更新' })
    : await run(() => api.pinned.create(payload), { success: '已添加' })
  if (ok !== undefined) {
    showEditor.value = false
    await load()
  }
}

async function remove(row) {
  const ok = await run(() => api.pinned.remove(row.id), { success: '已删除' })
  if (ok !== undefined) await load()
}

const columns = [
  {
    title: '优先级',
    key: 'priority',
    width: 90,
    sorter: (a, b) => a.priority - b.priority,
    render: (row) => h(NTag, { size: 'small', type: 'success', round: true }, { default: () => row.priority }),
  },
  { title: '标题', key: 'title', width: 240 },
  {
    title: '内容',
    key: 'body',
    render: (row) => h('div', { class: 'clamp-2', style: 'white-space: pre-wrap' }, row.body),
  },
  { title: '更新', key: 'updated_at', width: 165, render: (row) => formatTime(row.updated_at) },
  {
    title: '操作',
    key: 'actions',
    width: 150,
    render: (row) =>
      h(NSpace, { size: 4 }, {
        default: () => [
          h(NButton, { size: 'tiny', onClick: () => openEdit(row) }, { default: () => '编辑' }),
          h(
            NPopconfirm,
            { onPositiveClick: () => remove(row) },
            {
              trigger: () => h(NButton, { size: 'tiny', type: 'error', quaternary: true }, { default: () => '删除' }),
              default: () => `确定删除「${row.title}」？`,
            },
          ),
        ],
      }),
  },
]

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>固定记忆</h2>
      <n-space>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
        <n-button size="small" type="primary" @click="openCreate">新增</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0; margin-bottom: 16px">
      这一层<b>永不衰减、每轮必注入</b>。适合放身份、称呼、约定、雷区这类"绝对不能忘"的东西。
      内容会原样进 prompt，写短一点效果更好。
    </p>

    <n-card size="small" title="系统长期摘要" style="margin-bottom:16px">
      <n-space vertical>
        <n-text depth="3">依据用户原话低频更新，与下方手工固定内容分开。版本 {{ summary?.revision || 0 }} · {{ formatTime(summary?.updated_at) }}</n-text>
        <n-space>
          <n-button :loading="loading" :disabled="summary?.frozen" @click="refreshSummary">核对并更新</n-button>
          <n-button @click="freezeSummary">{{ summary?.frozen ? '恢复自动更新' : '暂停自动更新' }}</n-button>
        </n-space>
        <n-text v-if="summary?.error" type="warning">{{ summary.error }}；现有摘要保留。</n-text>
        <n-text v-if="summary?.skipped" depth="3">{{ summary.skipped }}</n-text>
        <div v-for="(item, index) in summary?.items || []" :key="index">
          <div>{{ item.text }}</div>
          <n-text depth="3"><span v-for="quote in item.evidence" :key="quote.message_id" style="margin-right: 12px">#{{ quote.message_id }} {{ formatTime(quote.at) }}：{{ quote.quote }}</span></n-text>
        </div>
        <n-empty v-if="!summary?.items?.length" description="尚未形成系统摘要，人工固定内容仍正常使用" />
        <n-collapse v-if="summary?.versions?.length">
          <n-collapse-item title="历史版本与撤销" name="versions">
            <div v-for="version in [...summary.versions].reverse()" :key="version.revision" style="margin-bottom:12px">
              <n-space align="center"><b>版本 {{ version.revision }}</b><n-button size="tiny" @click="restoreSummary(version.revision)">恢复并冻结</n-button></n-space>
              <div v-for="(item, index) in version.items" :key="index">{{ item.text }}</div>
            </div>
          </n-collapse-item>
        </n-collapse>
      </n-space>
    </n-card>
    <n-card size="small" title="手工固定内容（系统不会自动覆盖）">
      <n-data-table
        :data="items"
        :columns="columns"
        :bordered="false"
        size="small"
        :row-key="(row) => row.id"
        :loading="loading"
      />
      <n-empty v-if="!items.length && !loading" description="还没有固定记忆" style="padding: 32px 0" />
    </n-card>

    <n-modal v-model:show="showEditor" preset="card" :title="editing ? '编辑固定记忆' : '新增固定记忆'" style="max-width: 640px">
      <n-form label-placement="top">
        <n-form-item label="标题">
          <n-input v-model:value="form.title" placeholder="例如：他叫什么 / 每天的约定" maxlength="120" />
        </n-form-item>
        <n-form-item label="内容">
          <n-input
            v-model:value="form.body"
            type="textarea"
            :autosize="{ minRows: 5, maxRows: 14 }"
            placeholder="写具体、写短。这一层每轮都会占用 prompt 预算。"
          />
        </n-form-item>
        <n-form-item label="优先级（数值越大越靠前）">
          <n-input-number v-model:value="form.priority" :min="0" :max="999" />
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
