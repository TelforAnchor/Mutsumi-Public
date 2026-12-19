import { createApp } from 'vue'
import {
  NAlert,
  NBadge,
  NButton,
  NCard,
  NCheckbox,
  NCode,
  NCollapse,
  NCollapseItem,
  NDataTable,
  NDescriptions,
  NDescriptionsItem,
  NDivider,
  NDrawer,
  NDrawerContent,
  NEmpty,
  NForm,
  NFormItem,
  NH3,
  NInput,
  NInputNumber,
  NLayout,
  NLayoutContent,
  NLayoutHeader,
  NLayoutSider,
  NMenu,
  NModal,
  NP,
  NPagination,
  NPopconfirm,
  NRadioButton,
  NRadioGroup,
  NScrollbar,
  NSelect,
  NSlider,
  NSpace,
  NSpin,
  NStatistic,
  NStep,
  NSteps,
  NSwitch,
  NTabPane,
  NTable,
  NTabs,
  NTag,
  NText,
  NTimeline,
  NTimelineItem,
  NTooltip,
  create,
} from 'naive-ui'
import App from './App.vue'
import './styles.css'
import './workspace.css'

// 只全局注册真正用到的组件——后台是本地小工具，没必要把整套 UI 库打进来。
//
// ⚠️ 用模板却没注册的组件**不会报错**，Vue 只会打一条 warn 然后当原生元素渲染：
// `n-checkbox` 变成一个点不动的空行（「共用默认分区」那个开关就这么失效过），
// `n-table` 则会散架成几个互不相干的盒子。加组件时记得同步这里。
const components = [
  NAlert, NBadge, NButton, NCard, NCheckbox, NCode, NCollapse, NCollapseItem, NDataTable, NDescriptions,
  NDescriptionsItem, NDivider, NDrawer, NDrawerContent, NEmpty, NForm, NFormItem, NH3,
  NInput, NInputNumber, NLayout, NLayoutContent, NLayoutHeader, NLayoutSider, NMenu,
  NModal, NP, NPagination, NPopconfirm, NRadioButton, NRadioGroup, NScrollbar, NSelect,
  NSlider, NSpace, NSpin, NStatistic, NStep, NSteps, NSwitch, NTable, NTabPane, NTabs,
  NTag, NText, NTimeline, NTimelineItem, NTooltip,
]

createApp(App).use(create({ components })).mount('#app')
