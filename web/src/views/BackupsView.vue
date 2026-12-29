<script setup>
import { h, onMounted, ref } from 'vue'
import { NButton, NText, useDialog } from 'naive-ui'
import { api } from '../api'
import { formatBytes, formatTime } from '../store'
import { useAsync } from '../useAsync'

const { loading, run, message } = useAsync()
const dialog = useDialog()
const restoring = ref(false)
const overview = ref(null)
const migration = ref(null)
const jobs = ref([])

async function load() {
  await run(async () => {
    const [backups, mig, jobList] = await Promise.all([
      api.system.backups(),
      api.system.migration(),
      api.system.jobs(),
    ])
    overview.value = backups
    migration.value = mig
    jobs.value = jobList.items
  })
}

async function createBackup() {
  const result = await run(() => api.system.createBackup(), { success: '备份完成' })
  if (result) await load()
}

async function exportMirror() {
  await run(() => api.system.mirror(), { success: '镜像已导出' })
  await load()
}

async function runJob(name) {
  const result = await run(() => api.system.runJob(name), { quiet: true })
  if (!result) return
  if (result.ok) message.success(result.lastResult || '已完成')
  else message.error(result.lastError || '任务失败')
  await load()
}

function restoreLabel(entry) {
  if (entry.kind !== 'db' || !entry.name.endsWith('.db.gz')) return '仅导出'
  if (entry.bundleStatus === 'incomplete') return '配套不全'
  if (!overview.value?.canRestore) return '需离线恢复'
  return ''
}

function restore(entry) {
  if (restoreLabel(entry) || restoring.value) return
  const databaseOnly = entry.bundleStatus === 'database_only'
  const scope = databaseOnly
    ? '这可能是旧版备份，或配套文件已丢失。仅恢复数据库，当前冷库和素材保持不变，旧记录的原文可能不可用。'
    : '将恢复数据库及配套归档和素材。'
  dialog.warning({
    title: '恢复备份',
    content: `恢复「${entry.name}」会回到该时间点。${scope}系统会先保存安全备份，再自动重启。确认继续？`,
    positiveText: databaseOnly ? '确认仅恢复数据库' : '保存当前数据并恢复',
    negativeText: '取消',
    onPositiveClick: async () => {
      const result = await run(() => api.system.restore(entry.name, databaseOnly))
      if (!result) return
      restoring.value = true
      message.info('正在安全停机和恢复，请等待服务重新连接。')
      const requestedAt = Date.now()
      for (let attempt = 0; attempt < 60; attempt += 1) {
        await new Promise((resolve) => setTimeout(resolve, 2000))
        try {
          const next = await api.system.backups()
          if (next.lastRestore?.backup === entry.name && new Date(next.lastRestore.at).getTime() >= requestedAt - 1000) {
            overview.value = next
            restoring.value = false
            if (next.lastRestore.ok) message.success(next.lastRestore.message)
            else message.error(next.lastRestore.message)
            return
          }
        } catch { /* 服务安全重启期间连接会暂时中断。 */ }
      }
      restoring.value = false
      message.warning('尚未收到恢复结果，请检查服务状态后刷新；不要重复点击恢复。')
    },
  })
}

onMounted(load)
</script>

<template>
  <div class="page">
    <div class="page-head">
      <h2>备份与迁移</h2>
      <n-space>
        <n-button size="small" :loading="loading" @click="createBackup">立即备份</n-button>
        <n-button size="small" @click="exportMirror">导出 JSON 镜像</n-button>
        <n-button size="small" :loading="loading" @click="load">刷新</n-button>
      </n-space>
    </div>

    <n-alert type="info" :bordered="false" style="margin-bottom: 16px">
      <b>完整备份</b>含数据库、聊天原文冷库和用户素材，配套 .files.zip 与 .manifest.json 必须一起保存。旧版备份只含数据库。保留最近
      {{ overview?.policy?.keepRecent ?? 3 }} 份。<br />
      <template v-if="overview?.restoreHint">{{ overview.restoreHint }}<br /></template>
      <b>JSON 镜像</b>是人类可读的完整快照，带 revision 与 sha256，格式对齐小睦桌宠的
      mirror-manifest，将来双端同步直接复用。
    </n-alert>

    <n-alert v-if="restoring" type="warning" style="margin-bottom: 16px">正在恢复并重新连接，请勿关闭启动器或重复操作。</n-alert>
    <n-alert v-if="overview?.lastRestore" :type="overview.lastRestore.ok ? 'success' : 'error'" style="margin-bottom: 16px">{{ overview.lastRestore.message }}</n-alert>
    <n-card size="small" title="定时任务" style="margin-bottom: 16px">
      <n-data-table
        :data="jobs"
        :bordered="false"
        size="small"
        :row-key="(row) => row.name"
        :columns="[
          { title: '任务', key: 'title', width: 260 },
          { title: '周期', key: 'schedule', width: 130 },
          { title: '运行', key: 'runs', width: 70 },
          { title: '失败', key: 'failures', width: 70 },
          { title: '上次结果', key: 'lastResult', ellipsis: { tooltip: true } },
          {
            title: '操作',
            key: 'run',
            width: 90,
            render: (row) =>
              h(NButton, { size: 'tiny', onClick: () => runJob(row.name) }, { default: () => '立即运行' }),
          },
        ]"
      />
    </n-card>

    <n-card size="small" :title="`备份文件（${overview?.count ?? 0}）`" style="margin-bottom: 16px">
      <template #header-extra>
        <n-text depth="3" style="font-size: 12.5px">
          合计 {{ formatBytes(overview?.totalBytes ?? 0) }} · {{ overview?.directory }}
        </n-text>
      </template>
      <n-empty v-if="!overview?.entries?.length" description="还没有备份" style="padding: 40px 0" />
      <n-data-table
        v-else
        :data="overview.entries"
        :bordered="false"
        size="small"
        :row-key="(row) => row.path"
        :columns="[
          { title: '文件', key: 'name', ellipsis: { tooltip: true } },
          { title: '类型', key: 'kind', width: 100, render: row => ({
            complete: '配套齐全', incomplete: '配套缺失', database_only: '仅数据库', mirror: 'JSON 镜像',
          })[row.bundleStatus] || row.kind },
          { title: '大小', key: 'sizeBytes', width: 110, render: (row) => formatBytes(row.sizeBytes) },
          { title: '创建', key: 'createdAt', width: 170, render: (row) => formatTime(row.createdAt) },
          {
            title: '操作',
            key: 'actions',
            width: 110,
            render: row => restoreLabel(row)
              ? h(NText, { depth: 3 }, { default: () => restoreLabel(row) })
              : h(NButton, { size: 'tiny', quaternary: true, disabled: restoring, onClick: () => restore(row) }, { default: () => '恢复' }),
          },
        ]"
      />
    </n-card>

    <n-card v-if="migration" size="small" title="怎么搬到另一台机器">
      <p class="page-hint" style="margin-top: 0">
        所有状态都在 <span class="mono">{{ migration.dataDir }}</span> 里，整目录拷走即可。
      </p>
      <n-descriptions :column="1" size="small" label-placement="left" bordered>
        <n-descriptions-item v-for="item in migration.files" :key="item.path" :label="item.path">
          {{ item.what }}
        </n-descriptions-item>
      </n-descriptions>
      <n-divider />
      <ol class="page-hint" style="margin: 0; padding-left: 20px">
        <li v-for="step in migration.steps" :key="step">{{ step.replace(/^\d+\.\s*/, '') }}</li>
      </ol>
      <n-alert type="warning" :bordered="false" style="margin-top: 12px">
        {{ migration.note }}
      </n-alert>
    </n-card>
  </div>
</template>
