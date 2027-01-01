<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { NButton, NCard, NCollapse, NCollapseItem, NEmpty, NInput, NInputNumber, NPopconfirm, NSelect, NSpace, NSwitch, NTag } from 'naive-ui'
import { api } from '../api'
import CaptureTarget from '../components/CaptureTarget.vue'
import PlaybackControls from '../components/PlaybackControls.vue'
const playback = ref(null)
const emotions = { happy:'开心', shy:'害羞', surprised:'惊讶', sad:'难过', worried:'担心', tired:'疲倦' }
import { refreshStatus, store } from '../store'
import { useAsync } from '../useAsync'

const { run, notify } = useAsync()
const live = ref(null)
const pattern = ref(null)
async function previewHistory() {
  await run(async () => { pattern.value = await api.watch.history() })
}
const config = computed(() => live.value?.config)
const capture = computed(() => store.status?.localCapture)
const local = ref(null)
const synth = computed(() => live.value?.synthesis || {})
const engine = computed(() => local.value?.synthesis || synth.value)
const synthStatus = computed(() => {
  if (!config.value?.enabled) return '开启陪看后生效'
  if (!live.value?.policy?.ttsAllowed) return '合成服务未开启'
  if (local.value?.policyFresh === false) return '正在等待电脑连接'
  if (synth.value.elapsedMs >= 10000) return '还在准备声音，完成后直接发送'
  if (synth.value.elapsedMs) return '正在合成'
  if (engine.value.warming) return '模型正在预热'
  if (engine.value.retrying) return '预热未成功，等待重试，请检查电脑语音服务'
  if (engine.value.ready) return '合成服务已就绪'
  return local.value ? '等待本机服务就绪' : '等待电脑状态'
})
function samples(values) {
  const sorted = values.filter(v => Number.isFinite(v) && v > 0).sort((a, b) => a - b)
  if (!sorted.length) return '暂无样本'
  const pct = p => (sorted[Math.ceil(sorted.length * p) - 1] / 1000).toFixed(2)
  return sorted.length + ' 次 · 中位 ' + pct(.5) + ' 秒 · P95 ' + pct(.95) + ' 秒'
}
const recentSamples = computed(() => (live.value?.observations || []).filter(o => o.activity === config.value?.activity))
const synthesisTimes = computed(() => {
  const last = synth.value.last || {}
  return Object.entries({ queueMs: '等电脑', startupMs: '启动', inferenceMs: '合成', bridgeMs: '传输等', elapsedMs: '总耗时' })
    .filter(([key]) => Number.isFinite(last[key]))
    .map(([key, label]) => label + ' ' + (last[key] / 1000).toFixed(2) + ' 秒').join(' · ')
})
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
  ['screen', '屏幕画面', '与首页、受邀读屏和游戏共用采录目标'],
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
function voiceSetting(key, value) {
  return run(async () => {
    await api.config.save({ [key]: value })
    version++
    apply(await api.watch.status())
    await refreshStatus()
  })
}
const voiceState = computed(() => {
  const v = live.value?.voice
  if (!v?.enabled) return '语音输入已关闭'
  if (v.busy) return '正在识别'
  if (v.route === 'cloud') return v.ready ? '云端转写' : '缺少转写接口或密钥'
  if (v.route === 'pause') return '独立游戏模式已暂停语音输入'
  if (v.ready) return '电脑识别就绪'
  return !v.online && v.fallback && v.route !== 'local' ? '离线转云端 · 可能计费' : '电脑识别未就绪'
})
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
  playback.value?.clear()
  const item = { id: event.pointerId, send: autoSend.value, chunks: [] }
  session = item
  item.timer = setTimeout(() => finish(), 60000)
  try {
    if (local.value?.synthesis && config.value?.activity === 'video' && config.value.autoplay) {
      await api.desktopPtt.stopPlayback()
      if (session !== item || item.discard) return
    } else if (live.value?.playback?.id) {
      await api.watch.player({op:'stop',id:live.value.playback.id})
      if (session !== item || item.discard) return
    }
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
      <details style="margin-bottom: 14px">
        <summary>一起看视频的习惯 · 仅回放</summary>
        <p>看过去 28 天同类校历的晚上。只统计有观看凭据或明确说不看的日子，已说明有事的晚上另计。没有回执视为未知。</p>
        <NButton size="small" @click="previewHistory">查看近期规律</NButton>
        <p v-if="pattern">{{ pattern.dayType }} · 可比较 {{ pattern.comparable }} 晚，其中 {{ pattern.seen }} 晚一起观看。
          {{ pattern.time ? '常见记录时间约 ' + pattern.time : '证据还不够判断时间' }}。{{ pattern.status }}。
          {{ pattern.difference ? '这次与近期规律有区别。' : '' }}</p>
        <small>这里看的是共同活动记录，不代表她一定期待。不会改变心情、设置约定或主动发消息。</small>
      </details>
      <NCard size="small" class="main">
        <div class="row">
          <div>
            <strong>{{ config.enabled ? activities[config.activity] : '沉浸陪伴' }}</strong>
            <div class="muted">{{ !config.enabled ? '开启后按本机授权观察，麦克风需单独按键。' : live.running ? '正在观察…' : '约 ' + live.nextTickSeconds + ' 秒后再看一眼' }}</div>
          </div>
          <NButton :type="config.enabled ? 'default' : 'primary'" @click="update({ enabled: !config.enabled })">{{ config.enabled ? '关闭陪伴' : '开启陪伴' }}</NButton>
        </div>
        <div class="controls">
          <div class="pair choices">
            <button v-for="(label, key) in activities" :key="key" type="button" :aria-pressed="config.activity === key"
              :disabled="live.running && config.activity === key" @click="config.activity !== key && update({ activity: key })">
              <b>{{ label }}</b>
              <span>{{ key === 'game' ? '暂停语音回复 · 电脑卸载语音模型' : live.voice.cloudOnly ? '按键开麦 · 云端转写' : '按键开麦 · 优先电脑识别' }}</span>
              <small>{{ key === 'game' ? '按键录音直接交云端转写，可能计费' : config.video_voice ? '对白合成后直接发送' : '依照普通聊天语音偏好' }}</small>
            </button>
          </div>
          <NInput v-model:value="title" maxlength="120" placeholder="正在看或玩什么？如 MyGO 第7集" clearable
            @focus="editing = true" @blur="editing = false; title !== config.title && update({ title })" />
        </div>
        <div class="row">
          <small class="muted">日常文字聊天不预热。视频陪伴按开关常驻，游戏期间关闭本地合成。</small>
          <details>
            <summary>实时性能 · 当前模式</summary>
            <p>采集到画面 · {{ samples(recentSamples.map(o => o.capture_ms)) }}</p>
            <p>含画面理解 · {{ samples(recentSamples.map(o => o.screen_ms)) }}</p>
            <p>完整观察 · {{ samples(recentSamples.map(o => o.total_ms)) }}</p>
            <p v-if="config.activity === 'video'">松开按键到开始播放 · {{ samples(engine.onsetSamples || []) }}</p>
            <small>按最近有效样本统计。画面耗时含远程传输，游戏帧率需另测。</small>
          </details>
          <details v-if="synthesisTimes">
            <summary>{{ synth.last?.coldText ? '模型未加载，已保留文字' : '上次合成' }} · {{ synthesisTimes }}</summary>
            <p v-for="(item, i) in [...(synth.timings || [])].reverse()" :key="i" class="muted">
              {{ new Date(item.at * 1000).toLocaleTimeString() }} · {{ item.video ? '陪看' : '日常' }}
              · {{ item.coldText ? '未唤醒' : item.ok ? '成功' : '未完成' }} · {{ item.elapsedMs }} ms
              <template v-if="!item.coldText">
                · 排队 {{ (item.queueMs || 0) + (item.lockMs || 0) }} · 启动 {{ item.startupMs ?? '—' }}
                · 合成 {{ item.inferenceMs ?? '—' }} · 传输等 {{ item.bridgeMs ?? '—' }} ms
                · 尝试 {{ item.attempts ?? '—' }} 次
              </template>
            </p>
          </details>
          <label><NSwitch :value="config.audio_capture_enabled" @update:value="v => update({ audio_capture_enabled: v })" />采集内部音源</label>
          <template v-if="config.activity === 'video'">
            <label><NSwitch :value="config.quiet_reaction" @update:value="v => update({ quiet_reaction:v })" />不说话时也可以用桌宠表情回应</label>
            <small v-if="live.reaction">刚才的表情 · {{ emotions[live.reaction.emotion] }}</small>
            <label><NSwitch :value="config.video_voice" @update:value="v => update({ video_voice: v })" />常驻语音，合成后直接发出</label>
            <label><NSwitch :value="config.split_voice" :disabled="!config.video_voice" @update:value="v => update({ split_voice: v })" />长对白先发完整首句，每次最多两段</label>
            <label><NSwitch :value="config.autoplay" :disabled="!config.video_voice" @update:value="v => update({ autoplay: v })" />送达后在合成电脑播放一次，按键开麦时停播</label>
            <small v-if="config.video_voice" class="muted">{{ synthStatus }} · 仅朗读对白，文字偏好优先。语音不可用时保留文字。</small>
            <small v-if="config.video_voice && Number.isFinite(engine.pttOnsetMs)" class="muted">上次按键结束到首段人声写入电脑音频设备 {{ (engine.pttOnsetMs / 1000).toFixed(2) }} 秒，含转写和回复等待。</small>

            <PlaybackControls ref="playback" :state="live.playback" :samples="engine.onsetSamples"
              :active="config.enabled && config.video_voice && config.autoplay" @changed="value => live.playback=value" />
            <NButton v-if="local?.synthesis?.playing && !live.playback?.id" size="small" @click="run(() => api.desktopPtt.stopPlayback())">停止本次播放</NButton>
            <small v-if="engine.playError" class="muted">电脑未能播放，可在消息中手动播放。</small>
          </template>
          <label v-if="config.activity === 'video'"><NSwitch :value="config.instant_ptt" @update:value="v => update({ instant_ptt: v })" />按键说话转写后立即提交</label>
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
      <NCard size="small" title="选屏与窗口">
        <div class="screen-source">
          <CaptureTarget />
          <div class="stack">
            <div class="row">
              <b>电脑采录接口</b>
              <NTag :type="live.capture.online ? 'success' : 'warning'" size="small">{{ live.capture.online ? '在线' : '离线' }}</NTag>
            </div>
            <small v-if="!live.capture.online">请确认电脑上的本机网关正在运行。重新连接后会自动恢复。</small>
            <small v-else-if="capture && !capture.screen">请在下方「屏幕画面」打开本机授权。</small>
            <small v-else-if="capture?.activity">{{ capture.activity }}</small>
            <small v-else>游戏、视频和受邀读屏共用此选择。切换后从下一帧生效。</small>
            <small v-if="capture?.audioRetrySeconds && config.audio_capture_enabled" class="failure">上次内录超时，约 {{ capture.audioRetrySeconds }} 秒后重试。画面继续采集。</small>
          </div>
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
          <small v-else-if="key === 'audio' && config.activity === 'game'">
            游戏内录仅供云端影音理解。关闭可减少采集和等待，不影响按键说话。
          </small>
        </NCard>
        <NCard size="small">
          <div class="row"><b>外部麦克风 · 按键开麦</b><i :class="{ ready: recording || local?.micAvailable }" /></div>
          <p class="muted">{{ local?.enabled ? local.hotkey + ' · ' + (local.micAvailable ? '默认输入可用' : '等待麦克风') : '浏览器按住说话' }}</p>
          <div class="row">
            <span>{{ voiceState }}</span>
            <label>伴侣语音输入<NSwitch size="small" :value="live.voice.enabled" @update:value="v => voiceSetting('companion_voice_enabled', v)" /></label>
          </div>
        </NCard>
      </div>
      <NCard title="按键开麦" size="small">
        <div class="route">
          <label><NSwitch :value="live.voice.cloudOnly" @update:value="v => voiceSetting('voice_cloud_only', v)" />
            <b>全部云端转写</b>
          </label>
          <a href="#config?field=voice_cloud_model">{{ live.voice.model }} · 转写模型设置</a>
          <small class="muted">{{ live.voice.cloudOnly
            ? '热键、网页、电脑、手机和已启用的 QQ 语音使用同一云端模型。专用 ASR 使用 Token Plan，Omni 按量计费。失败时不会启动电脑识别。'
            : '电脑优先。一起玩游戏时直接使用云端，独立游戏模式和离线时遵循各自设置。' }}</small>
        </div>
        <div class="talk">
          <div v-if="local" class="stack">
            <div class="row">
              <label><NSwitch :value="local.enabled" @update:value="v => updateLocal({ enabled: v })" />本机全局热键</label>
              <NTag :type="local.state === 'recording' ? 'error' : 'default'">{{ local.enabled ? states[local.state] : '已禁用' }}</NTag>
            </div>
            <small v-if="local.policyFresh !== undefined" class="muted">
              {{ !local.policyFresh ? '等待电脑同步' : local.activity !== live.policy?.activity || local.voiceRoute !== live.voice.route ? '正在切换陪伴模式' : '电脑已同步' }}
              · 本机识别{{ local.asrLoaded ? '已加载' : '未加载' }} · 本机合成{{ local.ttsLoaded ? '已启动' : '未启动' }}
            </small>
            <div class="pair">
              <NSelect aria-label="热键" :options="keys" :value="local.hotkey" @update:value="v => updateLocal({ hotkey: v })" />
              <NSelect aria-label="操作方式" :options="modes" :value="local.mode" @update:value="v => updateLocal({ mode: v })" />
            </div>
            <label><NSwitch :value="local.auto_send" @update:value="v => updateLocal({ auto_send: v })" />结束录音后自动发送</label>
            <div class="muted">{{ local.mode === 'hold' ? '松开热键立即停止。' : '再按一次热键停止。' }}锁屏时丢弃录音。</div>
            <span v-if="local.lastError" role="alert" class="failure">{{ local.lastError }}</span>
            <small v-if="local.lastMs" class="muted">上次处理用时 {{ (local.lastMs / 1000).toFixed(1) }} 秒</small>
            <div v-if="local.lastTranscript">
              上次成功 · {{ local.lastSource }} · {{ local.lastTranscript }}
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
            <NInput v-model:value="draft" type="textarea" placeholder="转写草稿，可编辑后发送" :rows="3" />
            <NButton :loading="sending" :disabled="!draft.trim() || waiting" @click="run(send)">发送给小睦</NButton>
          </div>
        </div>
      </NCard>
      <NCard size="small">
        <NCollapse>
          <NCollapseItem title="节奏与采样设置" name="cadence">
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
          <div v-if="item.total_ms" class="metrics">
            <span>采屏往返 {{ item.capture_ms }} ms</span>
            <span>画面全程 {{ item.screen_ms }} ms</span>
            <span v-if="item.audio_ms">内录与分析 {{ item.audio_ms }} ms</span>
            <span>本轮共 {{ (item.total_ms / 1000).toFixed(1) }} 秒</span>
          </div>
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
.watch .page-head { margin-bottom: 0; }
.watch { grid-template-columns: minmax(0, 1fr); }
.watch .page-head { margin-bottom: 2px; }
.main { background-image: linear-gradient(115deg, var(--surface-soft), transparent); }
.screen-source { display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr); gap: 18px; align-items: start; }
.sensors p { margin: 8px 0 14px; }
.stack { gap: 12px; }
.main strong { font-size: 20px; }
.row, label { display: flex; align-items: center; flex-wrap: wrap; gap: 10px; }
.row { justify-content: space-between; }
.controls, .pair, .sensors, .talk { display: grid; align-items: center; gap: 14px; }
.controls { grid-template-columns: minmax(0, 1fr); margin: 18px 0; }
.choices button { display: grid; gap: 5px; height: 100%; padding: 15px 18px; cursor: pointer; text-align: left; font: inherit; color: inherit; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 12px; }
.choices button:hover, .choices button[aria-pressed="true"] { background: var(--tint); border-color: var(--accent); }
.choices b { font-size: 16px; }
.choices button[aria-pressed="true"] b { color: var(--accent); }
.choices small, .metrics { color: var(--muted); font-size: 13px; }
.metrics { display: flex; flex-wrap: wrap; gap: 4px 18px; margin-top: 9px; font-variant-numeric: tabular-nums; }
.failure { color: var(--danger); }
.route { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 24px; padding: 14px 16px; margin-bottom: 16px; border-radius: 10px; background: var(--surface-soft); }
.route small { flex: 1 1 100%; }
.route a { color: var(--accent); }
@media(max-width: 600px) { .pair.choices, .watch .pair { grid-template-columns: minmax(0, 1fr); } }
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
@media(max-width: 960px) { .screen-source, .sensors, .controls { grid-template-columns: 1fr; } }
</style>
