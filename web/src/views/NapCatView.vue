<script setup>
/**
 * QQ 连接页：引导用户把 NapCat 跑起来并连上。
 *
 * 这里刻意**不提供账号密码输入**——登录由 NapCat 扫码完成。
 * 把密码交给程序既不必要也很危险（明文落盘 + 风控对程序化登号极敏感）。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { refreshStatus, store } from '../store'
import { useAsync } from '../useAsync'

const { loading, run, notify } = useAsync()
const napcat = ref(null)
const guide = ref(null)
const manualPath = ref('')
const qqPathInput = ref('')
const logs = ref([])
const showConsole = ref(false)
let timer = null

const connected = computed(() => Boolean(store.status?.onebot?.connected))
const selfId = computed(() => store.status?.onebot?.selfId || 0)

// 二维码是带时效的，用生成时间当查询参数，NapCat 换一张浏览器才会重新拉
const qrSrc = computed(() => api.napcat.qrcodeUrl(napcat.value?.qrcodeMtime))

/**
 * 三个信号分开看——「进程在跑」什么都说明不了。
 *
 *   进程在跑   → 只是有个进程叫这个名字
 *   登录界面活 → NapCat 真的起来了（6099 能连上）
 *   已连接     → 扫码成功且反向 WS 通了，到这一步才算真的能用
 */
const stage = computed(() => {
  if (connected.value) return { key: 'connected', text: '已连接', type: 'success' }
  if (napcat.value?.webuiOpen) return { key: 'login', text: '等扫码登录', type: 'warning' }
  if (napcat.value?.running) return { key: 'stale', text: '进程在跑但没起来', type: 'error' }
  return { key: 'down', text: '未启动', type: 'default' }
})

async function load() {
  await run(async () => {
    const [statusPayload, guidePayload] = await Promise.all([
      api.napcat.status(),
      api.napcat.guide(),
    ])
    napcat.value = statusPayload
    guide.value = guidePayload
    await refreshStatus()
  }, { quiet: true })
}

async function detect() {
  await load()
  const found = napcat.value?.detected ?? []
  if (!found.length) {
    notify('没检测到 NapCat。如果你已经装了，请在下面手动填路径。', 'warning')
    return
  }
  const first = found[0]
  await run(() => api.napcat.setPath(first.path), {
    success: `已记录：${first.path}`,
  })
  await load()
}

async function savePath() {
  if (!manualPath.value.trim()) return
  await run(() => api.napcat.setPath(manualPath.value.trim()), { success: '已记录' })
  manualPath.value = ''
  await load()
}

async function launch(qq = '') {
  const result = await run(() =>
    api.napcat.launch({ qq, qqPath: qqPathInput.value.trim() }),
  )
  if (!result) return
  pushLog(`已启动：${(result.command ?? []).join(' ')}`)
  // 后端会把「快速登录为什么没成」翻译成人话，别浪费它
  if (result.hint) {
    showConsole.value = true
    notify(result.hint, 'warning')
  } else if (result.qrcodeAvailable) {
    showConsole.value = false
    notify('二维码已经生成，扫下面那张图。')
  } else {
    showConsole.value = true
    notify('启动命令跑了，但还没看到二维码——看下面的 NapCat 输出。', 'warning')
  }
  await load()
}

async function stop() {
  await run(() => api.napcat.stop(), { success: '已尝试结束进程' })
  await load()
}

/**
 * 「启动失败」时最有用的一键。
 *
 * 多出来的 NapCat 实例、被占住的 WebUI 端口、卡住的登录会话，一次清干净再起一个。
 * 之所以需要它：QQ 同一时间只让一个客户端登同一个号，多起一个必然报
 * 「当前账号已登录,无法重复登录」，而且它会把 WebUI 端口顶到 6100，
 * 于是「启动失败 + 登录界面要 token」两个毛病一起出现。
 */
async function restartNapCat() {
  const result = await run(() => api.napcat.restart({ qqPath: qqPathInput.value.trim() }), {
    success: '已经清掉旧的，重新起来了',
  })
  if (!result) return
  pushLog(`重启完成：${(result.command ?? []).join(' ')}`)
  if (result.hint) notify(result.hint, 'warning')
  showConsole.value = !result.qrcodeAvailable || Boolean(result.hint)
  await load()
}

async function quickLogin(account) {
  // 已经在跑就别再起一个——后端会拦，这里先把话说在前头
  if (napcat.value?.running) {
    notify('NapCat 已经在跑了。要重新登录请点「重启 NapCat」。', 'warning')
    return
  }
  const result = await run(() => api.napcat.launch({ qq: account.qq }), {
    success: `已用快速登录拉起 ${account.qq}`,
  })
  if (result) {
    if (result.fallbackFrom) {
      // 后端发现快速登录失败，已经自动改回二维码了
      showConsole.value = true
      notify(`快速登录没成（这台机器没存下 ${result.fallbackFrom} 的凭据），已经改成二维码登录。`, 'warning')
    } else {
      notify(`已用快速登录拉起 ${account.qq}`)
    }
  }
  await load()
}

async function openWebui() {
  const result = await run(() => api.napcat.openWebui())
  if (result?.token) notify('已带上 Token 打开登录界面，不用手输')
}

async function copyToken() {
  const token = napcat.value?.webuiToken
  if (!token) return
  try {
    await navigator.clipboard.writeText(token)
    notify('Token 已复制')
  } catch {
    notify('复制失败，请手动选中复制', 'warning')
  }
}

async function openFolder(path) {
  await run(() => api.napcat.openFolder(path || ''))
}

async function copyReverseUrl() {
  const url = napcat.value?.onebot?.reverseUrl
  if (!url) return
  try {
    await navigator.clipboard.writeText(url)
    notify('已复制到剪贴板')
  } catch {
    notify('复制失败，请手动选中复制', 'warning')
  }
}

function pushLog(text) {
  const stamp = new Date().toLocaleTimeString('zh-CN', { hour12: false })
  logs.value.unshift(`[${stamp}] ${text}`)
  if (logs.value.length > 30) logs.value.pop()
}

onMounted(async () => {
  await load()
  // 10 秒一次（以前 5 秒）：每次都要查进程、扫盘、探端口，太密只会白烧 CPU。
  // 页面在后台/被切走时干脆不轮询——没人看的时候刷新没有意义。
  timer = setInterval(async () => {
    if (document.hidden) return
    await refreshStatus()
    if (napcat.value) {
      const before = napcat.value.running
      napcat.value = await api.napcat.status().catch(() => napcat.value)
      if (napcat.value.running !== before) {
        pushLog(napcat.value.running ? 'NapCat 进程已启动' : 'NapCat 进程已退出')
      }
    }
  }, 10000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <div class="page" style="max-width: 1080px">
    <div class="page-head">
      <h2>QQ 连接</h2>
      <n-space align="center">
        <n-tag :type="stage.type" round>
          {{ stage.text }}{{ connected && selfId ? ` · ${selfId}` : '' }}
        </n-tag>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <n-alert type="warning" :bordered="false" style="margin-bottom: 16px">
      <b>机器人无法替你登录 QQ。</b>{{ napcat?.loginNote }}
      登录由 NapCat 完成——你只需扫一次码。
    </n-alert>

    <!-- 二维码：NapCat 会把它存成文件，这里直接画出来，省得用户去翻目录 -->
    <n-card v-if="napcat?.qrcodeAvailable && !connected" size="small" style="margin-bottom: 16px">
      <n-space align="center" size="large">
        <img
          :src="qrSrc"
          alt="扫码登录二维码"
          style="width: 220px; height: 220px; image-rendering: pixelated; border: 1px solid #eee; border-radius: 6px"
        />
        <div style="flex: 1; min-width: 0">
          <h3 style="margin: 0 0 8px">用手机 QQ 扫这个码</h3>
          <p class="page-hint" style="margin-top: 0">
            扫完在手机上点「允许登录」。<b>二维码有时效</b>（大约两分钟），过期就点下面的
            「重新生成」再扫一次。
          </p>
          <n-alert type="info" :bordered="false" style="margin-bottom: 12px">
            如果你只是想挂自己的号，也可以点下面的<b>「快速登录」</b>，连扫码都省了。
          </n-alert>
          <n-space>
            <n-button size="small" type="primary" :loading="loading" @click="launch()">
              重新生成
            </n-button>
            <n-button size="small" @click="openWebui">在浏览器里扫</n-button>
          </n-space>
          <div v-if="napcat?.quickLogin?.length" style="margin-top: 12px">
            <div class="muted" style="font-size: 12.5px; margin-bottom: 6px">
              这台机器上登录过的号。<b>只有之前成功登录过、凭据还在，快速登录才能用</b>；
              没凭据它会失败（报「已登录,无法重复登录」，那是误导）。
            </div>
            <n-space size="small">
              <n-button
                v-for="account in napcat.quickLogin"
                :key="account.qq"
                size="tiny"
                @click="quickLogin(account)"
              >
                快速登录 {{ account.nick }}（{{ account.qq }}）
              </n-button>
            </n-space>
            <div class="muted" style="font-size: 11.5px; margin-top: 6px">
              失败了不要紧：会自动改回二维码，扫上面那张就行。
            </div>
          </div>
        </div>
      </n-space>
    </n-card>

    <n-space align="start" size="large">
      <!-- 左：状态与控制 -->
      <div style="flex: 1; min-width: 0">
        <n-card size="small" title="NapCat 状态" style="margin-bottom: 14px">
          <n-descriptions :column="1" size="small" label-placement="left">
            <n-descriptions-item label="进程">
              <n-tag size="small" :type="napcat?.running ? 'success' : 'default'" :bordered="false">
                {{ napcat?.running ? '运行中' : '未运行' }}
              </n-tag>
              <span
                v-if="napcat?.napcatPids?.length"
                class="muted"
                style="margin-left: 8px; font-size: 12.5px"
              >
                {{ napcat.napcatPids.length }} 个 NapCat 进程<span
                  v-if="napcat.napcatPids.length > 1"
                  style="color: #d03050"
                >（多开了，点「重启 NapCat」收拾一下）</span>
              </span>
              <span
                v-if="stage.key === 'stale'"
                class="muted"
                style="margin-left: 8px; font-size: 12.5px; color: #d03050"
              >
                进程活着但登录界面没起来，说明启动没成功
              </span>
            </n-descriptions-item>
            <n-descriptions-item label="登录界面">
              <n-tag size="small" :type="napcat?.webuiOpen ? 'success' : 'default'" :bordered="false">
                {{ napcat?.webuiOpen ? `可访问 · ${napcat.webuiPort}` : '未启动' }}
              </n-tag>
              <n-button
                v-if="napcat?.webuiOpen"
                size="tiny"
                text
                type="primary"
                style="margin-left: 6px"
                @click="openWebui"
              >
                带上 Token 打开
              </n-button>
            </n-descriptions-item>
            <n-descriptions-item label="注入目标 QQ">
              <span v-if="napcat?.qqPath" class="mono" style="font-size: 12px">{{ napcat.qqPath }}</span>
              <span v-else class="muted">没找到 QQ.exe</span>
            </n-descriptions-item>
            <n-descriptions-item label="安装目录">
              <span v-if="napcat?.configuredPath" class="mono">{{ napcat.configuredPath }}</span>
              <span v-else class="muted">未设置</span>
            </n-descriptions-item>
            <n-descriptions-item label="机器人连接">
              <n-tag size="small" :type="connected ? 'success' : 'default'" :bordered="false">
                {{ connected ? '已连上' : '等待 NapCat 接入' }}
              </n-tag>
            </n-descriptions-item>
          </n-descriptions>

          <n-divider />

          <n-space>
            <n-button size="small" type="primary" :loading="loading" @click="launch()">启动 NapCat</n-button>
            <n-popconfirm @positive-click="restartNapCat">
              <template #trigger>
                <n-button size="small" :loading="loading">重启 NapCat</n-button>
              </template>
              会先结束现在的 NapCat（连它拉起来的 QQ），再重新启动一个。<br />
              <b>你自己开的 QQ 不会被动。</b><br />
              启动失败、或者登录界面提示要 token 的时候，用这个最省事。
            </n-popconfirm>
            <n-button size="small" :disabled="!napcat?.webuiOpen" @click="openWebui">打开登录界面</n-button>
            <n-button size="small" @click="detect">自动检测</n-button>
            <n-button size="small" quaternary type="error" @click="stop">结束进程</n-button>
          </n-space>

          <!-- WebUI 是带鉴权的：token 必须给出来，不然用户只能看着「请输入 token」发呆 -->
          <template v-if="napcat?.webuiOpen">
            <n-divider style="margin: 14px 0" />
            <div class="kv-line">
              <b>NapCat 登录界面</b>（端口 {{ napcat.webuiPort }}）
            </div>
            <n-space align="center" style="margin-top: 6px" wrap>
              <span class="mono" style="font-size: 12.5px">{{ napcat.webuiUrl }}</span>
              <n-button size="tiny" @click="openWebui">带上 Token 打开</n-button>
            </n-space>
            <n-space v-if="napcat.webuiToken" align="center" style="margin-top: 6px">
              <span class="muted" style="font-size: 12.5px">
                Token（手动进 WebUI 时要填）：
              </span>
              <span class="mono" style="font-size: 12.5px">{{ napcat.webuiToken }}</span>
              <n-button size="tiny" quaternary @click="copyToken">复制</n-button>
            </n-space>
            <div v-else class="muted" style="font-size: 12px; margin-top: 6px">
              没能从日志里读到 Token。点「重启 NapCat」后会重新生成一个并显示在这里。
            </div>
          </template>
        </n-card>

        <!-- 起不来的时候，最该看的就是它自己的输出 -->
        <n-card size="small" style="margin-bottom: 14px">
          <template #header>
            <n-space align="center">
              <span>NapCat 输出</span>
              <n-button size="tiny" text type="primary" @click="showConsole = !showConsole">
                {{ showConsole ? '收起' : '展开' }}
              </n-button>
            </n-space>
          </template>
          <template #header-extra>
            <n-button size="tiny" text @click="load">刷新</n-button>
          </template>
          <p v-if="!showConsole" class="page-hint" style="margin: 0">
            NapCat 起不来的时候，答案就在它的输出里（比如「找不到 QQ」「注入失败」）。
          </p>
          <template v-else>
            <pre
              class="mono"
              style="max-height: 320px; overflow: auto; background: #1b1f27; color: #d8dee9; padding: 12px; border-radius: 6px; font-size: 12px; line-height: 1.6; white-space: pre-wrap; margin: 0"
            >{{ napcat?.consoleTail || '（还没有输出。点「启动 NapCat」后再看。）' }}</pre>
            <p class="page-hint" style="margin-bottom: 0">
              完整日志：<span class="mono">{{ napcat?.consoleLogPath }}</span>
            </p>
          </template>
        </n-card>

        <!-- 找不到 QQ 时让用户手动指定 -->
        <n-card
          v-if="napcat?.shellReady && !napcat?.qqFound"
          size="small"
          title="指定 QQ.exe 的位置"
          style="margin-bottom: 14px"
        >
          <p class="page-hint" style="margin-top: 0">
            NapCat 靠注册表找 QQ，装在非默认位置或用了绿色版时找不到。把 QQ.exe 的完整路径填进来。
          </p>
          <n-space>
            <n-input
              v-model:value="qqPathInput"
              placeholder="例如 E:\qq\QQ.exe"
              style="width: 420px"
            />
          </n-space>
        </n-card>

        <!-- 没检测到就手动填 -->
        <n-card
          v-if="!napcat?.configuredPath && !napcat?.detected?.length"
          size="small"
          title="手动指定 NapCat 目录"
          style="margin-bottom: 14px"
        >
          <p class="page-hint" style="margin-top: 0">
            把 NapCat 解压后的文件夹路径粘进来，或者先点「自动检测」。
          </p>
          <n-space>
            <n-input
              v-model:value="manualPath"
              placeholder="例如 D:\NapCat"
              style="width: 420px"
              @keyup.enter="savePath"
            />
            <n-button size="small" @click="savePath">保存</n-button>
          </n-space>
        </n-card>

        <!-- 自动检测到多个时让用户选 -->
        <n-card
          v-if="napcat?.detected?.length"
          size="small"
          :title="`检测到 ${napcat.detected.length} 个可能的安装`"
          style="margin-bottom: 14px"
        >
          <n-space vertical size="small">
            <n-space v-for="item in napcat.detected" :key="item.path" align="center">
              <n-tag
                size="small"
                :type="item.path === napcat.configuredPath ? 'success' : 'default'"
                :bordered="false"
              >
                {{ item.path === napcat.configuredPath ? '当前使用' : '可用' }}
              </n-tag>
              <span class="mono" style="font-size: 12.5px">{{ item.path }}</span>
              <n-button size="tiny" text @click="run(() => api.napcat.setPath(item.path), { success: '已切换' }).then(load)">
                用它
              </n-button>
              <n-button size="tiny" text @click="openFolder(item.path)">打开</n-button>
            </n-space>
          </n-space>
        </n-card>

        <n-card size="small" title="反向 WS 地址（填到 NapCat 里）">
          <p class="page-hint" style="margin-top: 0">
            打开 NapCat 的 WebUI →「网络配置」→ 新增 <b>WebSocket 客户端</b> → URL 填下面这个。
          </p>
          <n-space align="center">
            <div
              class="mono code-surface"
              style="flex: 1; font-size: 13px"
            >
              {{ napcat?.onebot?.reverseUrl }}
            </div>
            <n-button size="small" @click="copyReverseUrl">复制</n-button>
          </n-space>
          <p v-if="napcat?.onebot?.tokenSet" class="page-hint" style="margin-bottom: 0">
            你设置了 Token，记得在 NapCat 那边也填一模一样的值。
          </p>
        </n-card>
      </div>

      <!-- 右：步骤与日志 -->
      <div style="width: 380px; flex: none">
        <n-card size="small" title="操作步骤" style="margin-bottom: 14px">
          <n-timeline>
            <n-timeline-item
              v-for="(item, index) in guide?.steps ?? []"
              :key="index"
              :type="index === 0 && !napcat?.configuredPath ? 'info' : 'default'"
            >
              <template #header>
                <b>{{ index + 1 }}. {{ item.title }}</b>
              </template>
              <div style="font-size: 13px; line-height: 1.75; white-space: pre-wrap">{{ item.body }}</div>
            </n-timeline-item>
          </n-timeline>
          <n-alert type="info" :bordered="false" style="margin-top: 10px">
            {{ guide?.downloadHint }}
          </n-alert>
        </n-card>

        <n-card size="small" title="操作记录">
          <n-empty v-if="!logs.length" description="还没有操作" style="padding: 20px 0" />
          <div v-for="(entry, index) in logs" :key="index" class="mono muted" style="font-size: 12px; line-height: 1.9">
            {{ entry }}
          </div>
        </n-card>
      </div>
    </n-space>
  </div>
</template>
