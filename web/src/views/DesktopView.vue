<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'
const { loading, run } = useAsync()
const data = ref(null)
const active = ref('')
const modelFolder = ref(null)
const motion = ref(null)
const expression = ref('')
const emotionOptions = [
  { value: 'calm', label: '平静' }, { value: 'happy', label: '开心' },
  { value: 'sad', label: '难过' }, { value: 'shy', label: '害羞' },
  { value: 'worried', label: '担心' }, { value: 'surprised', label: '惊讶' },
  { value: 'tired', label: '疲倦' }, { value: 'annoyed', label: '不高兴' },
]
const reactionMode = computed(() => ({ chat: '聊天回复', mood: '当前心情', manual: '手动优先', disabled: '已关闭', preview: '预览' }[data.value?.runtime?.reactionMode] || '等待状态'))
const model = computed(() => data.value?.models?.find((item) => item.id === active.value))
const motions = computed(() => (model.value?.motions || []).map((item, index) => ({ label: item.label, value: index })))
const expressions = computed(() => [{ label: '默认表情', value: '' }, ...(model.value?.expressions || []).map((name) => ({ label: name, value: name }))])
async function load() {
  const next = await run(() => api.desktop.status(), { quiet: true })
  if (next) { data.value = next; active.value = next.config.model }
}
async function update(values) {
  const next = await run(() => api.desktop.update(values), { success: '已保存' })
  if (next) { data.value = next; active.value = next.config.model }
}
async function selectModel(id) {
  active.value = id; motion.value = null; expression.value = ''
  await update({ model: id })
}
async function command(action, values) {
  const next = await run(() => api.desktop.command(action, values))
  if (next) data.value = next
}
async function play() {
  const item = model.value?.motions?.[motion.value]
  if (item) await command('motion', item)
}
let timer
let scaleTimer
function setScale(value) {
  data.value.config.scale = value / 100
  clearTimeout(scaleTimer)
  scaleTimer = setTimeout(() => update({ scale: value / 100 }), 250)
}
onMounted(async () => { await load(); timer = setInterval(load, 5000) })
onUnmounted(() => { clearInterval(timer); clearTimeout(scaleTimer) })
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>Live2D 桌宠</h2><n-space>
      <n-button :loading="loading" @click="command('start')">启动 / 显示</n-button>
      <n-button @click="command('hide')">隐藏</n-button>
      <n-button @click="command('controls')">桌面选项卡</n-button>
      <n-button @click="command('stop')">停止桌宠</n-button>
    </n-space>
    </div>
    <n-alert v-if="data?.error" type="warning" style="margin-bottom:16px">{{ data.error }}</n-alert>
    <p v-if="data?.running && data.runtime?.renderer" class="page-hint">
      {{ data.runtime.renderer }} · {{ data.runtime.gpu }} · 目标 {{ data.runtime.targetFps }} FPS · 实际 {{ data.runtime.measuredFps ?? "—" }} FPS · 内部 {{ data.runtime.renderSize?.join(' × ') }}
    </p>
    <n-alert v-if="data?.runtime?.gameBudget || data?.gameMode" type="info" style="margin-bottom:16px">游戏或全屏节能模式：桌宠保持可见，按窗口原生分辨率播放，帧率上限 45 FPS。</n-alert>
    <p class="page-hint">{{ data?.running ? (data?.runtime?.ready ? '桌宠运行中' : '正在加载模型') : '桌宠未运行' }} · 左键拖动，Ctrl＋滚轮缩放，右键打开选项卡；透明区域可点击穿透。</p>
    <n-card v-if="data" title="自备模型" size="small" style="margin-bottom:16px">
      <p class="page-hint">安装桌宠组件（运行 scripts/setup-desktop.bat），再填有权使用的模型文件夹。保留 .model3.json 和它引用的全部文件。</p>
      <n-space>
        <n-input :value="modelFolder ?? data.config.models_dir" placeholder="留空使用 data/live2d" @update:value="modelFolder = $event" />
        <n-button :loading="loading" @click="update({ models_dir: modelFolder ?? data.config.models_dir })">保存并扫描</n-button>
      </n-space>
      <p>{{ data.models.length }} 套模型 · {{ data.available ? '桌宠组件已安装' : '尚未安装桌宠组件' }}</p>
    </n-card>
    <n-card v-if="data" size="small" style="margin-bottom:16px">
      <n-space align="center">
        <n-checkbox :checked="data.config.enabled" @update:checked="(value) => update({ enabled: value })">随 bot 启动</n-checkbox>
        <n-checkbox :checked="data.config.topmost" @update:checked="(value) => update({ topmost: value })">置顶</n-checkbox>
        <n-checkbox :checked="data.config.follow_mouse" @update:checked="(value) => update({ follow_mouse: value })">眼动跟随鼠标</n-checkbox>
        <n-checkbox :checked="data.config.locked" @update:checked="(value) => update({ locked: value })">锁定位置</n-checkbox>
        <n-select style="width:130px" :value="data.config.fps" :options="[15,30,60].map((v) => ({ label: `设置 ${v} FPS`, value: v }))" @update:value="(value) => update({ fps: value })" />
        <n-button @click="command('reset')">重置位置和大小</n-button>
      </n-space>
      <p>大小 {{ Math.round(data.config.scale * 100) }}%</p>
      <n-slider :value="Math.round(data.config.scale * 100)" :min="35" :max="250" @update:value="setScale" />
    </n-card>
    <n-card v-if="data" title="聊天与心情联动" size="small" style="margin-bottom:16px">
      <n-space vertical>
        <n-checkbox :checked="data.config.auto_react" @update:checked="(value) => update({ auto_react: value })">让表情和动作跟随聊天与心情</n-checkbox>
        <p>当前关联：{{ data.reactionLink?.label }} · {{ data.runtime?.reactionLabel || '平静' }}（{{ reactionMode }}）</p>
        <p class="page-hint">按她已发送回复中的情绪和小动作表现，安静时恢复当前心情。自动动作至少间隔 12 秒；手动操作优先。预览不会发送消息或写入聊天记忆。</p>
        <n-space>
          <n-button v-for="item in emotionOptions" :key="item.value" size="small" :disabled="!data.running" @click="command('preview', { emotion: item.value })">预览{{ item.label }}</n-button>
        </n-space>
      </n-space>
    </n-card>
    <n-card v-if="data" size="small">
      <n-tabs :value="active" type="line" @update:value="selectModel">
        <n-tab-pane v-for="item in data.models" :key="item.id" :name="item.id" :tab="item.label">
          <p>{{ item.motions.length }} 个动作 · {{ item.expressions.length }} 个表情</p>
          <p v-if="data.runtime?.motionPhase === 'playing'">正在播放：{{ data.runtime.motion }}</p>
          <n-alert v-if="item.missing.length" type="error">缺少文件：{{ item.missing.join('、') }}</n-alert>
          <n-space vertical>
            <n-select v-model:value="motion" filterable clearable :options="motions" placeholder="选择任意动作（保留原始动作名）" />
            <n-space><n-button type="primary" :disabled="motion === null" @click="play">播放动作</n-button><n-button @click="command('stop_motion')">恢复待机</n-button></n-space>
            <n-select v-model:value="expression" filterable :options="expressions" placeholder="表情" @update:value="(name) => command('expression', { name })" />
          </n-space>
        </n-tab-pane>
      </n-tabs>
    </n-card>
  </div>
</template>
