<script setup>
import { computed, onUnmounted, ref, watch } from 'vue'
import { NButton, NSelect, NSpace, NText } from 'naive-ui'
import { api } from '../api'
import { refreshStatus, store } from '../store'
import { useAsync } from '../useAsync'

const { run, loading, notify } = useAsync()
const capture = computed(() => store.status?.localCapture)
const binding = ref(0)
const preview = ref('')
const pinned = computed(() => capture.value?.target?.startsWith('window:'))
const displays = computed(() => [
  ...(pinned.value ? [{ label: '仅看绑定窗口的可见区域', value: capture.value.target }] : []),
  { label: '始终看主屏', value: 'primary' },
  { label: '跟随前台窗口所在屏幕', value: 'foreground' },
  ...(capture.value?.displays || []),
])
let bindTimer, hideTimer, generation = 0
function hide() {
  generation++
  clearTimeout(hideTimer)
  if (preview.value) URL.revokeObjectURL(preview.value)
  preview.value = ''
}
function previewOnce() {
  hide()
  const ticket = generation
  run(async () => {
    const image = await api.desktop.capturePreview(capture.value.target)
    if (ticket !== generation) return
    preview.value = URL.createObjectURL(image)
    hideTimer = setTimeout(hide, 10000)
  })
}
function select(value) {
  hide()
  run(async () => {
    await api.desktop.capturePermission('target', value)
    await refreshStatus()
    if (store.lastError) throw new Error(store.lastError)
    notify('采录目标已更新')
  })
}
function cancelBinding() {
  clearInterval(bindTimer)
  binding.value = 0
}
function bindWindow() {
  if (binding.value) return
  hide()
  const initial = capture.value.target
  const deadline = Date.now() + 5000
  binding.value = 5
  bindTimer = setInterval(() => {
    binding.value = Math.ceil((deadline - Date.now()) / 1000)
    if (binding.value > 0) return
    cancelBinding()
    if (Date.now() - deadline > 2000 || capture.value?.target !== initial || document.hasFocus()) {
      notify('未及时切换到目标窗口，绑定已取消', 'warning')
      return
    }
    select('pin')
  }, 250)
}
watch(() => [capture.value?.screen, capture.value?.target, capture.value?.resolved].join('|'), hide)
onUnmounted(() => { cancelBinding(); hide() })
</script>

<template>
  <div v-if="capture?.target" class="picker">
    <NSelect size="small" aria-label="采录显示器" :value="capture.target" :options="displays"
      :disabled="loading || binding > 0" :fallback-option="false" placeholder="请重新选择显示器"
      @update:value="select" />
    <NSpace size="small">
      <NButton v-if="!binding" size="small" :disabled="loading" @click="bindWindow">绑定窗口 · 5 秒</NButton>
      <NButton v-else size="small" @click="cancelBinding">请切换窗口 · {{ binding }} 秒 · 取消</NButton>
      <NButton v-if="capture.preview && !pinned" size="small"
        :disabled="loading || !!binding || !capture.screen || !!capture.warning"
        @click="preview ? hide() : previewOnce()">
{{ preview ? '关闭预览' : '仅本机预览' }}
</NButton>
      <NButton size="small" :disabled="loading || !!binding" @click="refreshStatus">刷新列表</NButton>
    </NSpace>
    <NText v-if="capture.warning" type="warning">{{ capture.warning }}。暂停采屏。</NText>
    <NText v-else depth="2">当前 · {{ capture.resolved }}</NText>
    <NText v-if="pinned" depth="3">只看绑定窗口在当前屏幕的可见区域。切到其他窗口时暂停，重启后需重新绑定。</NText>
    <NText v-else-if="capture.target === 'foreground'" depth="3">跟随前台应用切换整块屏幕，预览时以前台窗口为准。</NText>
    <template v-if="preview">
      <img :src="preview" alt="采录屏幕单帧预览" />
      <NText depth="3">仅本机显示，10 秒后关闭。预览不发送给睦。</NText>
    </template>
  </div>
  <NText v-else depth="3">请在采录电脑上打开本机控制台，选择显示器或绑定窗口。</NText>
</template>

<style scoped>
.picker { display: grid; grid-template-columns: minmax(0, 1fr); gap: 10px; min-width: 0; }
.picker img { width: 100%; max-height: 320px; object-fit: contain; border-radius: 10px; }
</style>
