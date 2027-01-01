<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import { useUnsavedChanges } from '../useUnsavedChanges'
import NavIcon from '../components/NavIcon.vue'

const labels = { concept:'确定认识', impression:'相处印象', view:'她的观点', manual:'人工校订' }
const hints = {
  concept:'画像保留已确认的陈述。日常选择只使用当前有效、有直接依据的认识。',
  impression:'近期观察和长期理解保留各自依据。她当时的感受不能证明你的动机。',
  view:'来自个人兴趣和实践的看法，条件变化后可以修正。',
  manual:'人工内容按关键词或用餐、饮品选择生效。校订不会改写原话和旧记忆包。'
}
const data = ref(null)
const tab = ref('concept')
const query = ref('')
const focused = ref('')
const draft = ref(null)
const busy = ref(false)
const error = ref('')
const page = ref(0)
const evidence = ref([])
const cue = ref('')
const preview = ref(null)
const editor = ref(null)
const changes = ref([])
const editing = computed(() => !!draft.value)
useUnsavedChanges(() => editing.value)
const collections = computed(() => {
  const notes = data.value?.notes || []
  const sources = data.value?.items || []
  return { ...Object.fromEntries(Object.keys(labels).map(k=>[k,sources.filter(r=>r.kind===k)])), manual:notes }
})
const matches = computed(()=>collections.value[tab.value].filter(r=>[r.text,r.label,r.basis,r.key,r.keywords?.join(' ')].join(' ').toLowerCase().includes(query.value.trim().toLowerCase())))
const rows = computed(()=>matches.value.slice(page.value*30, page.value*30+30))
const selected = computed(()=>rows.value.find(r=>r.key===focused.value) || rows.value[0])
const correction = computed(()=>data.value?.notes.find(r=>r.source===selected.value?.key))
const last = computed(()=>data.value?.last || {})
const route = computed(()=>last.value.recall || {})
const readIds = computed(()=>[...(route.value.claim_ids || []).map(id=>'claim:'+id),...(route.value.manual_ids || [])])
const trace = computed(()=>readIds.value.map(id=>[...data.value.items,...data.value.notes].find(r=>r.key===id)?.text || id))
const modes = { known:'直接认识', none:'没有匹配', quoted:'原话核对', association:'自然联想', deliberate:'仔细回想', explicit:'明确回忆', dated:'按日期', followup:'追问', ondemand:'按需调用' }
watch([tab, query],()=>{page.value=0; focused.value='' })
watch(cue,()=>{preview.value=null})
watch(selected, async row=>{
  evidence.value=[]
  if (!row?.key.startsWith('claim:')) return
  try {
    const r = await api.cognition.evidence(row.key)
    if (row === selected.value) evidence.value=r.items
  } catch (e) { if (row === selected.value) error.value=e.message }
})
async function run(fn) {
  if (busy.value) return
  busy.value=true
  error.value=''
  try { await fn() } catch (e) { error.value=e.message } finally { busy.value=false }
}
async function refresh() {
  data.value=await api.cognition.read()
  changes.value=data.value.history
  preview.value=null
}
async function earlier() {
  const r=await api.cognition.history(changes.value.at(-1).revision)
  changes.value.push(...r.items)
}
function edit(row) {
  const existing = row?.keywords ? row : null
  draft.value=existing ? {...existing, words:existing.keywords.join('，')} : {
    key:'',kind:row?.kind || (tab.value==='manual'?'concept':tab.value),
    text:row?.text || '',original:row?.text || '',source:row?.key || '',
    scope:'关键词',words:'',basis:'',episode:null,enabled:true
  }
  editor.value.showModal()
}
function cancel() { editor.value.close(); draft.value=null }
async function save() {
  const {words,key,kind,text,source,original,scope,enabled,basis,episode}=draft.value
  const keywords=words.split(/[，,、\n]/).map(s=>s.trim()).filter(Boolean)
  await api.cognition.write({revision:data.value.revision,note:{key,kind,text,source,original,scope,enabled,basis,episode:episode||null,keywords}})
  cancel()
  tab.value='manual'
  query.value=''
  await refresh()
  const latest=data.value.history[0].key
  page.value=Math.max(0, Math.floor(data.value.notes.findIndex(n=>n.key===latest)/30))
  focused.value=latest
}
async function undo(revision) {
  if (!window.confirm('撤销这次校订？原始消息和记忆包保留。')) return
  await api.cognition.write({revision:data.value.revision,undo:revision})
  page.value=0
  await refresh()
}
async function simulate() {
  const text=cue.value
  const result=await api.cognition.preview(text)
  if (cue.value===text) preview.value=result
}
onMounted(()=>run(refresh))
</script>

<template>
  <section class="page knowledge">
    <header class="page-head">
      <h2>认识与记忆</h2>
      <div class="actions">
        <button :disabled="busy" @click="run(refresh)">刷新</button>
        <button class="primary" :disabled="!data || busy" @click="edit()">＋ 新建认识</button>
      </div>
    </header>
    <p v-if="error && !draft" class="error" role="alert">{{ error }}</p>
    <template v-if="data">
      <nav class="sources" aria-label="原始资料">
        <a href="#packets"><NavIcon name="packets" />情景记忆 <b>{{ data.counts.episodes }}</b></a>
        <a href="#facts"><NavIcon name="facts" />事实库 <b>{{ data.counts.facts }}</b></a>
        <a href="#profile"><NavIcon name="profile" />画像记录 <b>{{ data.counts.claims }}</b></a>
        <a href="#state">相处状态 ↗</a>
      </nav>
      <details class="box explain">
        <summary>最近一轮 · {{ modes[route.mode] || route.mode || '暂无召回记录' }} <small>{{ last.at?.slice(0,16).replace('T',' ') }}</small></summary>
        <p>{{ route.reason || '尚无可显示的选择依据' }}</p>
        <p v-for="item in trace" :key="item">{{ item }}</p>
        <a v-for="r in (route.refs||[])" :key="r.kind+r.id" :href="r.kind==='episode'?'#packets?id='+r.id:'#facts'">{{ r.kind==='episode'?'情景':'事实' }} #{{ r.id }} </a>
        <p class="muted">{{ last.request_started ? '已发起模型请求' : '未确认请求' }} · {{ last.model_returned ? '模型已返回' : '未确认返回' }}。这里记录初始召回，按当前版本显示条目，不能证明模型最终采用了它。</p>
        <a href="#conversation">查看对话和工具记录 →</a>
      </details>
      <form class="box" @submit.prevent="run(simulate)">
        <label for="cognition-test">试一句话</label>
        <div class="actions">
          <input id="cognition-test" v-model="cue" placeholder="例如，晚上吃什么？" maxlength="500">
          <button :disabled="busy||!cue.trim()">预览</button>
        </div>
        <p class="muted">只检查直接认识和人工背景。不会发消息、写记忆或调用模型。</p>
        <div v-if="preview" role="status" class="result">
          <strong>{{ preview.route?'可直接带入，无需先查情景包':'未命中直接认识，后续按对话策略判断' }}</strong>
          <p v-for="item in preview.items" :key="item.id">{{ item.text }}</p>
          <p v-if="preview.background">{{ preview.background }}</p>
        </div>
      </form>
      <div class="tabs">
        <button v-for="(label,key) in labels" :key="key" :aria-pressed="tab===key" @click="tab=key;query=''">
          {{ label }} <small>{{ collections[key].length }}</small>
        </button>
      </div>
      <p class="muted">{{ hints[tab] }}</p>
      <div class="browser">
        <section class="box list">
          <input v-model="query" type="search" aria-label="查找认识" placeholder="查找关键词、内容或编号">
          <div class="rows">
            <button v-for="row in rows" :key="row.key" :aria-pressed="row.key===selected?.key" @click="focused=row.key">
              <small>{{ row.label || labels[row.kind] }} · {{ row.at?.slice(0,10) }}</small>
              <span class="clamp-2">{{ row.text }}</span>
            </button>
            <p v-if="!rows.length" class="muted">这里还没有符合条件的内容。</p>
          </div>
          <div v-if="matches.length>30" class="actions">
            <button :disabled="!page" @click="page--">上一页</button>
            {{ page+1 }} / {{ Math.ceil(matches.length/30) }}
            <button :disabled="page*30+30>=matches.length" @click="page++">下一页</button>
          </div>
        </section>
        <article v-if="selected" class="box detail">
          <div class="actions">
            <small>{{ selected.key }} · {{ labels[selected.kind] }}</small>
            <button @click="edit(correction || selected)">{{ correction || selected.keywords ? '编辑校订' : '校订' }}</button>
          </div>
          <h3>{{ selected.text }}</h3>
          <p v-if="correction" class="result">已校订 · {{ correction.enabled?correction.text:'已停用' }}</p>
          <p v-if="selected.claim" class="muted">{{ selected.disputed?'存在争议':!selected.current?'已失效':selected.eligible?'当前有效，仍须匹配话题与依据':'不参与直接偏好选择' }}</p>
          <p v-if="selected.feeling">当时的感受 · {{ selected.feeling }}</p>
          <p v-if="selected.keywords">{{ selected.enabled?'生效中':'已停用' }} · {{ selected.scope }} · {{ selected.keywords.join('、') }}</p>
          <blockquote v-if="selected.original">原始内容 {{ selected.original }}</blockquote>
          <p v-if="selected.evidence || selected.basis">{{ selected.evidence || selected.basis }}</p>
          <a v-if="selected.episode" :href="'#packets?id='+selected.episode">关联情景 #{{ selected.episode }} →</a>
          <div v-for="(e,i) in evidence" :key="i" class="proof">
            <small>{{ e.at?.slice(0,10) }} · {{ e.kind==='explicit'?'明确陈述':'归纳依据' }}</small>
            <p>{{ e.quote || '没有保留引文' }}</p>
            <a v-if="e.episode" :href="'#packets?id='+e.episode">{{ e.title }} →</a>
          </div>
        </article>
      </div>
      <details class="box">
        <summary>人工修改记录 · {{ data.revision }} 次</summary>
        <div v-for="item in changes" :key="item.revision" class="proof">
          <small>#{{ item.revision }} · {{ item.at.slice(0,16).replace('T',' ') }} {{ item.undo?'撤销 #'+item.undo:'' }}</small>
          <p>{{ item.before?.text || '新增' }} → {{ item.after?.text || '已撤销' }}</p>
          <details><summary>变更详情</summary><pre>{{ JSON.stringify(item,null,2) }}</pre></details>
          <button :disabled="busy" @click="run(()=>undo(item.revision))">撤销这次修改</button>
        </div>
        <button v-if="changes.at(-1)?.revision>1" :disabled="busy" @click="run(earlier)">更早的记录</button>
      </details>
    </template>
    <dialog ref="editor" aria-label="认识校订" @cancel.prevent="!busy && cancel()">
      <form v-if="draft" @submit.prevent="run(save)">
        <h3>{{ draft.key || draft.source ? '校订认识' : '新建认识' }}</h3>
        <label>归属<select v-model="draft.kind" :disabled="!!draft.source || !!draft.key">
          <option value="concept">关于你的确定认识</option>
          <option value="impression">她对你的主观印象</option>
          <option value="view">她自己的观点</option>
        </select></label>
        <label>内容<textarea v-model.trim="draft.text" required maxlength="180" rows="3" /></label>
        <label>关键词 · 用逗号分隔，最多八个<input v-model="draft.words" required placeholder="填写会自然提及的具体词语"></label>
        <label>适用场景<select v-model="draft.scope">
          <option>关键词</option><option>用餐</option><option>饮品</option>
        </select></label>
        <label>补充依据<input v-model="draft.basis" maxlength="240"></label>
        <label>关联情景包编号（可选）<input v-model.number="draft.episode" type="number" min="1"></label>
        <label><input v-model="draft.enabled" type="checkbox"> 使用这条校订</label>
        <p class="muted">用餐、饮品也会在相应选择时匹配。校订会遮盖对应原条目，停用后两者都不带入。要恢复原条目，请撤销校订。</p>
        <p v-if="error" class="error" role="alert">{{ error }}</p>
        <div class="actions">
          <button type="button" :disabled="busy" @click="cancel()">取消</button>
          <button class="primary" :disabled="busy">保存校订</button>
        </div>
      </form>
    </dialog>
  </section>
</template>

<style scoped>
.knowledge { max-width:1180px; }
.box,dialog { border:1px solid var(--line); border-radius:16px; padding:18px; background:var(--surface); color:var(--ink); min-width:0; }
.box { margin-bottom:16px; }
.sources,.actions,.tabs,summary { display:flex; align-items:center; flex-wrap:wrap; gap:10px; }
.sources { margin:0 0 16px; padding:8px 0; border-block:1px solid var(--line-strong); }
.sources a { display:flex; align-items:center; gap:9px; padding:10px; }
.sources b { font-variant-numeric:tabular-nums; }
a,summary { color:var(--accent); font-weight:600; }
summary { min-height:38px; cursor:pointer; }
summary::after { margin-left:auto; content:"＋"; }
details[open]>summary::after { content:"−"; }
.actions { justify-content:space-between; }
.actions input { flex:1; min-width:120px; }
button,input,select,textarea { font:inherit; color:var(--ink); border:1px solid var(--line-strong); border-radius:10px; background:var(--surface); padding:9px 12px; min-height:44px; }
input:not([type="checkbox"]),textarea,select { width:100%; box-sizing:border-box; }
input[type="checkbox"] { accent-color:var(--accent); vertical-align:middle; }
button { cursor:pointer; }
button:hover,button[aria-pressed=true],.result { background:var(--tint); color:var(--accent); }
button[aria-pressed=true] { border-color:var(--accent); font-weight:600; }
button.primary { background:var(--accent); color:var(--surface); }
button:disabled { opacity:.55; }
.tabs button { flex:1; white-space:nowrap; }
.tabs { margin-top:22px; }
label { display:block; font-weight:600; margin:8px 0; }
label :is(input,textarea,select) { font-weight:400; }
.browser { display:grid; grid-template-columns:minmax(275px,2fr) minmax(0,3fr); gap:16px; align-items:start; }
.rows { overflow:auto; overscroll-behavior:contain; max-height:52dvh; margin:12px 0; }
.rows button { width:100%; text-align:left; display:block; padding:12px; margin-bottom:4px; border-color:transparent; }
.rows button[aria-pressed=true] { box-shadow:inset 3px 0 var(--accent); }
small,.muted { color:var(--muted); font-size:13px; }
p,blockquote { margin:8px 0; white-space:pre-wrap; line-height:1.7; }
h3 { font-family:var(--display-font); font-size:21px; line-height:1.6; }
.result,blockquote { padding:12px; border-radius:10px; background:var(--surface-soft); }
.proof { padding:12px 0; border-top:1px solid var(--line); }
pre { white-space:pre-wrap; overflow-wrap:anywhere; }
dialog { width:min(92vw,500px); max-height:88dvh; }
dialog::backdrop { background:#12251e66; }
.error { color:var(--danger); }
@media(max-width:800px) { .browser { grid-template-columns:1fr; gap:0; } .rows { max-height:29dvh; } .box { padding:13px; } }
</style>
