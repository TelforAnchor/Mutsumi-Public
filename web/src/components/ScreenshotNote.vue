<script setup>
import { computed, ref, watch } from 'vue'
import { api } from '../api'
const props = defineProps({ row: { type: Object, required: true } })
const note = computed(() => props.row.record)
const preview = ref(''), error = ref('')
watch(() => props.row.id, async (id, _, cleanup) => {
  const controller = new AbortController()
  let url = ''
  preview.value = error.value = ''
  cleanup(() => { controller.abort(); if (url) URL.revokeObjectURL(url) })
  try {
    const blob = await api.journal.original(id, controller.signal)
    if (!controller.signal.aborted) preview.value = url = URL.createObjectURL(blob)
  } catch (e) { if (!controller.signal.aborted) error.value = e.message }
}, { immediate: true })
</script>
<template>
  <section>
    <h4>原图与可见细节</h4>
    <a v-if="preview" :href="preview" target="_blank" rel="noopener" title="查看原图"><img :src="preview" alt="本条精读的原始截图"></a>
    <p v-else>{{ error || '正在读取原图…' }}</p>
    <ul><li v-for="line in note.observed" :key="line">{{ line }}</li></ul>
  </section>
  <section>
<h4>查到的资料</h4>
    <p>{{ note.term }} {{ note.lookup }}</p>
    <details v-for="(page, i) in note.pages" :key="i">
<summary>网页摘录 {{ i + 1 }}</summary>
      <p>{{ page.extract }}</p>
      <template v-for="link in page.urls" :key="link"><a v-if="/^https?:\/\//i.test(link)" :href="link" target="_blank" rel="noopener noreferrer">{{ link }}</a></template>
    </details>
  </section>
  <section><h4>睦的理解</h4><ul><li v-for="line in note.understood" :key="line">{{ line }}</li></ul><p v-if="!note.understood.length">还没有能确定的理解。</p></section>
  <section><h4>还没弄懂</h4><ul><li v-for="line in note.unclear" :key="line">{{ line }}</li></ul><p v-if="!note.unclear.length">这次没有记下疑问。</p></section>
</template>
<style scoped>
img { display: block; max-width: 100%; max-height: 24rem; object-fit: contain; }
h4 { margin-bottom: .5rem; }
details p { white-space: pre-wrap; overflow-wrap: anywhere; }
details a { display: block; overflow-wrap: anywhere; }
</style>
