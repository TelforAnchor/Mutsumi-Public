<script>
import { reactive as sharedState } from 'vue'

// Keep pending files across view switches in this console session.
const outgoing = sharedState([])
let submitting = false
</script>

<script setup>
import { computed, onMounted, onUnmounted, reactive, ref, watch } from 'vue'
import { api } from '../api'
import appIcon from '../assets/companion-app.png'
import { useAsync } from '../useAsync'
import { useUnsavedChanges } from '../useUnsavedChanges'

const pageSize = 30
const maxImageBytes = 8 * 1024 * 1024
const names = { user: '我', assistant: '若叶睦' }
const kinds = { life: '生活随记', reading: '读书感悟', user: '我的动态' }
const triggerKinds = [
  { label: '自动选择', value: 'auto' },
  { label: kinds.life, value: 'life' },
  { label: kinds.reading, value: 'reading' },
]
const switches = [
  { key: 'moments_caption_review', property: 'captionReview', label: '校对多句正文与评论问答（各多一次模型调用）' },
  { key: 'moments_enabled', property: 'enabled', label: '小睦参与空间动态' },
  { key: 'moments_auto_image', property: 'autoImage', label: '自动配图' },
]
const numbers = [
  { key: 'moments_daily_max', property: 'dailyMax', label: '每日上限（条）', min: 0, max: 8 },
  { key: 'moments_cooldown_hours', property: 'cooldownHours', label: '动态发布软冷却下限（小时，0=无下限）', min: 0, max: 48 },
  { key: 'moments_comment_delay_min_sec', property: 'commentDelayMinSec', label: '最短回复延迟（秒）', min: 0, max: 300 },
  { key: 'moments_comment_delay_max_sec', property: 'commentDelayMaxSec', label: '最长回复延迟（秒）', min: 0, max: 600 },
]
const fields = [...switches, ...numbers, { key: 'moments_caption_style', property: 'captionStyle' }]
const { run, notify } = useAsync()
const status = ref(null)
const form = reactive({})
const posts = ref([])
const hasOlder = ref(false)
const refreshing = ref(false)
const paging = ref(false)
const action = ref('')
const draft = ref('')
const location = ref('')
const photos = ref([])
const replies = reactive({})
const triggerKind = ref('auto')
const triggerTopic = ref('')
const zoom = ref('')
const assets = reactive({})
const assetErrors = reactive({})
const requests = new Map()
let revision = 0
let timer
let disposed = false

const changes = computed(() => Object.fromEntries(fields
  .filter(({ key, property }) => status.value && form[key] !== status.value[property])
  .map(({ key }) => [key, form[key]])))
const dirty = computed(() => Object.keys(changes.value).length > 0)
useUnsavedChanges(() => dirty.value)
const timeLabel = (at) => new Date(at * 1000).toLocaleString('zh-CN', { hour12: false, timeZone: status.value?.timezone })
const thumbPath = (key) => `/api/image-gen/picture/${key}?thumbnail=true`
const picturePath = (key) => `/api/image-gen/picture/${key}`
const avatarPath = (role) => `/api/clients/avatars/${role}`
const safeReadingUrl = (url) => /^https?:\/\//i.test(url) ? url : ''

function applyStatus(next, saved = []) {
  const keep = changes.value
  status.value = next
  for (const { key, property } of fields) {
    form[key] = !saved.includes(key) && Object.hasOwn(keep, key) ? keep[key] : next[property]
  }
}

async function fetchVisiblePosts() {
  const visibleCount = Math.max(pageSize, posts.value.length)
  const items = []
  let more
  do {
    const limit = Math.min(visibleCount - items.length, 100)
    const page = await api.momentsPosts({ limit, before_id: items.at(-1)?.id })
    items.push(...page.items)
    more = page.items.length === limit
  } while (more && items.length < visibleCount)
  return { items, more }
}

async function refresh(quiet = false) {
  if (refreshing.value || action.value || paging.value) return
  refreshing.value = true
  const version = revision
  try {
    const result = await run(() => Promise.all([api.momentsStatus(), fetchVisiblePosts()]), { quiet })
    if (!result || version !== revision || disposed) return
    applyStatus(result[0])
    posts.value = result[1].items
    hasOlder.value = result[1].more
  } finally {
    refreshing.value = false
  }
}

async function loadOlder() {
  const last = posts.value.at(-1)
  if (!last || refreshing.value || action.value || paging.value) return
  paging.value = true
  try {
    const next = await run(() => api.momentsPosts({ limit: pageSize, before_id: last.id }))
    if (!next || disposed) return
    posts.value.push(...next.items)
    hasOlder.value = next.items.length === pageSize
  } finally {
    paging.value = false
  }
}

async function mutate(key, operation) {
  if (action.value || paging.value) return
  action.value = key
  revision += 1
  try {
    await run(operation)
  } finally {
    action.value = ''
  }
}

function saveConfig() {
  if (numbers.some(({ key }) => !Number.isInteger(form[key]))) {
    notify('请填完整的整数设置', 'warning')
    return
  }
  if (form.moments_comment_delay_max_sec < form.moments_comment_delay_min_sec) {
    notify('最长回复延迟应大于或等于最短回复延迟', 'warning')
    return
  }
  return mutate('config', async () => {
    const result = await api.config.save(changes.value)
    applyStatus(await api.momentsStatus(), result.applied)
    const errors = Object.values(result.rejected)
    if (errors.length) notify(errors.join('；'), 'error')
    else notify('已保存动态设置')
  })
}

function trigger() {
  return mutate('trigger', async () => {
    const result = await api.triggerMoment({ kind: triggerKind.value, topic: triggerTopic.value.trim() })
    status.value = { ...status.value, plan: result.plan }
    if (result.ok) {
      replacePost(result.post)
      applyStatus(await api.momentsStatus())
      notify('小睦发了一条动态')
    } else {
      notify(result.reason, 'warning')
    }
  })
}

function addPhotos(event) {
  for (const file of event.target.files) {
    if (photos.value.length === 9) {
      notify('每条动态最多选 9 张图片', 'warning')
      break
    }
    if (!/^image\/(jpeg|png|webp|gif)$/.test(file.type) || file.size === 0 || file.size > maxImageBytes) {
      notify(`${file.name} 无法添加。请选择不超过 8 MiB 的 JPEG、PNG、WebP 或 GIF。`, 'warning')
      continue
    }
    photos.value.push({ file, url: URL.createObjectURL(file) })
  }
  event.target.value = ''
}

function removePhoto(index) {
  const [photo] = photos.value.splice(index, 1)
  URL.revokeObjectURL(photo.url)
}

function encodePhoto(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result).split(',')[1])
    reader.onerror = () => reject(new Error(`无法读取 ${file.name}`))
    reader.readAsDataURL(file)
  })
}

async function drainOutgoing() {
  if (submitting) return
  submitting = true
  try {
    while (outgoing.length && !outgoing[0].error) {
      const item = outgoing[0]
      try {
        const { request_id, text, location, reply_to_id } = item
        const result = item.post
          ? await api.addMomentComment(item.post, { request_id, text, reply_to_id })
          : await api.createMomentPost({ request_id, text, location, images_data: await Promise.all(item.files.map(encodePhoto)) })
        if (!result?.post?.id) throw new Error('没有收到发送确认')
        outgoing.shift()
        if (!disposed) {
          revision += 1
          replacePost(result.post)
        }
      } catch (error) {
        item.error = error.message || '未收到确认'
      }
    }
  } finally {
    submitting = false
  }
}

function resumeOutgoing(drop) {
  if (!outgoing[0]?.error) return
  if (drop) outgoing.shift()
  else outgoing[0].error = ''
  void drainOutgoing()
}

function publish() {
  if (!draft.value.trim() && !photos.value.length) return
  outgoing.push({ request_id: crypto.randomUUID(), text: draft.value.trim(), location: location.value.trim(),
    files: photos.value.map(photo => photo.file) })
  draft.value = location.value = ''
  photos.value.forEach(photo => URL.revokeObjectURL(photo.url))
  photos.value = []
  document.activeElement?.blur()
  void drainOutgoing()
}

function replacePost(post) {
  const index = posts.value.findIndex(item => item.id === post.id)
  if (index < 0) posts.value.unshift(post)
  else posts.value[index] = post
}

function openReply(postId, target = null) {
  replies[postId] = { text: replies[postId]?.text ?? '', target }
}

function sendComment(postId) {
  const reply = replies[postId]
  if (!reply?.text.trim()) return
  outgoing.push({ request_id: crypto.randomUUID(), post: postId, text: reply.text.trim(), reply_to_id: reply.target?.id ?? null })
  delete replies[postId]
  void drainOutgoing()
}

function like(postId) {
  return mutate('like', async () => replacePost((await api.toggleMomentLike(postId)).post))
}

function deletePost(postId) {
  return mutate('delete', async () => {
    await api.deleteMomentPost(postId)
    posts.value = posts.value.filter(post => post.id !== postId)
    delete replies[postId]
  })
}

function deleteComment(post, commentId) {
  return mutate('delete', async () => {
    await api.deleteMomentComment(commentId)
    replacePost({ ...post, comments: post.comments.filter(comment => comment.id !== commentId) })
    if (replies[post.id]?.target?.id === commentId) openReply(post.id)
  })
}

function threaded(comments) {
  const ids = new Set(comments.map(comment => comment.id))
  const children = new Map()
  for (const comment of comments) {
    const parent = ids.has(comment.reply_to_id) ? comment.reply_to_id : null
    if (!children.has(parent)) children.set(parent, [])
    children.get(parent).push(comment)
  }
  const result = []
  const stack = (children.get(null) ?? []).map(comment => ({ comment, depth: 0 })).reverse()
  while (stack.length) {
    const entry = stack.pop()
    result.push(entry)
    const replies = children.get(entry.comment.id) ?? []
    for (const child of [...replies].reverse()) {
      stack.push({ comment: child, depth: Math.min(entry.depth + 1, 3) })
    }
  }
  return result
}

const paths = computed(() => [
  avatarPath('assistant'), avatarPath('user'),
  ...posts.value.flatMap(post => post.images.map(thumbPath)),
  ...(zoom.value ? [picturePath(zoom.value)] : []),
])

watch(paths, (next) => {
  const wanted = new Set(next)
  for (const [path, controller] of requests) {
    if (!wanted.has(path)) {
      controller.abort()
      requests.delete(path)
    }
  }
  for (const path of Object.keys(assets)) {
    if (!wanted.has(path)) {
      URL.revokeObjectURL(assets[path])
      delete assets[path]
    }
  }
  for (const path of Object.keys(assetErrors)) {
    if (!wanted.has(path)) delete assetErrors[path]
  }
  for (const path of wanted) {
    if (assets[path] || requests.has(path) || assetErrors[path]) continue
    const controller = new AbortController()
    requests.set(path, controller)
    api.momentAsset(path, controller.signal).then(blob => {
      if (!controller.signal.aborted) assets[path] = URL.createObjectURL(blob)
    }).catch(() => {
      if (!controller.signal.aborted) assetErrors[path] = true
    }).finally(() => {
      if (requests.get(path) === controller) requests.delete(path)
    })
  }
}, { immediate: true })

onMounted(() => {
  refresh()
  timer = setInterval(() => refresh(true), 15000)
})
onUnmounted(() => {
  disposed = true
  clearInterval(timer)
  requests.forEach(controller => controller.abort())
  Object.values(assets).forEach(url => URL.revokeObjectURL(url))
  photos.value.forEach(photo => URL.revokeObjectURL(photo.url))
})
</script>

<template>
  <section class="page moments-view">
    <header class="page-head">
      <h2>空间动态</h2>
      <n-button size="small" :loading="refreshing" @click="refresh()">刷新</n-button>
    </header>

    <details v-if="status" class="moment-options">
      <summary>
        <span class="moment-state">{{ !status.enabled ? '动态已关闭' : status.sleeping ? '睡眠中，醒后再看' : '清醒' }}</span>
        <span>今日已发 {{ status.postedToday }} 条 · 待看 {{ status.pendingReactions || 0 }} 条</span>
        <span class="muted">{{ status.timezone === 'Asia/Shanghai' ? '北京时间' : status.timezone }}</span>
        <strong>{{ dirty ? '有改动未保存' : '设置与自主发布' }}</strong>
      </summary>
      <div class="settings-grid">
      <n-card size="small" title="动态设置">
        <p class="page-hint">睡眠期间暂停发动态、点赞和评论。醒来后她可以只看。正文面向普通朋友，评论只根据公开内容回应。</p>
        <div class="switch-row">
          <label v-for="field in switches" :key="field.key">
            {{ field.label }}
            <n-switch v-model:value="form[field.key]" :aria-label="field.label" :disabled="!!action" />
          </label>
        </div>
        <n-form-item label="动态正文措辞偏好">
          <n-input v-model:value="form.moments_caption_style" type="textarea" maxlength="240"
            placeholder="默认只分享一件想让朋友知道的事。可补充偏好，留空恢复默认。只影响新动态。" />
        </n-form-item>
        <n-form class="number-grid" label-placement="top" size="small">
          <n-form-item v-for="field in numbers.filter(f => !status.eventMode || !['dailyMax', 'cooldownHours'].includes(f.property))" :key="field.key" :label="field.label">
            <n-input-number v-model:value="form[field.key]" :min="field.min" :max="field.max"
              :precision="0" :disabled="!!action" :aria-label="field.label" />
          </n-form-item>
        </n-form>
        <div class="action-row">
          <span class="muted">小睦今日已发 {{ status.postedToday }} / {{ status.unlimited ? '不限' : status.dailyMax }} 条</span>
          <n-button size="small" type="primary" :loading="action === 'config'"
            :disabled="!dirty || !!action" @click="saveConfig">
保存设置
</n-button>
        </div>
      </n-card>
      <n-card size="small" title="自主发布">
        <p v-if="status.eventMode">有新素材时独立考虑是否发布。每批只判断一次，没有想分享的内容可以留在 <a href="#desk">私人相册</a>。</p>
        <p v-else-if="status.independent">空闲时会单独翻看近期经历，决定是否发布。可在「主动消息」调整选材机会并查看每次执行结果。</p>
        <p v-else>自主检定结合活动与素材决定是否发布。</p>
        <p class="muted">可用生活素材 {{ status.candidates ?? 0 }} 条 · {{ status.imageStatus }}</p>
        <n-space>
          <n-tag size="small">近 28 天 · 生活 {{ status.sourceStats28Days?.life ?? '—' }} 条</n-tag>
          <n-tag size="small">阅读 {{ status.sourceStats28Days?.reading ?? '—' }} 条</n-tag>
          <n-tag v-if="!status.eventMode" size="small">软冷却剩余 {{ status.softCooldownMinutes ?? '—' }} 分钟</n-tag>
        </n-space>
        <p v-if="status.locationProjection?.mode === 'model_opt_in'" class="muted">定位投影 · 小睦选择公开定位时，系统填入发布当下的实时地点。</p>
        <details v-if="status.eventMode && status.checks?.length">
          <summary>最近的分享判断</summary>
          <p v-for="row in status.checks" :key="row.at">
            {{ new Date(row.at).toLocaleString('zh-CN', { timeZone: status.timezone }) }} · {{ row.count }} 条素材 · {{ row.status }} {{ row.reason }}
          </p>
        </details>
        <div class="trigger-row">
          <n-select v-model:value="triggerKind" size="small" :options="triggerKinds" aria-label="发布类型" :disabled="!!action" />
          <n-input v-model:value="triggerTopic" size="small" placeholder="想法（选填）" maxlength="180" :disabled="!!action" />
          <n-button size="small" secondary type="primary" :loading="action === 'trigger'"
            :disabled="!!action || status.sleeping || !status.enabled || (!status.unlimited && !status.dailyMax)" @click="trigger">
{{ status.sleeping ? '睡眠中，暂不发布' : '让小睦现在发一条' }}
</n-button>
        </div>
      </n-card>
    </div>
    </details>

    <div class="feed">
      <n-card size="small" title="发一条动态">
        <div v-if="outgoing.length" role="status" class="composer-footer">
          <span>{{ outgoing[0].error || '发送中' }} · {{ outgoing[0].text.slice(0, 32) || '图片' }} · 待发 {{ outgoing.length }} 条</span>
          <template v-if="outgoing[0].error">
            <n-button size="tiny" @click="resumeOutgoing(false)">重试</n-button>
            <n-popconfirm @positive-click="resumeOutgoing(true)">
              <template #trigger><n-button size="tiny">移除</n-button></template>
              移除这条待发内容？
            </n-popconfirm>
          </template>
        </div>
        <form class="composer" @submit.prevent="publish">
          <n-input v-model:value="draft" type="textarea" placeholder="想分享什么？" maxlength="6000"
            :autosize="{ minRows: 3, maxRows: 9 }" />
          <div v-if="photos.length" class="photo-drafts">
            <div v-for="(photo, index) in photos" :key="photo.url">
              <img :src="photo.url" :alt="photo.file.name" />
              <button type="button" :aria-label="`移除 ${photo.file.name}`"
                @click="removePhoto(index)">
×
</button>
            </div>
          </div>
          <div class="composer-footer">
            <label class="file-picker">
              <input type="file" accept="image/jpeg,image/png,image/webp,image/gif" multiple
                :disabled="photos.length === 9" @change="addPhotos" />
              选图片（{{ photos.length }}/9）
            </label>
            <n-input v-model:value="location" size="small" placeholder="地点（选填）" maxlength="100" />
            <n-button size="small" type="primary" attr-type="submit"
              :disabled="!!action || (!draft.trim() && !photos.length)">
发布
</n-button>
          </div>
        </form>
      </n-card>

      <article v-for="post in posts" :key="post.id" class="moment">
        <img v-if="assets[avatarPath(post.author)] || post.author === 'assistant'" class="avatar"
          :src="assets[avatarPath(post.author)] || appIcon" alt="" />
        <span v-else class="avatar placeholder" aria-hidden="true">我</span>
        <div class="moment-body">
          <header class="moment-head">
            <div>
              <strong>{{ names[post.author] }}</strong>
              <p class="muted">
                <time :datetime="new Date(post.created_at * 1000).toISOString()">{{ timeLabel(post.created_at) }}</time>
                <template v-if="post.location"> · {{ post.location }}</template>
                <template v-if="post.author === 'assistant'"> · {{ kinds[post.source_kind] }}<template v-if="!post.location"> · 未显示定位</template></template>
              </p>
            </div>
            <n-popconfirm @positive-click="deletePost(post.id)">
              <template #trigger><n-button text size="small" :disabled="!!action">删除</n-button></template>
              删除这条动态及其评论？
            </n-popconfirm>
          </header>
          <p v-if="post.text" class="caption">{{ post.text }}</p>
          <a v-if="safeReadingUrl(post.reading_url)" class="reading-link" :href="safeReadingUrl(post.reading_url)"
            target="_blank" rel="noopener noreferrer">{{ post.reading_title || '阅读原文' }} ↗</a>
          <div v-if="post.images.length" class="photo-grid" :class="{ single: post.images.length === 1 }">
            <button v-for="(key, index) in post.images" :key="key" type="button" :aria-label="`查看第 ${index + 1} 张图片`"
              @click="zoom = key">
              <img v-if="assets[thumbPath(key)]" :src="assets[thumbPath(key)]" :alt="post.reading_title || `动态配图 ${index + 1}`" />
              <span v-else>{{ assetErrors[thumbPath(key)] ? '图片无法读取' : '正在读取图片…' }}</span>
            </button>
          </div>
          <div class="post-actions">
            <n-button size="tiny" :type="post.likes.includes('user') ? 'primary' : 'default'" secondary
              :aria-pressed="post.likes.includes('user')" :disabled="!!action" @click="like(post.id)">
              {{ post.likes.includes('user') ? '已点赞' : '点赞' }} · {{ post.likes.length }}
            </n-button>
            <n-button size="tiny" secondary @click="openReply(post.id)">评论 · {{ post.comments.length }}</n-button>
            <span v-if="post.likes.length" class="muted">{{ post.likes.map(actor => names[actor]).join('、') }} 点了赞</span>
          </div>
          <ol v-if="post.comments.length" class="thread">
            <li v-for="{ comment, depth } in threaded(post.comments)" :key="comment.id" :style="{ '--depth': depth }">
              <div class="comment-main">
                <strong>{{ names[comment.author] }}</strong>
                <span v-if="comment.reply_to_author" class="muted"> 回复 {{ names[comment.reply_to_author] }}</span>
                <p>{{ comment.text }}</p>
              </div>
              <div class="comment-actions">
                <n-button text size="tiny" @click="openReply(post.id, comment)">回复</n-button>
                <n-popconfirm @positive-click="deleteComment(post, comment.id)">
                  <template #trigger><n-button text size="tiny" :disabled="!!action">删除</n-button></template>
                  删除这条评论？
                </n-popconfirm>
              </div>
            </li>
          </ol>
          <form v-if="replies[post.id]" class="reply-form" @submit.prevent="sendComment(post.id)">
            <n-input v-model:value="replies[post.id].text" size="small" maxlength="1000"
              :placeholder="replies[post.id].target ? '回复 ' + names[replies[post.id].target.author] : '写评论'" />
            <n-button size="small" @click="delete replies[post.id]">取消</n-button>
            <n-button size="small" attr-type="submit" type="primary"
              :disabled="!!action || !replies[post.id].text.trim()">
发送
</n-button>
          </form>
        </div>
      </article>
      <n-empty v-if="status && !posts.length" description="还没有动态" />
      <n-button v-if="hasOlder" class="more" :loading="paging" :disabled="!!action || refreshing" @click="loadOlder">查看更早的动态</n-button>
    </div>

    <n-modal :show="!!zoom" preset="card" title="动态图片" class="moment-zoom" @update:show="zoom = ''">
      <img v-if="zoom && assets[picturePath(zoom)]" :src="assets[picturePath(zoom)]" alt="动态原图" />
      <p v-else>{{ zoom && assetErrors[picturePath(zoom)] ? '图片无法读取' : '正在读取原图…' }}</p>
    </n-modal>
  </section>
</template>

<style scoped>
.moments-view { max-width: 1120px; margin-inline: auto; }
.moment-options { border-radius: 16px; border: 1px solid var(--line); background: var(--surface); }
.moment-options > summary { display:flex; align-items:center; flex-wrap:wrap; gap:8px 16px; padding:14px 18px; font-size:14px; list-style:none; }
.moment-options > summary strong { margin-left:auto; color:var(--accent); }
.moment-options > summary strong::after { content:" ＋"; }
.moment-options[open] > summary strong::after { content:" −"; }
.moment-state { color:var(--accent); background:var(--surface-soft); border-radius:8px; padding:5px 10px; font-weight:600; }
.settings-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; }
.number-grid { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 0 12px; }
.switch-row, .action-row, .post-actions, .moment-head, .comment-actions {
  display: flex; align-items: center; gap: 10px; flex-wrap: wrap;
}
.switch-row { margin-bottom: 14px; justify-content: space-between; }
.switch-row label { display: flex; align-items: center; justify-content:space-between; min-height:44px; gap: 10px; }
.switch-row { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,205px),1fr)); gap:4px 20px; }
.action-row, .moment-head { justify-content: space-between; }
.moment-head p { color: var(--muted); margin: 0; }
.trigger-row, .composer-footer, .reply-form { display: flex; gap: 8px; align-items: center; }
.trigger-row { margin-top: 12px; }
.trigger-row .n-select { flex: 0 0 116px; }
.trigger-row .n-input, .reply-form .n-input { min-width: 0; flex: 1; }
.feed { display: grid; gap: 14px; margin: 20px auto 0; max-width: 780px; }
.composer { display: grid; gap: 12px; }
.composer-footer .n-input { flex: 1; max-width: 260px; }
.composer-footer .n-button { margin-left: auto; }
.file-picker { position: relative; cursor: pointer; padding: 4px 6px; white-space: nowrap; }
.file-picker input { position: absolute; inset: 0; width: 100%; opacity: 0; cursor: pointer; }
.file-picker:focus-within { outline: 2px solid var(--accent); border-radius: 6px; }
.file-picker:has(input:disabled) { opacity: .55; cursor: default; }
.photo-drafts { display: flex; flex-wrap: wrap; gap: 8px; }
.photo-drafts div { position: relative; width: 66px; height: 66px; }
.photo-drafts img { width: 100%; height: 100%; object-fit: cover; border-radius: 7px; }
.photo-drafts button {
  position: absolute; top: 2px; right: 2px; width: 22px; height: 22px; padding: 0;
  color: white; background: color-mix(in srgb, var(--pine) 88%, transparent); border: 0; border-radius: 50%; cursor: pointer;
}
.moment {
  display: grid; grid-template-columns: 40px minmax(0, 1fr); gap: 14px; padding: 20px;
  box-shadow: var(--card-shadow); background: var(--surface); border: 1px solid var(--line); border-radius: 16px;
}
.avatar { width: 40px; height: 40px; border-radius: 50%; object-fit: cover; }
.avatar.placeholder { display: grid; place-items: center; background: var(--tint); color: var(--accent); font-weight: 650; }
.caption { margin: 9px 0 12px; white-space: pre-wrap; overflow-wrap: anywhere; line-height: 1.65; }
.reading-link { display: inline-block; margin-bottom: 12px; color: inherit; overflow-wrap: anywhere; }
.photo-grid { display: grid; grid-template-columns: repeat(3, minmax(0, 116px)); gap: 6px; margin-bottom: 12px; }
.photo-grid.single { grid-template-columns: minmax(0, 208px); }
.photo-grid button {
  display: grid; place-items: center; aspect-ratio: 1; overflow: hidden; padding: 0; border: 0;
  border-radius: 8px; cursor: zoom-in; background: var(--surface-soft); color: inherit;
}
.photo-grid img { width: 100%; height: 100%; object-fit: cover; }
.photo-grid.single img { object-fit: contain; }
.post-actions { margin-top: 8px; }
.muted { color: var(--muted, #5e6f64); font-size: 12px; }
.thread {
  list-style: none; padding: 5px 10px; margin: 10px 0 0; border-radius: 9px;
  background: var(--surface-soft);
}
.thread li { margin-left: calc(var(--depth) * 13px); display: flex; justify-content: space-between; gap: 8px; padding: 6px 0; }
.thread li + li { border-top: 1px solid var(--line); }
.comment-main { min-width: 0; font-size: 13px; }
.comment-main p { margin: 2px 0 0; white-space: pre-wrap; overflow-wrap: anywhere; }
.comment-actions { flex: none; align-self: flex-start; gap: 8px; }
.reply-form { margin-top: 10px; }
.more { justify-self: center; }
:global(.moment-zoom.n-card) { width: min(900px, 94vw); }
.moment-zoom img { display: block; max-width: 100%; max-height: 77vh; margin-inline: auto; object-fit: contain; }
@media (max-width: 900px) { .settings-grid { grid-template-columns: 1fr; } }
@media (max-width: 540px) {
  .moments-view { padding-inline: 12px; }
  .trigger-row, .composer-footer, .moment-head, .thread li, .reply-form { flex-wrap: wrap; }
  .composer-footer .n-input { flex: 1 1 100%; max-width: none; }
  .trigger-row .n-input { min-width: 125px; }
  .moment { grid-template-columns: 32px minmax(0, 1fr); gap: 8px; padding: 12px; }
  .avatar { width: 32px; height: 32px; }
  .thread li { margin-left: calc(var(--depth) * 8px); }
}
</style>
