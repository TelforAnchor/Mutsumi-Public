<script setup>
/**
 * 表情包管理。
 *
 * 核心约定：**文件名就是它的意思**。`递黄瓜.png` 的标签就是「递黄瓜」，
 * 模型可以直接在回复里点名要它。所以要改语义 = 直接改名，所见即所得。
 */
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'
const { loading, run, notify } = useAsync()
const library = ref(null)
const editing = ref('')
const editValue = ref('')
const uploadTag = ref('')
const fileInput = ref(null)
const filter = ref('')
const saving = ref(false)
const editor = ref(null)
const preview = ref(null)
const trial = reactive({ tag: '', mode: 'intent', scene: 'remote', solo: false, proactive: false })
const scenes = [{ value: 'remote', label: '线上' }, { value: 'together', label: '主世界' }]
const scope = [{ value: 'both', label: '两种场景' }, ...scenes]
const options = [
  ['allow_solo', '可以只发一张图'], ['allow_intent', '按表达意图选图'],
  ['allow_together', '主世界动作图示'], ['allow_proactive', '主动消息配图'],
]
const statusName = { confirmed: '已送达', skipped: '未选择', failed: '未送达', cancelled: '已取消', unknown: '待核对' }
const items = computed(() => [...(library.value?.flat || []), ...Object.values(library.value?.byEmotion || {}).flat()])
const emotionDirs = computed(() => Object.entries(library.value?.byEmotion || {}))
const visible = computed(() => items.value.filter(item =>
  [item.tag, item.description, ...(item.intents || []), ...(item.related || []), ...(item.aliases || [])].join(' ').includes(filter.value.trim())))
const intentOptions = computed(() => Array.from(new Set(items.value.flatMap(x => x.intents || []))).map(value => ({ value, label: value })))
async function setOption(key, value) {
  if (saving.value || value == null) return
  saving.value = true
  try {
    if (key === 'enabled') await api.config.save({ sticker_enabled: value })
    else await api.stickers.options({ [key]: value })
    await load()
    notify('已保存')
  } catch (err) { notify(err.message, 'error') }
  finally { saving.value = false }
}
function edit(item) {
  editor.value = { ...item, aliases: item.aliases.join('，'), intents: [...item.intents] }
}
async function save(reset = false) {
  const item = editor.value
  const result = await run(() => api.stickers.edit({
    key: item.key, description: item.description, scene: item.scene, exact_only: item.exact_only, enabled: item.enabled,
    aliases: item.aliases.split(/[，,、]/).map(x => x.trim()).filter(Boolean), intents: item.intents, reset,
  }), { success: '已保存素材设置' })
  if (result) {
    editor.value = null
    await load()
  }
}

async function load() {
  await run(async () => {
    library.value = await api.stickers.list()
    preview.value = null
  })
}

function startRename(item) {
  editing.value = item.file || item.name
  editValue.value = item.tag.split('/').pop()
}

async function commitRename(item) {
  const tag = editValue.value.trim()
  if (!editing.value) return
  editing.value = ''
  if (!tag || tag === item.tag.split('/').pop()) return
  const result = await run(() => api.stickers.rename(item.file || item.name, tag), { success: '已改名' })
  if (result) await load()
}

async function remove(item) {
  const ok = await run(() => api.stickers.remove(item.file || item.name), { success: '已删除' })
  if (ok !== undefined) await load()
}

function pickFile() {
  fileInput.value?.click()
}

async function onFileChosen(event) {
  const files = Array.from(event.target.files ?? [])
  event.target.value = ''
  if (!files.length) return

  let done = 0
  for (const file of files) {
    // 上传时不填 tag 就用原文件名当标签——这正是「文件名即语义」的自然用法
    const tag = files.length === 1 ? uploadTag.value.trim() : ''
    const form = new FormData()
    form.append('file', file)
    form.append('tag', tag)
    try {
      await api.stickers.upload(form)
      done += 1
    } catch (error) {
      notify(`${file.name}: ${error.message}`, 'error')
    }
  }
  uploadTag.value = ''
  if (done) notify(`上传了 ${done} 张`)
  await load()
}

async function testTag(tag, mode = 'exact') {
  if (!tag?.trim()) return
  trial.tag = tag
  trial.mode = mode
  preview.value = await run(() => api.stickers.test(tag, { ...trial, mode, tag }))
}

async function openFolder() {
  await run(() => api.stickers.openFolder())
}

async function reload() {
  await run(() => api.stickers.reload(), { success: '已重新扫描' })
  await load()
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>睦的表情包</h2>
      <a href="/companion#my-stickers" target="_blank" rel="noopener">打开我的表情库（独立添加与发送）</a>
      <n-space align="center">
        <n-tag size="small" round>共 {{ library?.total ?? 0 }} 张</n-tag>
        <n-tag size="small" :type="library?.enabled ? 'success' : 'default'" round>
          {{ library?.enabled ? '已启用' : '已关闭' }}
        </n-tag>
        <n-button size="small" @click="openFolder">打开文件夹</n-button>
        <n-button size="small" :loading="loading" @click="reload">重新扫描</n-button>
      </n-space>
    </div>

    <div v-if="library?.options" class="sticker-tools">
      <n-card size="small" title="表达方式">
        <template #header-extra>
          <n-switch :value="library.enabled" :disabled="saving" @update:value="setOption('enabled', $event)" />
        </template>
        <p class="muted">由睦决定发不发图。点名可以重复，没选图就不附图。</p>
        <div v-for="[key, label] in options" :key="key" class="option-row">
          {{ label }}
          <n-switch size="small" :disabled="saving || !library.enabled" :value="library.options[key]" @update:value="setOption(key, $event)" />
        </div>
        <div class="option-row">
          按意图选图时避开最近几张
          <n-input-number style="width:110px" size="small" :value="library.options.avoid_recent" :min="0" :max="20"
            :disabled="saving || !library.options.allow_intent" @update:value="setOption('avoid_recent', $event)" />
        </div>
      </n-card>
      <n-card size="small" title="选图预览">
        <template #header-extra><n-tag :bordered="false" size="small">不会发送或计入历史</n-tag></template>
        <n-space vertical>
          <n-space>
            <n-radio-group v-model:value="trial.mode" size="small">
              <n-radio-button value="intent">按意图</n-radio-button>
              <n-radio-button value="exact">点名</n-radio-button>
            </n-radio-group>
            <n-select v-model:value="trial.scene" size="small" style="width:106px" :options="scenes" />
          </n-space>
          <n-space>
            <n-checkbox v-model:checked="trial.solo">单独发图</n-checkbox>
            <n-checkbox v-model:checked="trial.proactive">主动消息</n-checkbox>
          </n-space>
          <div class="option-row">
            <n-select v-model:value="trial.tag" filterable tag :options="trial.mode === 'intent' ? intentOptions : items.map(x => ({ label: x.tag, value: x.tag }))"
              placeholder="输入意图或标签" />
            <n-button :disabled="!trial.tag" @click="testTag(trial.tag, trial.mode)">预览</n-button>
          </div>
          <div v-if="preview" class="preview">
            <img v-if="preview.ok" :src="preview.url" :alt="preview.name" />
            <div>{{ preview.name || '不会附图' }}<br /><small class="muted">{{ preview.note }}</small></div>
          </div>
          <n-space v-else size="small">
            <n-button v-for="(label, key) in library.labels" :key="key" size="tiny" secondary
              @click="trial.mode = 'intent'; trial.tag = label; testTag(label, 'intent')">
              {{ label }} · {{ new Set(items.filter(x => x.enabled && !x.exact_only && x.intents?.includes(label)).map(x => x.key)).size }}
            </n-button>
          </n-space>
        </n-space>
      </n-card>
    </div>
    <n-card v-if="library?.counts" size="small" class="history">
      <details>
        <summary>近期选图 · 已送达 {{ library.counts.confirmed || 0 }} 张 · 点名 {{ library.counts.exact_confirmed || 0 }} · 按意图 {{ library.counts.intent_confirmed || 0 }} · 未送达 {{ library.counts.failed || 0 }} · 待核对 {{ library.counts.unknown || 0 }}</summary>
        <p v-if="!library.history.length" class="muted">暂时没有实际选图记录。</p>
        <div v-for="(row, i) in library.history" :key="i" class="record">
          <small>{{ new Date(row.at * 1000).toLocaleString() }}</small>
          <span>{{ row.scene === 'together' ? '同处' : '线上' }} · {{ row.mode === 'exact' ? '点名' : '意图' }} · {{ row.query }}</span>
          <span>{{ row.tag || '—' }} · {{ statusName[row.status] || row.status }}</span>
          <small class="muted">{{ row.reason }} {{ row.event }}</small>
        </div>
      </details>
    </n-card>

    <!-- 上传 -->
    <n-card size="small" style="margin-bottom: 16px">
      <n-space align="center" wrap>
        <input
          ref="fileInput"
          type="file"
          accept="image/png,image/jpeg,image/gif,image/webp,image/bmp"
          multiple
          style="display: none"
          @change="onFileChosen"
        />
        <n-button size="small" type="primary" :loading="loading" @click="pickFile">
          上传表情包
        </n-button>
        <span class="muted" style="font-size: 13px">标签（单张上传时可留空，用原文件名）</span>
        <n-input v-model:value="uploadTag" placeholder="例如：递黄瓜" style="width: 220px" size="small" />
        <n-divider vertical />
        <n-input
          v-model:value="filter"
          placeholder="搜索名称、意图、别名"
          clearable
          size="small"
          style="width: 200px"
        />
      </n-space>
    </n-card>

    <!-- 网格 -->
    <n-spin :show="loading">
      <n-empty
        v-if="!visible.length"
        description="还没有表情包。点上面的「上传表情包」，或者直接把图片丢进 data/stickers/。"
        style="padding: 60px 0"
      />
      <div
        v-else
        style="display: grid; grid-template-columns: repeat(auto-fill, minmax(180px, 1fr)); gap: 16px"
      >
        <n-card v-for="item in visible" :key="item.file || item.name" size="small" :bordered="true">
          <div
            style="height: 132px; display: flex; align-items: center; justify-content: center; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; margin-bottom: 10px"
          >
            <img
              :src="item.url"
              :alt="item.tag"
              style="max-width: 100%; max-height: 130px; object-fit: contain"
            />
          </div>

          <div v-if="editing === (item.file || item.name)">
            <n-input
              v-model:value="editValue"
              size="small"
              autofocus
              @keyup.enter="commitRename(item)"
              @blur="commitRename(item)"
            />
          </div>
          <div v-else>
            <n-button
              size="small"
              text
              style="font-weight: 600; font-size: 14px; padding: 0"
              @click="startRename(item)"
            >
              {{ item.tag }}
            </n-button>
          </div>

          <div class="muted" style="font-size: 11.5px; margin-top: 4px">
            {{ item.name }} · {{ Math.round(item.sizeBytes / 1024) }} KB
          </div>

          <div v-if="item.key" class="hints">
            <div>{{ item.description }}</div>
            <small>{{ item.enabled ? item.exact_only ? '仅点名' : item.intents.join(' · ') || '无意图' : '已停用' }}</small>
            <small v-if="item.enabled && !item.exact_only && item.related?.length">没有直接匹配时可用于 {{ item.related.join(' · ') }}</small>
            <small v-if="item.duplicate"> · 同图共用设置</small>
          </div>
          <n-space size="small" style="margin-top: 8px">
            <n-button v-if="item.key" size="tiny" secondary type="primary" @click="edit(item)">设置</n-button>
            <n-button size="tiny" quaternary @click="startRename(item)">改名</n-button>
            <n-button size="tiny" quaternary @click="testTag(item.tag)">预览</n-button>
            <n-popconfirm @positive-click="remove(item)">
              <template #trigger>
                <n-button size="tiny" quaternary type="error">删除</n-button>
              </template>
              删掉这张？
            </n-popconfirm>
          </n-space>
        </n-card>
      </div>
    </n-spin>

    <!-- 兼容旧结构 -->
    <n-card v-if="emotionDirs.length" size="small" title="情绪目录（兼容旧结构）" style="margin-top: 18px">
      <p class="page-hint" style="margin-top: 0">
        这些是放在<b>子目录</b>里的表情包，目录名（如 <span class="mono">shy</span>）会被当作情绪标签，
        可在上方卡片修改意图或限制使用范围。
      </p>
      <n-space vertical size="small">
        <n-space v-for="[name, files] in emotionDirs" :key="name" align="center">
          <n-tag size="small" type="info" :bordered="false">{{ name }}</n-tag>
          <span class="muted">{{ files.length }} 张</span>
        </n-space>
      </n-space>
    </n-card>

    <n-card size="small" title="目录标签" style="margin-top: 18px">
      <n-empty v-if="!library?.tags?.length" description="还没有标签" />
      <n-space v-else size="small">
        <n-tag v-for="tag in library.tags" :key="tag" size="small" :bordered="false">{{ tag }}</n-tag>
      </n-space>
    </n-card>
    <n-modal :show="!!editor" preset="card" style="width:min(480px,94vw)" title="素材设置" @update:show="v => { if (!v) editor = null }">
      <n-space v-if="editor" vertical :size="14">
        <div class="preview"><img :src="editor.url" :alt="editor.tag" /><b>{{ editor.tag }}</b></div>
        <div>画面描述 · 用于记忆<n-input v-model:value="editor.description" :maxlength="100" /></div>
        <div>点名别名 · 逗号分隔<n-input v-model:value="editor.aliases" /></div>
        <div>
表达意图 · 输入后回车新增
          <n-select v-model:value="editor.intents" multiple filterable tag :options="intentOptions" />
        </div>
        <n-select v-model:value="editor.scene" :options="scope" />
        <n-space>
          <n-checkbox v-model:checked="editor.enabled">启用</n-checkbox>
          <n-checkbox v-model:checked="editor.exact_only">仅允许明确点名</n-checkbox>
        </n-space>
        <div class="option-row">
          <n-button @click="save(true)">恢复默认</n-button>
          <n-button type="primary" :loading="loading" @click="save()">保存设置</n-button>
        </div>
      </n-space>
    </n-modal>
  </div>
</template>

<style scoped>
.sticker-tools { display:grid; grid-template-columns: repeat(auto-fit,minmax(min(100%,360px),1fr)); gap:16px; margin-bottom:16px; }
.option-row,.preview,.record { display:flex; align-items:center; gap:10px; }
.option-row { justify-content:space-between; min-height:32px; }
.preview img { width:88px; height:88px; object-fit:contain; border-radius:12px; }
.history { margin:0 0 16px; }
.history details { max-height:280px; overflow:auto; overscroll-behavior:contain; }
.history summary { cursor:pointer; }
.record { flex-wrap:wrap; padding:10px 0; border-bottom:1px solid var(--line); }
.hints { color:var(--n-text-color-3,inherit); font-size:13px; margin:6px 0; overflow-wrap:anywhere; }
</style>
