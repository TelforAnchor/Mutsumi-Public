<script setup>
import { onMounted, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'

const { loading, run } = useAsync()
const items = ref([])
const includeArchived = ref(false)
const editing = ref(null)
const showEditor = ref(false)
const form = ref({})

async function load() {
  await run(async () => {
    items.value = (await api.episodes.list({ limit: 100, include_archived: includeArchived.value })).items
  })
}

function openEdit(row) {
  editing.value = row
  form.value = {
    title: row.title,
    summary: row.summary,
    thoughts: row.thoughts || '',
    user_state: row.user_state,
    mutsumi_state: row.mutsumi_state,
    emotion: row.emotion,
    importance: row.importance,
    tags: (row.tags || []).join(', '),
    archived: row.archived ?? false,
  }
  showEditor.value = true
}

async function submit() {
  const payload = {
    ...form.value,
    tags: form.value.tags
      ? form.value.tags.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean)
      : [],
  }
  const ok = await run(() => api.episodes.update(editing.value.id, payload), { success: '已保存' })
  if (ok !== undefined) {
    showEditor.value = false
    await load()
  }
}

async function remove(row) {
  const ok = await run(() => api.episodes.remove(row.id), { success: '已删除' })
  if (ok !== undefined) await load()
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>情景记忆</h2>
      <n-space>
        <n-space align="center" size="small">
          <span class="muted" style="font-size: 13px">包含已归档</span>
          <n-switch v-model:value="includeArchived" size="small" @update:value="load" />
        </n-space>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <p class="page-hint" style="margin-top: 0; margin-bottom: 16px">
      每攒够若干轮对话，模型会把它们压成一段"回忆"。这里是记忆的骨架——
      事实和画像多半是从这些情景里提炼出来的。
    </p>

    <n-spin :show="loading">
      <n-timeline v-if="items.length">
        <n-timeline-item
          v-for="item in items"
          :key="item.id"
          :type="item.importance >= 0.7 ? 'success' : item.importance >= 0.5 ? 'info' : 'default'"
          :title="item.title"
        >
          <template #header>
            <n-space align="center" size="small">
              <span class="muted" style="font-size: 12.5px">{{ item.day }} {{ item.time_of_day }}</span>
              <n-tag size="tiny" :bordered="false">重要度 {{ item.importance.toFixed(2) }}</n-tag>
              <n-tag v-if="item.archived" size="tiny" type="warning" :bordered="false">已归档</n-tag>
              <n-tag size="tiny" :bordered="false">命中 {{ item.hit_count }}</n-tag>
            </n-space>
          </template>

          <div style="font-size: 13.5px; line-height: 1.8; white-space: pre-wrap; margin-bottom: 6px">
            {{ item.summary }}
          </div>
          <div v-if="item.thoughts" class="kv-line muted">当时小睦的想法：{{ item.thoughts }}</div>
          <div v-if="item.user_state" class="kv-line muted">他当时：{{ item.user_state }}</div>
          <div v-if="item.mutsumi_state" class="kv-line muted">小睦当时：{{ item.mutsumi_state }}</div>
          <n-space v-if="item.tags?.length" size="small" style="margin-top: 6px">
            <n-tag v-for="tag in item.tags" :key="tag" size="tiny" :bordered="false">{{ tag }}</n-tag>
          </n-space>
          <n-space size="small" style="margin-top: 10px">
            <n-button size="tiny" quaternary @click="openEdit(item)">编辑</n-button>
            <n-button size="tiny" quaternary type="error" @click="remove(item)">删除</n-button>
          </n-space>
        </n-timeline-item>
      </n-timeline>
      <n-empty v-else description="还没有情景记忆。攒够几轮对话后自动生成。" style="padding: 60px 0" />
    </n-spin>

    <n-modal v-model:show="showEditor" preset="card" title="编辑情景记忆" style="max-width: 720px">
      <n-form label-placement="top">
        <n-form-item label="标题">
          <n-input v-model:value="form.title" />
        </n-form-item>
        <n-form-item label="摘要">
          <n-input v-model:value="form.summary" type="textarea" :autosize="{ minRows: 4, maxRows: 12 }" />
        </n-form-item>
        <n-form-item label="当时小睦的想法">
          <n-input v-model:value="form.thoughts" type="textarea" :autosize="{ minRows: 2, maxRows: 5 }" />
        </n-form-item>
        <n-form-item label="用户当时的状态">
          <n-input v-model:value="form.user_state" type="textarea" :autosize="{ minRows: 2, maxRows: 5 }" />
        </n-form-item>
        <n-form-item label="小睦当时的状态">
          <n-input v-model:value="form.mutsumi_state" type="textarea" :autosize="{ minRows: 2, maxRows: 5 }" />
        </n-form-item>
        <n-space>
          <n-form-item label="情绪">
            <n-input v-model:value="form.emotion" style="width: 160px" />
          </n-form-item>
          <n-form-item label="重要度">
            <n-input-number v-model:value="form.importance" :min="0" :max="1" :step="0.05" />
          </n-form-item>
          <n-form-item label="归档">
            <n-switch v-model:value="form.archived" />
          </n-form-item>
        </n-space>
        <n-form-item label="标签（逗号分隔）">
          <n-input v-model:value="form.tags" />
        </n-form-item>
      </n-form>
      <template #footer>
        <n-space justify="end">
          <n-button @click="showEditor = false">取消</n-button>
          <n-button type="primary" :loading="loading" @click="submit">保存</n-button>
        </n-space>
      </template>
    </n-modal>
  </div>
</template>
