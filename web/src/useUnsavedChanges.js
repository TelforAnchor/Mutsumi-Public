import { onMounted, onUnmounted } from 'vue'

/** 当前页面声明未保存内容，菜单、分区切换和关闭页面共用保护。 */
export function useUnsavedChanges(isDirty) {
  function beforeNavigate(event) { if (isDirty()) event.preventDefault() }
  function beforeUnload(event) {
    if (!isDirty()) return
    event.preventDefault()
    event.returnValue = ''
  }
  onMounted(() => {
    window.addEventListener('mutsumi:before-navigate', beforeNavigate)
    window.addEventListener('beforeunload', beforeUnload)
  })
  onUnmounted(() => {
    window.removeEventListener('mutsumi:before-navigate', beforeNavigate)
    window.removeEventListener('beforeunload', beforeUnload)
  })
}
