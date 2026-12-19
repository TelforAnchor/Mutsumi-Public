<script setup>
import { onMounted, onUnmounted, reactive, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const form = reactive({
  tts_enabled: false,
  tts_api_url: 'http://127.0.0.1:9880',
  tts_ref_dir: '',
  tts_on_demand: false,
  tts_python: '',
  tts_workdir: '',
  tts_port: 9880,
})
const setup = ref(null)
const sample = ref('')

async function refresh() {
  const config = await api.config.get()
  for (const section of config.sections) {
    for (const field of section.fields) {
      if (Object.hasOwn(form, field.key)) form[field.key] = field.value
    }
  }
  setup.value = await api.life.voiceSetup()
}

async function save() {
  const values = { ...form }
  if (values.tts_on_demand) values.tts_api_url = 'http://127.0.0.1:' + values.tts_port
  await run(async () => {
    const result = await api.config.save(values)
    if (!result.ok) throw new Error('有字段未保存，请检查服务地址、端口或文件路径。')
    await refresh()
  }, { success: '语音设置已保存' })
}

function clearSample() {
  if (sample.value) URL.revokeObjectURL(sample.value)
  sample.value = ''
}
async function preview() {
  clearSample()
  const blob = await run(() => api.life.previewTts())
  if (blob) sample.value = URL.createObjectURL(blob)
}
onMounted(() => run(refresh))
onUnmounted(clearSample)
</script>

<template>
  <div class="page" style="max-width: 820px">
    <div class="page-head"><h2>角色语音</h2></div>
    <n-card title="连接自备声音" size="small">
      <p class="page-hint">先在 GPT-SoVITS 中加载你有权使用的权重。把参考 WAV 放在一个文件夹里，服务需要能访问同一路径。可用同名 JSON 填写参考台词和语言，例如 text 与 language（ja 或 zh）。</p>
      <n-form label-placement="top">
        <n-form-item label="参考音频文件夹">
          <n-input v-model:value="form.tts_ref_dir" placeholder="留空使用 data/voice" />
        </n-form-item>
        <n-form-item label="语音服务">
          <n-checkbox v-model:checked="form.tts_on_demand">由伴侣程序按需启动本地 GPT-SoVITS</n-checkbox>
        </n-form-item>
        <template v-if="form.tts_on_demand">
          <n-form-item label="GPT-SoVITS 安装目录"><n-input v-model:value="form.tts_workdir" placeholder="包含 api_v2.py 的目录" /></n-form-item>
          <n-form-item label="GPT-SoVITS 的 Python 路径"><n-input v-model:value="form.tts_python" placeholder="虚拟环境里的 python.exe" /></n-form-item>
          <n-form-item label="端口"><n-input-number v-model:value="form.tts_port" :min="1" :max="65535" /></n-form-item>
        </template>
        <n-form-item v-else label="已运行的 GPT-SoVITS 服务地址">
          <n-input v-model:value="form.tts_api_url" placeholder="http://127.0.0.1:9880" />
        </n-form-item>
        <n-checkbox v-model:checked="form.tts_enabled">启用角色语音</n-checkbox>
      </n-form>
      <p v-if="setup" class="page-hint">{{ setup.sample ? '已找到参考音频 ' + setup.sample : '当前目录没有找到参考 WAV' }}</p>
      <n-space>
        <n-button type="primary" :loading="loading" @click="save">保存并检测素材</n-button>
        <n-button :disabled="!setup?.sample" :loading="loading" @click="preview">试听已保存设置</n-button>
      </n-space>
      <audio v-if="sample" :src="sample" controls style="width: 100%; margin-top: 16px" />
    </n-card>
  </div>
</template>
