<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { NConfigProvider, NMessageProvider, NDialogProvider, darkTheme } from 'naive-ui'
import AppShell from './components/AppShell.vue'
import { refreshStatus } from './store'

const dark = ref(localStorage.getItem('mutsumi.theme') === 'dark')
const entryViews = { '/image-gen': 'image-gen', '/moments': 'moments' }
const entryView = entryViews[window.location.pathname] ?? 'dashboard'
let timer = null

const theme = computed(() => (dark.value ? darkTheme : null))

const overrides = computed(() => {
  const isDark = dark.value
  return {
    common: {
      primaryColor: isDark ? '#9bc7a8' : '#315c45',
      primaryColorHover: isDark ? '#b2d7bd' : '#3e7156',
      primaryColorPressed: isDark ? '#7fb08e' : '#244835',
      primaryColorSuppl: isDark ? '#9bc7a8' : '#315c45',
      infoColor: isDark ? '#7eb3bf' : '#3e6c77',
      successColor: isDark ? '#8bc49b' : '#377854',
      warningColor: isDark ? '#dfb765' : '#966619',
      errorColor: isDark ? '#df836f' : '#b04b37',
      borderRadius: '10px',
      borderRadiusSmall: '8px',
      bodyColor: isDark ? '#141b18' : '#f4f3ec',
      cardColor: isDark ? '#1c2521' : '#fffefa',
      modalColor: isDark ? '#1f2924' : '#fffefa',
      popoverColor: isDark ? '#222d28' : '#fffefa',
      tableColor: isDark ? '#1c2521' : '#fffefa',
      tableHeaderColor: isDark ? '#212c27' : '#f4f6f0',
      tableColorHover: isDark ? '#23302a' : '#f3f7ef',
      inputColor: isDark ? '#18201c' : '#fffefa',
      inputColorDisabled: isDark ? '#1a221e' : '#f2f3ed',
      actionColor: isDark ? '#212b26' : '#f6f7f1',
      hoverColor: isDark ? 'rgba(155, 199, 168, 0.1)' : 'rgba(49, 92, 69, 0.06)',
      borderColor: isDark ? '#2f3d36' : '#dce2d7',
      dividerColor: isDark ? '#2a3630' : '#e4e9df',
      textColorBase: isDark ? '#e6ede5' : '#21342b',
      textColor1: isDark ? '#e6ede5' : '#21342b',
      textColor2: isDark ? '#cbd6cc' : '#34493e',
      textColor3: isDark ? '#96a89b' : '#5e6f64',
      fontFamily: 'var(--ui-font)',
      fontFamilyMono: '"Cascadia Mono", Consolas, "Courier New", monospace',
    },
    Card: {
      borderRadius: '16px',
      borderColor: isDark ? '#35463d' : '#dce2d7',
      titleFontWeight: '650',
      titleTextColor: isDark ? '#e8efe7' : '#21342b',
      paddingSmall: '18px 20px',
      paddingMedium: '20px 22px',
    },
    Tabs: {
      colorSegment: isDark ? '#141b18' : '#edf1e8',
      tabColorSegment: isDark ? '#304338' : '#fffefa',
      tabTextColorActiveSegment: isDark ? '#b2d7bd' : '#1d362b',
    },
    Modal: {
      color: isDark ? '#1c2521' : '#fffefa',
      boxShadow: isDark ? '0 20px 64px #0008' : '0 20px 64px #1d362b30',
    },
    DataTable: {
      borderRadius: '14px',
      thFontWeight: '600',
      tdColorStriped: isDark ? '#202b25' : '#f8f8f2',
    },
    Button: {
      borderRadiusMedium: '10px',
      borderRadiusSmall: '9px',
      borderRadiusTiny: '7px',
      fontWeight: '550',
      textColorPrimary: isDark ? '#141b18' : '#fffefa',
    },
    Tag: {
      color: isDark ? '#28372e' : '#eef3ea',
      borderRadius: '999px',
    },
    Alert: {
      borderRadius: '12px',
    },
    Input: {
      colorFocus: isDark ? '#1c2521' : '#fffefa',
      borderRadius: '10px',
    },
  }
})
function toggleTheme() {
  dark.value = !dark.value
  localStorage.setItem('mutsumi.theme', dark.value ? 'dark' : 'light')
}

onMounted(() => {
  refreshStatus()
  timer = setInterval(refreshStatus, 15000)
})
onUnmounted(() => clearInterval(timer))
</script>

<template>
  <n-config-provider :theme="theme" :theme-overrides="overrides">
    <n-message-provider>
      <n-dialog-provider>
        <app-shell :dark="dark" :entry-view="entryView" @toggle-theme="toggleTheme" />
      </n-dialog-provider>
    </n-message-provider>
  </n-config-provider>
</template>
