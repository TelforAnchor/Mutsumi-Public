<script>
const paths = {
  dashboard: 'M3 10 12 3l9 7v10H3z M9 20v-7h6v7',
  state: 'M12 21C9 18 2 14 2 8.5 2 3 9 1 12 7c3-6 10-4 10 1.5C22 14 15 18 12 21Z M6 12h3l2-3 2 6 2-3h3',
  conversation: 'M4 16a9 8 0 1 1 4 3l-5 2z M8 10h8m-8 4h5',
  watch: 'M5 4h14q3 0 3 3v9q0 3-3 3H5q-3 0-3-3V7q0-3 3-3Z M10 8l5 3.5-5 3.5z M9 22h6',
  moments: 'M12 9C4-1 0 11 9 12 0 18 10 24 12 15c3 9 12 3 3-3 9-2 4-13-3-3Z M12 9a3 3 0 1 0 .01 6A3 3 0 0 0 12 9Z',
  life: 'M4 5h16v16H4z M8 3v4m8-4v4M4 10h16M8 14h3m2 0h3m-8 3h3',
  life_templates: 'M9 5h12M9 12h12M9 19h12M3 5h1M3 12h1M3 19h1',
  'main-arcs': 'M5 6v12M8 18c9 0 11-4 11-10M5 2a3 3 0 1 0 .01 6A3 3 0 0 0 5 2M5 15a3 3 0 1 0 .01 6A3 3 0 0 0 5 15M19 2a3 3 0 1 0 .01 6A3 3 0 0 0 19 2',
  desk: 'M3 8l9-5 9 5v10l-9 4-9-4zM3 8l9 5 9-5m-9 5v9M7.5 5.5l9 5',
  plans: 'M9 4H4v17h16V4h-5M9 2h6v5H9zM8 13l3 3 5-6',
  proactive: 'M2 5h20v14H2zM2 6l10 8 10-8',
  adaptation: 'M12 21V11M12 15Q2 16 3 6q8 0 9 9ZM12 12Q12 2 21 3q0 9-9 9ZM6 21h12',
  persona: 'M4 16 17 3l4 4L8 20l-5 1zM14 6l4 4M13 21h8',
  cognition: 'M8 5a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm14 3a3 3 0 1 1-6 0 3 3 0 0 1 6 0Zm-8 11a3 3 0 1 1-6 0 3 3 0 0 1 6 0ZM8 6l8 1m-10 1 4 8m8-5-5 6',
  packets: 'M3 5h7l2 3h9v12H3zM3 11h18M10 15h4',
  pinned: 'M9 3h10v3l-2 1v6l3 3H4l3-3V7L5 6V3zM12 16v6',
  episode_library: 'M3 11a9 9 0 1 1 2 7M3 5v6h6M12 7v5l4 2',
  facts: 'M5 3h10l4 4v14H5zM14 3v5h5M9 12h6m-6 4h4',
  profile: 'M12 3a4 4 0 1 1-.01 8A4 4 0 0 1 12 3ZM4 21a8 7 0 0 1 16 0z',
  nouns: 'M3 4h18v16H3z M8 20V4m4 5h5m-5 5h3',
  recall: 'M12 17a7 7 0 1 1 5-5M8 10h4m-2-2v4M15 15l6 6',
  media: 'M9 17V5l12-2v12M9 9l12-2M9 17a3 3 0 1 1-6 0 3 3 0 1 1 6 0M21 15a3 3 0 1 1-6 0 3 3 0 1 1 6 0',
  reading: 'M12 6Q7 3 2 5v14q5-2 10 1 5-3 10-1V5q-5-2-10 1v14',
  'image-gen': 'M3 4h18v16H3z M3 17l5-5 4 4 4-5 5 5M13 8a1.5 1.5 0 1 0 .01 3A1.5 1.5 0 0 0 13 8',
  desktop: 'M2 4h20v13H2zM12 17v4m-5 0h10M8 10h.1m7.9 0h.1M10 12q2 2 4 0',
  voice: 'M9 6a3 3 0 0 1 6 0v6a3 3 0 0 1-6 0zM5 11a7 7 0 0 0 14 0M12 18v4m-3 0h6',
  stickers: 'M12 3a9 9 0 1 0 .01 18A9 9 0 0 0 12 3ZM8 10h.1m7.9 0h.1M8 14q4 5 8 0',
  config: 'M3 6h4m4 0h10M3 12h10m4 0h4M3 18h4m4 0h10M7 4h4v4H7zM13 10h4v4h-4zM7 16h4v4H7z',
  models: 'M12 2 2 7l10 5 10-5zM2 7v10l10 5 10-5V7M12 12v10',
  qq: 'M3 8h18l-5-5M21 16H3l5 5',
  audit: 'M9 5H4v16h16V5h-5M9 3h6v4H9zM8 14l3 3 5-6',
  monitor: 'M2 12h5l3-9 4 18 3-9h5',
  logs: 'M3 4h18v16H3zM7 9l3 3-3 3m6 0h4',
  backups: 'M4 6a8 3 0 1 0 16 0 8 3 0 1 0-16 0v12a8 3 0 0 0 16 0V6M4 12a8 3 0 0 0 16 0',
  setup: 'M12 2a10 10 0 1 0 .01 20A10 10 0 0 0 12 2ZM16 8l-2 6-6 2 2-6z',
  companion: 'M19 5c-7 6-17-3-15 11 9 6 17-1 15-11ZM3 21l11-10',
  ops: 'M7 7l-5 5 5 5m10-10 5 5-5 5M14 4l-4 16',
  search: 'M10 3a7 7 0 1 0 .01 14A7 7 0 0 0 10 3ZM15 15l6 6',
  sun: 'M12 7a5 5 0 1 0 .01 10A5 5 0 0 0 12 7ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1 1m12 12 1 1M5 19l1-1M18 6l1-1',
  moon: 'M21 14A9 9 0 0 1 10 3a9.2 9.2 0 1 0 11 11Z',
  key: 'M10 11a6 6 0 1 1 3 3l-7 7H3v-4zM16 8h.1',
  menu: 'M3 6h18M3 12h18M3 18h18',
  external: 'M10 4H4v16h16v-6M13 3h8v8M21 3 10 14',
  sparkles: 'M10 4q1 8 8 9-7 1-8 9-1-8-8-9 7-1 8-9ZM19 2v6m-3-3h6',
  wrench: 'M14 3a6 6 0 0 0-4 8l-7 7 3 3 7-7a6 6 0 0 0 8-7l-4 3-3-3 2-4z',
  'chevron-down': 'm6 9 6 6 6-6',
  'arrow-right': 'M4 12h16m-6-6 6 6-6 6',
  check: 'M4 12l5 5L20 6',
  circle: 'M12 4a8 8 0 1 0 .01 16A8 8 0 0 0 12 4Z',
  refresh: 'M20 10A8 8 0 0 0 5 8M20 4v6h-6M4 14a8 8 0 0 0 15 2M4 20v-6h6',
  location: 'M12 22Q4 14 4 10a8 8 0 0 1 16 0q0 4-8 12ZM12 7a3 3 0 1 0 .01 6A3 3 0 0 0 12 7',
  heart: 'M12 21C9 18 2 14 2 8.5 2 3 9 1 12 7c3-6 10-4 10 1.5C22 14 15 18 12 21Z',
}
</script>

<script setup>
defineProps({ name: { type: String, required: true }, size: { type: Number, default: 18 } })
</script>

<template>
  <svg class="nav-icon" :width="size" :height="size" viewBox="0 0 24 24" aria-hidden="true"
    stroke="currentColor" stroke-width="1.65" stroke-linecap="round" stroke-linejoin="round" fill="none">
    <path :d="paths[name]" />
  </svg>
</template>
