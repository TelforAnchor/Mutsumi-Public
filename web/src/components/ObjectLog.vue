<script setup>
import { ref } from 'vue'
import { api } from '../api'

const data = ref(null), history = ref(false), busy = ref(false), error = ref(''), draft = ref(null)
const fields = ['id','revision','name','spot','detail','state','side','alias']
function edit(row) {
  draft.value = row ? Object.fromEntries(fields.map(k => [k,row[k]]))
    : {id:0,revision:0,name:'',alias:'',spot:'',detail:'',state:'放置',side:'她这边'}
}
async function run(task) {
  if (busy.value) return
  busy.value = true
  error.value = ''
  try { await task() } catch(e) { error.value = e.message } finally { busy.value = false }
}
async function refresh(next = history.value) {
  data.value = await api.desk.objects(next)
  history.value = next
}
function toggle() {
  run(async () => {
    await api.config.save({life_objects_enabled:!data.value.enabled})
    await refresh()
  })
}
function save() {
  run(async () => {
    data.value = await api.desk.object(draft.value)
    draft.value = null
    history.value = false
  })
}
</script>

<template>
  <details class="objects" @toggle="$event.target.open && run(() => refresh())">
    <summary>物品与环境 · 位置、使用与更正</summary>
    <p v-if="error" role="alert">{{ error }}</p>
    <template v-if="data">
      <div class="toolbar">
        <label><input type="checkbox" :checked="data.enabled" :disabled="busy" @change="toggle">延续物品状态</label>
        <button :disabled="busy" @click="run(() => refresh())">刷新</button>
        <button :disabled="busy || !!draft" @click="run(() => refresh(!history))">{{ history ? '看当前' : '看变更历史' }}</button>
        <button :disabled="busy || !!draft" @click="edit()">补充物品</button>
      </div>
      <div class="toolbar">
        <strong>{{ data.together ? '同处' : '隔屏' }} · {{ data.place || '地点待确认' }}</strong>
        <span v-if="data.journey">同行中</span>
        <span v-if="!history">眼前 {{ data.items.filter(x=>x.access==='眼前').length }} 件</span>
      </div>
      <p v-if="data.situation?.seat">你最后说明的位置 · {{ data.situation.seat.text }}</p>
      <p v-if="data.situation?.photo">刚才展示的照片 · {{ data.situation.photo.text }}（最多保留五分钟作对话线索，不计入现场物品）</p>
      <p>当前在{{ data.place || '未确认的地点' }}。同一次同处、地点未变时可跨时段延续。离场或超过一小时后展示最后位置。关闭后停止自动记录与使用，已有依据保留。</p>
      <form v-if="draft" @submit.prevent="save">
        <label>物品<input v-model.trim="draft.name" required maxlength="24" placeholder="蓝色马克杯"></label>
        <label>别名<input v-model.trim="draft.alias" maxlength="24" placeholder="例如，小蓝杯"></label>
        <label>位置<input v-model.trim="draft.spot" :required="draft.state === '放置'" maxlength="36" placeholder="书桌左侧"></label>
        <label>细节<input v-model.trim="draft.detail" maxlength="40" placeholder="还剩半杯"></label>
        <label>在哪一侧<select v-model="draft.side"><option>共同</option><option>她这边</option><option>我这边</option></select></label>
        <label>当前情况<select v-model="draft.state"><option>放置</option><option>随身</option><template v-if="draft.id"><option>归还</option><option>用尽</option><option>拿走</option><option>撤销</option></template></select></label>
        <small>随身指睦本人携带。撤销将从现状移除，历史仍可查看。</small>
        <div><button :disabled="busy">保存</button> <button type="button" @click="draft=null">取消</button></div>
      </form>
      <div class="entries">
        <p v-if="!data.items.length">还没有已确认的摆放或使用记录。</p>
        <article v-for="r in data.items" :key="r.revision">
          <div>
<strong>{{ r.name }}{{ r.alias ? "（"+r.alias+"）" : "" }}</strong> · {{ r.side }} · {{ history ? r.state : r.access }}
            <div>{{ [r.spot,r.detail].filter(Boolean).join(' · ') }}</div>
            <small>{{ new Date(r.at).toLocaleString('zh-CN') }} · {{ r.origin }} {{ r.quote }}</small>
          </div>
          <button v-if="!history" :disabled="!!draft" @click="edit(r)">更正</button>
        </article>
      </div>
    </template>
  </details>
</template>

<style scoped>
.objects{padding:14px 18px;border:1px solid #829b8b55;border-radius:14px;margin:0 0 18px;background:var(--card-color,transparent)}
summary{cursor:pointer;font-weight:600}.toolbar,article{display:flex;gap:12px;align-items:center;flex-wrap:wrap;margin-top:12px}
article{justify-content:space-between;border-top:1px solid #829b8b44;padding:10px 0}
.entries{max-height:46vh;overflow:auto;overscroll-behavior:contain}
small,p{opacity:.78}p[role=alert]{color:#a04335}button,input,select{font:inherit;color:inherit;background:transparent;border:1px solid #829b8b77;padding:5px 10px;border-radius:8px;max-width:100%;box-sizing:border-box}
button{cursor:pointer}form{display:grid;gap:10px;grid-template-columns:repeat(auto-fit,minmax(min(200px,100%),1fr));padding-block:10px}
form label{display:grid;gap:4px}button:disabled{opacity:.5}
</style>
