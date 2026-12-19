import { computed, ref } from 'vue'
import { useMessage } from 'naive-ui'

/**
 * 统一的「加载 + 报错」包装。
 *
 * 每个页面都要写 try/catch/finally + 弹提示，重复太多次了；而且失败必须
 * 让用户看见——后台的静默失败比报错更糟。
 */
export function useAsync() {
  const message = useMessage()
  const pending = ref(0)
  const loading = computed(() => pending.value > 0)

  async function run(fn, options = {}) {
    const { success = '', quiet = false } = options
    pending.value += 1
    try {
      const result = await fn()
      if (success) message.success(success)
      return result
    } catch (error) {
      if (!quiet) message.error(error?.message || '请求失败')
      return undefined
    } finally {
      pending.value -= 1
    }
  }

  function notify(text, type = 'success') {
    if (type === 'error') message.error(text)
    else if (type === 'warning') message.warning(text)
    else message.success(text)
  }

  return { loading, run, notify, message }
}
