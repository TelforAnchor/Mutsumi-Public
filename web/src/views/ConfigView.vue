<script setup>
/**
 * 通用配置页。
 *
 * 字段完全由后端的 schema 驱动——前端不写死任何一项。加设置项只改
 * app/config.py 的 CONFIG_SECTIONS，这里自动就出来了。
 */
import { computed, nextTick, onMounted, onUnmounted, reactive, ref } from 'vue'
import { configGroups, fieldMatches } from '../configIndex'
import { api } from '../api'
import { refreshStatus } from '../store'
import { useAsync } from '../useAsync'
import { useUnsavedChanges } from '../useUnsavedChanges'

const { loading, run, notify } = useAsync()
const sections = ref([])
const activeTab = ref('models')
const query = ref('')
const onlyChanged = ref(false)
const visible = computed(() => sections.value.map(group => ({
  ...group, fields: group.fields.filter(field => field.key !== "sticker_probability" && fieldMatches(field, query.value) &&
    (!onlyChanged.value || field.overridden || dirty[field.key])),
})).filter(group => group.fields.length))
const selected = computed(() => visible.value.find(group => group.key === activeTab.value) || visible.value[0])
function locate() {
  if (window.location.hash.split('?')[0] !== '#config') return
  const key = new URLSearchParams(window.location.hash.split('?')[1]).get('field')
  const group = sections.value.find(item => item.fields.some(field => field.key === key))
  if (!group) return
  query.value = ''
  onlyChanged.value = false
  activeTab.value = group.key
  nextTick(() => {
    const row = document.getElementById('field-' + key)
    row?.scrollIntoView({ block: 'center' })
    row?.focus({ preventScroll: true })
  })
}
const form = reactive({})
const dirty = reactive({})
const testing = ref({})
const testResults = ref({})

async function exportConfig() {
  const payload = await run(() => api.config.export())
  if (!payload) return
  const url = URL.createObjectURL(new Blob([JSON.stringify(payload.config, null, 2)], { type: 'application/json' }))
  const link = document.createElement('a')
  link.href = url
  link.download = 'mutsumi-config.json'
  link.click()
  window.setTimeout(() => URL.revokeObjectURL(url), 1000)
}

function showModelUsage() { window.location.hash = 'models' }

const dirtyKeys = computed(() => Object.keys(dirty).filter((key) => dirty[key]))
useUnsavedChanges(() => dirtyKeys.value.length > 0)
const restartKeys = computed(() => dirtyKeys.value.filter((key) => fieldOf(key)?.restart))

const fieldIndex = computed(() => {
  const index = {}
  for (const section of sections.value) {
    for (const field of section.fields) index[field.key] = field
  }
  return index
})

function fieldOf(key) {
  return fieldIndex.value[key]
}

async function load() {
  await run(async () => {
    const payload = await api.config.get()
    sections.value = configGroups(payload.sections)
    for (const section of payload.sections) {
      for (const field of section.fields) {
        form[field.key] = field.value
        dirty[field.key] = false
      }
    }
  })
}

function touch(key) {
  dirty[key] = true
}

async function save() {
  const values = {}
  for (const key of dirtyKeys.value) values[key] = form[key]
  if (!Object.keys(values).length) {
    notify('没有改动', 'warning')
    return
  }

  const result = await run(() => api.config.save(values))
  if (!result) return
  if (Object.keys(result.rejected).length) {
    const detail = Object.entries(result.rejected)
      .map(([key, reason]) => `${fieldOf(key)?.label ?? key}：${reason}`)
      .join('；')
    notify(detail, 'error')
    for (const key of Object.keys(values)) {
      if (!(key in result.rejected)) dirty[key] = false
    }
    await refreshStatus()
    return // 保留被拒绝字段的输入，不能用重新载入覆盖用户尚未保存的内容。
  } else {
    notify(result.message)
  }
  await load()
  await refreshStatus()
}

async function reset(section) {
  const keys = section.fields.filter((field) => field.overridden).map((field) => field.key)
  if (!keys.length) {
    notify('这一组没有改过的项', 'warning')
    return
  }
  const keep = Object.fromEntries(dirtyKeys.value.filter(key => !keys.includes(key)).map(key => [key, form[key]]))
  const done = await run(() => api.config.reset(keys), { success: '已恢复默认值（需重启）' })
  if (!done) return
  await load()
  for (const [key, value] of Object.entries(keep)) { form[key] = value; touch(key) }
}

async function testSlot(slot) {
  testing.value[slot] = true
  try {
    const result = await api.config.test({
      slot,
      base_url: form[`llm_${slot}_base_url`],
      api_key: form[`llm_${slot}_api_key`] || '',
      model: form[`llm_${slot}_model`],
      temperature: form[`llm_${slot}_temperature`] ?? 0.7,
      max_tokens: form[`llm_${slot}_max_tokens`] ?? 256,
    })
    testResults.value[slot] = result
    // 「连通」只说明这组值能用，**不代表已经保存**。早先这里只说连通，
    // 用户测完以为配好了，其实表单没提交——发图片依旧只得到占位符。
    if (result.ok) {
      notify(`${slot} 连通（${result.latencyMs ?? '—'}ms）—— 测试用的是表单里的值，记得点「保存」`)
    } else {
      notify(result.error || '连不通', 'error')
    }
  } catch (error) {
    testResults.value[slot] = { ok: false, error: error.message }
    notify(error.message, 'error')
  } finally {
    testing.value[slot] = false
  }
}

const SLOT_LABEL = { chat: '角色扮演', vision: '图片理解', summarize: '记忆归纳', embedding: '向量化' }

function isSlotKey(key) {
  return /^llm_(chat|vision|summarize|embedding)_model$/.test(key)
}

function slotOf(key) {
  const match = key.match(/^llm_(chat|vision|summarize|embedding)_/)
  return match ? match[1] : ''
}

/** 每个槽位的第一项上面插一条分隔小标题 + 测试按钮 */
function slotHeader(field) {
  return isSlotKey(field.key) ? slotOf(field.key) : ''
}

onMounted(async () => { window.addEventListener('hashchange', locate); await load(); locate() })
onUnmounted(() => window.removeEventListener('hashchange', locate))
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>设置</h2>
      <n-space>
        <n-button size="small" @click="exportConfig">导出脱敏配置</n-button>
        <n-button size="small" @click="showModelUsage">模型调用情况</n-button>
        <n-tag v-if="dirtyKeys.length" type="warning" size="small" round>
          {{ dirtyKeys.length }} 项未保存
        </n-tag>
        <n-tag v-if="restartKeys.length" type="info" size="small" round>
          {{ restartKeys.length }} 项需重启
        </n-tag>
        <n-button size="small" :disabled="!dirtyKeys.length" @click="load">撤销</n-button>
        <n-button size="small" :loading="loading" @click="load">重新载入</n-button>
        <n-button size="small" type="primary" :disabled="!dirtyKeys.length" :loading="loading" @click="save">
          保存
        </n-button>
      </n-space>
    </div>

    <section class="config-index">
      <div class="config-filters">
<n-input v-model:value="query" clearable placeholder="搜索设置名称、用途或配置键" aria-label="搜索设置" />
        <label><n-checkbox v-model:checked="onlyChanged">只看已调整</n-checkbox></label>
      </div>
      <nav aria-label="设置分类" class="section-pills">
        <button v-for="group in visible" :key="group.key" :aria-pressed="selected?.key === group.key"
          @click="activeTab = group.key">
{{ group.title }} <small>{{ group.fields.length }}</small>
</button>
      </nav>
    </section>
    <n-empty v-if="!selected && !loading" description="没有匹配的设置" />
    <section v-for="section in selected ? [selected] : []" :key="section.key">
      <div class="subheading">
<h3>{{ section.title }}</h3>
        <n-popconfirm @positive-click="reset(sections.find(group => group.key === section.key))">
          <template #trigger><n-button text size="small">恢复本组默认值</n-button></template>
          确认恢复「{{ section.title }}」整组已保存的覆盖值？
        </n-popconfirm>
      </div>
        <n-card size="small">
          <template v-for="field in section.fields" :key="field.key">
            <!-- 模型槽位之间插一条分隔，避免四组字段连成一片看不出来 -->
            <template v-if="slotHeader(field)">
              <n-divider v-if="field.key !== section.fields[0].key" style="margin: 12px 0 16px" />
              <div class="slot-banner">
                <n-tag type="success" size="small" :bordered="false">
                  {{ SLOT_LABEL[slotHeader(field)] }}
                </n-tag>
                <n-button
                  size="tiny"
                  secondary
                  :loading="testing[slotHeader(field)]"
                  @click="testSlot(slotHeader(field))"
                >
                  测试连通性
                </n-button>
                <n-text
                  v-if="testResults[slotHeader(field)]"
                  :type="testResults[slotHeader(field)].ok ? 'success' : 'error'"
                  style="font-size: 12.5px"
                >
                  {{ testResults[slotHeader(field)].ok
                    ? `可用 ${testResults[slotHeader(field)].latencyMs ?? ''}ms`
                    : testResults[slotHeader(field)].error }}
                </n-text>
              </div>
            </template>

            <n-form-item
              :id="'field-' + field.key" tabindex="-1" class="config-row"
              :label="field.label"
              label-placement="left"
              label-width="220"
              :show-feedback="false"
              style="margin-bottom: 12px"
            >
              <template #label><span class="field-label">{{ field.label }}<code>{{ field.key }}</code></span></template>
              <n-space align="center" style="width: 100%">
                <!-- 布尔 -->
                <n-switch
                  v-if="field.type === 'bool'"
                  :value="Boolean(form[field.key])"
                  @update:value="(value) => { form[field.key] = value; touch(field.key) }"
                />

                <!-- 数值 -->
                <n-input-number
                  v-else-if="field.type === 'number' || field.type === 'float'"
                  :value="form[field.key]"
                  :min="field.minimum ?? undefined"
                  :max="field.maximum ?? undefined"
                  :step="field.type === 'float' ? 0.05 : 1"
                  style="width: 220px"
                  @update:value="(value) => { form[field.key] = value; touch(field.key) }"
                />

                <!-- 下拉 -->
                <n-select
                  v-else-if="field.type === 'select'"
                  :value="form[field.key]"
                  :options="field.options"
                  style="width: 320px"
                  @update:value="(value) => { form[field.key] = value; touch(field.key) }"
                />

                <!-- 密钥 -->
                <n-input
                  v-else-if="field.secret"
                  :value="form[field.key]"
                  type="password"
                  show-password-on="click"
                  :placeholder="field.hasValue ? '已配置（留空 = 不修改）' : '还没填'"
                  style="width: 420px"
                  @update:value="(value) => { form[field.key] = value; touch(field.key) }"
                />

                <!-- 其他文本 / 时间 / 数字列表 -->
                <n-input
                  v-else
                  :value="form[field.key]"
                  :placeholder="field.type === 'time' ? 'HH:MM' : field.type === 'intlist' ? '逗号分隔' : ''"
                  :type="field.type === 'text' && String(field.key).includes('url') ? 'text' : 'text'"
                  style="width: 420px"
                  @update:value="(value) => { form[field.key] = value; touch(field.key) }"
                />

                <n-tag v-if="dirty[field.key]" size="tiny" type="warning" round>未保存</n-tag>
                <n-tag v-else-if="field.restart" size="tiny" :bordered="false">需重启</n-tag>
                <n-tag v-else-if="field.overridden" size="tiny" type="success" :bordered="false">
                  已改过
                </n-tag>
                <n-popconfirm v-if="field.overridden" @positive-click="reset({fields:[field]})">
                  <template #trigger><n-button text size="tiny">恢复此项</n-button></template>
                  恢复「{{ field.label }}」的默认值？
                </n-popconfirm>
                <span v-if="field.hint" class="muted" style="font-size: 12px">{{ field.hint }}</span>
              </n-space>
            </n-form-item>
          </template>
        </n-card>
    </section>
  </div>
</template>
