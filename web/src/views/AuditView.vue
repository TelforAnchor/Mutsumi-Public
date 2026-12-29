<script setup>
import { computed, onMounted, ref, shallowRef, watch } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'
import { useUnsavedChanges } from '../useUnsavedChanges'

const { run, loading, notify } = useAsync()
const session = shallowRef(null)
const catalog = computed(() => session.value?.catalog)
const results = computed(() => new Map((session.value?.results || []).map(r => [r.id, r])))
const selected = ref('')
const item = computed(() => catalog.value?.requirements.find(r => r.id === selected.value))
const filters = ref({ scope: 'all', group: '', scene: '', status: '', category: '', version: '', q: '' })
const draft = ref(null)
const file = ref(null)
const localSources = shallowRef(null)
const live = shallowRef(null)
const liveError = ref('')
const scopeNames = { all: '全部核对点', issues: '需处理', pending: '待补证', isolated: '隔离通过', verified: '目标环境通过', first: '建议先查' }
const scopeFor = status => {
  if (['部分实现', '未实现', '运行失败'].includes(status)) return 'issues'
  if (status === '目标环境通过') return 'verified'
  if (status === '隔离验证通过') return 'isolated'
  return status === '不适用' ? 'skip' : 'pending'
}
const statusOf = id => results.value.get(id)?.status || '未核对'
const counts = computed(() => {
  const total = { all: 0, issues: 0, pending: 0, verified: 0, isolated: 0, first: 0, skip: 0 }
  for (const r of catalog.value.requirements) {
    total.all++
    total[scopeFor(statusOf(r.id))]++
    if (r.first) total.first++
  }
  return total
})
const categories = computed(() => [...new Set(catalog.value.requirements.map(r => r.category))])
// Keep the offline JSON format. The first segment of target identifies the latest review batch.
const batchOf = r => r?.target.split(' · ')[0].trim()
const versions = computed(() => [...new Set([...results.value.values()].map(batchOf).filter(Boolean))]
  .sort((a, b) => b.localeCompare(a, 'zh-CN', { numeric: true })))
const latest = computed(() => versions.value.find(v => /^R\d+(?:\.\d+)*$/.test(v)))
function showLatest() {
  reset()
  filters.value.version = latest.value
}
const scene = computed(() => catalog.value?.scenarios.find(s => s.id === filters.value.scene))
const rows = computed(() => {
  if (!catalog.value) return []
  const f = filters.value
  const q = f.q.trim().toLowerCase()
  const list = catalog.value.requirements
  const base = scene.value ? scene.value.ids.map(id => list.find(r => r.id === id)) : list
  return base.filter(r => {
    const status = statusOf(r.id)
    return (f.scope === 'all' || (f.scope === 'first' ? r.first : scopeFor(status) === f.scope)) &&
      (!f.group || r.group === f.group) && (!f.category || r.category === f.category) &&
      (!f.version || batchOf(results.value.get(r.id)) === f.version) &&
      (!f.status || f.status === status) && (!q || [
        ...Object.values(r), catalog.value.modules[r.group].name, ...Object.values(results.value.get(r.id) || {}),
      ].join(' ').toLowerCase().includes(q))
  })
})
function blank(id) {
  return { id, status: '未核对', target: '', evidence: '', gap: '', next: '' }
}
const original = computed(() => results.value.get(selected.value) || blank(selected.value))
const dirty = computed(() => !!draft.value && JSON.stringify(draft.value) !== JSON.stringify(original.value))
useUnsavedChanges(() => dirty.value)
function select(id) {
  if (dirty.value && !window.confirm('当前修改尚未保存，确定放弃？')) return
  selected.value = id
  draft.value = id ? { ...original.value } : null
}
watch(rows, list => {
  if (!dirty.value && !list.some(r => r.id === selected.value)) select(list[0]?.id || '')
})
function reset(scope = 'all') {
  filters.value = { scope, group: '', scene: '', status: '', category: '', version: '', q: '' }
}
function apply(data) {
  session.value = data
  draft.value = null
  select(rows.value.find(r => r.id === selected.value)?.id || rows.value[0]?.id || '')
}
async function refresh() {
  if (dirty.value && !confirm('刷新将放弃未保存的修改，继续？')) return
  await run(async () => apply(await api.requirements.read()))
}
async function checkLive() {
  liveError.value = ''
  live.value = null
  try { live.value = await api.system.health() }
  catch (e) { liveError.value = e.message }
}
const alerts = computed(() => live.value?.checks.filter(c => ['warn', 'fail'].includes(c.status)) || [])
const shortCuts = {
  C: ['life', '日程与生活'], D: ['life_templates', '日程模板'], E: ['proactive', '主动消息'],
  F: ['packets?tab=blind', '回忆盲测'], G: ['packets', '记忆索引'], H: ['reading', '阅读与实践'],
  I: ['media', '影音'], J: ['voice', '语音'], K: ['watch', '陪伴性能'], L: ['conversation', '会话'],
  M: ['backups', '备份与迁移'], N: ['image-gen', '图像生成'], P: ['monitor', '运行监测'],
}
const link = computed(() => item.value && shortCuts[item.value.group])
async function save(change, success) {
  await run(async () => {
    apply(await api.requirements.save({ ...change, revision: session.value.revision }))
    notify(success)
  })
}
function undo() {
  if (confirm('撤销服务端最近一次保存或导入？这会恢复上一个版本的整份进度。')) save({ undo: true }, '已撤销')
}
function download(name, text) {
  const a = document.createElement('a')
  a.href = URL.createObjectURL(new Blob([text], { type: 'text/plain;charset=utf-8' }))
  a.download = name
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 3000)
}
function exportData(full) {
  const data = { baseline: catalog.value.baseline, results: catalog.value.requirements.map(r => results.value.get(r.id) || blank(r.id)) }
  if (full) data.catalog = catalog.value
  download((full ? '自查备份' : '核对进度') + '-v' + session.value.revision + '.json', JSON.stringify(data, null, 2))
}
async function delegate(batch, copy = false) {
  const c = catalog.value
  const groups = [...new Set(batch.map(r => r.group))]
  const data = { baseline: c.baseline, modules: Object.fromEntries(groups.map(k => [k, c.modules[k]])),
    requirements: batch, scenario: scene.value }
  const text = c.instructions + '\n\n仅核对以下 ' + batch.length + ' 项。first 表示建议优先，历史或讨论项不判硬性缺陷。\n' + JSON.stringify(data, null, 2)
  if (copy) {
    try { await navigator.clipboard.writeText(text); notify('已复制，请先检查摘录内容再转交'); return }
    catch { notify('剪贴板不可用，已改为下载', 'warning') }
  }
  download('核对委托-' + batch.length + '项.txt', text)
}
async function importFile(event) {
  const f = event.target.files[0]
  event.target.value = ''
  if (!f) return
  try {
    if (f.size > 12000000) throw Error('文件过大，请分批导入')
    const text = (await f.text()).replace(/^\uFEFF/, '')
    if (/\.html?$/i.test(f.name)) {
      // Only read the inert data block. Never insert HTML, execute scripts or send the archive.
      const block = text.match(/<script id="data" type="application\/json">([\s\S]*?)<\/script>/i)
      if (!block) throw Error('未识别到离线核对台的原话索引')
      const raw = JSON.parse(block[1])
      if (!raw.sources || raw.baseline !== catalog.value?.baseline) throw Error('原话索引与清单基线不一致')
      localSources.value = raw.sources
      notify('已在当前页面载入完整原话，离开即清除')
      return
    }
    const input = JSON.parse(text)
    const next = input.catalog || (Array.isArray(input.requirements) ? input : null)
    const incoming = Array.isArray(input) ? input : input.results || (next ? [] : null)
    if (!Array.isArray(incoming)) throw Error('请选择核对清单或带 results 数组的 JSON')
    if (!next && !catalog.value) throw Error('请先导入核对清单')
    const seen = new Set()
    const updates = []
    for (const x of incoming) {
      if (!x?.id || seen.has(x.id) || !session.value.states.includes(x.status)
        || Object.keys(blank('')).some(k => typeof x[k] !== 'string')) throw Error('编号重复、状态或字段错误，请核对 ' + (x?.id || '回填格式'))
      seen.add(x.id)
      if (x.status !== '未核对' || [x.target, x.evidence, x.gap, x.next].some(v => v.trim())) updates.push(x)
    }
    if (!next && !updates.length) throw Error('没有已填写的结果')
    const overwrite = updates.filter(x => results.value.has(x.id)).length
    const baseline = next?.baseline || input.baseline
    const warning = baseline && catalog.value && baseline !== catalog.value.baseline ? '清单基线不同，请核实。' : ''
    if (!confirm(warning + (next ? '更新清单 ' + next.requirements.length + ' 项。' : '') +
      '将保存 ' + updates.length + (session.value.local ? ' 条结果至本机，其中覆盖 ' : ' 条结果至当前服务，其中覆盖 ') + overwrite + ' 条。空白模板跳过，继续？')) return
    if (next) localSources.value = null
    await save({ catalog: next, results: updates }, session.value.local ? '已保存到本机' : '已保存到服务端')
  } catch (e) { notify(e.message, 'error') }
}
onMounted(() => { refresh(); checkLive() })
</script>

<template>
  <div class="page audit">
    <div class="page-head">
      <h2>需求自查</h2>
      <div class="tools">
        <button :disabled="loading" @click="refresh">刷新进度</button>
        <button :disabled="!session || loading || dirty" @click="file.click()">导入清单 / 结果</button>
        <input ref="file" hidden type="file" accept=".json,.html" @change="importFile">
        <template v-if="catalog">
          <button :disabled="loading || dirty" @click="exportData(false)">导出进度</button>
          <button :disabled="loading || dirty" @click="exportData(true)">备份全部</button>
          <button :disabled="loading || dirty || !session.canUndo" @click="undo">撤销上次保存</button>
        </template>
      </div>
    </div>
    <details class="health guide">
      <summary>使用说明 <span>怎么自己查、交给其他 AI 复查、保存结果</span></summary>
      <div class="steps">
        <section>
          <b>1. 从遇到的问题开始</b>
          <p>比如回复发错了窗口，先点「全部核对点」清空筛选，搜“位置”或“同处”。点选一项，对照原话、核对办法和通过依据，再看证据与缺口。跨模块场景可一次查看关联的几项。</p>
        </section>
        <section>
          <b>2. 自己验证，或请 AI 帮忙</b>
          <p>复现后填写核对状态、实测环境和事实，点「保存本项」。也可点「复制本项委托」，或筛选后「下载委托」，交给能查看工程的 AI。请先检查原话摘录，页面不会自动外发。</p>
        </section>
        <section>
          <b>3. 带回结果，按版本复查</b>
          <p>请对方按委托格式返回 JSON。先「备份全部」，再「导入清单 / 结果」，核对覆盖数量。空白模板会跳过，误操作可撤销最近一次保存。点「最近更新」查看最近编号批次的结果。</p>
        </section>
      </div>
      <p><b>怎么看结论？</b>「需处理」有已知问题。「待补证」还缺实际证据。「隔离通过」只在副本或模拟环境测过。「目标环境通过」要有实际使用环境的证据。「建议先查」标记优先顺序。下方实时检查只看运行状态，不能替你逐项验收。</p>
      <p><b>数据存在哪里？</b> {{ session?.local ? '当前进度只存这台电脑，不同步到云端。' : '进度保存在当前服务。' }}「导出进度」只含结果。换机或迁移用「备份全部」，含清单和结果。首次使用可导入完整备份，或先导入清单 JSON 再导入结果。</p>
      <p><b>后续更新</b> 每次发布按原编号更新，新增需求补新编号。端、环境与版本按“R版本号 · 实测环境”填写。每项只按最后一次回填分组，旧结论请查备份。刷新进度只会读取记录，不会运行全部测试。</p>
    </details>
    <details class="health">
      <summary>
        <b>实时运行检查</b>
        <span v-if="live">{{ live.checks.length }} 项 · {{ alerts.length }} 项需关注 {{ live.generatedAt }}</span>
        <span v-else>{{ liveError || '正在读取…' }}</span>
      </summary>
      <p>只读当前运行证据，不改写下方的验收结论。未触发、已关闭及未知均需单独核实。</p>
      <p v-for="a in alerts" :key="a.key"><strong>{{ a.title }}</strong> {{ a.detail }} {{ a.action }}</p>
      <div class="tools"><button @click="checkLive">重新检查</button><a href="#monitor">查看全部运行证据 ↗</a></div>
    </details>
    <template v-if="catalog">
      <div class="meta">
        <button v-if="latest" :disabled="loading || dirty" @click="showLatest">最近更新 · {{ latest }}</button>
        <span>清单基线 {{ catalog.baseline }}</span>
        <span>{{ session.local ? '仅存本机 · 不同步云端' : '当前服务' }} v{{ session.revision }} · {{ new Date(session.updated).toLocaleString() }}</span>
      </div>
      <div class="metrics">
        <button v-for="(name, key) in scopeNames" :key="key" :aria-pressed="filters.scope === key" :disabled="dirty" @click="reset(key)">
          {{ name }} <b>{{ counts[key] }}</b>
        </button>
      </div>
      <fieldset class="filters" :disabled="dirty || loading">
        <input v-model="filters.q" type="search" aria-label="搜索" placeholder="编号、原话、标题或证据">
        <select v-model="filters.group" aria-label="模块">
          <option value="">全部模块</option>
          <option v-for="(g, key) in catalog.modules" :key="key" :value="key">{{ key }} · {{ g.name }}</option>
        </select>
        <select v-model="filters.scene" aria-label="跨模块场景">
          <option value="">跨模块场景</option>
          <option v-for="s in catalog.scenarios" :key="s.id" :value="s.id">{{ s.id }} · {{ s.title }}</option>
        </select>
        <select v-model="filters.version" aria-label="验收批次">
          <option value="">全部验收批次</option><option v-for="v in versions" :key="v">{{ v }}</option>
        </select>
        <select v-model="filters.category" aria-label="类别">
          <option value="">全部类别</option><option v-for="c in categories" :key="c">{{ c }}</option>
        </select>
        <select v-model="filters.status" aria-label="状态">
          <option value="">全部状态</option><option v-for="s in session.states" :key="s">{{ s }}</option>
        </select>
      </fieldset>
      <p v-if="scene" class="scenario"><b>{{ scene.steps }}</b><br>{{ scene.verify }}</p>
      <div class="batch">
        <span>本批 {{ rows.length }} 项 · 委托含原话摘录，不含验收记录，请检查后再转交。</span>
        <div class="tools">
          <button :disabled="!rows.length" @click="delegate(rows, true)">复制本批委托</button>
          <button :disabled="!rows.length" @click="delegate(rows)">下载委托</button>
        </div>
      </div>
      <div v-if="item && draft" class="split">
        <div class="list" aria-label="核对点">
          <button v-for="r in rows" :key="r.id" :aria-pressed="r.id === selected" :disabled="loading"
            @click="select(r.id)">
            <span><b>{{ r.id }}</b> {{ r.title }}</span>
            <small><span>{{ r.first ? '优先 · ' : '' }}{{ r.category }}</span>
              <em :class="scopeFor(statusOf(r.id))">{{ statusOf(r.id) }}</em>
            </small>
          </button>
        </div>
        <article :key="item.id" class="detail">
          <div class="batch">
            <span>{{ catalog.modules[item.group].name }}</span>
            <a v-if="link" :href="'#' + link[0]">打开{{ link[1] }} ↗</a>
          </div>
          <h3>{{ item.id }} {{ item.title }}</h3>
          <p>{{ item.goal }}</p>
          <blockquote>
            <p v-if="item.question">{{ item.question }}</p>
            <small>{{ item.source }}</small> {{ item.quote || '仅有文档线索' }}
            <details v-if="localSources?.[item.source]?.text">
              <summary>完整原话 · 仅本页</summary><p>{{ localSources[item.source].text }}</p>
            </details>
          </blockquote>
          <dl>
            <dt>核对办法</dt><dd>{{ item.test }}</dd>
            <dt>通过依据</dt><dd>{{ item.verify }}</dd>
            <dt>相关入口</dt><dd>{{ catalog.modules[item.group].entry }}</dd>
          </dl>
          <details><summary>查看模块路径线索</summary>{{ catalog.modules[item.group].paths.join(' ') }}</details>
          <fieldset class="edit" :disabled="loading">
            <label>核对状态<select v-model="draft.status"><option v-for="s in session.states" :key="s">{{ s }}</option></select></label>
            <label>端、环境与版本<input v-model="draft.target"></label>
            <label class="wide">事实与证据<textarea v-model="draft.evidence" rows="6"></textarea></label>
            <label>反例或缺口<textarea v-model="draft.gap" rows="3"></textarea></label>
            <label>下一步<textarea v-model="draft.next" rows="3"></textarea></label>
          </fieldset>
          <div class="tools actions">
            <button class="primary" :disabled="!dirty || loading" @click="save({ results: [draft] }, '已保存 ' + item.id)">保存本项</button>
            <button :disabled="!dirty || loading" @click="draft = { ...original }">放弃修改</button>
            <button @click="delegate([item], true)">复制本项委托</button>
            <span v-if="dirty">尚未保存</span>
          </div>
        </article>
      </div>
      <p v-else>未找到匹配项。<button @click="reset()">清空筛选</button></p>
      <p class="foot">
        待补证包括未核对、仅见静态证据和证据不足。建议先查与其他分组可重叠。不适用 {{ counts.skip }} 项。
        如需展开完整原话，可从导入入口选择原离线核对台 HTML，仅在本页读取。
      </p>
    </template>
    <p v-else-if="session">尚无自查记录。请先导入核对清单 JSON，再导入核对结果，或直接导入完整备份。数据保存在{{ session.local ? '本机' : '当前服务' }}，独立于聊天记忆。</p>
    <p v-else>{{ loading ? '正在读取进度…' : '读取失败，请检查连接和管理权限后刷新进度。' }}</p>
  </div>
</template>

<style scoped>
.audit { color: var(--ink); line-height: 1.55; overflow-wrap: anywhere; }
.audit button, .audit select, .audit input:not([hidden]), .audit textarea {
  font: inherit; font-size: 13px; border: 1px solid var(--line-strong); background: var(--surface);
  color: var(--ink); border-radius: 9px; padding: 7px 10px; box-sizing: border-box; min-width: 0;
}
.audit button, summary, select { cursor: pointer; }
.audit button:disabled { opacity: .55; cursor: default; }
.audit button:enabled:hover, .audit button[aria-pressed=true] {
  background: var(--tint); color: var(--accent); border-color: var(--accent-line);
}
.audit button.primary:enabled { background: var(--accent); color: var(--surface); }
.audit a, summary { color: var(--accent); font-weight: 500; }
.guide { margin-bottom: 10px; }
.guide p { margin: 9px 0 0; font-size: 13px; color: var(--ink-soft); }
.steps { display: grid; gap: 12px; margin: 14px 0; grid-template-columns: repeat(auto-fit, minmax(min(240px, 100%), 1fr)); }
.steps section { padding: 14px; border-radius: 10px; background: var(--surface-soft); }
.steps b { color: var(--accent); }
.audit summary span { margin-left: 10px; font-size: 13px; }
.tools, .meta, .batch, .list small { display: flex; align-items: center; flex-wrap: wrap; gap: 7px; }
.meta, .batch, .list small { justify-content: space-between; }
.meta, .batch, .foot, .list small, .actions span { color: var(--muted); font-size: 12px; }
.meta, .batch { margin: 12px 0; }
.health, .scenario, .list, .detail {
  border-radius: 14px; border: 1px solid var(--line); background: var(--surface); padding: 14px 18px;
}
.metrics, .filters, .split, .edit { display: grid; gap: 10px; }
.metrics { grid-template-columns: repeat(6, minmax(0, 1fr)); }
.metrics button { text-align: left; }
.metrics b { display: block; font-size: 23px; font-weight: 500; font-variant-numeric: tabular-nums; }
fieldset { min-width: 0; margin: 14px 0; padding: 0; border: 0; }
.filters { grid-template-columns: 1.6fr 1.3fr 1.3fr 1fr 1fr 1fr; }
.split { grid-template-columns: minmax(225px, 30%) minmax(0, 1fr); align-items: start; gap: 16px; }
.list, .detail { overflow-y: auto; min-width: 0; max-height: clamp(450px, 65dvh, 970px); scrollbar-gutter: stable; }
.list { padding: 7px; overscroll-behavior: contain; }
.list button { width: 100%; text-align: left; margin: 2px 0; border-color: transparent; padding: 10px; }
.list button[aria-pressed=true] { box-shadow: inset 3px 0 var(--accent); }
.list small { margin-top: 6px; }
.list b { font-weight: 600; margin-right: 6px; font-variant-numeric: tabular-nums; }
em { font-style: normal; padding: 2px 6px; border-radius: 5px; background: var(--surface-soft); }
.issues { background: var(--danger-soft); color: var(--danger); }
.verified { background: var(--ok-soft); color: var(--ok); }
.pending { background: var(--warn-soft); color: var(--warn); }
.detail .batch { margin: 0; }
.detail h3 { margin: 12px 0 4px; font-size: 21px; }
.detail p { margin: 5px 0; white-space: pre-line; }
blockquote { margin: 12px 0; padding: 12px; border-left: 3px solid var(--accent-line); background: var(--surface-soft); }
dl { display: grid; grid-template-columns: 5em 1fr; gap: 8px; }
dt, blockquote small { color: var(--muted); }
dd { margin: 0; }
.edit { border-top: 1px solid var(--line); padding-top: 14px; grid-template-columns: 1fr 2fr; }
.edit label { display: grid; gap: 4px; min-width: 0; color: var(--ink-soft); font-size: 13px; }
.wide { grid-column: 1 / -1; }
.audit textarea { resize: vertical; width: 100%; line-height: 1.7; }
.actions { position: sticky; bottom: -14px; background: var(--surface); padding: 10px 0; border-top: 1px solid var(--line); }
@media(max-width: 1060px) {
  .metrics { grid-template-columns: repeat(3, 1fr); }
  .filters { grid-template-columns: 1fr 1fr; }
  .filters input { grid-column: 1 / -1; }
}
@media(max-width: 760px) {
  .split, .edit { grid-template-columns: minmax(0, 1fr); }
  .list { max-height: 27dvh; }
  .detail { max-height: none; padding: 12px; overflow: visible; }
  .actions { bottom: 0; }
  .metrics button { padding: 6px; font-size: 12px; }
}
</style>
