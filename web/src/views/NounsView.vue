<script setup>
import { computed, onMounted, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const items = ref([])
const keyword = ref('')
const showEditor = ref(false)
const editing = ref(null)
const form = ref({ term: '', category: '未分类', aliases: '' })

const filtered = computed(() => {
  const query = keyword.value.trim().toLowerCase()
  if (!query) return items.value
  return items.value.filter((item) =>
    `${item.term} ${item.category} ${item.aliases.join(' ')}`.toLowerCase().includes(query),
  )
})

async function load() {
  await run(async () => {
    const payload = await api.nouns.list()
    items.value = payload.items ?? []
  })
}

function openAdd() {
  editing.value = null
  form.value = { term: '', category: '未分类', aliases: '' }
  showEditor.value = true
}

function openEdit(item) {
  editing.value = item
  form.value = {
    term: item.term,
    category: item.category,
    aliases: (item.aliases || []).join(', '),
  }
  showEditor.value = true
}

async function save() {
  const payload = {
    term: form.value.term.trim(),
    category: form.value.category.trim() || '未分类',
    aliases: form.value.aliases
      .split(/[,，]/)
      .map((value) => value.trim())
      .filter(Boolean),
  }
  if (!payload.term) return
  if (editing.value) {
    await run(() => api.nouns.update(editing.value.id, payload), { success: '已保存' })
  } else {
    await run(() => api.nouns.create(payload), { success: '已添加' })
  }
  showEditor.value = false
  await load()
}

async function toggle(item, key) {
  await run(() => api.nouns.update(item.id, { [key]: !item[key] }), { success: '已更新' })
  await load()
}

async function remove(item) {
  await run(() => api.nouns.remove(item.id), { success: '已删除' })
  await load()
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>事件 / 作品专名库</h2>
      <n-space align="center">
        <n-input
          v-model:value="keyword"
          size="small"
          clearable
          placeholder="搜索专名 / 分类 / 别名"
          style="width: 260px"
        />
        <n-button size="small" type="primary" @click="openAdd">添加专名</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0">
      书名、曲名、作品名、软件名等会作为固定名称引用；用户引号或命名句里提到的词会自动加入。
      高频词不会被自动删除，可以手动固定或停用。
    </p>

    <n-empty v-if="!filtered.length" description="还没有专名" style="padding: 40px 0" />
    <n-space v-else vertical size="small">
      <n-card v-for="item in filtered" :key="item.id" size="small">
        <n-space align="center" justify="space-between">
          <n-space align="center">
            <n-text strong>{{ item.term }}</n-text>
            <n-tag size="tiny" :bordered="false">{{ item.category }}</n-tag>
            <n-tag v-if="item.pinned" size="tiny" type="success" :bordered="false">固定</n-tag>
            <n-tag v-if="!item.enabled" size="tiny" type="warning" :bordered="false">停用</n-tag>
            <n-tag size="tiny" :bordered="false">提到 {{ item.usageCount }}</n-tag>
            <n-text v-if="item.aliases.length" depth="3" style="font-size: 12.5px">
              别名：{{ item.aliases.join('、') }}
            </n-text>
          </n-space>
          <n-space size="small">
            <n-button size="tiny" @click="openEdit(item)">编辑</n-button>
            <n-button size="tiny" @click="toggle(item, 'pinned')">
              {{ item.pinned ? '取消固定' : '固定' }}
            </n-button>
            <n-button size="tiny" @click="toggle(item, 'enabled')">
              {{ item.enabled ? '停用' : '启用' }}
            </n-button>
            <n-popconfirm @positive-click="remove(item)">
              <template #trigger>
                <n-button size="tiny" type="error" quaternary>删除</n-button>
              </template>
              确定删除这个专名？
            </n-popconfirm>
          </n-space>
        </n-space>
      </n-card>
    </n-space>

    <n-modal v-model:show="showEditor" preset="card" :title="editing ? '编辑专名' : '添加专名'" style="max-width: 560px">
      <n-form label-placement="top">
        <n-form-item label="专名">
          <n-input v-model:value="form.term" placeholder="例如：春日影 / Revit" />
        </n-form-item>
        <n-form-item label="分类">
          <n-input v-model:value="form.category" placeholder="书名 / 曲名 / 作品 / 软件 / 地点" />
        </n-form-item>
        <n-form-item label="别名（逗号分隔）">
          <n-input v-model:value="form.aliases" placeholder="可选" />
        </n-form-item>
      </n-form>
      <template #footer>
        <n-space justify="end">
          <n-button @click="showEditor = false">取消</n-button>
          <n-button type="primary" :loading="loading" @click="save">保存</n-button>
        </n-space>
      </template>
    </n-modal>
  </div>
</template>
