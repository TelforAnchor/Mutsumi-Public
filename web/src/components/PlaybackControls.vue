<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { api } from '../api'

const props = defineProps({ state: {type:Object, default:null}, active: Boolean, samples: {type:Array, default:() => []} })
const emit = defineEmits(['changed'])
const busy = ref(false), message = ref(''), volume = ref(100), audio = ref(null), src = ref('')
const player = computed(() => props.state?.id ? props.state : null)
const position = n => (n / 1000).toFixed(1)
const history = computed(() => {
  const s = (props.samples || []).filter(Number.isFinite).sort((a,b) => a-b)
  return s.length > 1 ? '最近 ' + s.length + ' 次开麦，首声中位数 ' +
    position((s[Math.floor(s.length/2)] + s[Math.floor((s.length-1)/2)]) / 2) + ' 秒' : ''
})
let queue = [], request, disposed = false
watch(() => player.value?.volume, v => { if (Number.isFinite(v)) volume.value = v }, {immediate:true})
watch(() => props.active, v => { if (!v) clear() })
function clear() {
  request?.abort()
  queue = []
  audio.value?.pause()
  if (src.value) URL.revokeObjectURL(src.value)
  src.value = ''
  message.value = ''
}
async function listen() {
  if (src.value) URL.revokeObjectURL(src.value)
  src.value = ''
  const part = queue.shift()
  if (!part) { clear(); return }
  request = new AbortController()
  const signal = request.signal
  try {
    const blob = await api.imageGenAsset('/api/clients/voice/' + encodeURIComponent(part.key), signal)
    if (signal.aborted || disposed || !props.active) return
    src.value = URL.createObjectURL(blob)
    const target = audio.value
    target.src = src.value
    target.volume = volume.value / 100
    target.onloadedmetadata = async () => {
      if (signal.aborted || disposed) return
      target.currentTime = part.position / 1000
      try { await target.play() }
      catch { message.value = '电脑已停播，请点下方播放键继续。' }
    }
    target.load()
  } catch {
    if (!signal.aborted) message.value = '电脑已停播，这段音频暂时无法取回。可在原消息查看。'
  }
}
async function control(op) {
  if (busy.value || !player.value) return
  busy.value = true
  message.value = ''
  try {
    const result = await api.watch.player({op, id: player.value.id, volume: volume.value})
    if (disposed) return
    emit('changed',result.playback)
    if (op === 'transfer' && props.active) {
      clear()
      queue = result.segments
      await listen()
    }
  } catch (e) { message.value = e.message }
  finally { busy.value = false }
}
onUnmounted(() => { disposed=true; clear() })
defineExpose({ clear })
</script>

<template>
  <section class="controls">
    <small v-if="history" class="muted">{{ history }}，计至电脑写入人声。</small>
    <template v-if="player && active">
      <div class="track">
        <strong>{{ player.paused ? '电脑已暂停' : '电脑播放中' }}</strong>
        <progress :max="player.duration || 1" :value="player.position" aria-label="电脑播放进度"></progress>
        <small>{{ position(player.position) }} / {{ position(player.duration) }} 秒</small>
      </div>
      <div class="track">
        <button :disabled="busy" @click="control(player.paused?'resume':'pause')">{{ player.paused ? '继续' : '暂停' }}</button>
        <button :disabled="busy" @click="control('stop')">停止</button>
        <button :disabled="busy || !!src" @click="control('transfer')">在本设备续听</button>
        <label>电脑朗读音量 {{ volume }}% <input v-model.number="volume" aria-label="电脑朗读音量" type="range" min="0" max="100" :disabled="busy" @change="control('volume')"></label>
      </div>
      <small class="muted">暂停两分钟后停止。续听只接手当前已送达的音频，等电脑停播后再开始。播放位置可能受设备缓冲影响。</small>
    </template>
    <p v-if="message" role="status">{{ message }}</p>
    <div v-show="src" class="track">
      <audio ref="audio" controls @ended="listen"></audio>
      <button @click="clear">结束续听</button>
    </div>
  </section>
</template>

<style scoped>
.controls{width:100%;display:grid;gap:6px;min-width:0}
.track,.track label{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
progress{accent-color:var(--accent);flex:1;min-width:72px}
button{padding:6px 13px;border:1px solid var(--line);background:var(--surface);color:inherit;border-radius:12px;cursor:pointer}
input{accent-color:var(--accent)}audio{max-width:100%}
</style>
