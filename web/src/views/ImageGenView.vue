<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'
import { useUnsavedChanges } from '../useUnsavedChanges'

const styles = [
  { value: 'auto', label: '自动判断' },
  { value: 'scenery_pov', label: '纯景物随手拍（不出镜）' },
  { value: 'photo_2_5d', label: '2.5D 仿现实（出镜）' },
  { value: 'anime_2d', label: '纯二次元（出镜）' },
]
const shotNames = { portrait: '固定机位', selfie: '自拍', environment: '环境', object_pov: '物品' }
const photoLabels = {
  confirmed: '已确认交付', generated: '已生成 · 暂无交付确认', declined: '不想拍', unavailable: '当前不方便',
  invalid_request: '旧版请求无效', photo_context_error: '拍摄环境异常', invalid_photo_args: '构图参数缺失或无效',
  budget_exhausted: '预算或张数已用完', photo_disabled: '拍照已关闭', image_gen_failed: '生成失败', ok: '工具成功',
}
const modeLabels = { scenery_pov: '纯景物', photo_2_5d: '2.5D 仿现实', anime_2d: '二次元' }
const outfitLabels = {
  casual: '日常便服',
  school: '月之森校服',
  school_winter: '月之森校服',
  school_summer: '月之森校服',
  guitar: '粉色七弦吉他',
  none: '无需服装',
}
const refLabels = {
  'character_face.jpg': '1 · 人设主图（私服）',
  'outfit_casual.jpg': '2 · 日常便服（09/30/34）',
  'outfit_school.jpg': '3 · 月之森校服（冬/夏）',
  'outfit_guitar.jpg': '4 · 粉色七弦吉他',
  'style_2_5d_1.jpg': '5 · 2.5D 室内标杆',
  'style_2_5d_2.jpg': '6 · 2.5D 室外标杆',
}
const examples = [
  { label: '午后小店 · 冰芒果汁', idea: '桌上放着一杯冰芒果汁，玻璃杯上挂着水珠，背景是午后小店。', style: 'scenery_pov' },
  { label: '街角暖灯书店', idea: '路过街角的暖灯书店，隔着玻璃看到一排书，想拍给你看。', style: 'scenery_pov' },
  { label: '雨天烤面包 · 2.5D', idea: '雨天早晨，我在厨房烤面包，窗外的雨光落在木台面上。', style: 'photo_2_5d' },
  { label: '抱着吉他 · 二次元', idea: '排练间隙抱着吉他望窗外，斜斜的日光落在琴弦上。', style: 'anime_2d' },
]
const fieldMap = {
  image_gen_provider: 'provider',
  image_gen_base_url: 'baseUrl',
  image_gen_model: 'model',
  image_gen_resolution: 'resolution',
  image_gen_default_style: 'defaultStyle',
  image_gen_enabled: 'enabled',
  chat_photo_enabled: 'chatPhoto',
  image_gen_use_references: 'useReferences',
  image_gen_daily_max: 'dailyMax',
  image_gen_unit_price_cny: 'unitPriceCny',
  image_gen_daily_budget_cny: 'dailyBudgetCny',
}
const budgetFields = [
  { key: 'image_gen_daily_max', label: '每日自动上限（张）', max: 20, step: 1 },
  { key: 'image_gen_unit_price_cny', label: '单张估算单价（元）', max: 10, step: 0.01 },
  { key: 'image_gen_daily_budget_cny', label: '每日估算预算（元）', max: 50, step: 0.01, hint: '填 0 表示不限预算' },
]

const { run, notify } = useAsync()
const status = ref(null)
const form = reactive({ image_gen_api_key: '' })
const idea = ref('')
const styleHint = ref('auto')
const preview = ref(null)
const promptOverride = ref('')
const generated = ref(null)
const trialError = ref('')
const trial = ref('')
const saving = ref(false)
const refreshing = ref(false)
const deleting = ref(null)
const uploadingRef = ref('')
const refFileInput = ref(null)
const pendingRefName = ref('')
const enlarged = ref(null)
const assets = reactive({})
const assetErrors = reactive({})
const requests = new Map()

const formChanges = computed(() => {
  if (!status.value) return {}
  const changes = Object.fromEntries(Object.entries(fieldMap)
    .filter(([key, property]) => form[key] !== status.value[property])
    .map(([key]) => [key, form[key]]))
  if (form.image_gen_api_key.trim()) changes.image_gen_api_key = form.image_gen_api_key.trim()
  return changes
})
const dirty = computed(() => Object.keys(formChanges.value).length > 0)
useUnsavedChanges(() => dirty.value)
const providers = computed(() => Object.entries(status.value?.presets ?? {})
  .map(([value, preset]) => ({ value, label: preset.label })))
const references = computed(() => {
  const pack = status.value?.references
  return pack ? [pack.character, ...Object.values(pack.outfits), ...pack.styles.photo_2_5d] : []
})
const readyRefs = computed(() => references.value.filter(item => item.ready).length)
const usage = computed(() => status.value?.usage)
const serviceState = computed(() => {
  if (!status.value) return '—'
  if (!status.value.apiKeyConfigured) return '待配置密钥'
  return status.value.enabled ? '自动生图已启用' : '可手动试画'
})
const money = (value) => `¥${Number(value ?? 0).toFixed(2)}`
const elapsed = (record) => `${(record.elapsed_ms / 1000).toFixed(1)} 秒`
const timeLabel = (record) => new Date(record.at * 1000).toLocaleString('zh-CN', { hour12: false })
const pictureUrl = (record) => record?.picture_key ? `/api/image-gen/picture/${record.picture_key}` : ''
const thumbnail = (record) => pictureUrl(record) ? `${pictureUrl(record)}?thumbnail=true` : ''

async function loadStatus(savedKeys = []) {
  refreshing.value = true
  try {
    const next = await run(() => api.imageGenStatus())
    if (!next) return
    const keep = formChanges.value
    status.value = next
    for (const [key, property] of Object.entries(fieldMap)) {
      form[key] = !savedKeys.includes(key) && Object.hasOwn(keep, key) ? keep[key] : next[property]
    }
  } finally {
    refreshing.value = false
  }
}

function chooseProvider(value) {
  form.image_gen_provider = value
  const preset = status.value.presets[value]
  form.image_gen_base_url = preset.base_url
  form.image_gen_model = preset.model
  form.image_gen_unit_price_cny = preset.unit_price_cny
}

async function saveConfig() {
  if (budgetFields.some(({ key }) => form[key] === null)) {
    notify('请填完整张数、单价和预算', 'warning')
    return
  }
  saving.value = true
  try {
    const result = await run(() => api.config.save(formChanges.value))
    if (!result) return
    if (result.applied?.includes('image_gen_api_key')) form.image_gen_api_key = ''
    const errors = Object.entries(result.rejected)
    if (errors.length) notify(errors.map(([key, reason]) => `${key}：${reason}`).join('；'), 'error')
    else notify('已保存生图配置')
    await loadScenes()
    await loadStatus(result.applied)
  } finally {
    saving.value = false
  }
}

watch([idea, styleHint], () => {
  preview.value = null
  promptOverride.value = ''
  trialError.value = ''
})
function applyExample(example) {
  idea.value = example.idea
  styleHint.value = example.style
}

async function runTrial(kind) {
  const payload = { idea: idea.value.trim(), style_hint: styleHint.value }
  if (!payload.idea) return
  trial.value = kind
  trialError.value = ''
  try {
    if (kind === 'preview') {
      preview.value = await run(() => api.translateImageIdea(payload))
    } else {
      generated.value = null
      const result = await run(() => api.testImageGen({ ...payload, prompt_override: promptOverride.value }))
      if (!result) return
      generated.value = result.ok ? result.record : null
      trialError.value = result.error
      status.value.usage = result.usage
      await loadStatus()
    }
  } finally {
    trial.value = ''
  }
}

async function deleteRecord(record) {
  deleting.value = record.id
  try {
    const result = await run(() => api.deleteImageGenRecord(record.id), { success: '已删除生成记录' })
    if (!result) return
    if (generated.value?.id === record.id) generated.value = null
    if (enlarged.value?.id === record.id) enlarged.value = null
    status.value.recent = status.value.recent.filter(item => item.id !== record.id)
    await loadStatus()
  } finally {
    deleting.value = null
  }
}

function pickRefFile(name) {
  pendingRefName.value = name
  if (refFileInput.value) {
    refFileInput.value.value = ''
    refFileInput.value.click()
  }
}

async function onRefFileSelected(event) {
  const file = event.target?.files?.[0]
  const name = pendingRefName.value
  if (!file || !name) return
  uploadingRef.value = name
  try {
    const dataUrl = await new Promise((resolve, reject) => {
      const reader = new FileReader()
      reader.onload = () => resolve(String(reader.result || ''))
      reader.onerror = () => reject(new Error('读取图片失败'))
      reader.readAsDataURL(file)
    })
    const result = await run(() => api.uploadImageGenRef(name, dataUrl), { success: `已替换参考图：${refLabels[name] || name}` })
    if (result?.references && status.value) status.value.references = result.references
  } finally {
    uploadingRef.value = ''
    pendingRefName.value = ''
  }
}

const assetPaths = computed(() => new Set([
  ...references.value.map(item => item.preview_url),
  ...(status.value?.recent ?? []).map(thumbnail),
  pictureUrl(generated.value),
  pictureUrl(enlarged.value),
].filter(Boolean)))

watch(assetPaths, async (paths) => {
  for (const [path, controller] of requests) {
    if (!paths.has(path)) {
      controller.abort()
      requests.delete(path)
    }
  }
  for (const path of Object.keys(assets)) {
    if (!paths.has(path)) {
      URL.revokeObjectURL(assets[path])
      delete assets[path]
    }
  }
  for (const path of Object.keys(assetErrors)) if (!paths.has(path)) delete assetErrors[path]
  await Promise.all([...paths].map(async (path) => {
    if (assets[path] || requests.has(path) || assetErrors[path]) return
    const controller = new AbortController()
    requests.set(path, controller)
    try {
      const blob = await api.imageGenAsset(path, controller.signal)
      if (!controller.signal.aborted) assets[path] = URL.createObjectURL(blob)
    } catch {
      if (!controller.signal.aborted) assetErrors[path] = true
    } finally {
      if (requests.get(path) === controller) requests.delete(path)
    }
  }))
})
const scenes = ref(null)
const sceneSaving = ref(false)
const states = { waiting: '排队中', running: '绘制中', ready: '等待补图', done: '已附原消息', cancelled: '已取消', failed: '未完成', unknown: '需核对' }
let refreshScenes
async function loadScenes() {
  try {
    scenes.value = await api.sceneJobs()
  } catch (error) {
    if (!scenes.value) notify(error.message, 'error')
  }
}
async function updateScene(changes) {
  sceneSaving.value = true
  try {
    await api.stickers.options(changes)
    await loadScenes()
    notify('现场画面设置已保存')
  } catch (error) { notify(error.message, 'error') }
  finally { sceneSaving.value = false }
}
async function cancelJob(event) {
  await run(() => api.cancelScene(event))
  await loadScenes()
}
onMounted(() => {
  loadStatus()
  loadScenes()
  refreshScenes = setInterval(() => { if (!document.hidden && !sceneSaving.value) loadScenes() }, 15000)
})
onUnmounted(() => clearInterval(refreshScenes))
onUnmounted(() => {
  for (const controller of requests.values()) controller.abort()
  for (const url of Object.values(assets)) URL.revokeObjectURL(url)
})
</script>

<template>
  <div class="page image-studio">
    <div class="page-head">
      <h2>生图工坊</h2>
      <n-button size="small" :loading="refreshing" :disabled="saving || !!trial || deleting !== null" @click="loadStatus()">
        刷新
      </n-button>
    </div>

    <div class="image-stats">
      <n-card size="small"><n-statistic label="服务状态" :value="serviceState" /></n-card>
      <n-card size="small">
        <n-statistic label="今日已生图" :value="usage ? `${usage.countToday} / ${usage.dailyMax} 张` : '—'" />
      </n-card>
      <n-card size="small">
        <n-statistic label="今日估算花费"
          :value="usage ? `${money(usage.estimatedCostTodayCny)} / ${usage.dailyBudgetCny > 0 ? money(usage.dailyBudgetCny) : '不限预算'}` : '—'" />
      </n-card>
      <n-card size="small">
        <n-statistic label="若叶睦参考图就绪" :value="status ? `${readyRefs} / ${references.length} 张` : '—'" />
      </n-card>
    </div>
    <p v-if="usage?.blockReason" class="muted">{{ usage.blockReason }}。手动试画计入今日用量。</p>

    <n-card v-if="status" size="small" title="对话拍照" style="margin-bottom:16px">
      <p>{{ status.enabled && status.chatPhoto ? '已开启' : '已关闭' }} · 线上和同处都可以提出拍照请求。她愿意并且方便时才拍，双手演奏可用固定机位。共用自动生图预算。</p>
      <details v-if="status.photoAttempts?.length">
        <summary>最近的拍照记录 · {{ status.photoAttempts.length }} 次</summary>
        <p v-for="(row, i) in status.photoAttempts" :key="i">
          {{ new Date(row.at).toLocaleString('zh-CN') }} · {{ shotNames[row.shot] || '拍照' }} · {{ photoLabels[row.code] || row.code }}
          <small v-if="row.normalized"> · 已校正参数</small>
          <small v-if="row.fields?.length"> · {{ row.fields.join(' / ') }}</small>
        </p>
      </details>
      <small v-else class="muted">还没有拍照请求。可在下方生图设置中调整开关。</small>
    </n-card>
    <n-card v-if="scenes" size="small" title="主世界现场画面" style="margin-bottom:16px">
      <template #header-extra>
        <n-switch :value="scenes.options.scene_enabled" :disabled="sceneSaving" @update:value="v => updateScene({ scene_enabled: v })" />
      </template>
      <n-space align="center">
        <n-select style="width:190px" :value="scenes.options.scene_style" :options="styles.slice(2)" :disabled="sceneSaving"
          @update:value="v => updateScene({ scene_style: v })" />
        <n-tag size="small">{{ !scenes.enabled ? '自动生图总开关已关闭' : !scenes.connected ? '伴侣服务未连接' : scenes.options.scene_enabled ? '由睦决定' : '现场画面已关闭' }}</n-tag>
        <n-button size="small" @click="loadScenes">刷新任务</n-button>
      </n-space>
      <p class="muted">先送达动作和对白，再把画面补到原消息。手机独立接管时暂停新建付费画面。与自动生图共用下方的次数、预算和参考图设置。请求中断后不会自动再次付费。</p>
      <details :open="scenes.items.some(x => x.state === 'running')" style="max-height:360px;overflow:auto;overscroll-behavior:contain">
        <summary style="cursor:pointer">最近任务 · {{ scenes.items.length }}</summary>
        <article v-for="job in scenes.items" :key="job.event" style="padding:12px 0;border-bottom:1px solid var(--line)">
          <n-space align="center">
            <n-tag size="small">{{ states[job.state] }}</n-tag>
            <small>{{ new Date(job.at * 1000).toLocaleString() }} · {{ job.snapshot.location }} · 估算 {{ money(job.cost) }}</small>
            <n-popconfirm v-if="['running','waiting','ready'].includes(job.state)" @positive-click="cancelJob(job.event)">
              <template #trigger><n-button size="tiny">停止补图</n-button></template>
              已发出的生图请求仍可能计费。停止更新原消息吗？
            </n-popconfirm>
          </n-space>
          <div>{{ job.snapshot.text }}</div>
          <small class="muted">{{ job.snapshot.idea }} · {{ job.event }} {{ job.record_id ? '作品 #' + job.record_id : '' }} {{ job.reason }}</small>
        </article>
      </details>
    </n-card>
    <div v-if="status" class="studio-panels">
      <n-card title="模型与预算">
        <n-form label-placement="top" :disabled="saving">
          <div class="studio-fields">
            <n-form-item label="服务商" class="full-field">
              <n-select :value="form.image_gen_provider" :options="providers" @update:value="chooseProvider" />
            </n-form-item>
            <n-form-item label="Base URL" class="full-field"><n-input v-model:value="form.image_gen_base_url" /></n-form-item>
            <n-form-item label="API Key" class="full-field">
              <n-input v-model:value="form.image_gen_api_key" type="password" autocomplete="new-password"
                :placeholder="status.apiKeyConfigured ? '已配置，留空保持不变' : '输入所选服务商的 API Key'" />
            </n-form-item>
            <n-form-item label="模型名" class="full-field"><n-input v-model:value="form.image_gen_model" /></n-form-item>
            <n-form-item label="分辨率">
              <n-select v-model:value="form.image_gen_resolution"
                :options="[{ value: '1k', label: '1K' }, { value: '2k', label: '2K' }]" />
            </n-form-item>
            <n-form-item label="默认风格策略"><n-select v-model:value="form.image_gen_default_style" :options="styles" /></n-form-item>
            <n-form-item label="启用自动生图"><n-switch v-model:value="form.image_gen_enabled" /></n-form-item>
            <n-form-item label="允许对话拍照"><n-switch v-model:value="form.chat_photo_enabled" /></n-form-item>
            <n-form-item label="出镜附带参考图"><n-switch v-model:value="form.image_gen_use_references" /></n-form-item>
            <n-form-item v-for="field in budgetFields" :key="field.key" :label="field.label">
              <n-input-number v-model:value="form[field.key]" :min="0" :max="field.max" :step="field.step"
                :precision="field.step === 1 ? 0 : 2" :placeholder="field.hint" />
            </n-form-item>
          </div>
          <n-button type="primary" :loading="saving" :disabled="!dirty || !!trial || refreshing" @click="saveConfig">
            保存生图配置
          </n-button>
        </n-form>
      </n-card>

      <n-card title="试画一张">
        <n-space class="example-chips" size="small">
          <n-button
            v-for="example in examples"
            :key="example.label"
            size="small"
            round
            secondary
            :disabled="!!trial"
            @click="applyExample(example)"
          >
            {{ example.label }}
          </n-button>
        </n-space>
        <n-form label-placement="top" :disabled="!!trial">
          <n-form-item label="想分享的画面">
            <n-input v-model:value="idea" type="textarea" :autosize="{ minRows: 3, maxRows: 7 }" :maxlength="2500"
              placeholder="写下想拍到的景物、动作或当时的光线。" />
          </n-form-item>
          <n-form-item label="画面风格">
            <n-select v-model:value="styleHint" :options="styles" />
          </n-form-item>
        </n-form>
        <p v-if="styleHint === 'auto' && status.defaultStyle !== 'auto'" class="muted">
          当前默认策略为{{ modeLabels[status.defaultStyle] }}。也可直接指定画面风格。
        </p>
        <n-space>
          <n-button :loading="trial === 'preview'" :disabled="!idea.trim() || !!trial || saving" @click="runTrial('preview')">
            预览转译提示词
          </n-button>
          <n-button
            type="primary"
            :loading="trial === 'generate'"
            :disabled="!idea.trim() || !!trial || saving || !status.apiKeyConfigured"
            @click="runTrial('generate')"
          >
            立即试画一张
          </n-button>
        </n-space>
        <p class="muted">预览不会调用生图服务。试画预计花费 {{ money(status.unitPriceCny) }}。</p>
        <n-alert v-if="trialError" type="error">{{ trialError }}</n-alert>

        <section v-if="preview" class="trial-result">
          <div class="result-heading">
            <strong>{{ preview.brief.summary }}</strong>
            <n-tag size="small" :type="preview.brief.include_character ? 'success' : 'info'">
              {{ preview.brief.include_character ? '出镜' : '不出镜' }} · {{ modeLabels[preview.brief.style_mode] }}
            </n-tag>
            <span class="muted">{{ preview.brief.aspect_ratio }} · {{ outfitLabels[preview.brief.outfit] }}</span>
          </div>
          <pre class="shot-prompt">{{ preview.brief.prompt }}</pre>
          <p class="muted">排除项 · {{ preview.brief.negative_prompt }}</p>
          <p class="muted">所选参考图 · {{ preview.references_selected.map(item => refLabels[item.name]).join('、') || '无' }}</p>
          <details>
            <summary>编辑试画提示词</summary>
            <n-input v-model:value="promptOverride" type="textarea" :maxlength="5000" :disabled="!!trial"
              :autosize="{ minRows: 2, maxRows: 7 }" placeholder="留空使用自动转译，风格和出镜规则继续生效。" />
          </details>
        </section>
      </n-card>
    </div>

    <n-card v-if="generated" title="试画结果">
      <div class="generated-result">
        <button v-if="assets[pictureUrl(generated)]" type="button" class="image-button" aria-label="放大试画结果"
          @click="enlarged = generated">
          <img :src="assets[pictureUrl(generated)]" :alt="generated.brief.summary" />
        </button>
        <p v-else class="muted">{{ assetErrors[pictureUrl(generated)] ? '图片预览无法读取' : '正在读取图片…' }}</p>
        <div>
          <div class="result-heading">
            <n-tag size="small" type="success">{{ modeLabels[generated.brief.style_mode] }}</n-tag>
            <span class="muted">{{ money(generated.estimated_cost_cny) }} · {{ elapsed(generated) }}</span>
          </div>
          <p>{{ generated.brief.summary }}</p>
          <p v-if="!generated.references_used.length" class="muted">使用参考图 · 无</p>
          <div v-else class="reference-row">
            <figure v-for="item in generated.references_used" :key="item.name">
              <img v-if="assets[item.preview_url]" :src="assets[item.preview_url]" :alt="refLabels[item.name]" />
              <figcaption>{{ refLabels[item.name] }}</figcaption>
            </figure>
          </div>
          <p class="muted">实际发送的提示词</p>
          <pre class="shot-prompt">{{ generated.prompt }}</pre>
        </div>
      </div>
    </n-card>

    <n-card v-if="status">
      <n-collapse>
        <n-collapse-item :title="`参考图画册 · ${readyRefs} 张就绪`" name="refs">
          <input ref="refFileInput" type="file" accept="image/*" style="display: none" @change="onRefFileSelected" />
          <div class="reference-row">
            <figure v-for="item in references" :key="item.name">
              <img v-if="assets[item.preview_url]" :src="assets[item.preview_url]" :alt="refLabels[item.name]" />
              <div v-else class="reference-empty">{{ item.ready ? (assetErrors[item.preview_url] ? '无法预览' : '读取中') : '未就绪' }}</div>
              <figcaption>
                {{ refLabels[item.name] }}
                <small class="muted">{{ item.name }}</small>
                <n-button
                  size="tiny"
                  secondary
                  style="margin-top: 6px; width: 100%"
                  :loading="uploadingRef === item.name"
                  :disabled="!!uploadingRef"
                  @click="pickRefFile(item.name)"
                >
                  替换
                </n-button>
              </figcaption>
            </figure>
          </div>
          <p v-if="readyRefs < references.length" class="muted">点「替换」上传图片，或将 JPG 文件放入 data/image-refs。</p>
        </n-collapse-item>
      </n-collapse>
    </n-card>

    <n-card v-if="status" title="最近生成记录">
      <n-empty v-if="!status.recent.length" description="还没有生成记录" />
      <div v-else class="gallery-grid">
        <article v-for="record in status.recent" :key="record.id" class="gallery-card">
          <button v-if="record.picture_key" type="button" class="image-button gallery-preview"
            :aria-label="`放大图片：${record.idea}`" @click="enlarged = record">
            <img v-if="assets[thumbnail(record)]" :src="assets[thumbnail(record)]" :alt="record.idea" />
            <span v-else class="muted">{{ assetErrors[thumbnail(record)] ? '图片预览无法读取' : '正在读取图片…' }}</span>
          </button>
          <n-alert v-else type="error" :title="'生成失败'">{{ record.error }}</n-alert>
          <div class="result-heading">
            <n-tag size="small" :type="record.include_character ? 'success' : 'info'">{{ modeLabels[record.style_mode] }}</n-tag>
            <span class="muted">{{ money(record.estimated_cost_cny) }} · {{ elapsed(record) }}</span>
          </div>
          <p class="gallery-idea">{{ record.idea }}</p>
          <div class="gallery-footer">
            <small class="muted">{{ timeLabel(record) }} · #{{ record.id }} {{ ({ scene: '现场画面', chat_photo: '对话拍照', private_album: '私人留影', moments: '动态配图' })[record.source] || '' }}</small>
            <n-popconfirm @positive-click="deleteRecord(record)">
              <template #trigger>
                <n-button
                  size="tiny"
                  quaternary
                  type="error"
                  :loading="deleting === record.id"
                  :disabled="deleting !== null || !!trial || refreshing"
                >
                  删除
                </n-button>
              </template>
              删除这条生成记录？
            </n-popconfirm>
          </div>
        </article>
      </div>
    </n-card>

    <n-modal :show="!!enlarged" preset="card" title="生成图片" class="image-lightbox"
      style="width: min(920px, 94vw)" @update:show="(show) => { if (!show) enlarged = null }">
      <img v-if="assets[pictureUrl(enlarged)]" :src="assets[pictureUrl(enlarged)]" :alt="enlarged?.idea" />
      <p v-else>{{ assetErrors[pictureUrl(enlarged)] ? '图片无法读取' : '正在读取原图…' }}</p>
    </n-modal>
  </div>
</template>

<style scoped>
.image-studio { display: grid; gap: 16px; }
.image-stats, .studio-panels, .studio-fields, .gallery-grid, .generated-result { display: grid; gap: 14px; }
.image-stats { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.image-stats :deep(.n-statistic-value__content) { font-size: clamp(16px, 2vw, 24px); }
.studio-panels { grid-template-columns: minmax(0, 1fr) minmax(0, 1.2fr); align-items: start; }
.studio-fields { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 12px; }
.full-field { grid-column: 1 / -1; }
.example-chips { margin-bottom: 16px; }
.trial-result { margin-top: 18px; }
.trial-result summary { margin-bottom: 8px; cursor: pointer; }
.result-heading, .gallery-footer { display: flex; align-items: center; flex-wrap: wrap; gap: 8px; }
.shot-prompt { white-space: pre-wrap; overflow-wrap: anywhere; background: var(--surface-soft); padding: 12px; border-radius: 9px; font: inherit; line-height: 1.6; }
.generated-result { grid-template-columns: minmax(0, 1.15fr) minmax(0, 1fr); align-items: start; }
.reference-row { display: flex; flex-wrap: wrap; gap: 16px; }
.reference-row figure { width: 114px; margin: 0; }
.reference-row img, .reference-empty { width: 100%; height: 88px; border-radius: 8px; object-fit: cover; }
.reference-empty { display: grid; place-items: center; background: rgba(105, 128, 112, .10); }
.reference-row small { display: block; overflow-wrap: anywhere; }
.gallery-grid { grid-template-columns: repeat(auto-fill, minmax(min(218px, 100%), 1fr)); }
.gallery-card { display: grid; gap: 9px; align-content: start; padding: 10px; border: 1px solid var(--line); border-radius: 12px; }
.gallery-idea { overflow-wrap: anywhere; margin: 0; }
.gallery-footer { justify-content: space-between; }
.image-button { display: grid; place-items: center; width: 100%; overflow: hidden; padding: 0; border: 0; border-radius: 9px; color: inherit; background: rgba(105, 128, 112, .10); cursor: zoom-in; }
.image-button img { display: block; max-width: 100%; max-height: 570px; }
.gallery-preview { aspect-ratio: 4 / 3; }
.gallery-preview img { width: 100%; height: 100%; max-height: none; object-fit: cover; }
.image-lightbox img { display: block; width: 100%; max-height: 78vh; object-fit: contain; }
@media (max-width: 850px) {
  .image-stats { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .studio-panels, .generated-result { grid-template-columns: minmax(0, 1fr); }
}
@media (max-width: 480px) {
  .studio-fields { grid-template-columns: minmax(0, 1fr); }
  .reference-row { gap: 10px; }
  .gallery-footer { align-items: flex-start; }
}
</style>
