export function httpsReadingUrl(value) {
  if (typeof value !== 'string' || !/^https:\/\//i.test(value.trim())) return undefined
  try {
    const url = new URL(value.trim())
    if (url.protocol === 'https:' && url.hostname && !url.username && !url.password) return url.href
  } catch {
    return undefined
  }
}
