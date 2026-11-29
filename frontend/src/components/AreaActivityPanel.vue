<script setup lang="ts">
import { useChartColors } from '../composables/useChartColors'
import AnalysisShipTypeFilter from './AnalysisShipTypeFilter.vue'
// 区域船舶活动面板（issue #41 阶段二-A）：三模式（时刻在场/时段活动/两时段比较）。
// 展示层只做两件事：调用 api.ts 的 area 函数取后端结果 + 按后端字段渲染。
// 不在前端重算在场/进入/离开/时长，不自己拼 URL，不硬编码船型列表。
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { LineChart } from 'echarts/charts'
import { GridComponent, LegendComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { ComposeOption } from 'echarts/core'
import type { LineSeriesOption } from 'echarts/charts'
import type { GridComponentOption, LegendComponentOption, TooltipComponentOption } from 'echarts/components'
import {
  describeApiError,
  fetchAreaActivity,
  fetchAreaCompare,
  fetchAreaShipTypes,
  fetchAreaSnapshot,
  type ApiAreaBounds,
} from '../api'
import {
  AREA_PANEL_MODES,
  activityTruncationNote,
  areaQueryText,
  boundsEqual,
  boundsText,
  changeRateText,
  dailySeries,
  dash,
  areaInitialWindows,
  emptyResultText,
  eventFlagLabels,
  flagLabel,
  formatAge,
  formatCount,
  formatDecimal,
  formatHours,
  formatPosition,
  formatSeconds,
  formatSigned,
  formatSpan,
  formatSpeed,
  formatUtc,
  hasChangeRate,
  isEmptyResult,
  isNoData,
  priorStateLabel,
  readActivitySummary,
  readAlgorithm,
  readAreaHint,
  readAreaInfo,
  readComparability,
  readCoverage,
  readSnapshotSummary,
  shipTypeQueryValues,
  shipTypeSelectionText,
  snapshotTruncationNote,
  statusDescription,
  statusLabel,
  toAreaActivityResult,
  toAreaCompareResult,
  toAreaShipTypesResult,
  toAreaSnapshotResult,
  utcInputToIso,
  utcInputValue,
  utcRangeText,
  visitDetailId,
  visitFocusArgs,
  visitLocateArgs,
  visitStatusLabel,
  windowOrderError,
  type AreaActivityResult,
  type AreaAlgorithm,
  type AreaBounds,
  type AreaCompareResult,
  type AreaConditionHint,
  type AreaCoverage,
  type AreaFix,
  type AreaInfo,
  type AreaLimits,
  type AreaPanelMode,
  type AreaQueryDraft,
  type AreaShipTypeOption,
  type AreaSnapshotResult,
} from '../domain/areaActivity'

// pendingAction 为不可信外部输入（unknown），只在 readAreaHint 里做运行时收窄。
const props = defineProps<{
  open: boolean
  boundaryVisible: boolean
  drawing: boolean
  resolving: boolean
  areaNotice: string
  dataWindow?: { start: string; end: string } | null
  bounds: ApiAreaBounds
  defaultBounds: ApiAreaBounds
  areaLabel: string
  areaIsDefault: boolean
  agentContext?: { shipTypes?: string[] | null; at?: string | null; start?: string | null; end?: string | null } | null
  pendingAction?: unknown | null
}>()

type AreaDialogPayload = AreaQueryDraft & { text: string }

const emit = defineEmits<{
  close: []
  'update:boundary-visible': [visible: boolean]
  'restore-default': []
  'cancel-draw': []
  'update:bounds': []
  // 成功得到一组新结果时 emit 一次（失败/取消不发）：父组件据此推进「结果版本」。
  'results-updated': []
  'locate-ship': [payload: { shipId: number; startAt: string; endAt: string }]
  'focus-visit': [payload: { shipId: number; startAt: string; endAt: string; visitKey: string }]
  'use-area-in-dialog': [payload: AreaDialogPayload]
}>()

const regionLabel = computed(() => props.areaIsDefault ? props.areaLabel.replace(/（项目分析区域）$/, '') : props.areaLabel)

echarts.use([LineChart, GridComponent, LegendComponent, TooltipComponent, CanvasRenderer])

// —— 表单状态 ——
const mode = ref<AreaPanelMode>('snapshot')
const snapshotAt = ref('')
const activityStart = ref('')
const activityEnd = ref('')
const compareWindows = ref({ startA: '', endA: '', startB: '', endB: '' })
let dataWindowInitialized = false
watch(() => props.dataWindow, range => {
  if (dataWindowInitialized || !range) return
  const defaults = areaInitialWindows(range.start, range.end)
  if (!defaults) return
  dataWindowInitialized = true
  if (!snapshotAt.value) snapshotAt.value = utcInputValue(range.start)
  if (!activityStart.value && !activityEnd.value) { activityStart.value = defaults.start; activityEnd.value = defaults.end }
  if (!compareWindows.value.startA && !compareWindows.value.startB)
    compareWindows.value = { startA: defaults.startA, endA: defaults.endA, startB: defaults.startB, endB: defaults.endB }
}, { immediate: true })
const freshnessSeconds = ref('')
const visitLimit = ref('')

// —— 船型筛选（默认全选；来源为后端 ship-types 接口，不在前端硬编码） ——
const shipTypeOptions = ref<AreaShipTypeOption[]>([])
const shipTypeError = ref('')
const shipTypesLoading = ref(false)
const selectedShipTypes = ref<string[]>([])
const shipTypeHintIgnored = ref(false)

const allShipTypeValues = computed(() => shipTypeOptions.value.map(option => option.value))
const shipTypeFilter = computed(() => shipTypeQueryValues(selectedShipTypes.value, allShipTypeValues.value))
const shipTypeText = computed(() => shipTypeSelectionText(selectedShipTypes.value, shipTypeOptions.value))
// 后端语义：空船型 = 全部。因此「清空」后必须显式提示并阻止提交，避免静默变成全选。
const shipTypeFilterReady = computed(() => shipTypeOptions.value.length === 0 || selectedShipTypes.value.length > 0)

// —— 结果状态 ——
const loading = ref(false)
const error = ref('')
const notice = ref('')
const snapshotResult = ref<AreaSnapshotResult | null>(null)
const activityResult = ref<AreaActivityResult | null>(null)
const compareResult = ref<AreaCompareResult | null>(null)

interface ResultContext {
  bounds: AreaBounds
  label: string
  conditions: string
  timeLabel: string
  at: string
}

const resultContexts = ref<Record<AreaPanelMode, ResultContext | null>>({ snapshot: null, activity: null, compare: null })
const currentContext = computed(() => resultContexts.value[mode.value])
const staleText = computed(() => {
  const context = currentContext.value
  if (!context || boundsEqual(context.bounds, props.bounds)) return ''
  return `区域已变更，当前显示${context.label}的结果。`
})
const resultContextText = computed(() => {
  const context = currentContext.value
  if (!context) return ''
  return `结果所属区域：${context.label}（${boundsText(context.bounds)}）；条件：${context.conditions}。`
})
const expandedVisits = ref<Record<string, boolean>>({})
const queuedHint = ref<AreaConditionHint | null>(null)

// 空值视图对象：让模板始终有确定类型，是否渲染由 hasXxx 控制。
const snapshotView = computed<AreaSnapshotResult>(() => snapshotResult.value ?? {
  status: '',
  area: readAreaInfo(null),
  algorithm: readAlgorithm(null),
  coverage: readCoverage(null),
  summary: readSnapshotSummary(null),
  ships: [],
  limits: {},
  limitations: [],
  query: null,
})
const activityView = computed<AreaActivityResult>(() => activityResult.value ?? {
  status: '',
  area: readAreaInfo(null),
  algorithm: readAlgorithm(null),
  coverage: readCoverage(null),
  summary: readActivitySummary(null),
  daily: [],
  visits: [],
  limits: {},
  limitations: [],
  query: null,
})
const compareView = computed<AreaCompareResult>(() => compareResult.value ?? {
  status: '',
  area: readAreaInfo(null),
  algorithm: readAlgorithm(null),
  windows: { a: { start: null, end: null, days: null, length_hours: null, length_days: null }, b: { start: null, end: null, days: null, length_hours: null, length_days: null } },
  metrics: [],
  comparability: readComparability(null),
  a: { status: '', summary: readActivitySummary(null), coverage: readCoverage(null), daily: [] },
  b: { status: '', summary: readActivitySummary(null), coverage: readCoverage(null), daily: [] },
  limitations: [],
})

const hasSnapshot = computed(() => snapshotResult.value !== null)
const hasActivity = computed(() => activityResult.value !== null)
const hasCompare = computed(() => compareResult.value !== null)
const hasResult = computed(() => {
  if (mode.value === 'snapshot') return hasSnapshot.value
  if (mode.value === 'activity') return hasActivity.value
  return hasCompare.value
})

interface ResultMeta {
  status: string
  area: AreaInfo
  algorithm: AreaAlgorithm
  coverage: AreaCoverage | null
  limits: AreaLimits
  limitations: string[]
}

const resultMeta = computed<ResultMeta>(() => {
  if (mode.value === 'snapshot') {
    const result = snapshotView.value
    return { status: result.status, area: result.area, algorithm: result.algorithm, coverage: result.coverage, limits: result.limits, limitations: result.limitations }
  }
  if (mode.value === 'activity') {
    const result = activityView.value
    return { status: result.status, area: result.area, algorithm: result.algorithm, coverage: result.coverage, limits: result.limits, limitations: result.limitations }
  }
  const result = compareView.value
  return { status: result.status, area: result.area, algorithm: result.algorithm, coverage: null, limits: {}, limitations: result.limitations }
})

const coverageSummaryText = computed(() => {
  const coverage = resultMeta.value.coverage
  if (!coverage) return ''
  const batches = coverage.batch_ids.length ? coverage.batch_ids.join('、') : '—'
  const days = coverage.batch_days.length ? `（${coverage.batch_days.join('、')}）` : ''
  const parts = [
    `来源 ${dash(coverage.source)}`,
    `批次 ${batches}${days}`,
    `扫描报位 ${formatCount(coverage.scoped_fix_count)}`,
    `区域内报位 ${formatCount(coverage.region_fix_count)}`,
  ]
  if (coverage.window_region_fix_count !== null) parts.push(`窗口内区域内报位 ${formatCount(coverage.window_region_fix_count)}`)
  return parts.join('；')
})
const coverageWindowText = computed(() => {
  const coverage = resultMeta.value.coverage
  if (!coverage || (!coverage.scope_start && !coverage.scope_end)) return ''
  return `${formatUtc(coverage.scope_start)} → ${formatUtc(coverage.scope_end)}（UTC）`
})
const coverageNoteText = computed(() => resultMeta.value.coverage?.note ?? '')
const areaBasisText = computed(() => resultMeta.value.area.basis ?? '')

// compare 的 coverage 在 a/b 两期各自返回，不聚合到顶层。
function periodCoverageText(coverage: AreaCoverage): string {
  const batches = coverage.batch_ids.length ? coverage.batch_ids.join('、') : '—'
  const parts = [
    `来源 ${dash(coverage.source)}`,
    `批次 ${batches}`,
    `扫描报位 ${formatCount(coverage.scoped_fix_count)}`,
    `区域内报位 ${formatCount(coverage.region_fix_count)}`,
  ]
  if (coverage.scope_start || coverage.scope_end) parts.push(`覆盖时间 ${formatUtc(coverage.scope_start)} → ${formatUtc(coverage.scope_end)}（UTC）`)
  return parts.join('；')
}

const snapshotTruncation = computed(() => snapshotTruncationNote(snapshotView.value.limits))
const activityTruncation = computed(() => activityTruncationNote(activityView.value.limits))

// 每日统计块：activity 一组，compare 分 A/B 两组。
const dailyTables = computed(() => {
  if (mode.value === 'activity' && hasActivity.value) {
    return [{ key: 'activity', label: '全窗每日统计', rows: activityView.value.daily, status: activityView.value.status }]
  }
  if (mode.value === 'compare' && hasCompare.value) {
    return [
      { key: 'a', label: 'A 期每日统计', rows: compareView.value.a.daily, status: compareView.value.a.status },
      { key: 'b', label: 'B 期每日统计', rows: compareView.value.b.daily, status: compareView.value.b.status },
    ]
  }
  return []
})
const chartVisible = computed(() => mode.value === 'activity' && hasActivity.value && activityView.value.daily.length > 0)
const chartLabel = '每日活动趋势图（UTC）'

// —— 请求版本守卫 + AbortController：切模式、改条件、连续查询、区域变更都会作废旧响应 ——
let requestSeq = 0
let controller: AbortController | null = null

function abortInFlight() {
  if (controller) {
    controller.abort()
    controller = null
  }
  requestSeq += 1
  loading.value = false
}

function isAbortError(value: unknown): boolean {
  return typeof value === 'object' && value !== null && 'name' in value && (value as { name?: unknown }).name === 'AbortError'
}

function setMode(next: AreaPanelMode) {
  if (next === mode.value) return
  mode.value = next
  abortInFlight()
  error.value = ''
  notice.value = ''
  expandedVisits.value = {}
}

watch(() => props.bounds, () => {
  // 区域变了：作废在途请求，旧结果由 staleText 标记为「区域已变更，待查询」。
  abortInFlight()
  notice.value = ''
})

// —— 查询计划 ——
type QueryPlan =
  | { ok: false; message: string }
  | { ok: true; conditions: string; timeLabel: string; execute: (signal: AbortSignal) => Promise<unknown> }

function parseOptionalInt(text: string): { value: number | null; error: string | null } {
  const trimmed = text.trim()
  if (!trimmed) return { value: null, error: null }
  if (!/^\d+$/.test(trimmed)) return { value: null, error: '请输入正整数或留空' }
  const value = Number(trimmed)
  if (!Number.isFinite(value) || value < 1) return { value: null, error: '请输入不小于 1 的整数或留空' }
  return { value, error: null }
}

function planQuery(): QueryPlan {
  if (!shipTypeFilterReady.value) return { ok: false, message: '请选择船型。' }
  const shipTypes = shipTypeFilter.value
  // 默认区域传 null（后端按默认区返回 area_id=hormuz_core_v1/is_default=true）；
  // 只有自选矩形才传四个边界，否则后端按契约回显 area_id=custom，丢掉默认区身份。
  const bounds = props.areaIsDefault ? null : { ...props.bounds }
  if (mode.value === 'snapshot') {
    const at = utcInputToIso(snapshotAt.value)
    if (!at) return { ok: false, message: '请填写有效的时刻（UTC，格式 YYYY-MM-DDTHH:mm）。' }
    const freshness = parseOptionalInt(freshnessSeconds.value)
    if (freshness.error) return { ok: false, message: `新鲜度阈值：${freshness.error}` }
    return {
      ok: true,
      timeLabel: `${formatUtc(at)} UTC`,
      conditions: `时刻 ${formatUtc(at)} UTC；新鲜度阈值 ${freshness.value === null ? '后端默认' : `${freshness.value} 秒`}；船型 ${shipTypeText.value}`,
      execute: signal => fetchAreaSnapshot({
        at,
        bounds,
        ship_types: shipTypes,
        ...(freshness.value === null ? {} : { freshness_seconds: freshness.value }),
      }, signal),
    }
  }
  const visitLimitValue = parseOptionalInt(visitLimit.value)
  if (visitLimitValue.error) return { ok: false, message: `明细上限：${visitLimitValue.error}` }
  if (mode.value === 'activity') {
    const start = utcInputToIso(activityStart.value)
    const end = utcInputToIso(activityEnd.value)
    const orderError = windowOrderError(start, end)
    if (orderError) return { ok: false, message: orderError }
    return {
      ok: true,
      timeLabel: utcRangeText(start, end),
      conditions: `窗口 ${utcRangeText(start, end)}；船型 ${shipTypeText.value}${visitLimitValue.value === null ? '' : `；visit_limit=${visitLimitValue.value}`}`,
      execute: signal => fetchAreaActivity({
        start: start as string,
        end: end as string,
        bounds,
        ship_types: shipTypes,
        ...(visitLimitValue.value === null ? {} : { visit_limit: visitLimitValue.value }),
      }, signal),
    }
  }
  const startA = utcInputToIso(compareWindows.value.startA)
  const endA = utcInputToIso(compareWindows.value.endA)
  const startB = utcInputToIso(compareWindows.value.startB)
  const endB = utcInputToIso(compareWindows.value.endB)
  const errorA = windowOrderError(startA, endA)
  if (errorA) return { ok: false, message: `A 期：${errorA}` }
  const errorB = windowOrderError(startB, endB)
  if (errorB) return { ok: false, message: `B 期：${errorB}` }
  return {
    ok: true,
    timeLabel: '',
    conditions: `A ${utcRangeText(startA, endA)}；B ${utcRangeText(startB, endB)}；船型 ${shipTypeText.value}${visitLimitValue.value === null ? '' : `；visit_limit=${visitLimitValue.value}`}`,
    execute: signal => fetchAreaCompare({
      start_a: startA as string,
      end_a: endA as string,
      start_b: startB as string,
      end_b: endB as string,
      bounds,
      ship_types: shipTypes,
      ...(visitLimitValue.value === null ? {} : { visit_limit: visitLimitValue.value }),
    }, signal),
  }
}

async function runQuery() {
  const plan = planQuery()
  if (!plan.ok) {
    error.value = plan.message
    notice.value = ''
    return
  }
  if (controller) controller.abort()
  controller = new AbortController()
  requestSeq += 1
  const seq = requestSeq
  const queryMode = mode.value
  loading.value = true
  error.value = ''
  notice.value = ''
  try {
    const payload = await plan.execute(controller.signal)
    if (seq !== requestSeq) return
    if (queryMode === 'snapshot') {
      snapshotResult.value = toAreaSnapshotResult(payload)
      activityResult.value = null
      compareResult.value = null
    } else if (queryMode === 'activity') {
      activityResult.value = toAreaActivityResult(payload)
      snapshotResult.value = null
      compareResult.value = null
    } else {
      compareResult.value = toAreaCompareResult(payload)
      snapshotResult.value = null
      activityResult.value = null
    }
    expandedVisits.value = {}
    resultContexts.value[queryMode] = {
      bounds: { ...props.bounds },
      label: props.areaLabel,
      conditions: plan.conditions,
      timeLabel: plan.timeLabel,
      at: new Date().toISOString(),
    }
    // 只在成功写入新结果时通知父组件推进「结果版本」；失败与取消不发。
    emit('results-updated')
  } catch (cause) {
    if (seq !== requestSeq) return
    if (isAbortError(cause)) {
      notice.value = '查询已取消。'
      return
    }
    error.value = describeApiError(cause, '区域分析请求失败')
  } finally {
    if (seq === requestSeq) loading.value = false
  }
}

function cancelQuery() {
  if (!loading.value) return
  abortInFlight()
  notice.value = '查询已取消。'
}

// —— 船型列表 ——
function applyShipTypeSelection(hint: string[] | null | undefined) {
  const values = allShipTypeValues.value
  if (!values.length) {
    selectedShipTypes.value = []
    shipTypeHintIgnored.value = false
    return
  }
  if (hint && hint.length) {
    const matched = values.filter(value => hint.includes(value))
    shipTypeHintIgnored.value = matched.length === 0
    selectedShipTypes.value = matched.length ? matched : [...values]
    return
  }
  shipTypeHintIgnored.value = false
  selectedShipTypes.value = [...values]
}

async function loadShipTypes(hint: string[] | null) {
  if (shipTypesLoading.value) return
  shipTypesLoading.value = true
  shipTypeError.value = ''
  try {
    const payload = await fetchAreaShipTypes()
    const data = toAreaShipTypesResult(payload)
    shipTypeOptions.value = data.options
    applyShipTypeSelection(hint)
  } catch (cause) {
    shipTypeError.value = describeApiError(cause, '船型列表加载失败')
    // 列表不可用时不做前端兜底枚举：按「全部船型」提交并如实提示。
    shipTypeOptions.value = []
    selectedShipTypes.value = []
  } finally {
    shipTypesLoading.value = false
  }
}

// —— 上下文（对话）联动 ——
function applyHint(hint: AreaConditionHint, autoQuery: boolean) {
  if (hint.mode) setMode(hint.mode)
  else if (hint.startA || hint.endA || hint.startB || hint.endB) setMode('compare')
  else if (hint.start || hint.end) setMode('activity')
  else if (hint.at) setMode('snapshot')
  if (hint.at) snapshotAt.value = utcInputValue(hint.at) || snapshotAt.value
  if (hint.start) activityStart.value = utcInputValue(hint.start) || activityStart.value
  if (hint.end) activityEnd.value = utcInputValue(hint.end) || activityEnd.value
  if (hint.startA) compareWindows.value.startA = utcInputValue(hint.startA) || compareWindows.value.startA
  if (hint.endA) compareWindows.value.endA = utcInputValue(hint.endA) || compareWindows.value.endA
  if (hint.startB) compareWindows.value.startB = utcInputValue(hint.startB) || compareWindows.value.startB
  if (hint.endB) compareWindows.value.endB = utcInputValue(hint.endB) || compareWindows.value.endB
  if (hint.shipTypes) applyShipTypeSelection(hint.shipTypes)
  if (autoQuery) void runQuery()
  else notice.value = '已带入对话条件。'
}

async function applyHintWithQuery(hint: AreaConditionHint) {
  if (!shipTypeOptions.value.length && !shipTypesLoading.value) {
    await loadShipTypes(hint.shipTypes)
    applyHint(hint, true)
    return
  }
  applyHint(hint, true)
}

let bootstrapped = false
let consumedAction: unknown = null
function bootstrapOnOpen() {
  const pending = (props.pendingAction !== consumedAction ? readAreaHint(props.pendingAction) : null) ?? queuedHint.value
  if (pending) {
    consumedAction = props.pendingAction
    queuedHint.value = null
    bootstrapped = true
    void applyHintWithQuery(pending)
    return
  }
  if (bootstrapped) return
  bootstrapped = true
  const context = readAreaHint(props.agentContext)
  if (!shipTypeOptions.value.length && !shipTypesLoading.value) void loadShipTypes(context?.shipTypes ?? null)
  if (context) applyHint(context, false)
}

watch(() => props.open, (open, wasOpen) => {
  if (open && !wasOpen) bootstrapOnOpen()
  if (!open) abortInFlight()
  // immediate：面板 v-if 首次挂载时 open 已为 true，变化监听不会触发，首帧 bootstrap 会丢失。
}, { immediate: true })

watch(() => props.pendingAction, value => {
  const hint = readAreaHint(value)
  if (!hint) return
  if (!props.open) {
    queuedHint.value = hint
    return
  }
  consumedAction = value
  void applyHintWithQuery(hint)
}, { deep: true })

// —— 访问明细展开 ——
function toggleVisit(visitKey: string) {
  expandedVisits.value[visitKey] = !expandedVisits.value[visitKey]
}

function fixText(fix: AreaFix | null | undefined): string {
  if (!fix) return '—'
  const id = fix.id === null || fix.id === undefined ? '—' : `#${fix.id}`
  return `${id} · ${formatUtc(fix.recorded_at)} UTC · ${formatPosition(fix.latitude, fix.longitude)}`
}

function bracketText(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) return '—'
  return `${formatSeconds(seconds)}（外侧相邻报位 → 区内首/末点）`
}

function eventWindowText(inWindow: boolean): string {
  return inWindow ? '事件时间落在本窗口内，计入汇总' : '事件时间不在本窗口内，不计入汇总'
}

// —— 写入对话 ——
function useAreaInDialog() {
  const draft: AreaQueryDraft = {
    mode: mode.value,
    bounds: { ...props.bounds },
    areaLabel: props.areaLabel,
    areaIsDefault: props.areaIsDefault,
    shipTypes: shipTypeFilter.value,
    at: mode.value === 'snapshot' ? utcInputToIso(snapshotAt.value) : null,
    start: mode.value === 'activity' ? utcInputToIso(activityStart.value) : null,
    end: mode.value === 'activity' ? utcInputToIso(activityEnd.value) : null,
    startA: mode.value === 'compare' ? utcInputToIso(compareWindows.value.startA) : null,
    endA: mode.value === 'compare' ? utcInputToIso(compareWindows.value.endA) : null,
    startB: mode.value === 'compare' ? utcInputToIso(compareWindows.value.startB) : null,
    endB: mode.value === 'compare' ? utcInputToIso(compareWindows.value.endB) : null,
  }
  emit('use-area-in-dialog', { ...draft, text: areaQueryText(draft) })
  notice.value = '已把当前区域与条件写入对话输入框。'
}

// —— ECharts 每日趋势（按需引入，尊重 prefers-reduced-motion，窄屏减少刻度） ——
type AreaChartOption = ComposeOption<LineSeriesOption | GridComponentOption | LegendComponentOption | TooltipComponentOption>

const chartColors = useChartColors()
const chartEl = ref<HTMLElement | null>(null)
let chart: ReturnType<typeof echarts.init> | null = null
let chartObserver: ResizeObserver | null = null
const narrow = ref(false)
const motionQuery = window.matchMedia('(prefers-reduced-motion: reduce)')
const narrowQuery = window.matchMedia('(max-width: 640px)')
const motionAllowed = ref(!motionQuery.matches)

function onMotionChange() {
  motionAllowed.value = !motionQuery.matches
}
function onNarrowChange() {
  narrow.value = narrowQuery.matches
}

function disposeChart() {
  chartObserver?.disconnect()
  chartObserver = null
  chart?.dispose()
  chart = null
}

function renderDailyChart() {
  const series = dailySeries(activityView.value.daily)
  if (!chartEl.value || !series.dates.length) {
    chart?.clear()
    return
  }
  if (!chart) {
    chart = echarts.init(chartEl.value)
    chartObserver = new ResizeObserver(() => chart?.resize())
    chartObserver.observe(chartEl.value)
  }
  chart.setOption(buildDailyOption(series), true)
}

function buildDailyOption(series: ReturnType<typeof dailySeries>): AreaChartOption {
  // 窄屏减少横轴刻度（约 4 个），宽屏显示全部日期。
  const interval = narrow.value ? Math.max(0, Math.ceil(series.dates.length / 4) - 1) : 0
  return {
    animation: motionAllowed.value,
    animationDuration: motionAllowed.value ? 500 : 0,
    grid: { top: 30, right: 14, bottom: 24, left: 44 },
    legend: { top: 0, textStyle: { color: chartColors.value.label, fontSize: 10 }, itemWidth: 12, itemHeight: 8 },
    tooltip: { trigger: 'axis', confine: true },
    xAxis: {
      type: 'category',
      data: series.dates.map(date => date.slice(5)),
      axisLabel: { color: chartColors.value.label, fontSize: 10, interval, hideOverlap: true },
      axisLine: { lineStyle: { color: chartColors.value.grid } },
      axisTick: { show: false },
    },
    yAxis: {
      type: 'value',
      minInterval: 1,
      axisLabel: { color: chartColors.value.label, fontSize: 10 },
      splitLine: { lineStyle: { color: chartColors.value.grid } },
    },
    series: [
      { name: '去重船数', type: 'line', data: series.shipsObserved, symbolSize: 5, lineStyle: { width: 2, color: '#3B9EFF' }, itemStyle: { color: '#3B9EFF' } },
      { name: '观测进入', type: 'line', data: series.entries, symbolSize: 4, lineStyle: { width: 1.5, color: '#3FB950' }, itemStyle: { color: '#3FB950' } },
      { name: '观测离开', type: 'line', data: series.exits, symbolSize: 4, lineStyle: { width: 1.5, color: '#D29922' }, itemStyle: { color: '#D29922' } },
    ],
  }
}

watch(chartEl, (element, previous) => {
  if (previous && !element) disposeChart()
  if (element) void nextTick().then(renderDailyChart)
})
watch([() => activityResult.value, narrow, motionAllowed, chartColors], () => { void nextTick().then(renderDailyChart) })

onMounted(() => {
  motionQuery.addEventListener('change', onMotionChange)
  narrowQuery.addEventListener('change', onNarrowChange)
  onNarrowChange()
  if (props.open) bootstrapOnOpen()
})

onBeforeUnmount(() => {
  abortInFlight()
  motionQuery.removeEventListener('change', onMotionChange)
  narrowQuery.removeEventListener('change', onNarrowChange)
  disposeChart()
})
</script>

<template>
  <aside v-show="open" class="aa-panel" aria-label="区域船舶活动分析">
    <header class="aa-head">
      <h2>区域活动分析</h2>
      <button type="button" class="aa-icon-btn" aria-label="关闭区域活动分析" @click="emit('close')">✕</button>
    </header>

    <div class="aa-scroll" :aria-busy="loading">
      <!-- 分析区域 -->
      <section class="aa-section aa-region" aria-label="分析区域">
        <div class="aa-region-head">
          <strong>{{ dash(regionLabel) }}</strong>
          <label class="aa-boundary-switch">
            <input type="checkbox" role="switch" aria-label="显示区域边界" :checked="boundaryVisible" :aria-checked="boundaryVisible" @change="emit('update:boundary-visible', ($event.target as HTMLInputElement).checked)" />
            <span>显示边界</span>
          </label>
        </div>
        <div class="aa-row">
          <button type="button" class="aa-btn" :disabled="resolving" @click="emit('update:bounds')">圈选区域</button>
          <button v-if="!areaIsDefault" type="button" class="aa-btn" :disabled="resolving" @click="emit('restore-default')">恢复默认</button>
          <button v-if="drawing || resolving" type="button" class="aa-btn" @click="emit('cancel-draw')">取消绘制</button>
          <details class="aa-advanced aa-coordinates">
            <summary>区域坐标</summary>
            <p class="aa-mono aa-muted">{{ boundsText(props.bounds) }}</p>
          </details>
        </div>
        <p v-if="drawing" class="aa-notice" role="status">在地图上拖拽圈选。</p>
        <p v-if="resolving" class="aa-muted" role="status">正在校验新区域…</p>
        <p v-if="areaNotice" class="aa-notice" role="status">{{ areaNotice }}</p>
      </section>

      <!-- 分析模式 -->
      <div class="aa-mode-row">
        <div class="aa-modes segmented" role="group" aria-label="分析模式">
          <button
            v-for="item in AREA_PANEL_MODES"
            :key="item.value"
            type="button"
            class="aa-mode"
            :class="{ active: mode === item.value }"
            :aria-pressed="mode === item.value"
            :title="item.hint"
            @click="setMode(item.value)"
          >{{ item.label }}</button>
        </div>
      </div>

      <!-- 查询条件 -->
      <form class="aa-section aa-query" aria-label="查询条件" @submit.prevent="runQuery">

        <div v-if="mode === 'snapshot'" class="aa-field">
          <label for="aa-snapshot-at">时刻（UTC）</label>
          <input id="aa-snapshot-at" v-model="snapshotAt" type="datetime-local" step="60">
        </div>
        <fieldset v-else-if="mode === 'activity'" class="aa-time-fields">
          <legend>时段（UTC）</legend>
          <div class="aa-field">
            <label for="aa-activity-start">开始</label>
            <input id="aa-activity-start" v-model="activityStart" type="datetime-local" step="60">
          </div>
          <div class="aa-field">
            <label for="aa-activity-end">结束（不含）</label>
            <input id="aa-activity-end" v-model="activityEnd" type="datetime-local" step="60">
          </div>
        </fieldset>
        <template v-else>
          <fieldset v-for="period in ['A', 'B'] as const" :key="period" class="aa-time-fields">
            <legend>{{ period }} 段（UTC）</legend>
            <div class="aa-field">
              <label :for="`aa-compare-start-${period}`">开始</label>
              <input :id="`aa-compare-start-${period}`" v-model="compareWindows[`start${period}`]" type="datetime-local" step="60">
            </div>
            <div class="aa-field">
              <label :for="`aa-compare-end-${period}`">结束（不含）</label>
              <input :id="`aa-compare-end-${period}`" v-model="compareWindows[`end${period}`]" type="datetime-local" step="60">
            </div>
          </fieldset>
        </template>

        <AnalysisShipTypeFilter v-model="selectedShipTypes" :options="shipTypeOptions" @update:model-value="shipTypeHintIgnored = false" />
        <p v-if="shipTypeError" class="aa-warn" role="status">船型暂不可用，按全部船型查询。</p>
        <p v-else-if="shipTypeHintIgnored" class="aa-warn" role="status">未找到指定船型，已选全部。</p>

        <details class="aa-advanced">
          <summary>高级设置</summary>
          <div v-if="mode === 'snapshot'" class="aa-field">
            <label for="aa-freshness">最大报位龄期（秒）</label>
            <input id="aa-freshness" v-model="freshnessSeconds" type="number" min="1" max="86400" inputmode="numeric" placeholder="默认 3600">
          </div>
          <div v-else class="aa-field">
            <label for="aa-visit-limit">访问明细上限</label>
            <input id="aa-visit-limit" v-model="visitLimit" type="number" min="1" max="2000" inputmode="numeric" placeholder="默认 500">
          </div>
        </details>
        <div class="aa-row aa-query-actions">
          <button type="submit" class="aa-btn aa-btn-primary" :disabled="loading || !shipTypeFilterReady">{{ loading ? '查询中…' : '查询' }}</button>
          <button type="button" class="aa-btn" @click="useAreaInDialog">写入对话</button>
          <button v-if="loading" type="button" class="aa-btn" @click="cancelQuery">取消</button>
          <p v-if="!shipTypeFilterReady" class="aa-muted" role="status">请选择船型。</p>
        </div>
      </form>

      <!-- 状态 -->
      <p v-if="notice" class="aa-notice" role="status" aria-live="polite">{{ notice }}</p>
      <p v-if="error" class="aa-error" role="alert">{{ error }}</p>

      <!-- 结果归属 -->
      <p v-if="staleText" class="aa-stale" role="status">{{ staleText }}</p>

      <!-- 时刻在场结果 -->
      <section v-if="mode === 'snapshot' && hasSnapshot" class="aa-section aa-result" aria-labelledby="aa-snapshot-heading">
        <h3 id="aa-snapshot-heading">时刻在场</h3>
        <p v-if="currentContext?.timeLabel" class="aa-muted">{{ currentContext.timeLabel }}</p>
        <p v-if="isNoData(snapshotView.status)" class="aa-empty" role="status">{{ statusDescription('no_data') }}</p>
        <template v-else>
          <p v-if="isEmptyResult(snapshotView.status, snapshotView.summary.in_area_count)" class="aa-empty" role="status">{{ emptyResultText('snapshot') }}</p>
          <dl v-else class="aa-metrics">
            <div><dt>在场船舶</dt><dd>{{ formatCount(snapshotView.summary.in_area_count) }} <span>艘</span></dd></div>
          </dl>
          <p v-if="snapshotTruncation" class="aa-warn" role="status">{{ snapshotTruncation }}</p>
          <details v-if="snapshotView.ships.length" class="aa-disclosure">
            <summary>船舶列表</summary>
          <div class="aa-table-wrap" tabindex="0" role="region" aria-label="时刻在场船舶列表（窄屏可横向滚动）">
            <table class="aa-table">
              <caption>时刻在场船舶</caption>
              <thead>
                <tr>
                  <th scope="col">船名</th>
                  <th scope="col">MMSI</th>
                  <th scope="col">船型</th>
                  <th scope="col">位置</th>
                  <th scope="col">航速</th>
                  <th scope="col">报位时间（UTC）</th>
                  <th scope="col">龄期</th>
                  <th scope="col">新鲜度</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="ship in snapshotView.ships" :key="ship.ship_id">
                  <th scope="row">{{ dash(ship.name) }}<small>#{{ ship.ship_id }}<template v-if="ship.flag"> · {{ ship.flag }}</template></small></th>
                  <td class="aa-mono">{{ dash(ship.mmsi) }}</td>
                  <td>{{ dash(ship.ship_type) }}</td>
                  <td class="aa-mono">{{ formatPosition(ship.latitude, ship.longitude) }}</td>
                  <td>{{ formatSpeed(ship.speed) }}</td>
                  <td class="aa-mono" :title="ship.recorded_at">{{ formatUtc(ship.recorded_at) }}</td>
                  <td>{{ formatAge(ship.age_seconds) }}</td>
                  <td>
                    <span class="aa-chip" :class="ship.fresh ? 'aa-chip-ok' : 'aa-chip-warn'">{{ ship.fresh ? '新鲜' : '过期' }}</span>
                    <span class="aa-chip" :class="ship.inside ? 'aa-chip-ok' : 'aa-chip-empty'">{{ ship.inside ? '区内' : '区外' }}</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
          </details>
        </template>
      </section>

      <!-- 时段活动结果 -->
      <section v-else-if="mode === 'activity' && hasActivity" class="aa-section aa-result" aria-labelledby="aa-activity-heading">
        <h3 id="aa-activity-heading">时段活动</h3>
        <p v-if="currentContext?.timeLabel" class="aa-muted">{{ currentContext.timeLabel }}</p>
        <p v-if="isNoData(activityView.status)" class="aa-empty" role="status">{{ statusDescription('no_data') }}</p>
        <template v-else>
          <p v-if="isEmptyResult(activityView.status, activityView.summary.ships_observed)" class="aa-empty" role="status">{{ emptyResultText('activity') }}</p>
          <dl class="aa-metrics">
            <div><dt>出现船舶（去重）</dt><dd>{{ formatCount(activityView.summary.ships_observed) }} <span>艘</span></dd></div>
            <div><dt>观测进入</dt><dd>{{ formatCount(activityView.summary.observed_entry_count) }} <span>次</span></dd></div>
            <div><dt>观测离开</dt><dd>{{ formatCount(activityView.summary.observed_exit_count) }} <span>次</span></dd></div>
            <div><dt>累计船时</dt><dd>{{ formatHours(activityView.summary.observed_ship_hours) }}</dd></div>
          </dl>
          <p v-if="activityTruncation" class="aa-warn" role="status">{{ activityTruncation }}</p>
          <div v-if="chartVisible" class="aa-chart-block">
            <div ref="chartEl" class="aa-chart" role="img" :aria-label="chartLabel"></div>
          </div>
        </template>
      </section>

      <!-- 两时段比较结果 -->
      <section v-else-if="mode === 'compare' && hasCompare" class="aa-section aa-result" aria-labelledby="aa-compare-heading">
        <h3 id="aa-compare-heading">两时段比较</h3>
        <p v-if="isNoData(compareView.status)" class="aa-empty" role="status">{{ statusDescription('no_data') }}</p>
        <template v-else>
          <dl class="aa-facts aa-compare-windows">
            <div><dt>A 段</dt><dd>{{ utcRangeText(compareView.windows.a.start, compareView.windows.a.end) }}</dd></div>
            <div><dt>B 段</dt><dd>{{ utcRangeText(compareView.windows.b.start, compareView.windows.b.end) }}</dd></div>
          </dl>
          <div class="aa-table-wrap" tabindex="0" role="region" aria-label="两期指标对比表（窄屏可横向滚动）">
            <table class="aa-table">
              <caption>两期指标</caption>
              <thead>
                <tr>
                  <th scope="col">指标</th>
                  <th scope="col">单位</th>
                  <th scope="col">A 段</th>
                  <th scope="col">B 段</th>
                  <th scope="col">差值</th>
                  <th scope="col">变化率</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="metric in compareView.metrics" :key="metric.key">
                  <th scope="row">{{ metric.label }}</th>
                  <td>{{ dash(metric.unit) }}</td>
                  <td>{{ formatDecimal(metric.a, 2) }}</td>
                  <td>{{ formatDecimal(metric.b, 2) }}</td>
                  <td>{{ formatSigned(metric.delta, 2) }}</td>
                  <td>
                    <template v-if="hasChangeRate(metric.change_rate)">{{ changeRateText(metric.change_rate) }}</template>
                    <span v-else class="aa-muted" :title="changeRateText(metric.change_rate)">—</span>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </template>
      </section>

      <details v-if="dailyTables.length" class="aa-section aa-disclosure">
        <summary>每日明细</summary>
        <div v-for="table in dailyTables" :key="table.key" class="aa-daily-group">
          <h4>{{ table.label }}（UTC）</h4>
          <p v-if="!table.rows.length" class="aa-muted">该范围没有每日数据。</p>
          <div v-else class="aa-table-wrap" tabindex="0" role="region" :aria-label="`${table.label}表格（窄屏可横向滚动）`">
            <table class="aa-table">
              <caption class="aa-sr-only">{{ table.label }}</caption>
              <thead>
                <tr>
                  <th scope="col">日期</th>
                  <th scope="col">去重船数</th>
                  <th scope="col">进入</th>
                  <th scope="col">离开</th>
                  <th scope="col">累计船时</th>
                  <th scope="col">涉及访问</th>
                  <th scope="col">完整</th>
                  <th scope="col">截断</th>
                  <th scope="col">中断</th>
                  <th scope="col">不确定</th>
                </tr>
              </thead>
              <tbody>
                <tr v-for="row in table.rows" :key="row.date">
                  <th scope="row" class="aa-mono">{{ row.date }}</th>
                  <td>{{ formatCount(row.ships_observed) }}</td>
                  <td>{{ formatCount(row.observed_entry_count) }}</td>
                  <td>{{ formatCount(row.observed_exit_count) }}</td>
                  <td>{{ formatHours(row.observed_ship_hours) }}</td>
                  <td>{{ formatCount(row.visits_touching_day) }}</td>
                  <td>{{ formatCount(row.complete_visit_count) }}</td>
                  <td>{{ formatCount(row.truncated_visit_count) }}</td>
                  <td>{{ formatCount(row.interrupted_visit_count) }}</td>
                  <td>{{ formatCount(row.uncertain_visit_count) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>
      </details>

      <!-- 访问明细（仅时段活动） -->
      <details v-if="mode === 'activity' && hasActivity && !isNoData(activityView.status)" class="aa-section aa-disclosure">
        <summary>访问明细</summary>
        <p class="aa-muted">表内时间为 UTC。</p>
        <div v-if="activityView.visits.length" class="aa-table-wrap" tabindex="0" role="region" aria-label="访问明细表（窄屏可横向滚动）">
          <table class="aa-table">
            <caption>区域内访问明细（{{ activityView.visits.length }} 条；展开行含进入/离开证据报位与分段）</caption>
            <thead>
              <tr>
                <th scope="col">船舶</th>
                <th scope="col">访问状态</th>
                <th scope="col">首次入区</th>
                <th scope="col">最后入区</th>
                <th scope="col">观测时长</th>
                <th scope="col">窗口内时长</th>
                <th scope="col">分段 / 报位</th>
                <th scope="col">质量标记</th>
                <th scope="col">操作</th>
              </tr>
            </thead>
            <tbody>
              <template v-for="visit in activityView.visits" :key="visit.visit_key">
                <tr>
                  <th scope="row">
                    <span>{{ dash(visit.ship_name) }}</span>
                    <small>#{{ visit.ship_id }}<template v-if="visit.mmsi"> · {{ visit.mmsi }}</template><template v-if="visit.ship_type"> · {{ visit.ship_type }}</template></small>
                    <small class="aa-mono">{{ visit.visit_key }}</small>
                  </th>
                  <td>
                    {{ visitStatusLabel(visit.status) }}
                    <small v-if="visit.started_before_window">窗口前已在区内</small>
                    <small v-else-if="visit.touches_window">与本窗口有交集</small>
                  </td>
                  <td class="aa-mono">{{ formatUtc(visit.first_inside_at) }}</td>
                  <td class="aa-mono">{{ formatUtc(visit.last_inside_at) }}</td>
                  <td>{{ formatSeconds(visit.observed_seconds) }}</td>
                  <td>{{ formatSeconds(visit.window_seconds) }}</td>
                  <td>{{ visit.segment_count }} 段 / {{ visit.fix_count }} 报位<small>未观测 {{ formatSeconds(visit.unobserved_gap_seconds) }}</small></td>
                  <td>
                    <template v-if="visit.flags.length">
                      <span v-for="flag in visit.flags" :key="flag" class="aa-chip aa-chip-warn">{{ flagLabel(flag) }}</span>
                    </template>
                    <span v-else class="aa-muted">无</span>
                  </td>
                  <td class="aa-actions-cell">
                    <button type="button" class="aa-btn aa-btn-s" @click="emit('locate-ship', visitLocateArgs(visit))">地图定位</button>
                    <button type="button" class="aa-btn aa-btn-s" @click="emit('focus-visit', visitFocusArgs(visit))">显示区间</button>
                    <button
                      type="button"
                      class="aa-btn aa-btn-s"
                      :aria-expanded="!!expandedVisits[visit.visit_key]"
                      :aria-controls="visitDetailId(visit.visit_key)"
                      @click="toggleVisit(visit.visit_key)"
                    >{{ expandedVisits[visit.visit_key] ? '收起明细' : '展开明细' }}</button>
                  </td>
                </tr>
                <tr v-if="expandedVisits[visit.visit_key]" :id="visitDetailId(visit.visit_key)" class="aa-detail-row">
                  <td colspan="9">
                    <div class="aa-detail">
                      <div class="aa-detail-grid">
                        <section aria-label="进入证据">
                          <h5>进入证据</h5>
                          <dl class="aa-facts">
                            <div><dt>是否观测到进入</dt><dd>{{ visit.entry.observed ? '是' : '否（不计入进入次数）' }}</dd></div>
                            <div><dt>事件时间</dt><dd class="aa-mono">{{ formatUtc(visit.entry.observed_at) }}<small>{{ eventWindowText(visit.entry.in_window) }}</small></dd></div>
                            <div><dt>证据括号</dt><dd>{{ bracketText(visit.entry.bracket_seconds) }}</dd></div>
                            <div><dt>区内报位（首点）</dt><dd class="aa-mono">{{ fixText(visit.entry.inside_fix) }}</dd></div>
                            <div><dt>区外报位（前一点）</dt><dd class="aa-mono">{{ fixText(visit.entry.outside_fix) }}</dd></div>
                            <div v-if="eventFlagLabels(visit.entry).length"><dt>证据标记</dt><dd><span v-for="label in eventFlagLabels(visit.entry)" :key="label" class="aa-chip aa-chip-warn">{{ label }}</span></dd></div>
                          </dl>
                        </section>
                        <section aria-label="离开证据">
                          <h5>离开证据</h5>
                          <dl class="aa-facts">
                            <div><dt>是否观测到离开</dt><dd>{{ visit.exit.observed ? '是' : '否（不计入离开次数）' }}</dd></div>
                            <div><dt>事件时间</dt><dd class="aa-mono">{{ formatUtc(visit.exit.observed_at) }}<small>{{ eventWindowText(visit.exit.in_window) }}</small></dd></div>
                            <div><dt>证据括号</dt><dd>{{ bracketText(visit.exit.bracket_seconds) }}</dd></div>
                            <div><dt>区内报位（末点）</dt><dd class="aa-mono">{{ fixText(visit.exit.inside_fix) }}</dd></div>
                            <div><dt>区外报位（后一点）</dt><dd class="aa-mono">{{ fixText(visit.exit.outside_fix) }}</dd></div>
                            <div v-if="eventFlagLabels(visit.exit).length"><dt>证据标记</dt><dd><span v-for="label in eventFlagLabels(visit.exit)" :key="label" class="aa-chip aa-chip-warn">{{ label }}</span></dd></div>
                          </dl>
                        </section>
                      </div>
                      <h5>轨迹分段（{{ visit.segments.length }} 段；gap/跳点区间不计入时长）</h5>
                      <table class="aa-table">
                        <caption>访问 {{ visit.visit_key }} 的分段起止与报位 id</caption>
                        <thead>
                          <tr>
                            <th scope="col">段</th>
                            <th scope="col">开始</th>
                            <th scope="col">结束</th>
                            <th scope="col">起始报位</th>
                            <th scope="col">结束报位</th>
                            <th scope="col">段时长</th>
                            <th scope="col">窗口内</th>
                            <th scope="col">报位数</th>
                          </tr>
                        </thead>
                        <tbody>
                          <tr v-for="segment in visit.segments" :key="segment.segment_no">
                            <th scope="row">{{ segment.segment_no }}</th>
                            <td class="aa-mono">{{ formatUtc(segment.start_at) }}</td>
                            <td class="aa-mono">{{ formatUtc(segment.end_at) }}</td>
                            <td class="aa-mono">#{{ dash(segment.start_fix_id) }}</td>
                            <td class="aa-mono">#{{ dash(segment.end_fix_id) }}</td>
                            <td>{{ formatSeconds(segment.seconds) }}</td>
                            <td>{{ formatSeconds(segment.in_window_seconds) }}</td>
                            <td>{{ segment.fix_count }}</td>
                          </tr>
                        </tbody>
                      </table>
                      <dl class="aa-facts">
                        <div><dt>前置状态</dt><dd>{{ priorStateLabel(visit.prior_state) }}</dd></div>
                        <div><dt>访问状态</dt><dd>{{ visitStatusLabel(visit.status) }}</dd></div>
                        <div><dt>质量标记</dt><dd>{{ visit.flags.length ? visit.flags.map(flagLabel).join('；') : '无' }}</dd></div>
                      </dl>
                    </div>
                  </td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
        <p v-else class="aa-muted">暂无访问明细。</p>
      </details>

      <details v-if="hasResult" class="aa-section aa-disclosure">
        <summary>查询详情</summary>
        <p v-if="resultContextText" class="aa-muted">{{ resultContextText }}</p>
        <dl class="aa-facts">
          <div><dt>状态</dt><dd>{{ statusLabel(resultMeta.status) }}</dd></div>
          <div><dt>区域</dt><dd>{{ dash(resultMeta.area.name) }}<span v-if="resultMeta.area.version"> · v{{ resultMeta.area.version }}</span>（{{ resultMeta.area.is_default ? '默认' : '圈选' }}）</dd></div>
          <div><dt>区域边界</dt><dd class="aa-mono">{{ boundsText(resultMeta.area.bounds) }}<span v-if="resultMeta.area.span_deg">（{{ formatSpan(resultMeta.area.span_deg) }}）</span></dd></div>
          <div v-if="resultMeta.area.area_id"><dt>区域编号</dt><dd class="aa-mono">{{ resultMeta.area.area_id }}</dd></div>
          <div><dt>算法</dt><dd>{{ dash(resultMeta.algorithm.name) }}<span v-if="resultMeta.algorithm.version"> v{{ resultMeta.algorithm.version }}</span></dd></div>
          <div v-if="coverageSummaryText"><dt>数据覆盖</dt><dd>{{ coverageSummaryText }}</dd></div>
          <div v-if="coverageWindowText"><dt>覆盖时间</dt><dd class="aa-mono">{{ coverageWindowText }}</dd></div>
          <div v-if="coverageNoteText"><dt>覆盖说明</dt><dd>{{ coverageNoteText }}</dd></div>
          <div v-if="areaBasisText"><dt>区域依据</dt><dd>{{ areaBasisText }}</dd></div>
          <template v-if="mode === 'snapshot' && !isNoData(snapshotView.status)">
            <div><dt>区外新鲜报位</dt><dd>{{ formatCount(snapshotView.summary.out_of_area_fresh_count) }}</dd></div>
            <div><dt>过期报位</dt><dd>{{ formatCount(snapshotView.summary.stale_fix_count) }}</dd></div>
            <div><dt>参与判定船舶</dt><dd>{{ formatCount(snapshotView.summary.evaluated_ship_count) }}</dd></div>
            <div><dt>新鲜度阈值</dt><dd>{{ formatSeconds(snapshotView.summary.freshness_seconds) }}</dd></div>
          </template>
          <template v-else-if="mode === 'activity' && !isNoData(activityView.status)">
            <div><dt>访问数</dt><dd>{{ formatCount(activityView.summary.visit_count) }}</dd></div>
            <div><dt>未观测间隔</dt><dd>{{ formatSeconds(activityView.summary.unobserved_gap_seconds) }}</dd></div>
            <div><dt>访问状态</dt><dd>完整 {{ formatCount(activityView.summary.complete_visit_count) }}、起点截断 {{ formatCount(activityView.summary.truncated_start_visit_count) }}、终点截断 {{ formatCount(activityView.summary.truncated_end_visit_count) }}、缺报中断 {{ formatCount(activityView.summary.interrupted_visit_count) }}、含质量标记 {{ formatCount(activityView.summary.uncertain_visit_count) }}</dd></div>
            <div><dt>前置状态未知</dt><dd>{{ formatCount(activityView.summary.prior_state_unknown_visit_count) }}</dd></div>
            <div><dt>边界近邻事件</dt><dd>{{ formatCount(activityView.summary.near_boundary_event_count) }}</dd></div>
          </template>
          <template v-else-if="mode === 'compare'">
            <div><dt>A 段覆盖</dt><dd>{{ periodCoverageText(compareView.a.coverage) }}</dd></div>
            <div><dt>B 段覆盖</dt><dd>{{ periodCoverageText(compareView.b.coverage) }}</dd></div>
            <div><dt>时长（A/B）</dt><dd>{{ formatDecimal(compareView.windows.a.length_hours, 1) }} / {{ formatDecimal(compareView.windows.b.length_hours, 1) }} 小时</dd></div>
          </template>
        </dl>
        <ul v-if="mode === 'compare' && compareView.comparability.warnings.length" class="aa-limits">
          <li v-for="(warning, index) in compareView.comparability.warnings" :key="index">{{ warning }}</li>
        </ul>
        <ul v-if="resultMeta.limitations.length" class="aa-limits">
          <li v-for="(item, index) in resultMeta.limitations" :key="index">{{ item }}</li>
        </ul>
      </details>
    </div>
  </aside>
</template>

<style scoped>
.aa-panel {
  display: flex;
  flex-direction: column;
  width: 100%;
  height: 100%;
  min-width: 0;
  min-height: 0;
  background: var(--panel);
  color: var(--ink);
  border-left: 1px solid var(--line);
}
.aa-head { display: flex; align-items: center; gap: 8px; flex: 0 0 auto; height: 48px; padding: 0 14px; border-bottom: 1px solid var(--line); }
.aa-head h2 { flex: 1; margin: 0; font-size: 13px; font-weight: 600; }
.aa-icon-btn { border: 1px solid var(--line); background: transparent; color: var(--muted); border-radius: var(--radius-s); width: 24px; height: 24px; cursor: pointer; }
.aa-icon-btn:hover, .aa-icon-btn:focus-visible { color: var(--ink); border-color: var(--accent); outline: 0; }
.aa-scroll { flex: 1 1 auto; min-height: 0; overflow-y: auto; overflow-x: hidden; padding: 10px 16px 24px; }
.aa-section { padding: 12px 0; border-bottom: 1px solid var(--line); }
.aa-section:last-child { border-bottom: 0; }
.aa-section h3 { margin: 0 0 4px; font-size: 14px; font-weight: 650; }
.aa-section h4 { margin: 12px 0 6px; font-size: 11px; font-weight: 600; color: var(--ink); }
.aa-section h5 { margin: 10px 0 4px; font-size: 11px; font-weight: 600; color: var(--muted); }
.aa-region { padding-top: 2px; }
.aa-region-head { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 4px 14px; }
.aa-region-head > strong { font-size: 13px; font-weight: 620; }
.aa-boundary-switch { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; cursor: pointer; min-height: 28px; }
.aa-boundary-switch input { margin: 0; accent-color: var(--accent); }
.aa-boundary-switch input:focus-visible { outline: 2px solid var(--accent); outline-offset: 3px; }
.aa-muted { margin: 4px 0; color: var(--muted); font-size: 12px; line-height: 1.5; overflow-wrap: anywhere; }
.aa-mono { font-family: Consolas, 'Courier New', monospace; font-variant-numeric: tabular-nums; }
.aa-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 8px; }
.aa-mode-row { padding-top: 10px; }
.aa-modes { display: flex; flex-wrap: wrap; gap: 6px; }
.aa-mode, .aa-btn {
  border: 1px solid var(--line);
  background: transparent;
  color: var(--ink);
  border-radius: var(--radius-s);
  padding: 5px 10px;
  font-size: 11px;
  cursor: pointer;
}
.aa-btn-s { padding: 3px 8px; font-size: 10px; }
.aa-mode:hover, .aa-btn:hover:not(:disabled) { border-color: var(--accent); }
.aa-mode.active { border-color: var(--accent); color: var(--accent); background: color-mix(in srgb, var(--accent) 12%, transparent); }
.aa-mode:focus-visible, .aa-btn:focus-visible, .aa-advanced summary:focus-visible, .aa-disclosure summary:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.aa-btn:disabled { opacity: .45; cursor: not-allowed; }
.aa-btn-primary { padding: 7px 18px; border-color: transparent; background: var(--control-strong); color: var(--on-accent); font-weight: 600; }
.aa-query { display: grid; gap: 10px; }
.aa-query-actions { margin-top: 0; }
.aa-time-fields { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 146px), 1fr)); gap: 5px 8px; min-width: 0; margin: 0; padding: 4px 8px 8px; border: 1px solid var(--line); border-radius: 8px; }
.aa-time-fields legend { padding: 0 4px; color: var(--muted); font-size: 12px; }
.aa-field { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.aa-field label { color: var(--muted); font-size: 12px; }
.aa-field input {
  background: var(--page);
  border: 1px solid var(--line);
  border-radius: var(--radius-s);
  color: var(--ink);
  padding: 5px 7px;
  font-size: 11px;
  font-family: inherit;
  width: 100%;
  min-width: 0;
}
.aa-field input:focus-visible { outline: 1px solid var(--accent); outline-offset: 0; }
.aa-advanced summary, .aa-disclosure summary { width: fit-content; color: var(--muted); font-size: 12px; cursor: pointer; }
.aa-advanced[open] > .aa-field { margin-top: 6px; }
.aa-coordinates[open] { flex-basis: 100%; }
.aa-notice { margin: 4px 0; color: var(--accent); font-size: 10px; }
.aa-error { margin: 4px 0; color: var(--danger); font-size: 11px; overflow-wrap: anywhere; }
.aa-warn { margin: 6px 0; color: var(--warn); font-size: 10px; line-height: 1.6; }
.aa-stale { margin: 6px 0; padding: 6px 8px; border: 1px solid var(--warn); border-radius: var(--radius-s); color: var(--warn); font-size: 10px; line-height: 1.6; }
.aa-empty { margin: 6px 0; padding: 8px; background: var(--wash); border-radius: var(--radius-s); color: var(--ink); font-size: 11px; line-height: 1.6; }
.aa-chip { display: inline-block; margin: 0 3px 2px 0; padding: 1px 6px; border: 1px solid var(--line); border-radius: 999px; font-size: 9px; color: var(--muted); white-space: nowrap; }
.aa-chip-ok { border-color: var(--ok); color: var(--ok); }
.aa-chip-warn { border-color: var(--warn); color: var(--warn); }
.aa-chip-empty { border-color: var(--line); color: var(--subtle); }
.aa-facts { margin: 6px 0; display: flex; flex-direction: column; gap: 4px; }
.aa-facts > div { display: flex; gap: 8px; font-size: 10px; }
.aa-facts dt { flex: 0 0 96px; color: var(--muted); }
.aa-facts dd { flex: 1; margin: 0; min-width: 0; overflow-wrap: anywhere; }
.aa-facts dd small { display: block; color: var(--muted); }
.aa-compare-windows dt { flex: 0 0 auto; }
.aa-compare-windows > div { font-size: 12px; }
.aa-metrics { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 102px), 1fr)); gap: 8px; margin: 8px 0; }
.aa-metrics > div { padding: 8px 10px; border: 1px solid var(--line); border-radius: 8px; }
.aa-metrics dt { font-size: 12px; color: var(--muted); }
.aa-metrics dd { margin: 2px 0 0; color: var(--ink); font-size: 20px; font-weight: 650; font-variant-numeric: tabular-nums; }
.aa-metrics dd span { font-size: 12px; font-weight: 400; color: var(--muted); }
.aa-sr-only { position: absolute; width: 1px; height: 1px; padding: 0; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
.aa-limits { margin: 4px 0 0; padding-left: 16px; color: var(--muted); font-size: 10px; line-height: 1.6; }
.aa-limits li { overflow-wrap: anywhere; }
.aa-table-wrap { max-width: 100%; overflow-x: auto; margin-top: 6px; border: 1px solid var(--line); border-radius: var(--radius-s); }
.aa-table-wrap:focus-visible { outline: 1px solid var(--accent); outline-offset: 1px; }
.aa-table { width: 100%; min-width: max-content; border-collapse: collapse; font-size: 10px; font-variant-numeric: tabular-nums; }
.aa-table caption { padding: 6px 8px; text-align: left; color: var(--muted); font-size: 10px; }
.aa-table th, .aa-table td { padding: 5px 8px; border-bottom: 1px solid var(--line); text-align: left; vertical-align: top; white-space: nowrap; }
.aa-table thead th { position: sticky; top: 0; background: var(--wash); color: var(--muted); z-index: 1; }
.aa-table tbody th { font-weight: 600; }
.aa-table tbody th small { display: block; color: var(--muted); font-weight: 400; }
.aa-table tbody tr:hover { background: var(--wash); }
.aa-actions-cell { display: flex; flex-wrap: wrap; gap: 4px; }
.aa-detail-row td { background: var(--page); white-space: normal; }
.aa-detail { padding: 6px 2px; }
.aa-detail-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 8px 16px; }
.aa-daily-group { margin-top: 8px; }
.aa-chart-block { margin-top: 10px; }
.aa-chart { width: 100%; height: 200px; }
@media (max-width: 640px) {
  .aa-scroll { padding: 8px 10px 24px; }
  .aa-facts dt { flex-basis: 80px; }
  .aa-compare-windows dt { flex-basis: auto; }
  .aa-chart { height: 170px; }
}
@media (prefers-reduced-motion: reduce) {
  .aa-panel * { transition: none !important; animation: none !important; }
}
</style>
