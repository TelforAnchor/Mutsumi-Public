<script setup>
defineProps({ note: { type: Object, required: true } })
function stamp(value) {
  const s = Math.floor(value)
  return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0')
}
</script>
<template>
  <article v-for="(part, i) in [note, ...(note.windows || []).slice().reverse()]" :key="i" class="note-part">
    <strong>{{ i ? '先前片段' : part.kind }} · {{ part.scope }}</strong>
    <div v-if="part.acquired_by" class="coverage">媒体来源 · {{ part.acquired_by }}</div>
    <div class="coverage">实际覆盖 {{ (part.ranges || [[part.start, part.end]]).map(([a,b]) => stamp(a) + '–' + stamp(b)).join('、') }}</div>
    <p v-if="part.missed?.length">处理失败的片段：{{ part.missed.map(([a,b]) => stamp(a) + '–' + stamp(b)).join('、') }}</p>
    <p v-if="part.scene_search">{{ part.scene_search }}</p>
    <ol class="observations"><li v-for="(entry, j) in part.notes" :key="j"><time>{{ stamp(entry.second) }}</time>{{ entry.detail }}</li></ol>
    <details v-if="part.calls?.length" class="receipts">
<summary>查看 {{ part.calls.length }} 次模型调用回执</summary>
      <div v-for="call in part.calls" :key="call.id">
        <span v-if="call.start != null">{{ stamp(call.start) }}–{{ stamp(call.end) }} · </span><b>{{ call.model || 'Omni' }}</b> · 输入 {{ call.usage?.prompt_tokens }} · 输出 {{ call.usage?.completion_tokens }} · 缓存 {{ call.usage?.prompt_tokens_details?.cached_tokens ?? 0 }}
        · {{ call.latency_ms }} ms<br><code>{{ call.id }}</code>
        <p v-if="call.acoustic_cues?.length">音轨测量（相对本段开头） · {{ call.acoustic_cues.join('，') }}</p>
      </div>
    </details>
  </article>
  <section v-if="note.related?.length" class="note-part">
    <strong>联想到的旧版本</strong>
    <p class="muted">以下印象来自以前听过或看过的内容，不能证明这次也有相同细节。</p>
    <div v-for="item in note.related" :key="item.message_id + '-' + item.item">
      <b>{{ item.title }}</b> · {{ item.relation }}
      <p>{{ item.impression }}</p>
    </div>
  </section>
</template>
