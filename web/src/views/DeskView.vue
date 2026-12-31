<script setup>
import { computed, nextTick, onMounted, onUnmounted, ref } from 'vue'
import { deskHash, deskTabs } from '../deskTabs'
import { api } from '../api'
import MemoryCalendar from '../components/MemoryCalendar.vue'
import ObjectLog from '../components/ObjectLog.vue'

const calendarRefresh = ref(0)
let saved = {}
const data = ref(null), prefs = ref({}), busy = ref(false), info = ref(''), filter = ref('open')
const kinds = { todo: '待办', reminder: '睦提醒', alarm: '手机闹钟', wake: '叫起床 · 双提醒', timer: '倒计时', thought: '她的念头' }
const owners = { me: '我的', her: '她的', shared: '一起', help: '托她帮忙' }
const repeats = { once: '单次', daily: '每天', weekdays: '周一至周五', weekly: '每周' }
const states = { draft: '待核对', active: '进行中', done: '已完成', cancelled: '已取消', elapsed: '时间已过', pending: '等待手机打开时钟', requested: '已请求时钟，待人工核实', confirmed: '已由你确认', failed: '未设置，可重试', expired: '已过期' }
const levels = { curiosity: '好奇心', depth: '阅读深度', share: '分享动态', care: '主动关心' }
const switches = { schedule_reading_enabled: '自主阅读', moments_enabled: '空间动态', proactive_enabled: '主动联系', autonomy_album_enabled: '私人留影', autonomy_limits_enabled: '启用应急日上限' }
const blank = () => ({ title: '', kind: 'todo', owner: 'me', repeat: 'once', at: '', punctual: false })
const form = ref(blank()), minutes = ref(10)
const tab = ref('today'), search = ref(''), objectPanel = ref(null)
const pending = computed(() => data.value?.items?.filter(open) || [])
const tabCounts = computed(() => ({ tasks: pending.value.length }))
const progress = computed(() => {
  const { elapsed, left } = data.value?.pace || {}
  return elapsed + left > 0 ? Math.max(0, Math.min(100, elapsed * 100 / (elapsed + left))) : null
})
function selectTab() {
  if (!/^#\/?desk(?:\?|$)/.test(location.hash)) return
  const key = new URLSearchParams(location.hash.split('?')[1] || '').get('tab')
  tab.value = deskTabs.some(([name]) => name === key) ? key : 'today'
  nextTick(() => {
    const panel = objectPanel.value?.querySelector('details')
    if (tab.value === 'objects' && panel) panel.open = true
    const active = document.querySelector('.desk-tabs [aria-current]')
    if (active) {
      const strip = active.parentElement
      strip.scrollLeft = active.offsetLeft - (strip.clientWidth - active.offsetWidth) / 2
    }
  })
}
const slept = ref(''), woke = ref('')
const duration = m => m == null ? '未知' : (m >= 60 ? Math.floor(m / 60) + ' 小时 ' : '') + m % 60 + ' 分钟'
function updatePace(action, payload = {}) {
  return run(() => api.desk.pace({ action, ...payload }), '已更新，聊天和过往记忆保留。')
}
function correctSleep() {
  updatePace('sleep', { start: new Date(slept.value).toISOString(), end: new Date(woke.value).toISOString() })
}
const open = r => ['active','draft'].includes(r.status)
const items = computed(() => (data.value?.items || [])
  .filter(r => !search.value || [r.title, r.quote, kinds[r.kind], owners[r.owner]].join(' ').toLowerCase().includes(search.value.toLowerCase()))
  .filter(r => filter.value === 'all' ||
  (filter.value === 'open' ? open(r) || r.check_clock : filter.value === 'phone' ? r.device || r.check_clock :
    filter.value === 'promises' ? r.promise : r.kind === 'thought' && !r.promise)))
const date = s => s && new Date(s).toLocaleString('zh-CN', { hour12: false })
const local = s => s && new Date(+new Date(s) - new Date(s).getTimezoneOffset()*60000).toISOString().slice(0,16)
async function run(task, note = '') {
  if (busy.value) return
  busy.value = true
  info.value = ''
  try {
    if (task) await task()
    data.value = await api.desk.get()
    saved = data.value.settings
    prefs.value = { ...saved }
    info.value = note
  } catch (e) { info.value = e.message } finally { busy.value = false }
}
function edit(r) {
  form.value = { ...Object.fromEntries(Object.keys(blank()).map(k => [k,r[k]])), id:r.id, revision:r.revision, at:local(r.at), draft:r.status==='draft' }
  if (r.kind === 'timer') minutes.value = Math.max(1, Math.ceil((Date.parse(r.at)-Date.now())/60000))
  document.querySelector('#deskTitle')?.focus()
}
function submit() {
  const { draft, ...payload } = form.value
  payload.action = draft ? 'activate' : payload.id ? 'edit' : 'add'
  if (payload.kind === 'timer') {
    payload.at = new Date(Date.now()+minutes.value*60000).toISOString()
    payload.repeat = 'once'
  } else if (payload.at) payload.at = new Date(payload.at).toISOString()
  run(async () => { await api.desk.update(payload); form.value = blank() }, '已保存。手机响铃需在安卓「手机闹钟」核对。')
}
const sources = { reminder: '单次提醒', plan: '计划', care: '挂念', followup: '一次性关心' }
function link(r, p, detach = false) {
  const note = p.kind === 'reminder'
    ? '待办改期会等量移动这条提醒。待办完成或取消时，未发送的提醒会取消。'
    : p.kind === 'plan'
    ? '一方完成或取消时，另一方也会结束。关联计划尚未发出的提醒也会取消。'
    : '待办改期、完成或取消时，这次关心会放下。'
  if (!detach && !window.confirm(`把「${r.title}」和${sources[p.kind]}「${p.label}」关联？\n${note}`)) return
  run(() => api.desk.link({ id:r.id, revision:r.revision, kind:p.kind, target:p.id, version:p.version, detach }),
    detach ? '已解除关联，原记录保留。' : '已关联。')
}
function mark(r, action) {
  const body = { id:r.id, revision:r.revision }
  run(() => ['done','cancel'].includes(action) ? api.desk.update({ ...body, action }) : api.desk.device({ ...body, state: action }))
}
onMounted(() => {
  window.addEventListener('hashchange', selectTab)
  selectTab()
  run()
})
onUnmounted(() => window.removeEventListener('hashchange', selectTab))
</script>

<template>
  <main class="daybook">
    <header><h2>事务与自主生活</h2><button :disabled="busy" @click="tab==='album' ? calendarRefresh++ : run()">刷新</button></header>
    <nav class="desk-tabs" aria-label="事务与自主生活分区">
      <a v-for="[key, label] in deskTabs" :key="key" :href="'#'+deskHash(key)" :aria-current="tab === key ? 'page' : null">
        {{ label }} <small v-if="tabCounts[key]">{{ tabCounts[key] }}</small>
      </a>
    </nav>
    <div v-show="tab === 'objects'" ref="objectPanel"><ObjectLog /></div>
    <p v-if="info" role="status">{{ info }}</p>
    <div v-if="data?.pace" v-show="tab === 'today'" class="columns pace">
      <section>
        <header>
          <h3>生活节奏</h3>
          <strong>{{ data.pace.energy }}</strong>
        </header>
        <div class="activity">{{ data.pace.activity || '活动待同步' }}</div>
        <p v-if="data.privateSlot">
          她的安排 · {{ data.privateSlot.start }}–{{ data.privateSlot.end }} {{ data.privateSlot.activity }}
          · {{ data.privateSlot.state }}
        </p>
        <p v-if="data.privateReturn">她想在 {{ date(data.privateReturn * 1000) }} 再考虑。若正忙，等有空再看。</p>
        <progress v-if="progress != null" max="100" :value="progress" aria-label="当前时段进度" />
        <small>{{ data.pace.stage || '手动安排' }}</small>
        <p v-if="data.pace.stage">时段已过 {{ duration(data.pace.elapsed) }}，还剩 {{ duration(data.pace.left) }}</p>
        <p>{{ data.pace.basis }} · 上次睡眠 {{ duration(data.pace.sleep_minutes) }} · 今日活动负荷折合 {{ duration(data.pace.load_minutes) }}</p>
        <label><input type="checkbox" :disabled="busy" :checked="data.pace.enabled" @change="updatePace('review', {enabled: $event.target.checked})">长空档中途允许重新安排一次</label>
        <details>
          <summary>校正上一次睡眠</summary>
          <p>本机时间，只影响精力估计。睡眠时段与叫醒规则保持原样。</p>
          <form @submit.prevent="correctSleep">
            <label>入睡<input v-model="slept" type="datetime-local" required></label>
            <label>醒来<input v-model="woke" type="datetime-local" required></label>
            <button :disabled="busy">保存校正</button>
            <button type="button" :disabled="busy" @click="updatePace('reset')">恢复自动估计</button>
          </form>
        </details>
      </section>
      <section>
        <h3>最近的邀请</h3>
        <label><input type="checkbox" :disabled="busy" :checked="data.pace.inviting" @change="updatePace('invite', {enabled: $event.target.checked})">允许睦主动发起邀请</label>
        <p>根据近两天的对话整理，口头应允不会自动改变场景。放下后不再用这条记录判断重复。</p>
        <article v-for="o in data.invitations" :key="o.id">
          <small>{{ o.sender === 'assistant' ? '睦' : '你' }} · {{ date(o.at * 1000) }} · {{ o.status }}</small>
          <p>{{ o.quote }}</p>
          <button :disabled="busy" @click="updatePace('dismiss', {message: o.id})">放下邀请</button>
        </article>
        <small v-if="!data.invitations?.length">还没有明确的邀请。</small>
      </section>
    </div>
    <nav v-if="data && tab === 'today'" class="desk-next" aria-label="今日入口">
      <a href="#desk?tab=tasks">当前事务 <strong>{{ pending.length }}</strong> · 待续问题 {{ data.questions?.length || 0 }} →</a>
      <a href="#proactive">近况与关心 →</a>
      <a href="#life_templates">日程模板 →</a>
      <a href="#life?section=interests">兴趣与进展 →</a>
      <a href="#desk?tab=album">回忆日历 →</a>
    </nav>
    <MemoryCalendar v-if="tab==='album'" :key="calendarRefresh" />
    <div v-if="data" v-show="['tasks','preferences'].includes(tab)" :class="{columns: tab==='tasks'}">
      <section v-show="tab === 'tasks'">
        <h3>{{ form.draft ? '核对并启用' : form.id ? '修改事项' : '记下一件事' }}</h3>
        <form @submit.prevent="submit">
          <input id="deskTitle" v-model.trim="form.title" placeholder="例如，周末一起选花盆" required maxlength="200">
          <select v-model="form.kind" aria-label="方式"><option v-for="(label,k) in kinds" :key="k" :value="k">{{ label }}</option></select>
          <select v-model="form.owner" aria-label="归属"><option v-for="(label,k) in owners" :key="k" :value="k">{{ label }}</option></select>
          <template v-if="form.kind !== 'timer'">
            <input v-model="form.at" type="datetime-local" aria-label="本机时间" :required="!['thought','todo'].includes(form.kind) || form.repeat !== 'once'">
            <select v-model="form.repeat" aria-label="重复"><option v-for="(label,k) in repeats" :key="k" :value="k">{{ label }}</option></select>
          </template>
          <label v-else><input v-model.number="minutes" type="number" min="1" max="1440" required> 分钟</label>
          <label v-if="form.kind === 'reminder'"><input v-model="form.punctual" type="checkbox">准时打断睡眠</label>
          <button class="primary" :disabled="busy">{{ form.draft ? '确认启用' : '保存' }}</button>
          <button v-if="form.id" type="button" @click="form=blank()">放弃修改</button>
        </form>
        <p>使用本机时间。普通提醒等她醒来，叫起床会准时提醒。手机响铃需在 App 打开系统时钟并保存。修改或取消后，请核对旧闹钟。</p>
        <nav><button v-for="(label,k) in {open:'当前',promises:'已答应你的',thought:'她想做的',phone:'设备闹钟',all:'全部'}" :key="k" :class="{primary:filter===k}" @click="filter=k">{{ label }}</button></nav>
        <input v-model.trim="search" type="search" aria-label="搜索事务" placeholder="搜索标题、依据或类型" class="desk-query">
        <p v-if="!items.length">{{ search ? '当前分类没有匹配的事务。' : '这里还没有事项。' }}</p>
        <article v-for="r in items" :key="r.id">
          <strong>{{ r.title }}</strong>
          <p>{{ owners[r.owner] }} · {{ kinds[r.kind] }} · {{ r.settlement || states[r.status] }} {{ date(r.at) }} {{ repeats[r.repeat] }}</p>
          <p v-if="r.promise">
            已答应你的 · {{ {time:'到时再看',reading:'查阅后',phase:'当前活动变化后',return:'回来后'}[r.promise.event] }}
            · {{ r.promise.receipt }}<br>
            <small>{{ date(r.promise.start) }} 「{{ r.promise.words }}」 · 只唤醒睦，不设手机闹钟</small>
          </p>
          <small v-if="r.promise && open(r) && data.promiseEnabled === false">
            跟进需要开启事务助手和主动联系，按当前投递条件执行。
          </small>
          <small v-if="r.quote">依据 · {{ r.quote }}</small>
          <p v-if="r.sources?.length" class="source">
            原话来源
            <span v-for="(s,i) in r.sources" :key="i">{{ s.id ? '#' + s.id : '本轮' }}{{ s.retired ? '（已结束）' : '' }} </span>
          </p>
          <p v-for="l in r.links" :key="l.kind+l.id">
            {{ sources[l.kind] }} · {{ l.label }} {{ date(l.at) }} · {{ l.closed || '已关联' }}
            <button v-if="!l.closed && open(r)" :disabled="busy" @click="link(r,l,true)">解除关联</button>
          </p>
          <details v-if="data.proposals?.[r.id]?.length">
            <summary>可能是同一件事 · {{ data.proposals[r.id].length }} 条待核对</summary>
            <p>确认后才联动，原记录保留。不同场次请分开。</p>
            <p v-for="p in data.proposals[r.id]" :key="p.kind+p.id">
              {{ sources[p.kind] }} · {{ p.label }} {{ date(p.at) }}
              <button :disabled="busy" @click="link(r,p)">确认关联</button>
            </p>
          </details>
          <p v-if="r.device && open(r)">{{ states[r.device] }}</p>
          <nav v-if="open(r)">
            <button @click="edit(r)">{{ r.status==='draft'?'核对':'编辑 / 改期' }}</button>
            <button v-if="r.status==='active'" @click="mark(r,'done')">完成</button>
            <button @click="mark(r,'cancel')">取消</button>
            <template v-if="r.device==='requested'">
              <button @click="mark(r,'confirmed')">我已核实保存</button><button @click="mark(r,'failed')">没有设置</button>
            </template>
          </nav>
          <p v-if="r.check_clock">旧闹钟请在系统时钟手动检查 <button @click="mark(r,'checked')">已处理</button></p>
        </article>
      </section>
      <aside>
        <section v-if="tab === 'tasks' && data.deliveryChecks?.length">
          <h3>提醒送达待核对</h3>
          <p>这些提醒不会自动补发。核对后不影响后续周期。</p>
          <article v-for="check in data.deliveryChecks" :key="check.id">
            <strong>{{ check.text }}</strong>
            <p>{{ date(check.attempted) }} · {{ check.status === 'partial' ? '部分送达' : '送达结果未知' }}</p>
            <p v-if="check.delivered.length">已确认送达的内容</p>
            <p v-for="(part, index) in check.delivered" :key="index">{{ part }}</p>
            <button :disabled="busy" @click="run(() => api.desk.acknowledgeDelivery(check.id))">我已核对</button>
          </article>
        </section>
        <section v-show="tab === 'tasks'">
          <h3>被打断的问题</h3>
          <p>只保留明确的问题。中断十分钟后可在合适时接上，十二小时后放下。</p>
          <p v-if="!data.questions?.length">没有待续问题。</p>
          <article v-for="q in data.questions" :key="q.id">
            <p>{{ q.reason }}</p>
            <small>{{ date(q.at * 1000) }} 起可考虑</small>
            <button :disabled="busy" @click="run(() => api.desk.dismiss(q.id))">放下</button>
          </article>
        </section>
        <section v-show="tab === 'preferences'">
          <h3>相处节奏</h3>
          <label><input v-model="prefs.event_autonomy_enabled" type="checkbox">随经历自主决定</label>
          <p>{{ prefs.event_autonomy_enabled ? '对话结束、生活有变化或挂念到期时可以再考虑。长空档也可中途调整。' : '沿用原来的独立窗口与每日限制。' }}</p>
          <template v-if="prefs.event_autonomy_enabled">
            <label><input v-model="prefs.autonomy_activity_enabled" type="checkbox">自主安排眼前的空闲</label>
            <p>她可以换件事做，或留在原处休息。已有约定优先，时间到了也不会自动记为做完。关闭后保留已排日程。</p>
            <label><input v-model="prefs.autonomy_continuity" type="checkbox">空闲时回想经历与延续兴趣</label>
            <p v-if="prefs.autonomy_continuity" class="page-hint">最近七天她自己留下的问题，可以在空闲时继续想，也可以放下。产生打算和实际尝试分别记录。</p>
            <p v-if="prefs.autonomy_continuity && prefs.schedule_reading_enabled && prefs.autonomy_activity_enabled" class="page-hint">亲自安排的兴趣时段开始后，她可以取回相关原文，决定是否试一试。可在「个人兴趣」查看实践与分享记录。</p>
            <p>在新的空闲时段，睦可以回读已有摘录，记下想法或放下。合适时再尝试，是否联系单独判断。可能增加模型费用。关闭后保留已有记录。</p>
            <p>私人活动、发动态和主动联系分开判断。她可以不打扰你，自己读点东西。一起玩游戏或看视频时暂停独立活动。</p>
            <label><input v-model="prefs.autonomy_curiosity_traces" type="checkbox">近期好奇与阅读短记</label>
            <p v-if="!prefs.autonomy_continuity || !prefs.schedule_reading_enabled">开启自主阅读和空闲回想后可延续阅读线索。</p>
            <p v-else>短记会额外调用模型。近 7 天的阅读可成为兴趣线索，未解问题最多保留 14 天。淡出后仍可在阅读记录中查找。</p>
            <details v-if="data.sparks?.length">
              <summary>近期好奇 · {{ data.sparks.length }} 个主题</summary>
              <article v-for="item in data.sparks" :key="item.id">
                <small>{{ item.chat ? '对话好奇' : '自主阅读' }} · {{ item.days ? item.days + ' 天前' : '最近一天' }} · 相近阅读 {{ item.visits }} 次</small>
                <p><strong>{{ item.query }}</strong></p>
                <p v-if="item.earlier">以前查过 · {{ item.earlier }}</p>
                <p>网页摘录 · {{ item.excerpt }}</p>
                <p v-if="item.note">她的理解 · {{ item.note }}</p>
                <p v-if="item.feeling">当时所想 · {{ item.feeling }}</p>
                <p v-if="item.question">还想弄懂 · {{ item.question }}</p>
              </article>
            </details>
            <details v-if="data.privateChecks?.length">
              <summary>私人活动判断 · 最近 {{ data.privateChecks.length }} 次</summary>
              <article v-for="row in data.privateChecks" :key="row.at">
                <small>{{ date(row.at) }} · {{ ({ pass: '留白', defer: '稍后再看', read_glance: '浏览', read_full: '细读', interest: '兴趣', shift: '调整活动', capture_note: '记录', keep_photo: '留影' })[row.action] || '个人活动' }}</small>
                <small v-if="row.previous">上次安排 · {{ row.previous.activity }} · {{ row.previous.state }}</small>
                <p>{{ row.reason }}</p>
                <p v-if="row.action === 'shift' && row.decision && row.decision !== row.reason">{{ row.decision }}</p>
              </article>
            </details>
            <details v-if="data.continuity?.length">
              <summary>最近的回想 · {{ data.continuity.length }} 条</summary>
              <article v-for="row in data.continuity" :key="row.source_id">
                <small>{{ date(row.at) }} · {{ ({ reading_found: '读过', personal_moment: '经历', practice_finished: '尝试过' })[row.source_kind] }}</small>
                <p>{{ row.source }}</p>
                <blockquote v-if="row.quote">{{ row.quote }}</blockquote>
                <p>当时的想法 · {{ row.note }}</p>
                <small v-if="row.goal">留下的兴趣 · {{ row.goal }}</small>
                <small v-if="row.try_later">当时想找机会试试，结果见阅读与实践。</small>
              </article>
            </details>
            <label v-for="(v,k) in levels" :key="k" class="level">{{ v }} <input v-model.number="prefs['autonomy_'+k]" type="range" min="1" max="5"> {{ prefs['autonomy_'+k] }}</label>
            <label v-for="(v,k) in switches" :key="k"><input v-model="prefs[k]" type="checkbox">{{ v }}</label>
            <p>倾向从弱到强，不要求凑数。私人留影沿用动态配图开关和生图预算。关闭应急上限后仍可能产生联网及模型费用。</p>
            <div v-if="prefs.autonomy_limits_enabled">
              <label>阅读 <input v-model.number="prefs.schedule_reading_daily_max" type="number" min="0" max="10"></label>
              <label>动态 <input v-model.number="prefs.moments_daily_max" type="number" min="0" max="8"></label>
              <label>联系 <input v-model.number="prefs.proactive_daily_max" type="number" min="0"></label>
            </div>
          </template>
          <label><input v-model="prefs.day_assistant_enabled" type="checkbox">对话事务助手</label>
          <label><input v-model="prefs.day_infer_enabled" type="checkbox">从明确计划自动记普通待办</label>
          <button class="primary" :disabled="busy" @click="run(()=>api.config.save(Object.fromEntries(Object.entries(prefs).filter(([k,v]) => saved[k] !== v))),'偏好已保存')">保存偏好</button>
          <article v-if="data.last.at"><small>最近一次判断 · {{ date(data.last.at) }}</small><p>{{ data.last.reason }} {{ data.last.execution_reason }}</p></article>
        </section>
      </aside>
    </div>
  </main>
</template>

<style scoped>
.desk-tabs,.desk-next{margin:0 0 18px;display:flex;gap:6px}
.desk-tabs{position:relative;border-bottom:1px solid var(--line);flex-wrap:nowrap;overflow:auto;overscroll-behavior-x:contain}
.desk-tabs a,.desk-next a{color:var(--ink-soft);padding:10px 14px;text-decoration:none;white-space:nowrap;font-weight:550}
.desk-tabs a[aria-current]{color:var(--accent);box-shadow:inset 0 -3px var(--accent)}
.desk-tabs a:hover,.desk-next a{background:var(--surface);border-radius:10px}
.desk-next a{border:1px solid var(--line);font-size:14px}
.desk-tabs small{color:inherit;font-variant-numeric:tabular-nums}
.desk-query{margin:12px 0 2px;width:100%}
.activity{font-size:20px;line-height:1.5;font-weight:600}
.pace progress{display:block;width:100%;height:9px;margin:16px 0 4px;accent-color:var(--accent)}
.daybook{padding:24px var(--gutter);box-sizing:border-box;max-width:1280px;margin:auto;line-height:1.65;overflow-wrap:anywhere}
header,form,nav,.level{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
header,.level{justify-content:space-between}
.columns{display:grid;grid-template-columns:1.55fr 1fr;align-items:start;gap:16px}
section{min-width:0;padding:20px;box-shadow:var(--card-shadow);border:1px solid var(--line);background:var(--surface);border-radius:16px;margin-bottom:14px}
h3{margin:0 0 14px}p,small{color:var(--ink-soft);font-size:14px;margin:8px 0}
button,input,select{font:inherit;color:inherit;border:1px solid #829b8b66;background:var(--surface);border-radius:9px;padding:5px 10px;max-width:100%;box-sizing:border-box;accent-color:#38604e}
button{cursor:pointer}button:hover,.primary{background:#345747;color:white}
label{display:inline-flex;align-items:center;gap:5px;margin:5px 10px 8px 0}
.pace strong{color:var(--accent);background:var(--tint);border-radius:12px;padding:3px 12px}
.pace summary{color:var(--accent);cursor:pointer}
.pace label{flex-wrap:wrap;min-width:0}
.pace section{max-height:500px;overflow:auto;overscroll-behavior:contain}
.level{display:flex}input[type=number]{width:80px}
#deskTitle{width:100%}article{border-top:1px solid #829b8b44;margin-top:16px;padding-top:12px}
@media(max-width:850px){.desk-tabs a{padding:9px 11px;font-size:14px}.desk-next a{white-space:normal}.columns{grid-template-columns:1fr}section{padding:16px}label{max-width:100%;flex-wrap:wrap}button,select,input:not([type=checkbox]){min-height:40px}}
</style>
