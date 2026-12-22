<script setup>
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { api } from '../api'

const data = ref({ items: [], groups: {} })
const busy = ref(false), error = ref(''), day = ref(''), filter = ref('全部'), search = ref(''), group = ref('')
const thumbs = ref({}), preview = ref(''), lightbox = ref(null), draft = ref(''), editing = ref('')
let controller, viewer
const month = computed(() => data.value.month || '')
const days = computed(() => {
  if (!month.value) return []
  const first = new Date(month.value + '-01T12:00:00')
  const offset = (first.getDay() + 6) % 7
  const size = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate()
  return Array(offset).fill('').concat(Array.from({length: size}, (_, i) => month.value + '-' + String(i + 1).padStart(2, '0')))
})
const filters = {
  全部: () => true, 照片: r => r.picture, 合照: r => r.joint, 我的收藏: r => r.favorite,
  她的珍藏: r => r.kept || r.kind === '私人留影', 记忆: r => r.kind === '记忆',
  影音: r => r.kind === '影音印象', 兴趣与实践: r => ['兴趣','阅读','实践'].includes(r.kind), 已隐藏: r => r.hidden,
}
const matches = computed(() => data.value.items.filter(r =>
  (filter.value === '已隐藏' || !r.hidden) && filters[filter.value](r) &&
  (!group.value || r.group === group.value) &&
  (!search.value || [r.title, r.text, r.group, r.memory, r.place, r.thought, r.feeling].join(' ').toLowerCase().includes(search.value.toLowerCase()))))
const counts = computed(() => {
  const result = {}
  for (const r of matches.value) {
    const d = r.at.slice(0,10)
    result[d] = (result[d] || 0) + 1
  }
  return result
})
const limit = ref(24)
const entries = computed(() => matches.value.filter(r => !day.value || r.at.startsWith(day.value)))
const visible = computed(() => entries.value.slice(0, limit.value))
watch([day, filter, search, group], () => { limit.value = 24 })
watch([filter, search, group], () => { day.value = '' })
function clearPics() {
  controller?.abort()
  for (const url of Object.values(thumbs.value)) if (url) URL.revokeObjectURL(url)
  thumbs.value = {}
}
watch(visible, async rows => {
  controller?.abort()
  controller = new AbortController()
  const signal = controller.signal
  const keys = new Set(rows.map(r => r.picture).filter(Boolean))
  for (const key in thumbs.value) if (!keys.has(key)) {
    if (thumbs.value[key]) URL.revokeObjectURL(thumbs.value[key])
    delete thumbs.value[key]
  }
  const todo = [...keys].filter(k => !(k in thumbs.value))
  async function worker() {
    while (todo.length && !signal.aborted) {
      const key = todo.shift()
      try {
        const blob = await api.imageGenAsset('/api/image-gen/picture/' + encodeURIComponent(key) + '?thumbnail=true', signal)
        if (!signal.aborted) thumbs.value[key] = URL.createObjectURL(blob)
      } catch { if (!signal.aborted) thumbs.value[key] = '' }
    }
  }
  await Promise.all([worker(), worker(), worker()])
})
function closePic() {
  viewer?.abort()
  if (preview.value) URL.revokeObjectURL(preview.value)
  preview.value = ''
}
async function openPic(key) {
  closePic()
  viewer = new AbortController()
  const signal = viewer.signal
  try {
    const blob = await api.imageGenAsset('/api/image-gen/picture/' + encodeURIComponent(key), signal)
    if (signal.aborted) return
    preview.value = URL.createObjectURL(blob)
    lightbox.value.showModal()
  } catch { if (!signal.aborted) error.value = '图片暂时无法打开，仍可查看当时的文字。' }
}
onUnmounted(() => { clearPics(); closePic() })
async function load(value = '', change) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try {
    if (change) await api.desk.mark(change)
    const next = await api.desk.calendar(value)
    if (month.value !== next.month) { day.value = ''; limit.value = 24 }
    if (group.value && !next.groups[group.value]) group.value = ''
    editing.value = ''
    if (!change) clearPics()
    data.value = next
  } catch (e) { error.value = e.message }
  finally { busy.value = false }
}
function turn(n) {
  const d = new Date(month.value + '-01T12:00:00')
  d.setMonth(d.getMonth() + n)
  load(d.getFullYear() + '-' + String(d.getMonth()+1).padStart(2, '0'))
}
function mark(r, op) {
  load(month.value, { month: month.value, id:r.id, revision:r.revision, op, enabled:!r[op], group:draft.value })
}
function chooseGroup(value) {
  group.value = value
  const months = data.value.groups[value]
  if (months && !months.includes(month.value)) load(months.at(-1))
}
onMounted(() => load())
</script>

<template>
  <div class="memories">
    <p v-if="error" role="alert">{{ error }} <button @click="load(month)">重试</button></p>
    <aside>
      <div class="bar">
        <button aria-label="上个月" :disabled="busy || !month" @click="turn(-1)">‹</button>
        <input type="month" aria-label="选择月份" :value="month" :disabled="busy" @change="load($event.target.value)">
        <button aria-label="下个月" :disabled="busy || !month" @click="turn(1)">›</button>
      </div>
      <div class="grid">
        <span v-for="w in '一二三四五六日'" :key="w">{{ w }}</span>
        <template v-for="(d,i) in days" :key="i">
          <button v-if="d" :class="{selected:day===d, today:d===data.today}" :aria-label="d+'，'+(counts[d]||0)+'条'" @click="day=day===d?'':d">
            {{ Number(d.slice(-2)) }}<i v-if="counts[d]"></i>
          </button><span v-else />
        </template>
      </div>
      <div class="bar">
        <button @click="day=''">看整月</button>
        <button :disabled="busy" @click="group='';filter='全部';search='';load()">回到本月</button>
      </div>
      <label><input type="checkbox" :checked="data.enabled" :disabled="busy || !month" @change="load(month,{op:'enabled',enabled:!data.enabled})">允许睦自己收藏和回想</label>
      <p>沿用自主生活和私人留影开关。她可以只留下感受。想说时仍需满足主动联系条件。</p>
      <p>合照默认收藏。收藏与隐藏只改变相册记录，原文件仍按原有规则保存。影音仅显示印象。</p>
    </aside>
    <div class="stream">
      <div class="bar">
        <input v-model.trim="search" type="search" placeholder="在本月找照片、地点和往事" aria-label="搜索本月回忆">
        <select v-model="filter" aria-label="内容类型"><option v-for="(_,k) in filters" :key="k">{{ k }}</option></select>
        <select :value="group" aria-label="按经历浏览" @change="chooseGroup($event.target.value)">
          <option value="">所有经历</option>
          <option v-for="(_,k) in data.groups" :key="k">{{ k }}</option>
        </select>
      </div>
      <div v-if="group" class="bar"><button v-for="m in data.groups[group]" :key="m" :class="{selected:month===m}" @click="load(m)">{{ m }}</button></div>
      <h3>{{ day || month }} · {{ busy ? '整理中…' : entries.length+' 条' }}</h3>
      <p v-if="!entries.length && !busy">这段时间没有符合条件的记录。可切换月份或清除筛选。</p>
      <article v-for="r in visible" :id="'album-'+r.id" :key="r.id">
        <div class="meta">
          {{ r.at.slice(0,16).replace('T',' ') }} · {{ r.kind }} {{ r.period || '' }} {{ r.place || '' }} {{ r.mood || '' }}
          <strong v-if="r.group"> · {{ r.group }}</strong>
        </div>
        <div class="content">
          <button v-if="thumbs[r.picture]" class="pic" @click="openPic(r.picture)"><img :src="thumbs[r.picture]" alt="查看照片"></button>
          <div>
            <strong v-if="r.title">{{ r.title }}</strong>
            <p v-if="r.text">{{ r.text }}</p>
            <p v-if="r.picture && thumbs[r.picture]===''">图片暂不可用</p>
            <p v-if="r.feeling || r.thought" class="thought">{{ r.thought ? '翻看时' : '当时的感受' }} · {{ r.thought || r.feeling }}</p>
            <small v-if="r.memory">关联记忆 · {{ r.memory }}</small>
          </div>
        </div>
        <div class="bar">
          <button :disabled="busy" @click="mark(r,'favorite')">{{ r.favorite ? '★ 已收藏' : '☆ 收藏' }}</button>
          <button v-if="r.kept" :disabled="busy" @click="mark(r,'kept')">移出她的珍藏</button>
          <button @click="editing=r.id;draft=r.group">{{ r.group ? '更改经历' : '归入经历' }}</button>
          <button :disabled="busy" @click="mark(r,'hidden')">{{ r.hidden ? '恢复显示' : '隐藏' }}</button>
        </div>
        <form v-if="editing===r.id" class="bar" @submit.prevent="mark(r,'group')">
          <input v-model.trim="draft" list="album-groups" maxlength="40" placeholder="同名跨日归组，留空移出">
          <button :disabled="busy">保存</button><button type="button" @click="editing=''">取消</button>
        </form>
      </article>
      <button v-if="entries.length>limit" @click="limit+=24">继续查看</button>
    </div>
    <datalist id="album-groups"><option v-for="(_,k) in data.groups" :key="k" :value="k" /></datalist>
    <dialog ref="lightbox" @close="closePic" @click.self="lightbox.close()">
      <img v-if="preview" :src="preview" alt="照片原图"><button @click="lightbox.close()">关闭</button>
    </dialog>
  </div>
</template>

<style scoped>
.memories{display:grid;grid-template-columns:minmax(280px,320px) minmax(0,1fr);gap:18px;align-items:start}
aside,article{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:16px}
aside{position:sticky;top:12px}article{margin-bottom:12px;overflow-wrap:anywhere}
.bar,.content{display:flex;align-items:center;flex-wrap:wrap;gap:8px}
.bar{margin:8px 0;justify-content:flex-start}
aside .bar{justify-content:space-between}
.grid{display:grid;grid-template-columns:repeat(7,minmax(0,1fr));text-align:center;gap:3px;margin:12px 0}
.grid span,.meta,small,aside p{color:var(--ink-soft);font-size:13px}
.grid button{position:relative;border:0;aspect-ratio:1;padding:0;border-radius:50%}
.today{outline:1px solid var(--accent)}i{position:absolute;background:currentColor;bottom:3px;left:46%;width:4px;height:4px;border-radius:50%}
input,select,button{font:inherit;color:inherit;background:var(--surface);border:1px solid var(--line);border-radius:9px;padding:6px 10px;max-width:100%;box-sizing:border-box}
button{cursor:pointer}button:hover,.selected{color:white;background:#365f4d}button:disabled{opacity:.6}
label{display:flex;align-items:center;gap:5px;margin-top:20px}
.content{align-items:flex-start;margin:12px 0}.content div{flex:1;min-width:135px}
p{white-space:pre-wrap;margin:7px 0}.thought{border-left:3px solid #89a897;padding-left:12px}
.pic{padding:0;overflow:hidden;line-height:0}.pic img{width:132px;height:126px;object-fit:cover}
dialog{padding:10px;border:none;border-radius:14px;background:var(--surface)}
dialog img{display:block;max-width:84vw;max-height:76vh;margin-bottom:8px}
[role=alert]{grid-column:1/-1}
@media(max-width:900px){.memories{grid-template-columns:1fr}aside{position:static}.grid button{aspect-ratio:auto;min-height:34px}.pic img{width:98px;height:98px}.bar{font-size:14px}}
</style>
