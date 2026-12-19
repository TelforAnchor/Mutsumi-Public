<script setup>
defineProps({
  name: { type: String, required: true },
  title: { type: String, required: true },
  summary: { type: String, default: '' },
  open: Boolean,
  scroll: Boolean,
})
defineEmits(['toggle'])
</script>

<template>
  <section class="proactive-panel">
    <h3 class="panel-heading">
      <button :id="`proactive-heading-${name}`" type="button" class="panel-toggle" :aria-expanded="open"
              :aria-controls="`proactive-panel-${name}`" @click="$emit('toggle')">
        <span class="panel-title">{{ title }}</span>
        <span v-if="summary" class="panel-summary">{{ summary }}</span>
        <span class="panel-arrow" aria-hidden="true">{{ open ? '收起 ▴' : '展开 ▾' }}</span>
      </button>
    </h3>
    <div :id="`proactive-panel-${name}`" class="panel-content" :class="{ 'is-open': open }"
         :inert="!open" role="region" :aria-labelledby="`proactive-heading-${name}`">
      <div class="panel-inner">
        <div class="panel-body" :class="{ 'panel-scroll': scroll }" :tabindex="scroll && open ? 0 : undefined">
          <slot />
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.proactive-panel {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--surface);
  box-shadow: var(--card-shadow);
  overflow-wrap: anywhere;
}
.panel-heading { margin: 0; }
.panel-toggle {
  display: flex;
  width: 100%;
  min-height: 52px;
  align-items: center;
  gap: 8px 12px;
  padding: 10px 14px;
  border: 0;
  border-radius: 14px;
  background: transparent;
  color: var(--ink);
  text-align: left;
}
.panel-toggle:hover { background: var(--surface-soft); }
.panel-title { font-size: 15px; font-weight: 650; }
.panel-summary {
  padding: 3px 8px;
  border-radius: 999px;
  background: var(--tint);
  color: var(--accent);
  font-size: 11px;
  font-weight: 500;
}
.panel-arrow {
  margin-left: auto;
  color: var(--muted);
  font-size: 12px;
  white-space: nowrap;
}
.panel-content {
  display: grid;
  grid-template-rows: 0fr;
  visibility: hidden;
  transition: grid-template-rows 180ms ease, visibility 180ms;
}
.panel-content.is-open { grid-template-rows: 1fr; visibility: visible; }
.panel-inner { min-height: 0; min-width: 0; overflow: hidden; }
.panel-body { padding: 12px 14px 16px; border-top: 1px solid var(--line); }
.panel-scroll {
  max-height: min(62dvh, 34rem);
  overflow-y: auto;
  scrollbar-width: thin;
  scrollbar-color: var(--line-strong) transparent;
}
@media (max-width: 480px) {
  .panel-toggle { flex-wrap: wrap; column-gap: 8px; }
  .panel-summary { max-width: 52%; }
  .panel-body { padding-inline: 10px; }
}
@media (prefers-reduced-motion: reduce) {
  .panel-content { transition: none; }
}
</style>
