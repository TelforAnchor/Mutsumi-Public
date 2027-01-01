<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { api } from '../api'
import { refreshStatus, store } from '../store'
import { httpsReadingUrl } from '../readingLinks'
import { useAsync } from '../useAsync'
import ScreenshotNote from '../components/ScreenshotNote.vue'
import MediaNote from '../components/MediaNote.vue'
const props = defineProps({mode: {type: String, required: true}})
const media = computed(() => props.mode === 'media')
const tab = ref(media.value ? 'media' : 'readings')
const controls = computed(() => media.value ? [['media','分享笔记'],['trial','链接测试'],['validation','部署回执']] : [['readings','文档与网页'],['screenshots','截图精读'],['practice','日程实践']])
const query = ref(''), filter = ref(''), offset = ref(0), rows = ref([]), more = ref(false), selected = ref(null)
const history = ref(null), url = ref(''), focus = ref(''), trial = ref(null), trialBusy = ref(false), error = ref('')
const { run } = useAsync()
const pc = computed(() => store.status?.resources?.biliPC)
const pcBusy = ref(false)
async function setPC(enabled) {
  pcBusy.value = true
  try {
    await run(async () => {
      await api.config.save({ bili_pc_fallback: enabled })
      await refreshStatus()
    }, { success: enabled ? '已允许配对电脑协助取源' : '已关闭电脑取源' })
  } finally {
    pcBusy.value = false
  }
}
const busy = ref(false)
const pageSize = 15
let version = 0

const readingParts = computed(() => {
  const record = selected.value?.record
  return record?.pages?.length ? record.pages : (record?.items || [])
})

const readingUrls = computed(() => {
  const row = selected.value
  if (!row) return []
  const sources = readingParts.value.flatMap((part) => [part.url, ...(Array.isArray(part.urls) ? part.urls : [])])
  return [...new Set([row.url, ...sources].map(httpsReadingUrl).filter(Boolean))]
})

const readingExcerpts = computed(() => {
  const row = selected.value
  if (!row) return []
  const extracts = [...new Set(readingParts.value.map((part) => (part.extract || part.text)?.trim()).filter(Boolean))]
  const original = row.originalText?.trim()
  if (!original || extracts.some((text) => text.startsWith(original))) return extracts
  return [original, ...extracts.filter((text) => !original.startsWith(text))]
})

async function load(readingId = null) {
  const request = ++version
  const kind = tab.value
  error.value = ''
  if (kind === 'trial') { busy.value = false; return }
  busy.value = true
  try {
    if (kind === 'validation') {
      const response = await api.journal.validation()
      if (request === version) history.value = response
    } else {
      const q = filter.value
      let pageOffset = offset.value
      let response = await api.journal.records({ kind, q, offset: pageOffset })
      if (request !== version) return
      const firstPage = response
      while (readingId && response.more && !response.items.some(row => row.id === readingId)) {
        pageOffset += pageSize
        response = await api.journal.records({ kind, q, offset: pageOffset })
        if (request !== version) return
      }
      const linked = readingId && response.items.find(row => row.id === readingId)
      if (linked) offset.value = pageOffset
      else response = firstPage
      rows.value = response.items
      selected.value = linked || response.items.find(row => row.id === selected.value?.id) || response.items[0]
      more.value = response.more
    }
  } catch (e) { if (request === version) error.value = e.message }
  finally { if (request === version) busy.value = false }
}
function selectTab(key) {
  tab.value = key
  offset.value = 0
  selected.value = null
  rows.value = []
  more.value = false
  filter.value = query.value = ''
  load()
}
function search() { offset.value = 0; filter.value = query.value.trim(); load() }
function page(delta) { offset.value += delta * pageSize; load() }
async function test() {
  trialBusy.value = true
  trial.value = null
  try { trial.value = await run(() => api.journal.trial(url.value, focus.value)) }
  finally { trialBusy.value = false }
}
function title(row) {
  const readingTitle = tab.value === 'readings' && row.record.source !== 'shared_document' ? row.title : ''
  return row.record.title || readingTitle || row.query || row.record.question || row.note
}
function pages(record) { return record.pages || (record.items || []).map(i => ({ urls: [i.url], extract: i.text })) }
function safeLink(url) { return /^https?:\/\//i.test(url || '') ? url : undefined }
function stamp(row) { return typeof row.at === 'number' ? new Date(row.at * 1000).toLocaleString('zh-CN', {hour12:false}) : row.at?.replace('T',' ') }

function openLinkedReading() {
  if (media.value) return false
  const [route, search] = window.location.hash.slice(1).split('?')
  if (route !== 'journal' || !search) return false
  const params = new URLSearchParams(search)
  const readingId = Number(params.get('reading'))
  if (!Number.isSafeInteger(readingId) || readingId < 1) return false
  tab.value = 'readings'
  offset.value = 0
  query.value = filter.value = [...(params.get('q') || '')].slice(0, 120).join('').trim()
  load(readingId)
  return true
}

onMounted(() => {
  window.addEventListener('hashchange', openLinkedReading)
  if (!openLinkedReading()) load()
})
onUnmounted(() => {
  version += 1
  window.removeEventListener('hashchange', openLinkedReading)
})
</script>
<template>
  <div class="page journal">
    <div class="page-head"><h2>{{ media ? '音乐与视频' : '阅读与实践' }}</h2><n-button size="small" :loading="busy" @click="load()" v-if="tab !== 'trial'">刷新</n-button></div>
    <div class="journal-links">
<a v-if="media" href="#config?field=omni_shares_enabled">分享开关与模型 ↗</a>
    <n-card v-if="media" size="small">
      <n-space align="center">
        <strong>伴侣 · 本地文件</strong>
        <a href="#config?field=omni_acoustic_cues">音轨测量 ↗</a>
        <a href="#config?field=companion_media_upload_mb">调整单个附件上限 ↗</a>
        <n-tag v-if="store.status?.resources?.storage?.limitMiB != null">{{ store.status.resources.storage.limitMiB || '已关闭' }}{{ store.status.resources.storage.limitMiB ? ' MiB' : '' }}</n-tag>
      </n-space>
      <p class="page-hint">在电脑或手机聊天区选择「音乐与视频」，可附上想听看的时间点。纯音频最长 4 小时，原件保留 15 天，之后只保留已形成的印象。普通语音留言走单独的转写入口。</p>
    </n-card>
    <n-card v-if="media && pc && store.status?.resources?.capture" size="small">
      <n-space align="center">
        <strong>B 站视频 · 电脑协助读取</strong>
        <n-switch :value="pc.enabled" :loading="pcBusy" @update:value="setPC" />
        <n-tag :type="pc.online ? 'success' : 'default'">{{ pc.online ? '电脑在线' : '电脑离线' }}</n-tag>
        <n-text v-if="pc.enabled && pc.online" depth="3">{{ pc.last }}</n-text>
      </n-space>
      <p class="page-hint">云端读不到公开视频时，由配对电脑读取并上传到云端分析。无需登录浏览器，会占用电脑上行带宽。</p>
    </n-card>
      <a v-if="media" href="#config?field=video_max_seconds">片段长度 ↗</a><a v-if="media" href="#config?field=companion_voice_enabled">普通语音转写 ↗</a>
      <template v-else><a href="#config?field=document_study_enabled">文档精读开关 ↗</a><a href="#config?field=screenshot_study_enabled">截图精读开关 ↗</a><a href="#config?field=schedule_reading_enabled">自主阅读开关 ↗</a><a href="#config?field=web_research_model">联网模型 ↗</a></template>
    </div>
    <nav class="section-pills" aria-label="记录类型"><button v-for="[key,label] in controls" :key="key" :aria-pressed="tab===key" @click="selectTab(key)">{{ label }}</button></nav>
    <n-alert v-if="error" type="error">{{ error }}</n-alert>
    <template v-else-if="tab==='trial'">
      <n-card title="测试公开链接" size="small">
<p class="page-hint">调用当前 Omni 模型，按实际输入输出计费。测试结果只显示在这里。</p>
        <n-form label-placement="top">
<n-form-item label="音乐或视频链接"><n-input v-model:value="url" placeholder="QQ 音乐、网易云或哔哩哔哩的公开链接" /></n-form-item>
          <n-form-item label="关注片段（可选）"><n-input v-model:value="focus" placeholder="例如：看 02:00 到 02:10" /></n-form-item>
        </n-form><n-button type="primary" :loading="trialBusy" :disabled="!url.trim() || trialBusy" @click="test">调用模型测试</n-button>
      </n-card>
      <n-card v-if="trial" :title="trial.title" size="small"><media-note :note="trial" /></n-card>
    </template>
    <template v-else-if="tab==='validation'">
      <p class="page-hint">部署时保存的样例回执。金额按测试时的单价折算，实际扣款以账户账单为准。</p>
      <details class="archive-row" v-for="sample in history?.samples" :key="sample.title + sample.source">
<summary>{{ sample.title }} <small>{{ sample.source }} · ¥{{ sample.estimated_rmb }}</small></summary>
        <p>{{ sample.coverage }}</p><p v-for="call in sample.requests" :key="call.id"><code>{{ call.id }}</code><br>输入 {{ call.input }} · 输出 {{ call.output }} · 缓存 {{ call.cached_input }}</p>
      </details><n-empty v-if="!busy && !history?.samples?.length" description="此安装尚无部署回执" />
    </template>
    <template v-else>
      <form class="records-search" @submit.prevent="search"><n-input v-model:value="query" clearable :placeholder="media ? '按媒体标题查找' : tab === 'readings' ? '查主题、文档原文或笔记' : '按主题查找'" /><n-button attr-type="submit">查找</n-button></form>
      <div v-if="rows.length" class="journal-grid">
        <div class="record-list">
<button v-for="row in rows" :key="row.id" @click="selected = row" :aria-pressed="selected?.id===row.id">
          <small>{{ row.record.kind || (tab==='practice' ? (row.kind==='practice_finished' ? '实践完成' : '开始尝试') : tab==='screenshots' ? '截图精读' : '网页资料') }} {{ stamp(row) }}</small>{{ title(row) }}
</button>
</div>
        <article v-if="selected" class="record-detail">
<h3>{{ title(selected) }}</h3>
          <media-note v-if="media" :note="selected.record" />
          <screenshot-note v-else-if="tab==='screenshots'" :row="selected" />
          <template v-else-if="tab==='readings'">
            <small>{{ stamp(selected) }} · 阅读 #{{ selected.id }}</small>
            <template v-if="selected.record.source === 'shared_document'">
              <p v-if="pages(selected.record).every(p => p.understanding)" class="muted">{{ selected.record.understanding?.split('\n')[0] }}</p>
              <p v-else style="white-space:pre-wrap">{{ selected.record.understanding }}</p>
              <details v-for="(p,i) in pages(selected.record)" :key="selected.id + '-' + i" class="note-part"
                :open="filter.trim() ? [p.extract, p.understanding].some(v => v?.toLowerCase().includes(filter.trim().toLowerCase())) : i === 0">
                <summary>第 {{ i + 1 }} 段 · {{ p.extract?.length || 0 }} 字</summary>
                <p style="white-space:pre-wrap">{{ p.understanding }}</p>
                <strong>对应原文</strong>
                <p style="white-space:pre-wrap">{{ p.extract }}</p>
              </details>
            </template>
            <div v-else :key="selected.id" class="reading-detail">
              <section class="reading-part">
                <h4>原文地址</h4>
                <a v-for="link in readingUrls" :key="link" :href="link" target="_blank" rel="noopener noreferrer">{{ link }}</a>
                <p v-if="!readingUrls.length" class="muted">暂无可打开的 HTTPS 地址</p>
              </section>
              <section class="reading-part reading-note">
                <h4>若叶睦的读书笔记（她的总结、理解与感受）</h4>
                <p v-if="selected.mutsumiNote">{{ selected.mutsumiNote }}</p>
                <p v-else class="muted">旧记录未生成读书笔记，下方为原文内容</p>
                <p v-if="selected.mutsumiFeeling"><strong>她的感受</strong><br>{{ selected.mutsumiFeeling }}</p>
              </section>
              <details class="reading-part reading-original" open>
                <summary>原文内容</summary>
                <p v-for="excerpt in readingExcerpts" :key="excerpt" class="note-part">{{ excerpt }}</p>
                <p v-if="!readingExcerpts.length" class="muted">此记录暂无原文摘录</p>
              </details>
            </div>
            <code v-if="selected.record.response_id">{{ selected.record.response_id }}</code>
          </template>
          <template v-else>
<small>{{ stamp(selected) }} · 依据阅读 #{{ selected.record.reading_id }}</small><p>{{ selected.note }}</p><blockquote v-if="selected.record.quote">{{ selected.record.quote }}</blockquote>
            <a href="#life_templates">查看日程模板 ↗</a>
</template>
        </article>
      </div>
      <n-empty v-else-if="!busy" :description="filter ? '没有匹配的记录' : media ? '还没有已保存的分享笔记' : '目前没有此类记录'" />
      <div class="pager" v-if="rows.length || offset"><n-button size="small" :disabled="!offset || busy" @click="page(-1)">上一页</n-button><span>第 {{ offset / pageSize + 1 }} 页</span><n-button size="small" :disabled="!more || busy" @click="page(1)">下一页</n-button></div>
    </template>
  </div>
</template>

<style scoped>
.reading-detail {
  display: grid;
  gap: 14px;
  margin: 14px 0;
  overflow-wrap: anywhere;
}
.reading-part h4,
.reading-original summary {
  margin: 0 0 6px;
  font-size: 14px;
  font-weight: 650;
}
.reading-part p {
  margin: 0;
  white-space: pre-wrap;
}
.reading-note,
.reading-original {
  padding: 12px 14px;
  border-radius: 11px;
  border: 1px solid var(--line);
}
.reading-note {
  background: var(--tint);
  border-color: var(--accent-line);
}
.reading-note p + p {
  margin-top: 10px;
}
.reading-original {
  background: var(--surface-soft);
}
.reading-original summary {
  margin: 0;
  cursor: pointer;
}
.reading-original[open] summary {
  margin-bottom: 8px;
}
.reading-original .note-part + .note-part {
  margin-top: 12px;
}
</style>
