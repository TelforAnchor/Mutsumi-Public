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
  await run(async () => {
    const payload = await api.state.get()
    current.value = payload.current
    form.value = { ...payload.state }
    delete form.value.moodLabel
    portrait.value = payload.portrait || null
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
        <n-button size="small" :loading="loading" @click="reflect()">复盘印象</n-button>
        <n-button size="small" :loading="loading" @click="reflect(true)">恢复自动印象</n-button>
        <n-tag v-if="dirty" type="warning" size="small" round>有未保存的改动</n-tag>
        <n-button size="small" :disabled="!dirty" @click="reset">撤销</n-button>
        <n-button size="small" type="primary" :loading="loading" @click="save">保存并生效</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0; margin-bottom: 18px">
      这些字段每一轮都会注入 prompt。改完点保存就生效，<b>不需要重启进程</b>。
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

    <n-card size="small" title="对用户的态度 / 关键词 / 近况" style="margin-bottom: 16px">
      <n-form label-placement="left" label-width="90">
        <n-form-item label="态度">
          <n-input v-model:value="form.attitude" placeholder="例如：在意 / 观察 / 有点别扭" />
        </n-form-item>
        <n-form-item label="关键词">
          <n-input v-model:value="form.keywords" placeholder="例如：静室 / 黄瓜长高了" />
        </n-form-item>
        <n-form-item label="近况">
          <n-input
            v-model:value="form.recent_note"
            type="textarea"
            :autosize="{ minRows: 2, maxRows: 4 }"
            placeholder="一句话描述她最近的状态"
          />
        </n-form-item>
      </n-form>
    </n-card>

    <n-card size="small" title="他给你的印象（自动快照）" style="margin-bottom: 16px">
      <template #header-extra>
        <n-tag v-if="portrait?.updatedAt" size="small" :bordered="false">
          {{ portrait.updatedAt.replace('T', ' ').slice(0, 16) }}
        </n-tag>
      </template>
      <p v-if="portrait?.summary" style="margin: 0 0 12px; line-height: 1.8">
        {{ portrait.summary }}
      </p>
      <n-empty v-else description="还没有生成，下一次对话或每日保养后出现" />
      <n-descriptions v-if="portrait" :column="1" size="small" label-placement="left">
        <n-descriptions-item label="态度">{{ portrait.attitude || '—' }}</n-descriptions-item>
        <n-descriptions-item label="关键词">{{ portrait.keywords || '—' }}</n-descriptions-item>
        <n-descriptions-item label="近况">{{ portrait.recent || '—' }}</n-descriptions-item>
      </n-descriptions>
      <p class="muted" style="margin: 10px 0 0; font-size: 12.5px">
        这是她心里的印象快照，24 小时更新一次；上面的态度/关键词/近况会自动同步到这里。
      </p>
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

    <n-card size="small" title="当前 prompt 里的状态栏">
      <n-code
        :code="`心情：${form.mood}；正在做：${form.activity || '发呆'}；对他：${form.attitude || '在意'}；关键词：${form.keywords || '（空）'}；近况：${form.recent_note || '（空）'}`"
        language="text"
        word-wrap
      />
    </n-card>
  </div>
</template>
