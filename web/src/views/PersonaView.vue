<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const layers = ref([])
const slug = ref('mutsumi')
const body = ref('')
const original = ref('')
const totalChars = ref(0)

const preview = ref('')
const previewMeta = ref(null)
const showPreview = ref(false)

const dirty = computed(() => body.value !== original.value)

const LAYER_HINT = {
  mutsumi: '最高优先级。与其它层冲突时以这里为准。改这里最直接影响「像不像」。',
  canon: '世界观与背景。它让回复有底，但不需要主动提起。',
  style: '语言风格。改这里比改人设更立竿见影——正反例对照最有效。',
  motif: '意象库与生活素材。让句子有质感的具体细节。',
  boundary: '亲密互动的三档边界：自然允许 / 会害羞 / 角色内克制拒绝。',
}

async function loadList() {
  await run(async () => {
    const payload = await api.persona.list()
    layers.value = payload.layers
    totalChars.value = payload.totalChars
    if (!layers.value.some((item) => item.slug === slug.value && item.present)) {
      slug.value = layers.value.find((item) => item.present)?.slug ?? ''
    }
    if (slug.value) await loadLayer()
  })
}

async function loadLayer() {
  if (!slug.value) return
  await run(async () => {
    const payload = await api.persona.get(slug.value)
    body.value = payload.body
    original.value = payload.body
  })
}

async function save() {
  const result = await run(() => api.persona.save(slug.value, body.value), { success: '已热重载，下一轮生效' })
  if (result) {
    original.value = body.value
    totalChars.value = result.totalChars
  }
}

function revert() {
  body.value = original.value
}

async function openPreview() {
  const payload = await run(() => api.persona.preview())
  if (!payload) return
  preview.value = payload.prompt
  previewMeta.value = payload
  showPreview.value = true
}

function pick(value) {
  if (dirty.value && !window.confirm('当前层有未保存的改动，确定切换？')) return
  slug.value = value
  loadLayer()
}

onMounted(loadList)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>人设提示词</h2>
      <n-space>
        <n-text depth="3" style="font-size: 13px">共 {{ totalChars }} 字</n-text>
        <n-button size="small" @click="openPreview">预览最终 prompt</n-button>
        <n-button size="small" :disabled="!dirty" @click="revert">撤销</n-button>
        <n-button size="small" type="primary" :disabled="!dirty" :loading="loading" @click="save">
          保存并热重载
        </n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0; margin-bottom: 16px">
      五层 markdown，按<b>角色卡 → 世界观 → 语言风格 → 意象 → 边界</b>的顺序拼进 system prompt。
      保存后立即生效，不需要重启。改动前建议先点「预览最终 prompt」看看整体效果。
    </p>

    <n-space align="start" size="large">
      <n-card size="small" style="width: 220px; flex: none" title="层级">
        <n-space vertical size="small">
          <n-button
            v-for="item in layers"
            :key="item.slug"
            size="small"
            block
            :type="item.slug === slug ? 'primary' : 'default'"
            :ghost="item.slug !== slug"
            :disabled="!item.present"
            @click="pick(item.slug)"
          >
            {{ item.title }}
            <span v-if="item.present" class="muted" style="margin-left: 6px">{{ item.chars }}</span>
          </n-button>
        </n-space>
      </n-card>

      <n-card size="small" style="flex: 1; min-width: 0">
        <template #header>
          <n-space align="center" size="small">
            <span>{{ layers.find((item) => item.slug === slug)?.title ?? slug }}</span>
            <n-tag v-if="dirty" size="tiny" type="warning" round>未保存</n-tag>
          </n-space>
        </template>
        <n-alert v-if="LAYER_HINT[slug]" type="default" :bordered="false" style="margin-bottom: 12px">
          {{ LAYER_HINT[slug] }}
        </n-alert>
        <n-input
          v-model:value="body"
          type="textarea"
          :autosize="{ minRows: 26, maxRows: 44 }"
          placeholder="这一层还没有内容"
          style="font-family: 'Cascadia Mono', Consolas, monospace; font-size: 13px"
        />
      </n-card>
    </n-space>

    <n-modal v-model:show="showPreview" preset="card" title="最终 system prompt（示例消息）" style="max-width: 1000px">
      <n-space align="center" style="margin-bottom: 12px">
        <n-tag size="small" :bordered="false">字符 {{ previewMeta?.chars }}</n-tag>
        <n-tag size="small" :bordered="false">估算 tokens {{ previewMeta?.estimatedTokens }}</n-tag>
        <n-tag size="small" :bordered="false">
          检索：事实 {{ previewMeta?.recall?.facts?.length ?? 0 }} / 情景数量见下
        </n-tag>
      </n-space>
      <div class="prompt-preview">{{ preview }}</div>
    </n-modal>
  </div>
</template>
