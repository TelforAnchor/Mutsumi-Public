<script setup>
import { computed, ref, watch } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'

const props = defineProps({ plan: { type: Object, default: null } })
const emit = defineEmits(['updated'])
const { run, loading, notify } = useAsync()
const term = ref()
const knowledge = ref('')
const clock = ref('')
const zone = ref('')
const trip = ref({})
const exceptions = ref([])
const form = ref({})
const preview = ref(null)
const periods = { winter: '寒假', summer: '暑假' }
const live = computed(() => ['同行中', '返程中'].includes(trip.value.state))
const pending = computed(() => ['待商量', '已约定'].includes(trip.value.state))
const minute = value => value?.slice(0, 16) || ''
let requestId = 0

async function load(year) {
  const id = ++requestId
  const data = await run(() => api.lifeTemplates.school(year))
  if (!data || id !== requestId) return
  term.value = { ...data.term, announced: { ...data.term.announced } }
  knowledge.value = data.knowledge
  exceptions.value = Object.entries(data.term.exceptions).map(([day, type]) => ({ day, type }))
  if (year) return
  trip.value = data.trip
  clock.value = minute(data.now)
  zone.value = data.zone
  form.value = {
    start: minute(data.trip.start), returning: minute(data.trip.returning), home: minute(data.trip.home),
    place: data.trip.place || '', together: data.trip.together ?? true,
  }
  preview.value = null
}
watch(() => props.plan, value => { if (value) load() }, { immediate: true })
watch(form, () => { preview.value = null }, { deep: true })

function setNotice(key, day) {
  if (day) term.value.announced[key] = day
  else delete term.value.announced[key]
}
async function save() {
  const entries = Object.fromEntries(exceptions.value.map(row => [row.day, row.type]))
  if (entries[''] || Object.keys(entries).length !== exceptions.value.length) {
    return notify('请补齐日期并合并重复例外', 'warning')
  }
  const data = await run(() => api.lifeTemplates.saveSchool({ ...term.value, exceptions: entries }),
    { success: '校历已保存，今天已排定的内容保留' })
  if (data) {
    term.value = { ...data, announced: { ...data.announced } }
    preview.value = null
    const current = await run(() => api.lifeTemplates.school(data.year))
    if (current && term.value.year === current.term.year) {
      trip.value = current.trip
      knowledge.value = current.knowledge
    }
  }
}
async function submit(action, inspect = false) {
  const body = { action, revision: trip.value.revision }
  if (action === 'agree') {
    if (!form.value.start) return notify('请先选出发时间', 'warning')
    Object.assign(body, form.value, { willing: true, returning: form.value.returning || null, home: form.value.home || null })
    if (!inspect && preview.value) {
      body.decisions = Object.fromEntries(Object.entries(preview.value.duties || {}).map(([k, v]) => [k, v.decision]))
    }
  }
  const stamp = JSON.stringify(form.value)
  const result = await run(() => api.lifeTemplates.journey(body, inspect))
  if (!result) return
  if (inspect) {
    if (stamp === JSON.stringify(form.value)) preview.value = result
    return
  }
  notify(result.state === '待商量' ? '已保留意向，待处理的冲突仍有效' : '当前状态 · ' + result.state)
  emit('updated')
}
</script>

<template>
  <n-card v-if="term" size="small" class="term-card">
    <n-collapse>
      <n-collapse-item :title="'校历与同行 · ' + trip.state + (trip.place ? ' · ' + trip.place : '')" name="journey">
        <div class="panes">
          <section>
            <n-space align="center">
              <n-button size="tiny" :disabled="loading || term.year <= 2000" @click="load(term.year - 1)">上一年</n-button>
              <strong>{{ term.year }} 学年</strong>
              <n-button size="tiny" :disabled="loading || term.year >= 2199" @click="load(term.year + 1)">下一年</n-button>
            </n-space>
            <p class="muted">起止均包含。默认寒假从春节前 15 天到节后 15 天，暑假在七八月。保存后保留今天与手动日程。</p>
            <div v-for="(label, key) in periods" :key="key" class="row">
              <strong>{{ label }}</strong>
              <template v-if="term[key]">
                <input v-model="term[key][0]" type="date" :aria-label="label + '开始'">
                至
                <input v-model="term[key][1]" type="date" :aria-label="label + '结束'">
                <n-button text @click="term[key] = null; setNotice(key, '')">清除</n-button>
                <label class="notice-date">
                  学校通知日期
                  <input type="date" :aria-label="label + '通知日期'" :max="term[key][1]"
                         :value="term.announced[key] || ''" @change="setNotice(key, $event.target.value)">
                </label>
              </template>
              <n-button v-else size="small" @click="term[key] = ['', '']">未设置，补录日期</n-button>
            </div>
            <p class="muted">通知日期可留空。填未来日期时，睦在那天前只按惯例估计。返校、考试等例外始终优先。</p>
            <div v-for="(row, i) in exceptions" :key="i" class="row">
              <input v-model="row.day" type="date" aria-label="例外日期">
              <select v-model="row.type" aria-label="当天安排">
                <option>返校</option><option>考试</option><option>休息</option>
              </select>
              <n-button text @click="exceptions.splice(i, 1)">删除</n-button>
            </div>
            <n-space>
              <n-button size="small" @click="exceptions.push({ day: '', type: '返校' })">添加例外日期</n-button>
              <n-button size="small" :loading="loading" @click="save">保存校历</n-button>
            </n-space>
            <div v-if="knowledge" class="knowledge">
              <strong>睦现在知道的校历 · 已保存</strong>
              <p>{{ knowledge }}</p>
            </div>
          </section>
          <section>
            <strong>共同出行</strong>
            <p class="muted">按 {{ zone }} 填写。只确定返程就留空到家时间。后台修改直接影响角色日程。</p>
            <label class="row">出发<input v-model="form.start" type="datetime-local" :min="clock" :disabled="live"></label>
            <label class="row">返程<input v-model="form.returning" type="datetime-local"></label>
            <label class="row">到家<input v-model="form.home" type="datetime-local"></label>
            <label class="row">落脚点<input v-model.trim="form.place" maxlength="36" placeholder="未明确就留空"></label>
            <n-checkbox v-model:checked="form.together">两人正在同处</n-checkbox>
            <div v-for="(duty, key) in (preview || trip).duties" :key="key" class="row">
              <span>{{ duty.start.slice(0, 16).replace('T', ' ') }} · {{ duty.label }}</span>
              <select v-if="preview" v-model="duty.decision" :aria-label="duty.label + '的处理方式'">
                <option>待定</option><option>请假</option><option>改期</option>
                <option v-if="duty.label === '排练'">线上</option><option>取消</option>
              </select>
              <span v-else>{{ duty.decision }}</span>
            </div>
            <p v-if="preview" class="muted">已预览。待定事项会保留，出发前须处理。这里只调整角色世界的安排。</p>
            <n-space style="margin-top: 12px">
              <n-button size="small" :disabled="loading" @click="submit('agree', true)">预览冲突</n-button>
              <n-button v-if="preview" size="small" type="primary" :loading="loading" @click="submit('agree')">保存安排</n-button>
              <n-button v-if="live || pending" size="small" :disabled="loading" @click="submit(live ? 'end' : 'cancel')">
                {{ live ? '结束同行' : '取消安排' }}
              </n-button>
            </n-space>
          </section>
        </div>
      </n-collapse-item>
    </n-collapse>
  </n-card>
</template>

<style scoped>
.term-card { margin-bottom: 16px }
.notice-date { flex-basis: 100%; color: var(--text-color-2); font-size: 13px }
.knowledge { padding: 12px 14px; margin-top: 14px; border-left: 3px solid #779a87; background: #779a8710; line-height: 1.7 }
.knowledge p { margin: 5px 0 0 }
.panes { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 360px), 1fr)); gap: 24px }
.row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin: 10px 0 }
input, select { border: 1px solid #8a998666; border-radius: 7px; padding: 5px 8px; color: inherit; background: var(--n-color, transparent); font: inherit; max-width: 100% }
</style>
