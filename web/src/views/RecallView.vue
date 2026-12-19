<script setup>
import { ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'

const { loading, run, notify } = useAsync()
const query = ref('')
const result = ref(null)

async function search() {
  const payload = await run(() => api.recall(query.value))
  if (payload) result.value = payload
}

async function consolidate() {
  const payload = await run(() => api.consolidate())
  if (!payload) return
  if (payload.ok) notify(payload.summary)
  else notify(payload.reason || payload.error || '没有可归纳的内容', 'warning')
}

async function maintenance() {
  const payload = await run(() => api.maintenance())
  if (payload) notify(payload.summary)
}
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>记忆检索</h2>
      <n-space>
        <n-button size="small" :loading="loading" @click="consolidate">立即归纳一次</n-button>
        <n-button size="small" :loading="loading" @click="maintenance">跑一次保养</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0; margin-bottom: 16px">
      输入一句话，看她在回复之前到底想起了什么。<b>这是排查「她怎么突然提起那件事」最快的方法</b>——
      下面展示的就是真正会进 prompt 的文本。
    </p>

    <n-card size="small" style="margin-bottom: 14px">
      <n-space>
        <n-input
          v-model:value="query"
          placeholder="例如：我下周要交实习报告，有点烦"
          style="width: 460px"
          @keyup.enter="search"
        />
        <n-button type="primary" :loading="loading" @click="search">检索</n-button>
      </n-space>
    </n-card>

    <template v-if="result">
      <n-card size="small" title="检索参数" style="margin-bottom: 14px">
        <n-descriptions :column="3" size="small" label-placement="left">
          <n-descriptions-item label="候选池">
            事实 {{ result.debug.factPool }} / 情景 {{ result.debug.episodePool }}
          </n-descriptions-item>
          <n-descriptions-item label="语义检索">
            {{ result.debug.semantic ? '已启用' : '未配置 embedding，已重新分配权重' }}
          </n-descriptions-item>
          <n-descriptions-item label="耗时">{{ result.debug.elapsedMs }} ms</n-descriptions-item>
        </n-descriptions>
        <n-space v-if="result.debug.weights" size="small" style="margin-top: 8px">
          <n-tag v-for="(value, key) in result.debug.weights" :key="key" size="tiny" :bordered="false">
            {{ key }} {{ value }}
          </n-tag>
        </n-space>
      </n-card>

      <n-card size="small" title="最终注入 prompt 的文本" style="margin-bottom: 14px">
        <div class="prompt-preview">{{ result.block }}</div>
      </n-card>

      <n-space align="start" size="large">
        <n-card size="small" title="命中事实" style="flex: 1; min-width: 0">
          <n-empty v-if="!result.facts.length" description="没有命中" />
          <div v-for="item in result.facts" :key="item.id" class="log-entry">
            <div class="log-head">#{{ item.id }} · 得分 {{ item.score }}</div>
            <div style="font-size: 13.5px; line-height: 1.75">{{ item.text }}</div>
          </div>
        </n-card>
        <n-card size="small" title="命中情景" style="flex: 1; min-width: 0">
          <n-empty v-if="!result.episodes.length" description="没有命中" />
          <div v-for="item in result.episodes" :key="item.id" class="log-entry">
            <div class="log-head">#{{ item.id }} · 得分 {{ item.score }}</div>
            <div style="font-size: 13.5px; line-height: 1.75">{{ item.text }}</div>
          </div>
        </n-card>
      </n-space>
    </template>

    <n-empty v-else description="输入一句话开始检索" style="padding: 60px 0" />
  </div>
</template>
