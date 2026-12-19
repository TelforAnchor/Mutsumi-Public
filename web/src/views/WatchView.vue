<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { NButton, NCard, NCollapse, NCollapseItem, NEmpty, NInput, NInputNumber, NPopconfirm, NSelect, NSpace, NSwitch, NTag } from 'naive-ui'
import { api } from '../api'
import { refreshStatus, store } from '../store'
import { useAsync } from '../useAsync'

const { run, notify } = useAsync()
const live = ref(null)
const config = computed(() => live.value?.config)
const capture = computed(() => store.status?.localCapture)
const local = ref(null)
const title = ref('')
const editing = ref(false)
const draft = ref('')
const autoSend = ref(false)
const busy = ref(false)
const recording = ref(false)
const waiting = ref(false)
const sending = ref(false)
const keys = ['F8', 'F9', 'RightAlt', 'ScrollLock'].map(value => ({ label: value, value }))
const modes = [{ label: '按住说话', value: 'hold' }, { label: '按下切换', value: 'toggle' }]
const states = { idle: '待机', recording: '录音中', transcribing: '转写中', error: '出错' }
const activities = { video: '一起看视频', game: '一起玩游戏' }
const channels = [
  ['screen', '屏幕画面', '跟随首页选择的显示器或窗口'],
  ['audio', '内部音源 · WASAPI', '只听播放设备，台词与麦克风分开处理'],
]
const cadence = [
  ['sample_interval_seconds', '观察间隔', 15, 180],
  ['audio_seconds', '每次内录', 4, 15],
  ['min_speak_gap_seconds', '自然开口间隔参考', 30, 600],
]
const reactions = { quiet: '安静同看', spoke: '开口发言', skipped_busy: '暂缓发言', skipped_unchanged: '没有变化', error: '观察未完成' }
let timer, session, disposed = false, version = 0, polling = false

function apply(data) {
  live.value = data
  if (!editing.value) title.value = data.config.title
}
async function refresh() {
  if (polling) return
  polling = true
  const current = version
  try {
    const data = await api.watch.status()
    if (current === version) apply(data)
    if (store.status?.localPtt) {
      const device = await api.desktopPtt.status()
      if (current === version) local.value = device
    }
  } finally { polling = false }
}
function update(patch) {
  return run(async () => {
    const result = await api.watch.update(patch)
    version++
    apply(result)
    await refreshStatus()
  })
}
function updateLocal(patch) {
  return run(async () => {
    local.value = await api.desktopPtt.update(patch)
    version++
  })
}
function grant(key, value) {
  run(async () => {
    await api.desktop.capturePermission(key, value)
    await refreshStatus()
    await refresh()
  })
}
function tick() {
  busy.value = true
  run(async () => {
    const data = await api.watch.tick()
    apply(data.status)
    notify(data.result)
  }).finally(() => { busy.value = false })
}
function clear() {
  run(async () => { apply(await api.watch.clear()) })
}
async function send() {
  const text = draft.value.trim()
  if (!text || disposed || sending.value) return
  sending.value = true
  try {
    const result = await api.clientInput({ text, id: crypto.randomUUID(), at: Math.floor(Date.now() / 1000), scene: 'auto', source: 'companion_ptt' })
    if (draft.value.trim() === text) draft.value = ''
    notify(result.queuedLocal ? '已加入本机待发队列' : '已发送')
  } finally { sending.value = false }
}
async function convert(blob) {
  const decoder = new OfflineAudioContext(1, 1, 16000)
  const audio = await decoder.decodeAudioData(await blob.arrayBuffer())
  if (audio.duration < 0.25) return
  const offline = new OfflineAudioContext(1, Math.min(960000, Math.floor(audio.duration * 16000)), 16000)
  const source = offline.createBufferSource()
  source.buffer = audio
  source.connect(offline.destination)
  source.start()
  const samples = (await offline.startRendering()).getChannelData(0)
  const bytes = new Uint8Array(samples.length * 2)
  const pcm = new DataView(bytes.buffer)
  let sum = 0
  for (let i = 0; i < samples.length; i++) {
    const v = Math.round(Math.max(-1, Math.min(1, samples[i])) * 32767)
    pcm.setInt16(i * 2, v, true)
    sum += v * v
  }
  if (Math.sqrt(sum / samples.length) < 100) return
  let binary = ''
  for (let i = 0; i < bytes.length; i += 16384) binary += String.fromCharCode(...bytes.subarray(i, i + 16384))
  return btoa(binary)
}
async function begin(event) {
  if (session || waiting.value || event.button !== 0 || !event.isPrimary) return
  event.currentTarget.setPointerCapture(event.pointerId)
  const item = { id: event.pointerId, send: autoSend.value, chunks: [] }
  session = item
  item.timer = setTimeout(() => finish(), 60000)
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true }, video: false })
    if (session !== item) {
      stream.getTracks().forEach(track => track.stop())
      return
    }
    item.stream = stream
    if (stream.getAudioTracks().some(track => /loopback|stereo mix|what u hear|立体声混音|回环/i.test(track.label))) {
      throw new Error('请选择外部麦克风')
    }
    const mic = new MediaRecorder(stream)
    item.mic = mic
    mic.ondataavailable = e => item.chunks.push(e.data)
    mic.onerror = cancel
    mic.onstop = () => {
      if (session === item) cancel()
      if (item.discard || disposed) return
      run(async () => {
        const pcm = await convert(new Blob(item.chunks, { type: mic.mimeType }))
        if (!pcm || disposed) return notify('没有听清，请按住再说一次', 'warning')
        const result = await api.voiceInput(pcm)
        if (disposed || !result.text?.trim()) return
        const empty = !draft.value.trim()
        draft.value = [draft.value, result.text].filter(Boolean).join('\n')
        if (empty && item.send && autoSend.value) await send()
      }).finally(() => { waiting.value = false })
    }
    item.start = performance.now()
    mic.start()
    recording.value = true
  } catch (error) {
    if (session === item) {
      cancel()
      notify(error.message || '请允许浏览器使用麦克风', 'error')
    }
  }
}
function finish(event, discard = false) {
  const item = session
  if (!item || (event && item.id !== event.pointerId)) return
  session = null
  clearTimeout(item.timer)
  recording.value = false
  item.discard = discard || !item.mic || performance.now() - item.start < 250
  waiting.value = !item.discard
  try {
    if (item.mic?.state === 'recording') item.mic.stop()
  } finally { item.stream?.getTracks().forEach(track => track.stop()) }
}
function cancel() { finish(null, true) }
onMounted(() => {
  run(refresh)
  timer = setInterval(() => run(refresh, { quiet: true }), 2000)
  window.addEventListener('blur', cancel)
  document.addEventListener('visibilitychange', cancel)
})
onUnmounted(() => {
  disposed = true
  clearInterval(timer)
  cancel()
  window.removeEventListener('blur', cancel)
  document.removeEventListener('visibilitychange', cancel)
})
</script>

<template>
  <section class="page watch">
    <div class="page-head">
      <h2>陪伴模式</h2>
      <NButton size="small" @click="run(refresh)">刷新</NButton>
    </div>
    <template v-if="config">
      <NCard size="small" class="main">
        <div class="row">
          <div>
            <strong>{{ config.enabled ? activities[config.activity] : '沉浸陪伴' }}</strong>
            <div class="muted">{{ !config.enabled ? '开启后按本机授权观察，麦克风需单独按键。' : live.running ? '正在观察…' : '约 ' + live.nextTickSeconds + ' 秒后再看一眼' }}</div>
          </div>
          <NButton :type="config.enabled ? 'default' : 'primary'" @click="update({ enabled: !config.enabled })">{{ config.enabled ? '关闭陪伴' : '开启陪伴' }}</NButton>
        </div>
        <div class="controls">
          <NSpace>
            <NButton v-for="(label, key) in activities" :key="key" :type="config.activity === key ? 'primary' : 'default'" secondary @click="update({ activity: key })">{{ label }}</NButton>
          </NSpace>
          <NInput v-model:value="title" maxlength="120" placeholder="正在看或玩什么？如 MyGO 第7集" clearable
            @focus="editing = true" @blur="editing = false; title !== config.title && update({ title })" />
        </div>
        <div class="row">
          <label><NSwitch :value="config.auto_speak" @update:value="v => update({ auto_speak: v })" />择机主动开口</label>
          <NSpace>
            <NButton :loading="busy || live.running" :disabled="!config.enabled" @click="tick">立即观察一次</NButton>
            <NPopconfirm @positive-click="clear">
              <template #trigger><NButton :disabled="!live.observationCount">清空缓存</NButton></template>
              清除当前观察和未归档的摘要素材？已保存的记忆不受影响。
            </NPopconfirm>
          </NSpace>
        </div>
      </NCard>
      <div class="sensors">
        <NCard v-for="[key, label, hint] in channels" :key="key" size="small">
          <div class="row"><b>{{ label }}</b><i :class="{ ready: live.capture[key] }" /></div>
          <p class="muted">{{ hint }}</p>
          <div class="row">
            {{ !live.capture.online ? '接口离线' : live.capture[key] ? '在线 · 已授权' : '在线 · 待授权' }}
            <label v-if="capture">本机授权<NSwitch size="small" :value="capture[key]" @update:value="v => grant(key, v)" /></label>
          </div>
          <small v-if="key === 'audio' && !config.audio_capture_enabled">本次陪伴已关闭内录</small>
        </NCard>
        <NCard size="small">
          <div class="row"><b>外部麦克风 · 按键开麦</b><i :class="{ ready: recording || local?.micAvailable }" /></div>
          <p class="muted">{{ local?.enabled ? local.hotkey + ' · ' + (local.micAvailable ? '默认输入可用' : '等待麦克风') : '浏览器按住说话' }}</p>
          {{ !live.voice.enabled ? '伴侣语音输入未开启' : live.voice.busy ? '正在识别' : live.voice.ready ? '本地识别就绪' : live.voice.fallback ? '云端转写就绪' : '本地识别未就绪' }}
        </NCard>
      </div>
      <NCard title="按键开麦" size="small">
        <div class="talk">
          <div v-if="local" class="stack">
            <div class="row">
              <label><NSwitch :value="local.enabled" @update:value="v => updateLocal({ enabled: v })" />本机全局热键</label>
              <NTag :type="local.state === 'recording' ? 'error' : 'default'">{{ local.enabled ? states[local.state] : '已禁用' }}</NTag>
            </div>
            <div class="pair">
              <NSelect aria-label="热键" :options="keys" :value="local.hotkey" @update:value="v => updateLocal({ hotkey: v })" />
              <NSelect aria-label="操作方式" :options="modes" :value="local.mode" @update:value="v => updateLocal({ mode: v })" />
            </div>
            <label><NSwitch :value="local.auto_send" @update:value="v => updateLocal({ auto_send: v })" />结束录音后自动发送</label>
            <div class="muted">{{ local.mode === 'hold' ? '松开热键立即停止。' : '再按一次热键停止。' }}锁屏时丢弃录音。</div>
            <span v-if="local.lastError">{{ local.lastError }}</span>
            <div v-if="local.lastTranscript">
              最近转写 · {{ local.lastTranscript }}
              <NButton text type="primary" @click="draft = local.lastTranscript">填入草稿</NButton>
            </div>
          </div>
          <div class="stack">
            <div class="row"><b>浏览器麦克风</b><label><NSwitch v-model:value="autoSend" />松手自动发送</label></div>
            <button class="hold" :class="{ active: recording }" :disabled="waiting" @pointerdown.prevent="begin"
              @pointerup="finish" @pointercancel="cancel" @lostpointercapture="finish" @contextmenu.prevent>
              {{ recording ? '正在听 · 松开结束' : waiting ? '正在转写…' : '按住对小睦说话' }}
            </button>
            <small class="muted">每次最多 60 秒。请选用麦克风，佩戴耳机可减少扬声器串音。</small>
            <NInput v-model:value="draft" type="textarea" placeholder="转写草稿，可编辑后发送" :autosize="{ minRows: 2, maxRows: 5 }" />
            <NButton :loading="sending" :disabled="!draft.trim() || waiting" @click="run(send)">发送给小睦</NButton>
          </div>
        </div>
      </NCard>
      <NCard size="small">
        <NCollapse>
          <NCollapseItem title="节奏与采样设置" name="cadence">
            <label><NSwitch :value="config.audio_capture_enabled" @update:value="v => update({ audio_capture_enabled: v })" />采集内部音源</label>
            <div class="sensors">
              <div v-for="[key, label, min, max] in cadence" :key="key">
                <p>{{ label }} · {{ min }}–{{ max }} 秒</p>
                <NInputNumber :value="config[key]" :min="min" :max="max" :precision="0" @update:value="v => v && update({ [key]: v })" />
              </div>
            </div>
          </NCollapseItem>
        </NCollapse>
      </NCard>
      <NCard size="small" title="近期连续观察">
        <template #header-extra><small>20 分钟内 · {{ live.observationCount }} / 24</small></template>
        <NEmpty v-if="!live.observationCount" description="还没有观察记录" />
        <article v-for="item in live.observations" :key="item.id">
          <NSpace align="center">
            <time>{{ item.at.slice(11, 19) }}</time>
            <NTag size="small">{{ activities[item.activity] }}</NTag>
            <b>{{ item.title }}</b>
          </NSpace>
          <p>画面摘要 · {{ item.visual || '未取得画面' }}</p>
          <p>内部声音（视频/游戏） · {{ item.internal_audio || '无有效采样' }}</p>
          <div class="response">小睦反应 · {{ reactions[item.decision] }} {{ item.spoken_text }} <span class="muted">{{ item.reason }}</span></div>
        </article>
      </NCard>
    </template>
  </section>
</template>

<style scoped>
.watch, .stack { display: grid; gap: 16px; overflow-wrap: anywhere; min-width: 0; }
.watch { grid-template-columns: minmax(0, 1fr); }
.watch .page-head { margin-bottom: 2px; }
.main { background-image: linear-gradient(115deg, var(--surface-soft), transparent); }
.sensors p { margin: 8px 0 14px; }
.stack { gap: 12px; }
.main strong { font-size: 20px; }
.row, label { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.row { justify-content: space-between; }
.controls, .pair, .sensors, .talk { display: grid; align-items: center; gap: 14px; }
.controls { grid-template-columns: auto 1fr; margin: 18px 0; }
.sensors { grid-template-columns: repeat(3, minmax(0, 1fr)); align-items: stretch; }
.talk { grid-template-columns: repeat(auto-fit, minmax(min(100%, 320px), 1fr)); gap: 28px; align-items: start; }
.pair { grid-template-columns: 1fr 1fr; }
.muted { font-size: 13px; color: var(--muted); }
i { height: 9px; width: 9px; border-radius: 50%; background: var(--line-strong); }
i.ready { background: var(--ok); box-shadow: 0 0 0 4px var(--ok-soft); }
.hold { padding: 16px; border-radius: 12px; color: inherit; border: 1px solid var(--accent-line); background: var(--tint); touch-action: none; user-select: none; cursor: pointer; font: inherit; font-weight: 600; }
.hold.active { color: var(--danger); background: var(--danger-soft); border-color: var(--danger); }
article { margin: 12px 0 18px 4px; padding: 0 0 4px 16px; border-left: 2px solid var(--accent-line); }
article:last-child { margin-bottom: 0; }
article p { margin: 6px 0; }
.response { border: 1px solid var(--line); background: var(--surface-soft); border-radius: 8px; padding: 8px 12px; }
time { color: var(--accent); font-variant-numeric: tabular-nums; }
@media(max-width: 880px) { .sensors, .controls { grid-template-columns: 1fr; } }
</style>
