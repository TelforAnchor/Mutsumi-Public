<script setup>
/**
 * 首次使用向导。
 *
 * 目标：让一个完全不懂命令行的人，从零到「能在 QQ 上和她说话」。
 * 每一步都做三件事：说清楚为什么、给一个输入框、立刻验证。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import NavIcon from '../components/NavIcon.vue'
import { api } from '../api'
import { refreshStatus, store } from '../store'
import { useAsync } from '../useAsync'

const { loading, run, notify } = useAsync()

const emit = defineEmits(['finished'])

const step = ref(0)
const check = ref(null)
const napcat = ref(null)
const opening = ref(null)
const openingForm = reactive({ preset: 'greenhouse', meeting: '', bond: '', affection: '' })
const testing = ref(false)
const testResult = ref(null)

const form = reactive({
  llm_chat_api_key: '',
  llm_chat_base_url: 'https://dashscope.aliyuncs.com/compatible-mode/v1',
  llm_chat_model: 'qwen-plus-character',
  llm_vision_api_key: '',
  llm_vision_model: 'deepseek-v4-flash-vision-exp',
  llm_summarize_api_key: '',
  llm_summarize_model: 'qwen-plus',
  allowed_users: '',
})

const STEPS = [
  { key: 'welcome', title: '开始之前' },
  { key: 'model', title: '接通模型' },
  { key: 'qq', title: '接通 QQ' },
  { key: 'user', title: '告诉她是和谁说话' },
  { key: 'opening', title: '你们的前情' },
  { key: 'done', title: '完成' },
]

const current = computed(() => STEPS[step.value])

const requiredDone = computed(() => check.value?.requiredReady ?? 0)
const requiredTotal = computed(() => check.value?.requiredTotal ?? 3)

async function refresh() {
  await run(async () => {
    const [checkPayload, napcatPayload, openingPayload] = await Promise.all([
      api.config.check(),
      api.napcat.status(),
      api.opening.status(),
    ])
    opening.value = openingPayload
    check.value = checkPayload
    napcat.value = napcatPayload
    await refreshStatus()
  }, { quiet: true })
}

async function testModel() {
  testing.value = true
  testResult.value = null
  try {
    testResult.value = await api.config.test({
      slot: 'chat',
      base_url: form.llm_chat_base_url,
      api_key: form.llm_chat_api_key,
      model: form.llm_chat_model,
      max_tokens: 32,
    })
    if (testResult.value.ok) notify('接通了')
    else notify(testResult.value.error || '连不通', 'error')
  } catch (error) {
    testResult.value = { ok: false, error: error.message }
    notify(error.message, 'error')
  } finally {
    testing.value = false
  }
}

async function saveModel() {
  const values = {}
  // 密钥留空就不提交（表示"不修改"）
  if (form.llm_chat_api_key) values.llm_chat_api_key = form.llm_chat_api_key
  if (form.llm_vision_api_key) values.llm_vision_api_key = form.llm_vision_api_key
  if (form.llm_summarize_api_key) values.llm_summarize_api_key = form.llm_summarize_api_key
  values.llm_chat_base_url = form.llm_chat_base_url
  values.llm_chat_model = form.llm_chat_model
  values.llm_vision_model = form.llm_vision_model
  values.llm_summarize_model = form.llm_summarize_model

  const result = await run(() => api.config.save(values), { success: '已保存，立即生效' })
  if (result) {
    for (const key of Object.keys(form)) {
      if (key.endsWith('_api_key')) form[key] = ''
    }
    await refresh()
  }
}

async function launchNapCat() {
  const result = await run(() => api.napcat.launch())
  if (result) {
    notify('已启动。首次运行会弹出二维码，用 QQ 小号扫它。')
    await refresh()
  }
}

async function openWebui() {
  await run(() => api.napcat.openWebui())
}

async function detectNapCat() {
  await refresh()
  if (napcat.value?.detected?.length) {
    const first = napcat.value.detected[0]
    await run(() => api.napcat.setPath(first.path), { success: '已找到 NapCat' })
    await refresh()
  } else {
    notify('没检测到 NapCat，请手动选目录或先安装', 'warning')
  }
}

async function saveUser() {
  // 两步一起做：写进配置（旧安装的迁移来源），同时**立刻**建好名单。
  // 只写配置的话要重启才生效，用户会以为没保存上。
  const result = await run(async () => {
    const saved = await api.config.save({ allowed_users: form.allowed_users })
    return saved
  }, { success: '已加进名单，她马上就能认出你了' })
  if (result) {
    await refresh()
  }
}

async function saveOpening() {
  const result = await run(() => api.opening.save(openingForm), { success: '已保存共同前情' })
  if (result) {
    opening.value = result
    step.value = 5
  }
}
onMounted(refresh)
</script>

<template>
  <div class="page" style="max-width: 900px">
    <div class="page-head">
      <h2>开始使用</h2>
      <n-space align="center">
        <n-tag :type="check?.ready ? 'success' : 'warning'" round>
          必填项 {{ requiredDone }} / {{ requiredTotal }}
        </n-tag>
        <n-button size="small" :loading="loading" @click="refresh">重新检测</n-button>
      </n-space>
    </div>

    <n-steps :current="step + 1" size="small" style="margin-bottom: 22px">
      <n-step v-for="item in STEPS" :key="item.key" :title="item.title" />
    </n-steps>

    <!-- ------------------------------------------------ 1 开始之前 -->
    <n-card v-if="current.key === 'welcome'" size="small">
      <n-h3 style="margin-top: 0">先花一分钟搞清楚它是什么</n-h3>
      <p class="page-hint">
        这个程序让一个 QQ 号变成「若叶睦」。它由三部分组成，你只需要管前两步：
      </p>
      <n-descriptions :column="1" size="small" bordered style="margin: 14px 0">
        <n-descriptions-item label="1. 机器人本体">
          就是这个程序。负责记忆、人设、说话方式。它已经跑起来了——你现在看到的就是它的后台。
        </n-descriptions-item>
        <n-descriptions-item label="2. NapCat（QQ 协议端）">
          一个独立的小程序，负责真正登录 QQ。你得另外下载它。
        </n-descriptions-item>
        <n-descriptions-item label="3. 大模型 API">
          负责"思考"。需要去阿里云百炼（或任何 OpenAI 兼容服务）申请一个 Key。
        </n-descriptions-item>
      </n-descriptions>

      <n-alert type="warning" :bordered="false" style="margin-bottom: 12px">
        <b>关于 QQ 号：请务必用小号。</b>走第三方协议端挂 QQ 存在被风控的风险。
        另外——机器人<b>无法</b>替你输入账号密码登录，登录始终由 NapCat 扫码完成。
      </n-alert>
      <n-alert type="info" :bordered="false">
        提前准备好：① 一个用了段日子的 QQ 小号 ② 一个模型 API Key。
        两样都有就可以往下走了。
      </n-alert>

      <n-space justify="end" style="margin-top: 18px">
        <n-button type="primary" @click="step = 1">我准备好了</n-button>
      </n-space>
    </n-card>

    <!-- ------------------------------------------------ 2 模型 -->
    <n-card v-if="current.key === 'model'" size="small">
      <n-h3 style="margin-top: 0">接入大模型</n-h3>
      <p class="page-hint" style="margin-bottom: 16px">
        至少填<b>角色扮演</b>那一栏。另外两个可选——不填也能聊，只是她看不见图片、
        也不会把聊天内容整理成长期记忆。
      </p>

      <n-alert type="info" :bordered="false" style="margin-bottom: 16px">
        默认填的是阿里云百炼的地址。去 <b>dashscope.console.aliyun.com</b> 注册后创建
        API Key，复制过来即可。用别的服务（DeepSeek / OpenAI / 自建反代）也行，
        把「接口地址」和「模型名」一起改掉就好。
      </n-alert>

      <n-form label-placement="left" label-width="130">
        <n-form-item label="接口地址">
          <n-input v-model:value="form.llm_chat_base_url" />
        </n-form-item>
        <n-form-item label="角色模型 · Key">
          <n-input
            v-model:value="form.llm_chat_api_key"
            type="password"
            show-password-on="click"
            :placeholder="check?.items?.find((i) => i.key === 'chat')?.ok ? '已配置（留空 = 不修改）' : 'sk-...'"
          />
        </n-form-item>
        <n-form-item label="角色模型名">
          <n-input v-model:value="form.llm_chat_model" />
        </n-form-item>

        <n-divider>下面两个可选</n-divider>

        <n-form-item label="看图模型 · Key">
          <n-input
            v-model:value="form.llm_vision_api_key"
            type="password"
            show-password-on="click"
            placeholder="可以填和上面一样的 Key"
          />
        </n-form-item>
        <n-form-item label="看图模型名">
          <n-input v-model:value="form.llm_vision_model" />
        </n-form-item>
        <n-form-item label="归纳模型 · Key">
          <n-input
            v-model:value="form.llm_summarize_api_key"
            type="password"
            show-password-on="click"
            placeholder="可以填和上面一样的 Key"
          />
        </n-form-item>
        <n-form-item label="归纳模型名">
          <n-input v-model:value="form.llm_summarize_model" />
        </n-form-item>
      </n-form>

      <n-alert
        v-if="testResult"
        :type="testResult.ok ? 'success' : 'error'"
        :bordered="false"
        style="margin-bottom: 14px"
      >
        {{ testResult.ok ? `接通了，模型 ${testResult.model}，${testResult.latencyMs}ms` : testResult.error }}
      </n-alert>

      <n-space justify="space-between">
        <n-button @click="step = 0">上一步</n-button>
        <n-space>
          <n-button :loading="testing" @click="testModel">测试一下</n-button>
          <n-button type="primary" :loading="loading" @click="saveModel">保存</n-button>
          <n-button type="primary" ghost @click="step = 2">下一步</n-button>
        </n-space>
      </n-space>
    </n-card>

    <!-- ------------------------------------------------ 3 QQ -->
    <n-card v-if="current.key === 'qq'" size="small">
      <n-h3 style="margin-top: 0">接通 QQ</n-h3>

      <n-alert
        :type="store.status?.onebot?.connected ? 'success' : 'warning'"
        :bordered="false"
        style="margin-bottom: 16px"
      >
        <template v-if="store.status?.onebot?.connected">
          已连接。<b>QQ 号 {{ store.status.onebot.selfId || '加载中' }}</b>。
        </template>
        <template v-else>
          还没连上。按下面三步做。
        </template>
      </n-alert>

      <ol class="page-hint" style="padding-left: 20px; line-height: 2">
        <li>
          <b>下载 NapCat</b>：搜「NapCatQQ Releases」，下载 Windows 版解压到任意目录。
        </li>
        <li>
          <b>让本程序知道它在哪</b>：
          <n-space align="center" style="margin: 8px 0">
            <n-button size="small" @click="detectNapCat">自动检测</n-button>
            <n-tag v-if="napcat?.configuredPath" size="small" type="success">
              {{ napcat.configuredPath }}
            </n-tag>
            <n-tag v-else size="small">未设置</n-tag>
          </n-space>
          <span class="muted">检测不到就去「QQ 连接」页手动选目录。</span>
        </li>
        <li>
          <b>启动并扫码</b>：点「启动 NapCat」，<b>二维码会直接出现在这个页面下方</b>，
          用挂着机器人的那个 QQ 小号扫它。
          <n-space align="center" style="margin: 8px 0">
            <n-button size="small" type="primary" :loading="loading" @click="launchNapCat">
              启动 NapCat
            </n-button>
            <n-button size="small" :disabled="!napcat?.webuiOpen" @click="openWebui">
              打开登录界面
            </n-button>
            <n-tag
              size="small"
              :type="napcat?.onebot?.connected ? 'success' : napcat?.webuiOpen ? 'warning' : 'default'"
            >
              {{ napcat?.onebot?.connected ? '已连接' : napcat?.webuiOpen ? '等扫码' : '未运行' }}
            </n-tag>
          </n-space>
        </li>
        <li>
          <b>把反向地址填进 NapCat</b>：打开它的 WebUI →
          「网络配置」→ 新增 <b>WebSocket 客户端</b> → URL 填：
          <div class="mono code-surface" style="margin: 6px 0">
            {{ napcat?.onebot?.reverseUrl }}
          </div>
          <b>确认它是启用状态</b>再保存。这一步没做完，扫码登录成功了机器人也收不到消息。
        </li>
      </ol>

      <n-space justify="space-between" style="margin-top: 18px">
        <n-button @click="step = 1">上一步</n-button>
        <n-space>
          <n-button :loading="loading" @click="refresh">重新检测</n-button>
          <n-button type="primary" ghost @click="step = 3">下一步</n-button>
        </n-space>
      </n-space>
    </n-card>

    <!-- ------------------------------------------------ 4 白名单 -->
    <n-card v-if="current.key === 'user'" size="small">
      <n-h3 style="margin-top: 0">她只跟谁说话</n-h3>
      <p class="page-hint" style="margin-bottom: 16px">
        填你自己的 QQ 号。<b>名单是她的门。</b>不在名单里的消息她一律当没看见——
        不回复，也不会暴露自己的存在。
      </p>

      <n-form label-placement="left" label-width="120">
        <n-form-item label="你的 QQ 号">
          <n-input
            v-model:value="form.allowed_users"
            placeholder="例如 123456789"
            style="width: 380px"
          />
        </n-form-item>
      </n-form>

      <n-alert type="info" :bordered="false">
        不知道自己的 QQ 号？在 QQ 里点左上角头像就能看到。
        <br />
        保存后重启服务，她只接收这个 QQ 的私聊。
      </n-alert>

      <n-space justify="space-between" style="margin-top: 18px">
        <n-button @click="step = 2">上一步</n-button>
        <n-space>
          <n-button :loading="loading" @click="saveUser">保存</n-button>
          <n-button type="primary" ghost @click="step = 4">下一步</n-button>
        </n-space>
      </n-space>
    </n-card>

    <n-card v-if="current.key === 'opening'" size="small" title="你们怎么熟起来的">
      <n-alert v-if="opening?.status === 'unbound'" type="info">请先在上一步保存你的 QQ 号。</n-alert>
      <n-alert v-else-if="opening?.status === 'existing' || opening?.status === 'saved'" type="success">已有关系进度或已保存开场，可以继续。</n-alert>
      <template v-else-if="opening">
        <n-radio-group v-model:value="openingForm.preset">
          <n-space>
            <n-radio-button v-for="(preset, id) in opening.presets" :key="id" :value="id">{{ preset.label }}</n-radio-button>
            <n-radio-button value="custom">自己填写</n-radio-button>
            <n-radio-button value="none">从初次见面开始</n-radio-button>
          </n-space>
        </n-radio-group>
        <n-form v-if="openingForm.preset === 'custom'" label-placement="top" style="margin-top: 12px">
          <n-form-item label="你们怎么认识"><n-input v-model:value="openingForm.meeting" type="textarea" :maxlength="240" /></n-form-item>
          <n-form-item label="怎么渐渐熟起来"><n-input v-model:value="openingForm.bond" type="textarea" :maxlength="400" /></n-form-item>
          <n-form-item label="为什么互有好感"><n-input v-model:value="openingForm.affection" type="textarea" :maxlength="400" /></n-form-item>
        </n-form>
        <div v-else-if="opening.presets[openingForm.preset]" style="margin: 16px 0">
          <p>{{ opening.presets[openingForm.preset].meeting }}</p>
          <p>{{ opening.presets[openingForm.preset].bond }}</p>
          <p>{{ opening.presets[openingForm.preset].affection }}</p>
        </div>
      </template>
      <n-space justify="space-between" style="margin-top: 16px">
        <n-button @click="step = 3">上一步</n-button>
        <n-button v-if="opening?.status === 'available'" type="primary" :loading="loading" @click="saveOpening">保存并继续</n-button>
        <n-button v-else type="primary" :disabled="!opening || opening.status === 'unbound'" @click="step = 5">继续</n-button>
      </n-space>
    </n-card>

    <!-- 完成 -->
    <n-card v-if="current.key === 'done'" size="small">
      <n-h3 style="margin-top: 0">检查一下</n-h3>

      <n-space vertical size="small" style="margin-bottom: 18px">
        <n-space v-for="item in check?.items ?? []" :key="item.key" align="center">
          <n-tag :type="item.ok ? 'success' : 'default'" size="small" :bordered="false">
            <span :aria-label="item.ok ? '已通过' : '待完成'" role="img"><NavIcon :name="item.ok ? 'check' : 'circle'" :size="16" /></span>
          </n-tag>
          <span style="min-width: 180px">{{ item.label }}</span>
          <span v-if="!item.ok" class="muted" style="font-size: 12.5px">{{ item.hint }}</span>
        </n-space>
      </n-space>

      <n-alert v-if="check?.ready" type="success" :bordered="false">
        <b>都齐了。</b>现在去 QQ 上给她发一句话试试。
        <br />
        第一次回复可能要等几秒——她在"打字"。
        <p><a href="#desktop">配置自备桌宠</a> · <a href="#voice">配置自备语音</a></p>
      </n-alert>
      <n-alert v-else type="warning" :bordered="false">
        必填项还没齐（上面带 ○ 的）。补齐之后就能聊天了。
      </n-alert>

      <n-space justify="space-between" style="margin-top: 18px">
        <n-button @click="step = 4">上一步</n-button>
        <n-space>
          <n-button :loading="loading" @click="refresh">重新检测</n-button>
          <n-button type="primary" @click="emit('finished')">进入后台</n-button>
        </n-space>
      </n-space>
    </n-card>
  </div>
</template>
