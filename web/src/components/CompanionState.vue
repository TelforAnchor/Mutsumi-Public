<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api } from '../api'
import { useAsync } from '../useAsync'

const { run, loading } = useAsync()
const data = ref(null)
const form = reactive({ scene: 'remote', location: '', revision: 0, minutes: 120, policy: 'instant', shared_home: false })
const policies = computed(() => [
  ...(data.value?.state.locked && data.value.state.until ? [{ value: 'keep', label: '保留原截止时间' }] : []),
  { value: 'instant', label: '即时修正' },
  { value: 'locked', label: '重新限时锁定' },
  { value: 'permanent', label: '锁定至手动解除' },
])
const modes = [{ label: '隔着手机', value: 'remote' }, { label: '共同场景', value: 'together' },
  { label: '待确认', value: 'uncertain' }]
const states = { pending: '等待', ready: '到了想起的时候', expired: '已过期', done: '已考虑', cancelled: '已取消' }
async function load() {
  const result = await run(() => api.life.companion())
  if (result) {
    data.value = result
    const { permanent, locked, until } = result.state
    form.policy = permanent ? 'permanent' : locked && until ? 'keep' : 'instant'
    form.minutes = 120
    Object.assign(form, { shared_home: Boolean(result.state.shared_home), scene: result.state.scene, location: result.state.location, revision: result.state.revision })
  }
}
async function save() {
  if (await run(() => api.life.scene({ ...form }), { success: '相处场景已更新' })) await load()
}
async function undo() {
  if (await run(() => api.life.undoScene(form.revision), { success: '已解除覆盖，继续当前场景' })) await load()
}
async function cancel(id) {
  if (await run(() => api.life.cancelIntention(id), { success: '已取消，记录保留' })) await load()
}
onMounted(load)
</script>

<template>
  <n-card title="相处与自己的活动" size="small" style="margin-bottom: 16px">
    <template #header-extra><n-button size="small" :loading="loading" @click="load">刷新</n-button></template>
    <template v-if="data">
      <div class="scene-toolbar">
        <n-select v-model:value="form.scene" :options="modes" style="width: 150px" aria-label="相处方式" />
        <n-input v-model:value="form.location" placeholder="已成立的场景地点" style="width: 220px" />
        <n-select v-model:value="form.policy" style="width: 150px" aria-label="修正范围"
          :options="policies" />
        <n-input-number v-if="form.policy === 'locked'" v-model:value="form.minutes" :min="5" :max="1440" style="width: 122px" aria-label="有效分钟">
          <template #suffix>分钟</template>
        </n-input-number>
        <n-button size="small" type="primary" secondary :loading="loading" @click="save">纠正场景</n-button>
        <n-button v-if="data.state.until || data.state.permanent" size="small" :loading="loading" @click="undo">解除覆盖</n-button>
      </div>
      <n-text depth="3">保留原截止时间只更新场景。即时修正会解除锁定，期满后从最后地点继续。</n-text>
      <n-space align="center" style="margin-top:10px">
        <n-checkbox v-model:checked="form.shared_home">共同居住</n-checkbox>
        <n-text depth="3">随场景保存。同住时回家只确认抵达住所。碰面后可用「位置 → 回到身边」确认同室。</n-text>
        <n-tag v-if="data.state.permanent" type="warning">已持续锁定</n-tag>
        <n-text v-if="data.state.shared?.conflict" type="warning">{{ data.state.shared.conflict }}</n-text>
      </n-space>
      <div class="scene-facts">
        <span v-if="data.state.user_position?.location" class="fact-chip">你最后的位置 · {{ data.state.user_position.location }}</span>
        <span v-if="data.state.scene_note" class="fact-chip">{{ data.state.scene_note }}</span>
        <span v-if="data.state.proximity" class="fact-chip">{{ data.state.proximity }}</span>
        <span v-if="data.state.rest?.stage" class="fact-chip">{{ data.state.rest.stage }}</span>
        <span v-if="data.state.outward" class="fact-chip">{{ data.state.outward }}</span>
        <span v-if="data.state.until" class="fact-chip">有效至 {{ data.state.until.replace('T', ' ').replace(/\.\d+/, '') }}</span>
        <span v-if="data.schedule?.event" class="fact-chip">日程 · {{ data.schedule.event }}（{{ data.schedule.location }}）</span>
        <span class="fact-chip">回忆方式 · {{ { legacy: '原有召回', ondemand: '按需查阅', hybrid: '按需查阅与自然联想' }[data.memory_mode] }}</span>
        <span v-if="data.state.activity" class="fact-chip is-accent">{{ data.state.activity }} · {{ data.state.activity_location }}</span>
      </div>
      <n-space style="margin: 10px 0">
        <a href="/companion" target="_blank" rel="noopener">进入伴侣 · 主世界动作与观察</a>
        <a href="#config?field=night_grace_minutes">作息与入睡设置</a>
      </n-space>
      <div v-for="task in data.tasks" :key="task.id" class="task-row">
        <span>{{ new Date(task.at * 1000).toLocaleString() }} · {{ task.reason }}</span>
        <n-space align="center" size="small">
          <n-tag size="small" :bordered="false">{{ states[task.status] || task.status }}</n-tag>
          <n-button v-if="['pending', 'ready'].includes(task.status)" size="tiny" @click="cancel(task.id)">取消</n-button>
        </n-space>
      </div>
      <n-collapse style="margin-top: 12px">
        <n-collapse-item v-if="data.memory_mode === 'hybrid' || data.associations?.length"
                         title="最近带入的自然联想" name="associations">
          <div v-for="item in data.associations" :key="item.id" class="kv-line">
            {{ new Date(item.iso).toLocaleString() }} · {{ item.title }}
          </div>
          <n-text v-if="!data.associations?.length" depth="3">暂时没有命中明确的往事</n-text>
        </n-collapse-item>
        <n-collapse-item title="最近的回忆与判断记录" name="runs">
          <div v-for="item in data.runs" :key="item.id" class="log-entry">
            <div class="log-head">{{ item.created_at }} · {{ item.status }} · 输入 {{ item.prompt_tokens }} / 输出 {{ item.completion_tokens }}</div>
            <div v-for="(step, index) in item.steps" :key="index" class="kv-line">
              {{ step.tool }} · {{ step.transport || 'local' }} · {{ step.ok ? '成功' : step.code }} · {{ step.elapsed_ms }} ms
              <span v-if="step.cause"> · {{ ({schema:'参数格式', stale:'状态变化', evidence:'依据不足', policy:'权限或开关', condition:'条件未满足'})[step.cause] || step.cause }}</span>
              <span v-if="step.fields?.length"> · {{ step.fields.join('、') }}</span>
            </div>
          </div>
          <n-text v-if="!data.runs.length" depth="3">还没有运行记录</n-text>
        </n-collapse-item>
      </n-collapse>
    </template>
  </n-card>
</template>

<style scoped>
.scene-toolbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
  margin-bottom: 12px;
}
.scene-facts {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 10px;
}
.fact-chip {
  font-size: 12.5px;
  color: var(--ink-soft);
  background: var(--surface-soft);
  border: 1px solid var(--line);
  border-radius: 999px;
  padding: 4px 11px;
}
.fact-chip.is-accent {
  background: var(--tint);
  border-color: var(--accent-line);
  color: var(--accent);
  font-weight: 550;
}
.task-row {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  padding: 8px 12px;
  margin-top: 8px;
  border-radius: 10px;
  background: var(--surface-soft);
  border: 1px solid var(--line);
  font-size: 13px;
}
</style>
