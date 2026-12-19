/**
 * 后台界面的静态检查。
 *
 * 存在的理由很具体：`vite build` **不会**发现「用了没定义的变量」——Rollup 把
 * 未知标识符当成浏览器全局变量原样留下，构建照样成功，直到用户点那个按钮才在
 * 浏览器里炸出 `xxx is not defined`。这个坑真发生过一次（改函数参数名时漏改了
 * 函数体里的一处引用）。
 *
 * 所以这里必须开着 `no-undef`：它才是能提前拦住这类错误的那个开关。
 * 跑法：node eslint.config.mjs 由 scripts/build-web.ps1 调用，或 npm run lint。
 */
import js from '@eslint/js'
import pluginVue from 'eslint-plugin-vue'
import globals from 'globals'

export default [
  {
    ignores: ['dist/**', 'node_modules/**'],
  },
  js.configs.recommended,
  ...pluginVue.configs['flat/recommended'],
  {
    files: ['**/*.{js,mjs,vue}'],
    languageOptions: {
      ecmaVersion: 2023,
      sourceType: 'module',
      globals: {
        ...globals.browser,
      },
    },
    rules: {
      // 这条就是本文档开头说的那个坑的守门人。**不要关。**
      'no-undef': 'error',
      // 没用到的变量多半是改了一半留下的，提醒一下
      'no-unused-vars': ['warn', { args: 'none', caughtErrors: 'none' }],
      // Vue 单文件组件的模板里，组件名用多词更好读，但本项目大量用 n-xxx，
      // 自定义组件名不强制
      'vue/multi-word-component-names': 'off',
      // 模板里属性换行的风格不强求，易读优先
      'vue/max-attributes-per-line': 'off',
      'vue/singleline-html-element-content-newline': 'off',
      'vue/html-self-closing': 'off',
      'vue/attributes-order': 'off',
      'vue/html-indent': 'off',
      'vue/html-closing-bracket-newline': 'off',
      'vue/first-attribute-linebreak': 'off',
    },
  },
]
