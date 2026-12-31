<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import CompanionState from '../components/CompanionState.vue'
import DirectorTimeline from '../components/DirectorTimeline.vue'
import { useAsync } from '../useAsync'

const { loading, run, notify } = useAsync()
const data = ref(null)
const interestName = ref('')
const nextStep = reactive({})
const motivation = ref('')
onMounted(() => {
  if (location.hash.includes('section=interests')) document.getElementById('interests')?.scrollIntoView()
})
async function toggleViews(enabled) {
  await run(() => api.config.save({ interest_views_enabled: enabled }))
  await load()
}
async function changeInterest(op, revision, view_id) {
  const result = await run(() => api.life.interest({ op, revision, view_id, next: op === 'redirect' ? nextStep[revision] : '', why: op === 'start' ? motivation.value.trim() : '', title: op === 'start' ? interestName.value.trim() : '' }), { success: '已更新个人兴趣' })
  if (result && op === 'start') { interestName.value = ''; motivation.value = '' }
  await load()
}
const anchorDraft = reactive({})
const form = reactive({ tier: 'soft', topic: '', condition: '', resistance: 3 })
const review = ref(null)
const reviewResult = ref('')
async function reviewPlan(plan, action) {
  const result = await run(() => api.life.reviewPlan(plan.id, { action, result: reviewResult.value }), { success: '已处理，记录已保留' })
  if (result) { review.value = null; reviewResult.value = ''; await load() }
}
const editing = ref(null)
const editForm = reactive({ topic: '', condition: '', resistance: 3 })

const TIERS = [
  { key: 'absolute', label: '绝对不做' },
  { key: 'conditional', label: '除非特定情况' },
  { key: 'soft', label: '不太愿意（可突破）' },
]

const threads = computed(() => data.value?.threads ?? [])
const pending = computed(() => data.value?.pendingShares ?? [])
const duePlans = computed(() => data.value?.duePlans ?? [])
const events = computed(() => data.value?.events ?? [])
const boundaries = computed(() => data.value?.boundaries ?? [])
const slot = computed(() => data.value?.slot ?? {})

function byTier(tier) {
  return boundaries.value.filter((item) => item.tier === tier)
}

async function toggleVoice() {
  const enabled = !(data.value && data.value.voice && data.value.voice.voiceMode)
  await run(() => api.life.setVoice(enabled), {
    success: enabled ? '语音模式已开' : '语音模式已关',
  })
  await load()
}

async function refreshWeather() {
  await run(() => api.life.refreshWeather(), { success: '天气已更新' })
  await load()
}

async function load() {
  await run(async () => {
    data.value = await api.life.overview()
  })
}

async function advance(thread) {
  await run(() => api.life.advance(thread.id), { success: '已推进一格' })
  await load()
}

async function togglePause(thread) {
  await run(() => api.life.pause(thread.id, !thread.paused), {
    success: thread.paused ? '已恢复' : '已暂停',
  })
  await load()
}

async function removeThread(thread) {
  await run(() => api.life.removeThread(thread.id), { success: '已删除这条生活线' })
  await load()
}

async function restoreThreads() {
  await run(() => api.life.restoreThreads(), { success: '已恢复默认生活线' })
  await load()
}

async function restoreBoundaries() {
  await run(() => api.life.restoreBoundaries(), { success: '已恢复默认底线' })
  await load()
}

async function addAnchor(thread) {
  const name = (anchorDraft[thread.id] || '').trim()
  if (!name) {
    notify('先给这个名字', 'warning')
    return
  }
  await run(() => api.life.addAnchor(thread.id, { name, kind: 'object', named_by: 'user' }), {
    success: '记住了这个名字',
  })
  anchorDraft[thread.id] = ''
  await load()
}

async function markShared(event) {
  await run(() => api.life.share([event.id]), { success: '已从待分享素材移除' })
  await load()
}

async function addBoundary() {
  if (!form.topic.trim()) {
    notify('写一句内容', 'warning')
    return
  }
  await run(
    () =>
      api.life.addBoundary({
        tier: form.tier,
        topic: form.topic.trim(),
        condition: form.condition.trim(),
        resistance: form.resistance,
      }),
    { success: '已加入底线' },
  )
  form.topic = ''
  form.condition = ''
  await load()
}

function openEdit(item) {
  editing.value = item
  editForm.topic = item.topic
  editForm.condition = item.condition
  editForm.resistance = item.resistance
}

async function saveEdit() {
  if (!editing.value) return
  const id = editing.value.id
  await run(
    () =>
      api.life.updateBoundary(id, {
        topic: editForm.topic.trim(),
        condition: editForm.condition.trim(),
        resistance: editForm.resistance,
      }),
    { success: '已保存' },
  )
  editing.value = null
  await load()
}

async function removeBoundary(item) {
  await run(() => api.life.removeBoundary(item.id), { success: '已删除' })
  await load()
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>生活与底线</h2>
      <n-space>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <CompanionState />

    <DirectorTimeline :plan="data?.director" @updated="load" />
    <n-card size="small" title="现在" style="margin-bottom: 16px">
      <n-space align="center" size="large">
        <n-tag type="success" :bordered="false">{{ slot.activity || '—' }}</n-tag>
        <n-text depth="3">地点：{{ slot.location || '—' }}</n-text>
        <n-tag :type="slot.is_free ? 'info' : 'default'" size="small" :bordered="false">
          {{ slot.is_free ? '空闲' : '在忙' }}
        </n-tag>
        <n-text depth="3">时段：{{ slot.start }}–{{ slot.end }}（延迟 ×{{ slot.replyDelayMult }}）</n-text>
        <n-text v-if="data && data.weather && data.weather.weather" depth="3">
          天气：{{ data.weather.weather }}
        </n-text>
        <n-button size="tiny" quaternary :loading="loading" @click="refreshWeather">刷新天气</n-button>
        <n-button size="tiny" :type="data && data.voice && data.voice.voiceMode ? 'primary' : 'default'" @click="toggleVoice">
          {{ data?.voice?.voiceMode ? '接下来发语音（点击停用）' : '接下来3条用语音' }}
        </n-button>
        <n-text v-if="data?.voice" depth="3" style="font-size: 12px">
          {{ data.voice.autoVoice === false ? '已暂停自发语音' : '日常按心情概率发送' }}
          <span v-if="data.voice.last_reason"> · {{ data.voice.last_reason }}</span>
        </n-text>
      </n-space>
    </n-card>

    <n-card id="interests" size="small" title="个人兴趣与进展" style="margin-bottom: 16px">
      <div v-if="data?.interestActivity" style="margin-bottom:12px">
        <n-space align="center">
          <strong>近 7 天</strong>
          <n-tag size="small">留下感想 {{ data.interestActivity.reviews }}</n-tag>
          <n-tag size="small">自主发起兴趣 {{ data.interestActivity.starts }}</n-tag>
          <n-tag size="small">形成个人做法 {{ data.interestActivity.views }}</n-tag>
        </n-space>
        <p class="page-hint">只统计已记录的结果，手动新增不计入自主发起。三项可以独立发生。
          <span v-if="!data.interestActivity.canReview">当前设置或陪伴模式已暂停空闲复盘。</span>
          <span v-else-if="!data.interestActivity.starts">这段时间没有新兴趣记录。可到<a href="#proactive">主动消息</a>查看她有过哪些选择。</span>
        </p>
      </div>
      <label><input type="checkbox" :checked="data?.interestEnabled" :disabled="!data || loading" @change="changeInterest($event.target.checked ? 'enable':'disable')">允许睦自主发展兴趣并纳入空闲日程</label>
      <div style="margin-top:8px">
        <label><input type="checkbox" :checked="data?.interestViewsEnabled" :disabled="!data || loading" @change="toggleViews($event.target.checked)">从实践调整个人做法</label>
        <p class="page-hint">一次体验可以试行。后来遇到不同的结果，她可以改主意。只在相关兴趣下参考，不写入相处习惯。每次符合条件的模拟实践最多多调用一次模型。关闭后保留历程。</p>
      </div>
      <p class="page-hint">手动搁置须自行恢复。查资料与亲自尝试分开记录。反复受挫时先退出日程候选，仍可换方法、搁置或结束。关闭后保留历史与人工操作。</p>
      <n-space align="center">
        <n-input v-model:value="interestName" maxlength="60" placeholder="一件想慢慢做的小事" @keyup.enter="interestName.trim().length >= 2 && changeInterest('start')" />
        <n-input v-model:value="motivation" maxlength="100" placeholder="为什么想做（可选）" />
        <n-button size="small" :disabled="loading || interestName.trim().length < 2" @click="changeInterest('start')">添加兴趣</n-button>
      </n-space>
      <p v-if="data?.foreground" class="page-hint">
        与此刻活动相关 · <strong>{{ data.foreground.title }}</strong>。她能在普通交流中考虑这件事，无须主动提起。
      </p>
      <p v-else-if="data?.interestEnabled && data?.interests?.length" class="page-hint">
        当前活动与已有兴趣没有明确关联。暂不把以后的打算当作正在做的事。
      </p>
      <p v-if="data?.interests?.length" class="page-hint">动态与对话分别记录。「对话已送达」只统计明确引用该素材并确认送达的消息，不代表已读。旧对话和未标注来源的表达可能没有记录。</p>
      <p v-if="data?.readingTrial">
        单次尝试 · 阅读 #{{ data.readingTrial.reading_id }} · {{ data.readingTrial.activity }}（至 {{ data.readingTrial.end }}）
        <span v-if="data.readingTrial.practice"> · 正在尝试 {{ data.readingTrial.practice }}</span>
        <small v-else> · 只有安排，尚无实践记录</small>
      </p>
      <p v-if="!data?.interests?.length && !data?.readingTrial" class="muted">暂时没有记录。</p>
      <div v-for="g in data?.interests" :key="g.id" style="margin-top:14px;border-top:1px solid #8883;padding-top:10px">
        <n-space align="center">
          <strong>{{ g.title }}</strong><n-tag size="small">{{ g.status }}</n-tag>
          <template v-if="g.state !== 'closed'">
            <n-button size="tiny" :disabled="loading" @click="changeInterest(g.state === 'paused' ? 'resume' : 'pause', g.revision)">{{ g.state === 'paused' ? '恢复' : '搁置' }}</n-button>
            <n-popconfirm @positive-click="changeInterest('stopped', g.revision)">
              <template #trigger><n-button size="tiny" :disabled="loading">结束</n-button></template>
              结束这项兴趣并保留历次记录？
            </n-popconfirm>
          </template>
        </n-space>
        <div v-if="g.lesson && !g.lesson.superseded" style="margin:10px 0;padding:10px 12px;border-left:3px solid #83a498;background:#83a49810;overflow-wrap:anywhere">
          <n-space align="center">
            <strong>{{ g.lesson.label }}</strong>
            <small v-if="g.lesson.muted">已撤销</small>
            <small v-else-if="g.lesson.op !== 'drop' && (!data.interestEnabled || !data.interestViewsEnabled || g.state !== 'active')">暂停采用</small>
            <n-button v-if="g.lesson.op !== 'drop'" size="tiny" :disabled="loading"
              @click="changeInterest(g.lesson.muted ? 'restore_view' : 'mute_view', g.revision, g.lesson.id)">
              {{ g.lesson.muted ? '恢复采用' : '撤销采用' }}
            </n-button>
          </n-space>
          <div v-if="g.lesson.choice">{{ g.lesson.when }} · {{ g.lesson.choice }}</div>
          <small class="muted">模拟体验 #{{ g.lesson.source }}「{{ g.lesson.quote }}」<span v-if="g.lesson.prior"> · 对照 #{{ g.lesson.prior }}</span></small>
        </div>
        <p v-else-if="g.view">她目前的看法 · {{ g.view }} <small>经历 #{{ g.view_source }}</small></p>
        <p v-if="g.motive">最初的动机 · {{ g.motive }}</p>
        <p v-if="g.slot">
          当前安排 · {{ g.slot.activity }}（至 {{ g.slot.end }}）
          <span v-if="g.slot.practice"> · 正在尝试 {{ g.slot.practice }}</span>
          <small v-else class="muted"> · 暂无开始实践的记录</small>
        </p>
        <p v-if="g.research">查过的资料 · {{ g.research }} <small class="muted">{{ g.research_sharing }}</small></p>
        <p v-if="g.result">经历记录 · {{ g.result }} <small class="muted">{{ g.result_sharing }}</small></p>
        <p v-if="g.stalls >= 2 && g.state==='active'">连续 {{ g.stalls }} 次未有进展，等待新的做法。</p>
        <n-space v-if="g.state==='active'" align="center">
          <n-input v-model:value="nextStep[g.revision]" maxlength="100" placeholder="下次换个做法" />
          <n-button size="small" :disabled="loading || !(nextStep[g.revision]?.trim().length>=2)" @click="changeInterest('redirect',g.revision)">调整下一步</n-button>
        </n-space>
        <p v-if="g.next" class="muted">想试试 · {{ g.next }}</p>
        <details>
          <summary style="cursor:pointer">历程 · {{ g.history.length }} 条</summary>
          <p v-for="(h, index) in g.history" :key="index">
            {{ h.at.slice(0,16).replace('T',' ') }} · {{ h.manual ? '手动' : '自主' }}{{ h.status }}
            <span v-if="h.why"> · {{ h.why }}</span>
            <span v-if="h.source_id"> · 起点 #{{ h.source_id }}</span>
            <small v-if="h.sharing" class="muted"> · {{ h.sharing }}</small>
            <span v-if="h.note"> · 来源 #{{ h.evidence_id }} {{ h.note }}</span>
            <span v-if="h.lesson"> · {{ h.lesson.label }} {{ h.lesson.when }} {{ h.lesson.choice }}{{ h.lesson.muted ? '（已撤销）' : h.lesson.superseded ? '（已更新）' : '' }}</span>
            <span v-else-if="h.view"> · 当时的看法 {{ h.view }}</span>
            <span v-if="h.next"> · 想试试 {{ h.next }}</span>
          </p>
        </details>
      </div>
    </n-card>

    <n-card size="small" title="生活线" style="margin-bottom: 16px">
      <n-space justify="end" style="margin-bottom: 8px">
        <n-button size="tiny" quaternary @click="restoreThreads">恢复默认生活线</n-button>
      </n-space>
      <div class="life-table" tabindex="0" role="region" aria-label="主线与阶段">
        <n-table style="min-width: 680px" :single-line="false" size="small">
          <thead>
            <tr>
              <th>线</th>
              <th style="width: 150px">阶段</th>
              <th>标志物</th>
              <th style="width: 260px">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="thread in threads" :key="thread.id">
              <td>
                {{ thread.title }}
                <n-tag v-if="thread.status === 'done'" size="tiny" :bordered="false">本轮完成</n-tag>
                <n-tag v-if="thread.paused" size="tiny" type="warning" :bordered="false">已暂停</n-tag>
              </td>
              <td>
                <template v-if="thread.progression_mode === 'schedule'">{{ thread.stage }} · 按作息循环</template>
                <template v-else>
                  {{ thread.stage }}（{{ thread.stage_index + 1 }}/{{ thread.stages.length }}）
                  <n-text depth="3">第 {{ thread.cycle_no || 1 }} 轮</n-text>
                </template>
                <div v-if="thread.progress?.adjustment"><n-text depth="3">{{ thread.progress.adjustment }}</n-text></div>
              </td>
              <td>
                <n-space size="small">
                  <n-tag v-for="anchor in thread.anchors" :key="anchor.id" size="tiny" :bordered="false">
                    {{ anchor.name }}
                  </n-tag>
                  <n-text v-if="!thread.anchors.length" depth="3">—</n-text>
                </n-space>
              </td>
              <td>
                <n-space size="small" align="center">
                  <n-input v-model:value="anchorDraft[thread.id]" size="tiny" placeholder="起个名字" style="width: 100px" />
                  <n-button size="tiny" @click="addAnchor(thread)">记住</n-button>
                  <n-button v-if="thread.progression_mode !== 'schedule' && (!thread.paused) && (thread.status !== 'done' || thread.progression_mode === 'cycle')" size="tiny" @click="advance(thread)">
                    {{ thread.status === 'done' ? '开始下一轮' : '推进' }}
                  </n-button>
                  <n-button size="tiny" quaternary @click="togglePause(thread)">
                    {{ thread.paused ? '恢复' : '暂停' }}
                  </n-button>
                  <n-popconfirm @positive-click="removeThread(thread)">
                    <template #trigger>
                      <n-button size="tiny" quaternary type="error">删</n-button>
                    </template>
                    删除这条生活线？账本会保留。
                  </n-popconfirm>
                </n-space>
              </td>
            </tr>
          </tbody>
        </n-table>
      </div>
    </n-card>

    <n-modal :show="Boolean(review)" preset="card" title="确认实际完成结果" style="max-width: 580px" @update:show="(shown) => { if (!shown) review = null }">
      <p>{{ review?.note }}</p>
      <n-input v-model:value="reviewResult" type="textarea" placeholder="填写你确认的完成结果，作为用户提供的事实保存" />
      <template #footer><n-button type="primary" @click="reviewPlan(review, 'record')">保存结果</n-button></template>
    </n-modal>
    <n-card v-if="duePlans.length" size="small" title="到期但尚未执行的安排" style="margin-bottom: 16px">
      <n-text depth="3">这些安排保留待办状态，不会仅因时间到了就记为已经完成。</n-text>
      <n-space vertical style="margin-top: 8px">
        <n-space v-for="plan in duePlans" :key="plan.id" align="center">
          <n-text>{{ plan.note }}</n-text>
          <n-tag size="small">{{ plan.classification === 'simulated' ? '角色日常（可模拟）' : plan.classification === 'tool' ? '需要工具结果' : '需要确认实际结果' }}</n-tag>
          <n-button size="tiny" :disabled="plan.classification !== 'simulated'" @click="reviewPlan(plan, 'simulate')">批准为模拟生活</n-button>
          <n-button size="tiny" @click="review = plan">录入实际结果</n-button>
          <n-popconfirm @positive-click="reviewPlan(plan, 'cancel')">
            <template #trigger><n-button size="tiny" quaternary>取消安排</n-button></template>
            取消此安排并保留原记录？
          </n-popconfirm>
        </n-space>
      </n-space>
    </n-card>

    <div class="grid-cards" style="margin-bottom: 16px">
      <n-card size="small" title="待分享的进展">
        <n-empty v-if="!pending.length" description="没有新的进展" style="padding: 20px 0" />
        <n-space v-else vertical>
          <n-space v-for="event in pending" :key="event.id" align="center" justify="space-between">
            <n-text style="font-size: 13px">{{ event.thread_title }}：{{ event.note }}</n-text>
            <n-button size="tiny" quaternary @click="markShared(event)">移出待分享</n-button>
          </n-space>
        </n-space>
      </n-card>

      <n-card size="small" title="最近的生活账本">
        <n-empty v-if="!events.length" description="还没有记录" style="padding: 20px 0" />
        <n-space v-else vertical size="small">
          <n-text v-for="event in events.slice(0, 8)" :key="event.id" depth="3" style="font-size: 12.5px">
            {{ event.at.slice(5, 16) }} · {{ event.note }}
          </n-text>
        </n-space>
      </n-card>
    </div>

    <n-card size="small" title="意愿与底线">
      <n-space align="center" style="margin-bottom: 12px">
        <n-select v-model:value="form.tier" :options="TIERS" style="width: 190px" size="small" />
        <n-input v-model:value="form.topic" size="small" placeholder="内容，如：恐怖片 / 熬夜" style="width: 220px" />
        <n-input
          v-if="form.tier === 'conditional'"
          v-model:value="form.condition"
          size="small"
          placeholder="什么情况下可以（逗号分隔）"
          style="width: 240px"
        />
        <n-input-number v-model:value="form.resistance" :min="1" :max="5" size="small" style="width: 110px" />
        <n-button size="small" type="primary" @click="addBoundary">加入</n-button>
        <n-button size="small" quaternary @click="restoreBoundaries">恢复默认底线</n-button>
      </n-space>

      <div class="grid-cards">
        <n-card v-for="tier in TIERS" :key="tier.key" size="small" :title="tier.label">
          <n-empty v-if="!byTier(tier.key).length" description="空" style="padding: 12px 0" />
          <n-space v-else vertical size="small">
            <n-space v-for="item in byTier(tier.key)" :key="item.id" align="center" justify="space-between">
              <n-text style="font-size: 13px">
                {{ item.topic }}
                <span v-if="item.condition" class="muted">（{{ item.condition }}）</span>
              </n-text>
              <n-space size="small" align="center">
                <n-tag size="tiny" :bordered="false">抗性 {{ item.resistance }}</n-tag>
                <n-tag v-if="item.breakthroughs" size="tiny" type="success" :bordered="false">
                  突破 {{ item.breakthroughs }}
                </n-tag>
                <n-button size="tiny" quaternary @click="openEdit(item)">改</n-button>
                <n-popconfirm @positive-click="removeBoundary(item)">
                  <template #trigger>
                    <n-button size="tiny" quaternary type="error">删</n-button>
                  </template>
                  确定删除这条底线？
                </n-popconfirm>
              </n-space>
            </n-space>
          </n-space>
        </n-card>
      </div>

      <n-modal
        :show="Boolean(editing)"
        preset="card"
        title="修改底线"
        style="max-width: 520px"
        @update:show="(value) => { if (!value) editing = null }"
      >
        <n-space vertical size="small">
          <n-text depth="3">类型：{{ editing ? TIERS.find((tier) => tier.key === editing.tier)?.label : '' }}</n-text>
          <n-input v-model:value="editForm.topic" placeholder="内容" />
          <n-input
            v-if="editing && editing.tier === 'conditional'"
            v-model:value="editForm.condition"
            placeholder="什么情况下可以（逗号分隔）"
          />
          <n-space align="center">
            <n-text depth="3">抗性</n-text>
            <n-input-number v-model:value="editForm.resistance" :min="1" :max="5" style="width: 120px" />
          </n-space>
          <n-space justify="end">
            <n-button @click="editing = null">取消</n-button>
            <n-button type="primary" @click="saveEdit">保存</n-button>
          </n-space>
        </n-space>
      </n-modal>
    </n-card>
  </div>
</template>
