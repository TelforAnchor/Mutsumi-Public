<script setup>
/**
 * 表情包管理。
 *
 * 核心约定：**文件名就是它的意思**。`递黄瓜.png` 的标签就是「递黄瓜」，
 * 模型可以直接在回复里点名要它。所以要改语义 = 直接改名，所见即所得。
 */
import { computed, onMounted, onUnmounted, ref } from 'vue'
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
// 精调滑块的本地值：拖动时只改它，停手 400ms 才写库一次。
// 直接绑 @update:value 等于每动一格发一个 PUT（拖一次能写 25 次）。
const tuning = ref(null)
let tuneTimer = null

/**
 * 使用频率的档位。
 *
 * 直接给一个 0~1 的小数没人有感觉——「0.15」到底是多还是少？所以做成档位，
 * 并且把「平均每几条回复附一张」直接写出来。底下那个数字仍然可以精调。
 */
const FREQUENCY = [
  { key: 'off', label: '关闭', probability: 0, enabled: false, hint: '完全不发表情包' },
  { key: 'rare', label: '很少', probability: 0.01, enabled: true, hint: '偶尔一张，几乎注意不到' },
  { key: 'mild', label: '偶尔', probability: 0.04, enabled: true, hint: '一天下来能见到几次' },
  { key: 'normal', label: '正常', probability: 0.1, enabled: true, hint: '差不多每十条一次' },
  { key: 'often', label: '经常', probability: 0.25, enabled: true, hint: '聊几句就来一张' },
]

const currentFrequency = computed(() => {
  if (!library.value?.enabled) return FREQUENCY[0]
  const probability = library.value?.probability ?? 0
  // 找最接近的档位（用户可能直接改过底下的数字）
  return [...FREQUENCY]
    .filter((item) => item.key !== 'off')
    .reduce((best, item) =>
      Math.abs(item.probability - probability) < Math.abs(best.probability - probability) ? item : best,
    )
})

const effectiveProbability = computed(() =>
  library.value?.enabled ? (library.value?.probability ?? 0) : 0,
)

/** 「平均每 N 条回复附一张」——比百分比直观得多。 */
const everyN = computed(() => {
  const probability = effectiveProbability.value
  if (probability <= 0) return '不会发'
  if (probability >= 1) return '每条都发'
  return `大约每 ${Math.round(1 / probability)} 条回复附一张`
})

/** 本次运行真实发生的比例，用来判断「感觉太频繁」到底是设定问题还是运气。 */
const observed = computed(() => {
  const turns = library.value?.observed?.turns ?? 0
  const stickers = library.value?.observed?.stickers ?? 0
  if (!turns) return ''
  const rate = ((stickers / turns) * 100).toFixed(0)
  return `本次运行：${turns} 条回复里附了 ${stickers} 张（${rate}%）`
})

/** 哪些情绪现在抽得出图——空的就是「库里没有对得上的图」。 */
const unresolved = computed(() => {
  const resolvable = library.value?.resolvable ?? {}
  return Object.entries(resolvable)
    .filter(([, name]) => !name)
    .map(([emotion]) => emotion)
})

const EMOTION_LABEL = {
  happy: '开心',
  shy: '害羞',
  sad: '难过',
  worried: '担心',
  surprised: '惊讶',
  tired: '疲惫',
  annoyed: '无奈',
  calm: '平静',
  silent: '沉默',
}

async function setFrequency(item) {
  saving.value = true
  try {
    await api.config.save({ sticker_enabled: item.enabled, sticker_probability: item.probability })
    notify(
      item.enabled ? `表情包频率已设为「${item.label}」` : '已关闭表情包',
    )
    await load()
  } catch (error) {
    notify(error.message || '保存失败', 'error')
  } finally {
    saving.value = false
  }
}

function onTuneInput(value) {
  tuning.value = value
  if (tuneTimer) clearTimeout(tuneTimer)
  tuneTimer = setTimeout(() => commitTune(value), 400)
}

async function commitTune(value) {
  if (tuneTimer) {
    clearTimeout(tuneTimer)
    tuneTimer = null
  }
  saving.value = true
  try {
    await api.config.save({ sticker_probability: value, sticker_enabled: value > 0 })
    tuning.value = null
    await load()
  } catch (error) {
    notify(error.message || '保存失败', 'error')
  } finally {
    saving.value = false
  }
}

onUnmounted(() => {
  if (tuneTimer) clearTimeout(tuneTimer)
})

const items = computed(() => library.value?.flat ?? [])
const emotionDirs = computed(() => Object.entries(library.value?.byEmotion ?? {}))

const visible = computed(() => {
  const keyword = filter.value.trim()
  if (!keyword) return items.value
  return items.value.filter((item) => item.tag.includes(keyword))
})

async function load() {
  await run(async () => {
    library.value = await api.stickers.list()
  })
}

function startRename(item) {
  editing.value = item.name
  editValue.value = item.tag
}

async function commitRename(item) {
  const tag = editValue.value.trim()
  editing.value = ''
  if (!tag || tag === item.tag) return
  const result = await run(() => api.stickers.rename(item.name, tag), { success: '已改名' })
  if (result) await load()
}

async function remove(item) {
  const ok = await run(() => api.stickers.remove(item.name), { success: '已删除' })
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

async function testTag(tag) {
  const result = await run(() => api.stickers.test(tag))
  if (!result) return
  if (result.ok) notify(`「${tag}」会发：${result.name}`)
  else notify(result.note || '没有匹配的表情包', 'warning')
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
      <h2>表情包</h2>
      <n-space align="center">
        <n-tag size="small" round>共 {{ library?.total ?? 0 }} 张</n-tag>
        <n-tag size="small" :type="library?.enabled ? 'success' : 'default'" round>
          {{ library?.enabled ? '已启用' : '已关闭' }}
        </n-tag>
        <n-button size="small" @click="openFolder">打开文件夹</n-button>
        <n-button size="small" :loading="loading" @click="reload">重新扫描</n-button>
      </n-space>
    </div>

    <n-alert type="info" :bordered="false" style="margin-bottom: 16px">
      <b>文件名就是它的意思。</b>把图片放进 <span class="mono">data/stickers/</span> 后，
      文件名去掉扩展名就是它的标签——例如 <span class="mono">递黄瓜.png</span> 的标签是「递黄瓜」。
      她会知道自己有哪些表情包，并可能在回复里点名要某一张。
      <br />
      想让某张的意思变一点？直接在下面<b>点名字改</b>就行。
    </n-alert>

    <!-- ============================================ 使用频率 -->
    <n-card size="small" title="什么时候会发表情包" style="margin-bottom: 16px">
      <n-space align="center" wrap style="margin-bottom: 12px">
        <n-button
          v-for="item in FREQUENCY"
          :key="item.key"
          size="small"
          :type="currentFrequency.key === item.key ? 'primary' : 'default'"
          :loading="saving"
          @click="setFrequency(item)"
        >
          {{ item.label }}
        </n-button>
        <n-divider vertical />
        <n-text depth="3" style="font-size: 13px">{{ currentFrequency.hint }}</n-text>
      </n-space>

      <n-alert :type="effectiveProbability > 0 ? 'success' : 'default'" :bordered="false">
        <b>{{ everyN }}</b>
        <span v-if="effectiveProbability > 0" class="muted">
          （{{ (effectiveProbability * 100).toFixed(0) }}%）
        </span>
        <br />
        <span class="muted" style="font-size: 12.5px">{{ observed || '还没有数据——聊几句这里就会显示实际发生的比例。' }}</span>
      </n-alert>

      <n-collapse style="margin-top: 12px">
        <n-collapse-item title="精调 / 为什么有时候不发" name="detail">
          <div class="muted" style="font-size: 12.5px; margin-bottom: 10px">
            上面是概率上限。<b>实际还要看有没有对得上的图</b>：她按当下情绪（
            {{ Object.values(EMOTION_LABEL).join(' / ') }}）去库里找对应的表情包，
            找不到就<b>不发</b>——一张不对味的表情包比不发表情包更糟。
            想让她发得出来，把文件名起成情绪词就行（<span class="mono">开心.jpg</span>）。
          </div>
          <div v-if="unresolved.length" class="muted" style="font-size: 12.5px; margin-bottom: 10px">
            现在<b>发不出来</b>的情绪：
            <n-tag v-for="item in unresolved" :key="item" size="tiny" :bordered="false" style="margin: 0 4px">
              {{ EMOTION_LABEL[item] ?? item }}
            </n-tag>
          </div>
          <n-space align="center">
            <span class="muted" style="font-size: 12.5px">精确概率</span>
            <n-slider
              :value="tuning ?? effectiveProbability"
              :min="0"
              :max="0.5"
              :step="0.01"
              style="width: 260px"
              :format-tooltip="(v) => `${(v * 100).toFixed(0)}%`"
              @update:value="onTuneInput"
            />
            <span class="mono" style="font-size: 12.5px">{{ (effectiveProbability * 100).toFixed(0) }}%</span>
          </n-space>
        </n-collapse-item>
      </n-collapse>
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
          placeholder="搜索标签"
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
        <n-card v-for="item in visible" :key="item.name" size="small" :bordered="true">
          <div
            style="height: 132px; display: flex; align-items: center; justify-content: center; background: var(--surface-soft); border: 1px solid var(--line); border-radius: 10px; overflow: hidden; margin-bottom: 10px"
          >
            <img
              :src="item.url"
              :alt="item.tag"
              style="max-width: 100%; max-height: 130px; object-fit: contain"
            />
          </div>

          <div v-if="editing === item.name">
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

          <n-space size="small" style="margin-top: 8px">
            <n-button size="tiny" quaternary @click="startRename(item)">改名</n-button>
            <n-button size="tiny" quaternary @click="testTag(item.tag)">试发</n-button>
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
        按情绪随机抽一张。两种方式可以共存。
      </p>
      <n-space vertical size="small">
        <n-space v-for="[name, files] in emotionDirs" :key="name" align="center">
          <n-tag size="small" type="info" :bordered="false">{{ name }}</n-tag>
          <span class="muted">{{ files.length }} 张</span>
        </n-space>
      </n-space>
    </n-card>

    <n-card size="small" title="当前标签列表（她会看到这些）" style="margin-top: 18px">
      <n-empty v-if="!library?.tags?.length" description="还没有标签" />
      <n-space v-else size="small">
        <n-tag v-for="tag in library.tags" :key="tag" size="small" :bordered="false">{{ tag }}</n-tag>
      </n-space>
    </n-card>
  </div>
</template>
