/**
 * 检查 `api.xxx.yyy()` 的调用在 api.js 里真的有定义。
 *
 * 为什么需要它（而不是靠 eslint）：这类错误是**属性名写错**，不是自由标识符，
 * `no-undef` 完全看不见。构建也不会报——`api.stickers.delete` 在运行时才是
 * `undefined`，点了按钮才炸 `is not a function`。而它已经真实发生过：
 * StickerView 调 `api.stickers.delete()`，api.js 里却叫 `remove()`，
 * 于是「删除表情包」这个功能从上线起就是坏的，谁点谁报错。
 *
 * 做法：真的把 api.js 模块加载起来（给它一个假的 localStorage/window），
 * 遍历出「命名空间 → 方法名」的真实形状，再去源码里核对每一处调用。
 * 不猜、不靠正则匹配定义文本，所以不会漏。
 */
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { dirname, join, relative, resolve } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const here = dirname(fileURLToPath(import.meta.url))
const srcDir = resolve(here, '..', 'src')

/** api.js 在模块顶层会读 localStorage，Node 里没有，先垫上。 */
const store = new Map()
globalThis.localStorage = {
  getItem: (key) => (store.has(key) ? store.get(key) : null),
  setItem: (key, value) => store.set(key, String(value)),
  removeItem: (key) => store.delete(key),
}
globalThis.window = globalThis.window ?? { location: { origin: 'http://127.0.0.1' } }

const { api } = await import(pathToFileURL(join(srcDir, 'api.js')).href)

/** 把 api 对象的形状摊平成 `命名空间.方法` 的集合。 */
function shapeOf(target, prefix = '') {
  const paths = new Set()
  for (const [key, value] of Object.entries(target)) {
    const full = prefix ? `${prefix}.${key}` : key
    paths.add(full)
    if (value && typeof value === 'object') {
      for (const nested of shapeOf(value, full)) paths.add(nested)
    }
  }
  return paths
}

const valid = shapeOf(api)

function walk(dir) {
  const out = []
  for (const entry of readdirSync(dir)) {
    const path = join(dir, entry)
    if (statSync(path).isDirectory()) out.push(...walk(path))
    else if (/\.(js|mjs|vue)$/.test(entry)) out.push(path)
  }
  return out
}

const problems = []
for (const file of walk(srcDir)) {
  if (file.endsWith('api.js')) continue
  const text = readFileSync(file, 'utf8')
  const where = relative(srcDir, file)

  // 只看真正被调用的那一层：api.ns.method(
  for (const match of text.matchAll(/\bapi\.([A-Za-z_$][\w$]*)\.([A-Za-z_$][\w$]*)\s*\(/g)) {
    const path = `${match[1]}.${match[2]}`
    if (!valid.has(path)) {
      const line = text.slice(0, match.index).split('\n').length
      const suggestion = [...valid].find(
        (candidate) => candidate.split('.')[0] === match[1] && candidate.split('.').length === 2,
      )
      problems.push(
        `${where}:${line}  api.${path}() 在 api.js 里不存在` +
          (suggestion ? `（该命名空间下可用：${[...valid]
            .filter((c) => c.startsWith(`${match[1]}.`) && c.split('.').length === 2)
            .map((c) => c.split('.')[1])
            .join(', ')}）` : ''),
      )
    }
  }
}

if (problems.length) {
  console.error('前台接口调用有拼写错误：\n')
  for (const line of problems) console.error('  ' + line)
  console.error('\n（这类错误构建不会报，要等用户点按钮才炸，所以在这里拦住。）')
  process.exit(1)
}

console.log(`接口调用检查通过（${valid.size} 个可用路径）`)
