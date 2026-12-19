<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const slots = ref({})
const availability = ref({})
const usage = ref({})
const results = ref(null)
const vision = ref(null)
const testUrl = ref('')
const testResult = ref(null)

const SLOT_META = {
  chat: { label: '角色扮演', hint: '负责对话表达；以当前配置和实际体验为准。' },
  vision: { label: '图片理解', hint: '负责当前识图流程，再将结果交给聊天模型。' },
  summarize: { label: '归纳压缩', hint: '负责记忆主体、时间、状态与证据，准确性优先。' },
  embedding: { label: '向量化', hint: '记忆检索用。不配也能跑，但召回质量会下降。' },
}

async function load() {
  await run(async () => {
    const [payload, visionPayload] = await Promise.all([api.system.models(), api.vision.status()])
    slots.value = payload.slots
    availability.value = payload.availability
    usage.value = payload.usage
    vision.value = visionPayload
  })
}

async function test() {
  // 不能用 quiet：失败时界面一声不吭，用户会以为模型是通的。
  const payload = await run(() => api.system.testModels(), { success: '测试完成' })
  if (payload) results.value = payload.results
}

async function testVision() {
  if (!testUrl.value.trim()) return
  const result = await run(() => api.vision.describeUrl(testUrl.value.trim()))
  if (result) testResult.value = result
}

async function clearVisionCache() {
  await run(() => api.vision.clearCache(), { success: '已清空识图缓存' })
  await load()
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>模型调用情况</h2>
      <n-space>
        <n-button size="small" :loading="loading" @click="test">连通性测试</n-button>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <n-alert type="info" :bordered="false" style="margin-bottom: 16px">
      模型配置在「设置 · 模型与 API」页实时编辑（存数据库），保存后立即生效；
      <span class="mono">.env</span> 里写的只是初始默认值。
      四个槽位可以指向完全不同的供应商——只要接口是 OpenAI 兼容的。
    </n-alert>

    <n-card size="small" title="今日用量" style="margin-bottom: 16px">
      <n-descriptions :column="4" size="small" label-placement="left">
        <n-descriptions-item label="调用">{{ usage.calls ?? 0 }} 次</n-descriptions-item>
        <n-descriptions-item label="输入 tokens">{{ usage.promptTokens ?? 0 }}</n-descriptions-item>
        <n-descriptions-item label="输出 tokens">{{ usage.completionTokens ?? 0 }}</n-descriptions-item>
        <n-descriptions-item label="平均耗时">{{ usage.avgLatencyMs ?? 0 }} ms</n-descriptions-item>
      </n-descriptions>
      <n-space v-if="usage.callsBySlot && Object.keys(usage.callsBySlot).length" size="small" style="margin-top: 8px">
        <n-tag v-for="(value, key) in usage.callsBySlot" :key="key" size="tiny" :bordered="false">
          {{ key }} {{ value }}
        </n-tag>
      </n-space>
    </n-card>

    <n-card size="small" title="识图" style="margin-bottom: 16px">
      <template #header-extra>
        <n-space align="center" size="small">
          <n-tag size="tiny" :type="vision?.available ? 'success' : 'warning'" :bordered="false">
            {{ vision?.available ? '可用' : '未配置 vision 槽位' }}
          </n-tag>
          <n-button size="tiny" @click="clearVisionCache">清空缓存</n-button>
        </n-space>
      </template>

      <p class="page-hint" style="margin: 0 0 10px">
        角色模型是纯文本的，看图必须先经 vision 槽位转成描述再注入。
        同一张图按内容哈希缓存，只识别一次。识图失败会退回「（发来一张图片）」，不影响回复。
      </p>

      <n-descriptions :column="3" size="small" label-placement="left">
        <n-descriptions-item label="已识别">{{ vision?.described ?? 0 }} 张</n-descriptions-item>
        <n-descriptions-item label="命中缓存">{{ vision?.cached ?? 0 }} 张</n-descriptions-item>
        <n-descriptions-item label="失败">{{ vision?.failed ?? 0 }} 张</n-descriptions-item>
        <n-descriptions-item label="单条上限">{{ vision?.maxImages ?? 3 }} 张</n-descriptions-item>
        <n-descriptions-item label="缓存目录" :span="2">{{ vision?.cacheDir }}</n-descriptions-item>
      </n-descriptions>

      <n-divider />

      <n-space>
        <n-input v-model:value="testUrl" placeholder="贴一个图片 http(s) 地址试识别" style="width: 420px" />
        <n-button size="small" :loading="loading" @click="testVision">试识别</n-button>
      </n-space>
      <n-alert v-if="testResult" type="default" :bordered="false" style="margin-top: 10px">
        <template v-if="testResult.ok">
          <div><b>{{ testResult.kind }}</b>&emsp;{{ testResult.description }}</div>
          <div v-if="testResult.textInImage" class="kv-line">文字：{{ testResult.textInImage }}</div>
          <div v-if="testResult.appOrGame" class="kv-line">应用：{{ testResult.appOrGame }}</div>
        </template>
        <template v-else>{{ testResult.error || '识别失败' }}</template>
      </n-alert>
    </n-card>

    <n-card v-if="Object.keys(usage.detailsByModel || {}).length" size="small" title="实际调用参数与推理用量" style="margin-bottom:16px">
      <p class="page-hint">以下为新版启动后的统计。推理 Token 可能已包含在输出用量中，不额外相加；供应商未返回的用量标为未知。</p>
      <div v-for="(item, key) in usage.detailsByModel" :key="key" class="log-entry">
        <b>{{ SLOT_META[item.slot]?.label || item.slot }} · {{ item.model }}</b>
        <div>已记录 {{ item.calls }} 次 · 推理 {{ item.reasoningReportedCalls ? item.reasoningTokens : '未知' }} · 缓存输入 {{ item.cachedReportedCalls ? item.cachedPromptTokens : '未知' }}</div>
        <div class="muted">最近请求：{{ JSON.stringify(item.lastParameters) }} · 尝试 {{ item.lastAttempts }} 次 · 结束原因 {{ item.lastFinishReason || '未知' }}</div>
        <n-text v-if="item.droppedParameters?.length" type="warning">此次降级移除了 {{ item.droppedParameters.join('、') }}</n-text>
      </div>
    </n-card>
    <n-space vertical size="large">
      <n-card v-for="(slot, name) in slots" :key="name" size="small">
        <template #header>
          <n-space align="center" size="small">
            <span>{{ SLOT_META[name]?.label ?? name }}</span>
            <n-tag size="tiny" :type="availability[name] ? 'success' : 'warning'" :bordered="false">
              {{ availability[name] ? '已配置' : '未配置' }}
            </n-tag>
            <n-tag v-if="results?.[name]" size="tiny" :type="results[name].ok ? 'success' : 'error'" :bordered="false">
              {{ results[name].ok ? `可用 ${results[name].latencyMs ?? ''}ms` : '不可用' }}
            </n-tag>
          </n-space>
        </template>

        <p class="page-hint" style="margin: 0 0 10px">{{ SLOT_META[name]?.hint }}</p>

        <n-descriptions :column="2" size="small" label-placement="left" bordered>
          <n-descriptions-item label="接口地址">{{ slot.baseUrl }}</n-descriptions-item>
          <n-descriptions-item label="模型">{{ slot.model }}</n-descriptions-item>
          <n-descriptions-item label="密钥">{{ slot.apiKeyMasked || '（未配置）' }}</n-descriptions-item>
          <n-descriptions-item label="温度 / 上限">
            {{ slot.temperature }} / {{ slot.maxTokens || '—' }}
          </n-descriptions-item>
        </n-descriptions>

        <n-alert v-if="results?.[name] && !results[name].ok" type="error" :bordered="false" style="margin-top: 10px">
          {{ results[name].error }}
        </n-alert>

        <div class="muted mono" style="margin-top: 10px; font-size: 12px">
          MUTSUMI_LLM_{{ name.toUpperCase() }}_API_KEY=…
        </div>
      </n-card>
    </n-space>
  </div>
</template>
