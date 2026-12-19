<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const items = ref([])
const filter = ref('')
const autoRefresh = ref(false)
let timer = null

const filtered = computed(() => {
  const keyword = filter.value.trim()
  if (!keyword) return items.value
  return items.value.filter(
    (item) =>
      item.section.includes(keyword) ||
      item.body.includes(keyword) ||
      Object.values(item.fields || {}).some((value) => String(value).includes(keyword)),
  )
})

async function load() {
  await run(async () => {
    items.value = (await api.perspective(200)).items
  }, { quiet: true })
}

function toggleAuto() {
  if (timer) {
    clearInterval(timer)
    timer = null
  }
  if (autoRefresh.value) timer = setInterval(load, 5000)
}

onMounted(async () => {
  await load()
})

onUnmounted(() => {
  if (timer) clearInterval(timer)
})
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>数据透视日志</h2>
      <n-space align="center">
        <span class="muted" style="font-size: 13px">自动刷新（5 秒）</span>
        <n-switch v-model:value="autoRefresh" size="small" @update:value="toggleAuto" />
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0; margin-bottom: 16px">
      每一轮对话都记了：发了什么、召回了哪些记忆、守卫有没有拦、模型耗时多少。
      <b>出问题时，先翻这里。</b>完整日志也在 <span class="mono">data/logs/</span> 下的文本文件里。
    </p>

    <n-card size="small" style="margin-bottom: 14px">
      <n-input v-model:value="filter" placeholder="过滤（标题 / 内容 / 字段）" clearable />
    </n-card>

    <n-card size="small">
      <n-empty v-if="!filtered.length" description="还没有日志" style="padding: 60px 0" />
      <div v-for="(item, index) in filtered" :key="index" class="log-entry">
        <div class="log-head">{{ item.ts }}</div>
        <div class="log-title">{{ item.section }}</div>
        <pre v-if="item.body">{{ item.body }}</pre>
        <div v-if="Object.keys(item.fields || {}).length" style="margin-top: 6px">
          <n-space size="small">
            <n-tag v-for="(value, key) in item.fields" :key="key" size="tiny" :bordered="false">
              {{ key }}: {{ value }}
            </n-tag>
          </n-space>
        </div>
      </div>
    </n-card>
  </div>
</template>
