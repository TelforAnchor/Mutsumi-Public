<script setup>
import { computed, h, onMounted, ref } from 'vue'
import { NTag } from 'naive-ui'
import { api } from '../api'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const data = ref(null)
const onlyIssues = ref(false)
const category = ref('')
const categories = [{ label: '全部模块', value: '' }, ...['连接与进程', '聊天与交付', '记忆与生活', '后台任务'].map((value) => ({ label: value, value }))]

const statusMeta = {
  ok: { label: '正常', type: 'success' },
  warn: { label: '需注意', type: 'warning' },
  fail: { label: '未运行/失败', type: 'error' },
  off: { label: '已关闭', type: 'default' },
  unknown: { label: '尚待验证', type: 'info' },
}

const rows = computed(() => {
  const checks = (data.value?.checks || []).filter((item) => !category.value || item.category === category.value)
  return onlyIssues.value
    ? checks.filter((item) => ['warn', 'fail', 'unknown'].includes(item.status))
    : checks
})

const findings = computed(() => data.value?.findings || [])
const summary = computed(() => data.value?.summary || {})
const overall = computed(() => data.value?.overall || 'unknown')

const overallText = computed(() => {
  if (overall.value === 'ok') return '当前检查项正常'
  if (overall.value === 'attention') return '部分功能尚待验证或存在需注意的记录'
  return '有功能明确未运行，先看下面的失败项'
})

const overallType = computed(() =>
  overall.value === 'ok' ? 'success' : overall.value === 'attention' ? 'warning' : 'error',
)

const columns = [
  { title: '功能', key: 'title', width: 170 },
  {
    title: '状态',
    key: 'status',
    width: 105,
    render: (row) => {
      const meta = statusMeta[row.status] || statusMeta.unknown
      return h(NTag, { type: meta.type, size: 'small', bordered: false }, { default: () => meta.label })
    },
  },
  {
    title: '配置',
    key: 'configured',
    width: 80,
    render: (row) => (row.configured ? '开启' : '关闭/未配'),
  },
  { title: '实际', key: 'actual', width: 130 },
  {
    title: '证据 / 说明',
    key: 'detail',
    render: (row) =>
      h('div', { style: 'line-height:1.65' }, [
        h('div', null, row.detail || '—'),
        row.evidence ? h('div', { style: 'color:#888;font-size:12px;margin-top:2px' }, row.evidence) : null,
      ]),
  },
  { title: '建议', key: 'action', width: 180, ellipsis: { tooltip: true } },
]

async function load() {
  await run(async () => {
    data.value = await api.system.health()
  })
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>运行监测</h2>
      <n-space>
        <n-button tag="a" href="#audit" size="small">需求自查</n-button>
        <n-select v-model:value="category" :options="categories" size="small" style="width: 160px" />
        <n-switch v-model:value="onlyIssues" size="small">
          <template #checked>只看待关注</template>
          <template #unchecked>全部功能</template>
        </n-switch>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0; margin-bottom: 16px">
      查看联系链、角色工具、记忆复盘、实际语音交付与后台任务。尚无调用记录的功能会显示未验证。
    </p>

    <n-spin :show="loading">
      <n-alert :type="overallType" :show-icon="true" style="margin-bottom: 14px">
        <b>{{ overallText }}</b>
        <div v-if="data" class="muted" style="font-size: 12.5px; margin-top: 4px">
          检查时间 {{ data.generatedAt }} · 累计运行 {{ data.activeHours }} 小时
        </div>
      </n-alert>

      <n-space size="large" style="margin-bottom: 14px">
        <n-statistic label="正常" :value="summary.ok ?? 0" />
        <n-statistic label="需注意" :value="summary.warn ?? 0" />
        <n-statistic label="失败" :value="summary.fail ?? 0" />
        <n-statistic label="已关闭" :value="summary.off ?? 0" />
        <n-statistic label="无法判断" :value="summary.unknown ?? 0" />
      </n-space>

      <n-alert v-if="findings.length" type="warning" :show-icon="true" style="margin-bottom: 14px">
        发现 {{ findings.length }} 项需要确认：
        <span v-for="item in findings.slice(0, 6)" :key="item.key" style="margin-left: 8px">
          {{ item.title }}
        </span>
        <span v-if="findings.length > 6">…</span>
      </n-alert>

      <n-data-table
        size="small"
        :columns="columns"
        :data="rows"
        :row-key="(row) => row.key"
        :pagination="false"
        :bordered="false"
        striped
      />
      <n-empty v-if="!rows.length" description="没有需要显示的检查项" style="padding: 30px 0" />
    </n-spin>
  </div>
</template>
