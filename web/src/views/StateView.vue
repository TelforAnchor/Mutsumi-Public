<script setup>
import { onMounted, ref, watch } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'
import { useUnsavedChanges } from '../useUnsavedChanges'

const { loading, run } = useAsync()
const form = ref({
  mood: 0,
  mood_baseline: 0,
  activity: '',
  attitude: '',
  keywords: '',
  recent_note: '',
  relationship_stage: '',
  relationship_score: 0,
  sleep_state: '',
})
const portrait = ref(null)
const fields = [
  { key: 'attitude', label: '她当时的感受', duration: '3 天' },
  { key: 'keywords', label: '原话关键词', duration: '14 天' },
  { key: 'recent_note', label: '你最近提过', duration: '48 小时' },
]
const topic = ref('')
const sample = ref(null)
const modes = [
  { label: '按话题选取', value: 'related' },
  { label: '只在问印象时', value: 'asked' },
  { label: '不带入', value: 'off' },
]
async function preview() {
  const data = await run(() => api.state.previewPortrait(topic.value.trim()))
  if (data) sample.value = data.context
}
async function changeMode(mode) {
  if (await run(() => api.config.save({ portrait_context_mode: mode }))) {
    portrait.value.mode = mode
    sample.value = null
  }
}
const current = ref(null)
const availability = { sleeping: '熟睡', busy: '专注中', break: '休息', free: '空闲' }
const original = ref(null)
const dirty = ref(false)
useUnsavedChanges(() => dirty.value)

const MOOD_PRESETS = [
  { label: '很低落', value: -80 },
  { label: '有点沉', value: -35 },
  { label: '安稳', value: 0 },
  { label: '不错', value: 35 },
  { label: '心情很好', value: 70 },
  { label: '少见的轻快', value: 95 },
]

const ACTIVITY_PRESETS = [
  '练琴', '在院子里', '浇水', '擦琴弦', '发呆', '躺着', '看手机',
  '听歌', '上课', '图书馆', '吃饭', '便利店', '准备睡觉', '刚醒', '散步',
]

async function load() {
  sample.value = null
  await run(async () => {
    const payload = await api.state.get()
    current.value = payload.current
    form.value = { ...payload.state }
    delete form.value.moodLabel
    portrait.value = payload.portrait || null
    for (const { key } of fields) {
      if (!portrait.value?.manualFields?.includes(key)) form.value[key] = ''
    }
    original.value = JSON.parse(JSON.stringify(form.value))
    dirty.value = false
  })
}

async function reflect(automatic = false) {
  if (await run(() => api.state.reflect(automatic), { success: '印象已更新' })) await load()
}

function reset() {
  if (original.value) form.value = JSON.parse(JSON.stringify(original.value))
  dirty.value = false
}

async function save() {
  const payload = {}
  for (const [key, value] of Object.entries(form.value)) {
    if (value !== null && value !== undefined && value !== original.value?.[key]) payload[key] = value
  }
  const result = await run(() => api.state.update(payload), { success: '立即生效' })
  if (result) {
    current.value = result.current || current.value
    form.value = { ...result.state }
    delete form.value.moodLabel
    original.value = JSON.parse(JSON.stringify(form.value))
    dirty.value = false
    await load()
  }
}

// 「有没有未保存的改动」用快照比较算出来，不能无脑置 true。
// 以前 watch 里直接 `dirty.value = true`，而 load/save 先改 form 再置 dirty=false，
// watcher 的 flush 晚于这两步，于是刚进页面就显示「有未保存的改动」，
// 保存成功后标记也还在——用户会反复点保存。
watch(
  form,
  () => {
    if (!original.value) {
      dirty.value = false
      return
    }
    dirty.value = JSON.stringify(form.value) !== JSON.stringify(original.value)
  },
  { deep: true },
)

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>角色状态</h2>
      <n-space>
        <n-button size="small" :disabled="dirty" :loading="loading" @click="reflect()">复盘印象</n-button>
        <n-button size="small" :disabled="dirty" :loading="loading" @click="reflect(true)">恢复自动印象</n-button>
        <n-tag v-if="dirty" type="warning" size="small" round>有未保存的改动</n-tag>
        <n-button size="small" :disabled="!dirty" @click="reset">撤销</n-button>
        <n-button size="small" type="primary" :loading="loading" @click="save">保存并生效</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0; margin-bottom: 18px">
      保存后立即生效。按话题选取时，近期感受也可能轻微影响其他话题的语气，最多保留 72 小时。下方可预览。
    </p>

    <n-card v-if="current" size="small" title="实时连续状态" style="margin-bottom: 16px">
      <n-space align="center">
        <n-tag :type="current.presence === 'together' ? 'success' : 'info'">{{ current.presence === 'together' ? '同处 · together' : '隔屏 · remote' }}</n-tag>
        <n-tag>{{ availability[current.availability] || '未知' }}</n-tag>
        <span>{{ current.activity }}</span>
      </n-space>
      <n-space><span>实时地点 · {{ current.location || '尚未记录' }}</span><span>同处绑定 · {{ current.co_location || '未绑定' }}</span></n-space>
      <n-space><span>静息心情基线 · {{ current.mood_baseline }}（−5 至 +10）</span><span>好感度 · {{ current.relationship_score }} / 100</span></n-space>
    </n-card>

    <n-card size="small" title="心情" style="margin-bottom: 16px">
      <n-slider
        v-model:value="form.mood"
        :min="-100"
        :max="100"
        :step="1"
        :marks="{ '-100': '很低落', '-25': '有点沉', 0: '安稳', 45: '不错', 100: '轻快' }"
      />
      <div class="mood-scale"><span>-100</span><span>0</span><span>+100</span></div>
      <n-space style="margin-top: 12px">
        <n-button
          v-for="preset in MOOD_PRESETS"
          :key="preset.label"
          size="tiny"
          :type="form.mood === preset.value ? 'primary' : 'default'"
          @click="form.mood = preset.value"
        >
          {{ preset.label }}
        </n-button>
      </n-space>
      <n-divider />
      <n-form-item label="静息心情基线（心情会随时间回归到这个值）" :show-feedback="false">
        <n-slider v-model:value="form.mood_baseline" :min="-5" :max="10" :step="1" />
      </n-form-item>
    </n-card>

    <n-card size="small" title="正在做的事" style="margin-bottom: 16px">
      <n-input v-model:value="form.activity" placeholder="例如：在院子里给黄瓜浇水" />
      <n-space style="margin-top: 10px">
        <n-button
          v-for="item in ACTIVITY_PRESETS"
          :key="item"
          size="tiny"
          @click="form.activity = item"
        >
          {{ item }}
        </n-button>
      </n-space>
    </n-card>

    <n-card size="small" title="态度、关键词与近况" style="margin-bottom: 16px">
      <p class="muted">自动内容按原话时间到期。感受随相关印象使用，关键词帮助匹配，近况只引用你说过的话。</p>
      <div v-for="f in fields" :key="f.key" class="profile-row">
        <n-space align="center">
          <strong>{{ f.label }}</strong>
          <n-tag v-if="portrait?.manualFields?.includes(f.key)" type="warning" size="small">已固定</n-tag>
          <n-tag v-else size="small">自动 · {{ f.duration }}</n-tag>
        </n-space>
        <div v-if="portrait?.derived?.[f.key]" class="proof">
          {{ portrait.derived[f.key].value }}
          <small class="muted">原话 #{{ portrait.derived[f.key].id }} · {{ portrait.derived[f.key].at.slice(0,16).replace('T',' ') }}</small>
        </div>
        <p v-else class="muted">暂无有效依据，下一次复盘有相关原话时再更新。</p>
        <n-input v-model:value="form[f.key]" :maxlength="f.key === 'attitude' ? 60 : f.key === 'keywords' ? 200 : 400"
          clearable placeholder="可选，填写并保存后固定带入" />
        <n-button v-if="portrait?.manualFields?.includes(f.key)" text type="primary" style="margin-top:8px"
          @click="form[f.key] = ''">{{ form[f.key] ? '解除此项固定' : '保存后恢复自动' }}</n-button>
      </div>
      <p class="muted">清空并保存可单独解除固定。顶部的「恢复自动印象」会在复盘成功后解除全部固定。</p>
    </n-card>

    <n-card v-if="portrait" size="small" title="她对我的印象" style="margin-bottom: 16px">
      <template #header-extra>
        <n-tag size="small" :bordered="false">
          {{ portrait.updatedAt?.replace('T', ' ').slice(0, 16) || '还没有复盘记录' }}
        </n-tag>
      </template>
      <n-alert v-if="portrait.error" type="warning">{{ portrait.error }}</n-alert>
      <p v-if="!portrait.attributed" class="muted">旧版或临时概括，仅供查看，不会整段带进聊天。</p>
      <p style="line-height:1.8">{{ portrait.summary || '这次没有形成新的印象。' }}</p>
      <details v-if="portrait.observations?.length">
        <summary>查看原话依据（{{ portrait.observations.length }}）</summary>
        <div v-for="item in portrait.observations" :key="item.message_id" style="margin:10px 0">
          <div>{{ item.text }}</div>
          <small class="muted">{{ item.at.slice(0,10) }} · 你说「{{ item.quote }}」</small>
        </div>
      </details>
      <details v-if="portrait.history?.length">
        <summary>往期印象（{{ portrait.history.length }}）</summary>
        <div style="max-height:16rem;overflow:auto;overscroll-behavior:contain">
          <p v-for="(item,i) in portrait.history" :key="i">{{ item.at?.slice(0,16).replace('T',' ') }} · {{ item.summary || '暂无' }}</p>
        </div>
      </details>
      <n-divider />
      <n-space align="center">
        <strong>自动印象与长期摘要</strong>
        <n-select style="width:175px" :value="portrait.mode" :options="modes" :disabled="loading" @update:value="changeMode" />
      </n-space>
      <p class="muted">约每 6 小时检查新原话。开启摘要自动核验后，有候选印象会另调核验模型。平时最多选一条，直接问印象时最多两条。手工固定内容和常规记忆检索单独生效。</p>
      <n-input v-model:value="topic" :maxlength="800" placeholder="输入一句话，预览印象背景，不会发给睦" @input="sample=null" @keyup.enter="topic.trim() && preview()" />
      <n-button style="margin-top:8px" size="small" :disabled="!topic.trim()" :loading="loading" @click="preview">预览本轮带入</n-button>
      <p v-if="sample !== null" style="white-space:pre-wrap;overflow-wrap:anywhere">{{ sample || '这句话不带入印象或长期摘要。' }}</p>
    </n-card>

    <n-card size="small" title="关系阶段" style="margin-bottom: 16px">
      <n-slider v-model:value="form.relationship_score" :min="0" :max="100" :step="1" />
      <n-space align="center" style="margin-top: 12px">
        <span class="muted" style="font-size: 13px">当前阶段</span>
        <n-tag type="success">{{ form.relationship_stage || '—' }}</n-tag>
        <span class="muted" style="font-size: 12.5px">
          0 刚认识 · 10 音乐同好 · 30 会主动开口的人 · 60 很重要的人 · 100 唯一的那个位置
        </span>
      </n-space>
      <n-divider />
      <n-form-item label="手动指定阶段名（留空则按分数自动推）" :show-feedback="false">
        <n-input v-model:value="form.relationship_stage" placeholder="留空 = 自动" />
      </n-form-item>
    </n-card>

    <n-card size="small" title="已保存的基础状态栏">
      <n-code
        :code="portrait?.statusLine || '暂无状态'"
        language="text"
        word-wrap
      />
    </n-card>
  </div>
</template>

<style scoped>
.profile-row { padding: 14px 0; border-top: 1px solid var(--n-border-color); }
.proof { margin: 8px 0; overflow-wrap: anywhere; }
.proof small { display: block; }
</style>
