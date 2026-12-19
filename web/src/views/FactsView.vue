<script setup>
import { h, onMounted, reactive, ref } from 'vue'
import { NButton, NInputNumber, NPopconfirm, NSpace, NSwitch, NTag } from 'naive-ui'
import { api } from '../api'
import { formatTime } from '../store'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const rows = ref([])
const total = ref(0)
const page = ref(1)
const size = ref(20)

const query = reactive({
  search: '',
  order: 'recent',
  include_archived: false,
  pinned_only: false,
})

const ORDER_OPTIONS = [
  { label: '最新', value: 'recent' },
  { label: '最重要', value: 'importance' },
  { label: '最早', value: 'oldest' },
]

async function load() {
  await run(async () => {
    const payload = await api.facts.list({
      limit: size.value,
      offset: (page.value - 1) * size.value,
      search: query.search,
      order: query.order,
      include_archived: query.include_archived,
      pinned_only: query.pinned_only,
    })
    rows.value = payload.items
    total.value = payload.total
  })
}

function search() {
  page.value = 1
  load()
}

async function togglePin(row) {
  await run(() => api.facts.update(row.id, { pinned: !row.pinned }), { quiet: true })
  await load()
}

async function toggleArchive(row) {
  await run(() => api.facts.update(row.id, { archived: !row.archived }), { quiet: true })
  await load()
}

async function setImportance(row, value) {
  await run(() => api.facts.update(row.id, { importance: value }), { quiet: true })
}

async function remove(row) {
  const ok = await run(() => api.facts.remove(row.id), { success: '已删除' })
  if (ok !== undefined) await load()
}

const columns = [
  { type: 'selection', width: 40 },
  {
    title: '重要度',
    key: 'importance',
    width: 110,
    render: (row) =>
      h(NInputNumber, {
        value: row.importance,
        size: 'tiny',
        min: 0,
        max: 1,
        step: 0.05,
        'onUpdate:value': (value) => setImportance(row, value),
      }),
  },
  {
    title: '内容',
    key: 'text',
    render: (row) =>
      h('div', [
        h('div', { style: 'line-height: 1.7' }, row.text),
        row.tags?.length
          ? h(
              NSpace,
              { size: 4, style: 'margin-top: 6px' },
              {
                default: () =>
                  row.tags.map((tag) => h(NTag, { size: 'tiny', bordered: false }, { default: () => tag })),
              },
            )
          : null,
      ]),
  },
  { title: '创建', key: 'created_at', width: 160, render: (row) => formatTime(row.created_at) },
  {
    title: '命中',
    key: 'hit_count',
    width: 70,
    render: (row) => h(NTag, { size: 'tiny', bordered: false }, { default: () => row.hit_count }),
  },
  {
    title: '操作',
    key: 'actions',
    width: 200,
    render: (row) =>
      h(NSpace, { size: 4 }, {
        default: () => [
          h(
            NSwitch,
            {
              value: row.pinned,
              size: 'small',
              'onUpdate:value': () => togglePin(row),
            },
          ),
          h(NButton, { size: 'tiny', quaternary: true, onClick: () => toggleArchive(row) },
            { default: () => (row.archived ? '恢复' : '归档') }),
          h(
            NPopconfirm,
            { onPositiveClick: () => remove(row) },
            {
              trigger: () => h(NButton, { size: 'tiny', type: 'error', quaternary: true }, { default: () => '删除' }),
              default: () => '删除后无法恢复（建议用归档）。确定？',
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
      <h2>事实库</h2>
      <n-text depth="3" style="font-size: 13px">共 {{ total }} 条</n-text>
    </div>

    <n-card size="small" style="margin-bottom: 14px">
      <n-space align="center">
        <n-input
          v-model:value="query.search"
          placeholder="搜索内容"
          style="width: 240px"
          clearable
          @keyup.enter="search"
        />
        <n-select v-model:value="query.order" :options="ORDER_OPTIONS" style="width: 130px" @update:value="search" />
        <n-space align="center" size="small">
          <span class="muted" style="font-size: 13px">只看钉住</span>
          <n-switch v-model:value="query.pinned_only" size="small" @update:value="search" />
        </n-space>
        <n-space align="center" size="small">
          <span class="muted" style="font-size: 13px">包含已归档</span>
          <n-switch v-model:value="query.include_archived" size="small" @update:value="search" />
        </n-space>
        <n-button size="small" type="primary" :loading="loading" @click="search">查询</n-button>
      </n-space>
    </n-card>

    <n-card size="small">
      <n-data-table
        :data="rows"
        :columns="columns"
        :bordered="false"
        size="small"
        :row-key="(row) => row.id"
        :loading="loading"
        :scroll-x="1000"
      />
      <n-space justify="end" style="margin-top: 14px">
        <n-pagination
          v-model:page="page"
          v-model:page-size="size"
          :item-count="total"
          :page-sizes="[20, 50, 100]"
          show-size-picker
          @update:page="load"
          @update:page-size="search"
        />
      </n-space>
    </n-card>
  </div>
</template>
