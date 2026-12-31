<script setup>
import { onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { formatTime } from '../store'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const conversations = ref([])
const active = ref('')
const messages = ref([])
const hasEarlier = ref(false)
const earlier = ref([])
const pending = ref([])
const context = ref(null)
let timer = null
let refreshing = false
let messageRequest = 0

async function loadConversations() {
  if (refreshing) return
  refreshing = true
  try {
    await run(async () => {
      const [receipts, chats] = await Promise.all([api.inbox(), api.conversations()])
      pending.value = receipts.items
      conversations.value = chats.items
      if (!conversations.value.some((item) => item.conversation_id === active.value)) {
        active.value = conversations.value[0]?.conversation_id || ''
        messages.value = []
        earlier.value = []
      }
      if (active.value) await loadMessages()
    })
  } finally { refreshing = false }
}

async function loadMessages() {
  if (!active.value) return
  const request = ++messageRequest
  const conversation = active.value
  await run(async () => {
    const result = await api.messages({ conversation_id: conversation, limit: 200 })
    const snapshot = await api.context({ conversation_id: conversation })
    if (request === messageRequest && active.value === conversation) {
      const first = result.items[0]?.id
      if (first && earlier.value.length) {
        earlier.value.push(...messages.value.filter((m) => m.id < first && m.id > earlier.value.at(-1).id))
      } else {
        hasEarlier.value = result.hasEarlier
      }
      messages.value = result.items
      context.value = snapshot
    }
  })
}

function pick(value) {
  active.value = value
  earlier.value = []
  messages.value = []
  loadMessages()
}

async function loadEarlier() {
  const conversation = active.value
  const first = earlier.value[0]?.id || messages.value[0]?.id
  if (!first) return
  const result = await run(() => api.messages({ conversation_id: conversation, before_id: first, limit: 200 }))
  if (result && conversation === active.value && first === (earlier.value[0]?.id || messages.value[0]?.id)) {
    earlier.value = [...result.items, ...earlier.value]
    hasEarlier.value = result.hasEarlier
  }
}

onMounted(loadConversations)
onMounted(() => { timer = setInterval(() => { if (!document.hidden) loadConversations() }, 5000) })
onUnmounted(() => { clearInterval(timer); ++messageRequest })
const receiptState = { pending: '已接收', processing: '处理中', failed: '回复未成功', interrupted: '处理中断' }
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>对话记录</h2>
      <n-button size="small" :loading="loading" @click="loadConversations">刷新</n-button>
    </div>

    <p class="page-hint" style="margin-top: 0; margin-bottom: 16px">
      原始消息仅在归档覆盖已验证且超过保留期后清理。未完成处理的接收记录保留在下方，不会自动重发旧回复。
    </p>

    <n-card v-if="pending.length" size="small" title="接收与处理记录（含失败）" style="margin-bottom:16px">
      <div v-for="item in pending" :key="item.receipt_id" style="margin-bottom:8px">
        <span class="muted">{{ formatTime(item.received_at) }} · {{ receiptState[item.state] || item.state }} · {{ item.conversation_id }}</span>
        <div class="muted">{{ item.message_id ? `输入已保存为对话记录 #${item.message_id}` : '原始输入已保留，尚未关联正式消息' }}</div>
        <div style="white-space:pre-wrap">{{ item.raw_text }}</div>
      </div>
    </n-card>
    <div class="conversation-layout">
      <n-card size="small" title="会话" class="conversation-list">
        <n-empty v-if="!conversations.length" description="还没有对话" />
        <n-space v-else vertical size="small">
          <n-button
            v-for="item in conversations"
            :key="item.conversation_id"
            size="small"
            :type="item.conversation_id === active ? 'primary' : 'default'"
            :ghost="item.conversation_id !== active"
            block
            @click="pick(item.conversation_id)"
          >
            {{ item.conversation_id.startsWith('pet:') ? '桌宠历史' : '本人私聊' }}（{{ item.n }}）
          </n-button>
        </n-space>
      </n-card>

      <n-card size="small" style="flex: 1; min-width: 0">
        <n-collapse v-if="context?.manifest" style="margin-bottom:16px">
          <n-collapse-item title="最近一轮实际读取的上下文" name="context">
            <n-text depth="3">
              {{ formatTime(context.manifest.at) }} · {{ context.manifest.world_id }} · 最近 {{ context.manifest.history_count }}/{{ context.manifest.requested }} 条。
              {{ context.available ? '' : '重启后保留索引，正文可在下方对话记录核对。' }}
            </n-text>
            <div v-for="(count, name) in context.manifest.sections" :key="name">{{ name }}：{{ count }} 字</div>
            <div v-if="context.manifest.actorUsage" class="recall-steps">
              <b>实际模型用量 · 输入 / 输出 Token</b>
              <div v-for="(call, index) of context.manifest.director?.usage" :key="index">
                {{ call.review ? '导演复核' : '导演' }} · {{ call.input }} / {{ call.output }} · {{ call.ms }} ms
              </div>
              <div>回复生成 · {{ context.manifest.actorUsage.input }} / {{ context.manifest.actorUsage.output }}</div>
              <div>工具耗时 {{ context.manifest.diagnostics?.tool_ms ?? 0 }} ms · 全程 {{ context.manifest.diagnostics?.total_end_to_end_ms ?? '—' }} ms</div>
              <small>仅计本轮前台请求，异步复盘另计。分段长度以字符表示。</small>
              <details v-if="context.manifest.director?.inputChars">
                <summary>导演输入构成</summary>
                <div v-for="(count, name) of context.manifest.director.inputChars" :key="name">{{ name }} · {{ count }} 字符</div>
              </details>
            </div>
            <div v-if="context.manifest.recall?.mode" class="recall-steps">
              <b>记忆检索</b>
              <div v-if="context.manifest.recall.range?.length">
                日期范围 {{ [...new Set(context.manifest.recall.range)].join(' 至 ') }}
              </div>
              <div>候选记忆 {{ context.manifest.recall.candidate_ids?.length || 0 }} 条</div>
              <div>
                自然带入
                <template v-for="item in context.manifest.recall.refs" :key="item.kind + item.id">
                  <a v-if="item.kind === 'episode'" :href="'#packets?id=' + item.id"> #{{ item.id }} </a>
                  <span v-else> 事实 #{{ item.id }} </span>
                </template>
                <span v-if="!context.manifest.recall.refs?.length">无</span>
              </div>
              <div v-for="(search, i) in context.manifest.recall.searches" :key="i">
                第 {{ i + 1 }} 次想找细节 · 候选 {{ search.candidate_ids.length }} 条 · 提供 {{ search.refs.length }} 条
                <template v-for="item in search.refs" :key="item.kind + item.id">
                  <a v-if="item.kind === 'episode'" :href="'#packets?id=' + item.id"> #{{ item.id }} </a>
                </template>
              </div>
              <div v-for="(item, i) in context.manifest.recall.reads" :key="i">
                #{{ item.id }} · {{ item.original ? '原始记录 ' + item.original_rows + ' 条' : '记忆细节' }}
              </div>
            </div>
            <div style="max-height:360px;overflow:auto">
              <div v-for="(item, index) in context.messages" :key="index" style="white-space:pre-wrap;margin-top:8px">
                <b>{{ item.role === 'user' ? '他' : '若叶睦' }}</b>：{{ item.content }}
              </div>
            </div>
          </n-collapse-item>
        </n-collapse>
        <n-spin :show="loading">
          <n-empty v-if="!messages.length" description="这个会话没有消息" style="padding: 60px 0" />
          <div v-if="hasEarlier" class="earlier-bar">
            <n-button size="small" secondary :loading="loading" @click="loadEarlier">查看更早记录</n-button>
          </div>
          <div class="chat-stream">
            <div
              v-for="item in [...earlier, ...messages]"
              :key="item.id"
              class="chat-row"
              :class="item.role === 'user' ? 'is-user' : 'is-bot'"
            >
              <div class="chat-meta">
                <b>{{ item.role === 'user' ? '他' : '若叶睦' }}</b>
                <span>{{ formatTime(item.iso) }}</span>
                <span v-if="item.scene">{{ item.scene === 'together' ? '同处' : '隔屏' }}</span>
              </div>
              <div class="chat-bubble">
                <details v-if="item.action" :open="item.scene === 'together'">
                  <summary>动作</summary>
                  <div>{{ item.action }}</div>
                </details>
                <div v-if="item.speech ?? item.content">{{ item.speech ?? item.content }}</div>
              </div>
            </div>
          </div>
        </n-spin>
      </n-card>
    </div>
  </div>
</template>

<style scoped>
.conversation-layout {
  display: flex;
  align-items: flex-start;
  gap: 16px;
}
.conversation-list {
  width: 240px;
  flex: none;
}
.earlier-bar {
  display: flex;
  justify-content: center;
  margin-bottom: 14px;
}
.chat-stream {
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.chat-row {
  flex: none;
  display: flex;
  flex-direction: column;
  max-width: min(760px, 88%);
}
.chat-row.is-bot {
  align-self: flex-start;
  align-items: flex-start;
}
.chat-row.is-user {
  align-self: flex-end;
  align-items: flex-end;
}
.chat-meta {
  flex-wrap: wrap;
  display: flex;
  align-items: baseline;
  gap: 8px;
  font-size: 12px;
  color: var(--muted);
  margin: 0 4px 5px;
  font-variant-numeric: tabular-nums;
}
.chat-meta b {
  font-weight: 600;
  color: var(--ink-soft);
}
.chat-bubble {
  font-size: 13.5px;
  line-height: 1.78;
  white-space: pre-wrap;
  overflow-wrap: break-word;
  word-break: break-word;
  min-width: 72px;
  width: fit-content;
  max-width: 100%;
  padding: 10px 14px;
  border-radius: 16px;
  border: 1px solid var(--line);
  color: var(--ink);
}
.chat-row.is-bot .chat-bubble {
  background: var(--bubble-mutsumi);
  border-color: var(--accent-line);
  border-top-left-radius: 5px;
}
.chat-row.is-user .chat-bubble {
  background: var(--bubble-user);
  border-top-right-radius: 5px;
}
@media (max-width: 900px) {
  .conversation-layout {
    flex-direction: column;
  }
  .conversation-layout { align-items: stretch; }
  .conversation-list {
    width: 100%;
  }
  .chat-row {
    max-width: 95%;
  }
}
</style>
