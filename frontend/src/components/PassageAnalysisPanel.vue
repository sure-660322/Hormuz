<script setup lang="ts">
import { useChartColors } from '../composables/useChartColors'
import AnalysisShipTypeFilter from './AnalysisShipTypeFilter.vue'
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import * as echarts from 'echarts/core'
import { BarChart } from 'echarts/charts'
import { GridComponent, TooltipComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import type { ComposeOption } from 'echarts/core'
import type { BarSeriesOption } from 'echarts/charts'
import type { GridComponentOption, TooltipComponentOption } from 'echarts/components'
import {
  dateWindow, offsetLabel, passageBounds, passageDurationDays, passageObservationTime,
  passageOffset, passageWindowLabel, restorePassageWindow,
} from '../domain/passageWindow'
import {
  describeApiError,
  fetchPassageCompare,
  fetchPassageEvidence,
  fetchPassageMeta,
  fetchPassageStatistics,
  type AgentAnalysisAction,
  type AgentMapAction,
  type ApiDailyStats,
  type ApiPassageCompare,
  type ApiPassageEvidence,
  type ApiPassageMeta,
  type ApiPassageStatistics,
} from '../api'

echarts.use([BarChart, GridComponent, TooltipComponent, CanvasRenderer])

type ChartOption = ComposeOption<BarSeriesOption | GridComponentOption | TooltipComponentOption>

const props = defineProps<{
  // 证据→地图联动复用智能体地图动作执行器（App.vue 注入）。
  executeMapAction: (action: AgentMapAction, signal: AbortSignal) => Promise<{ message: string; outcome: 'ok' | 'error' | 'cancelled' }>
  // 智能体「查看通行分析」动作：恢复该次调用的条件与结果（一次性，置 null 忽略）。
  restore: AgentAnalysisAction | null
}>()

const DIRECTIONS = [
  { value: '', label: '全部方向' },
  { value: 'inbound', label: '入湾（东→西）' },
  { value: 'outbound', label: '出湾（西→东）' },
] as const

const DAY_STATUS_LABEL: Record<string, string> = {
  ok: '正常',
  zero: '有效零结果',
  partial: '含不确定候选',
  no_observation: '无观测',
}

const METRIC_LABEL: Record<string, string> = {
  passage_count: '确定通行次数',
  unique_ship_count: '去重艘数',
  inbound_count: '入湾次数',
  outbound_count: '出湾次数',
  uncertain_candidate_count: '不确定候选',
}

// ------------------------------------------------------------- 查询条件
const mode = ref<'single' | 'compare'>('single')
const singleWindow = ref(dateWindow('2026-02-26', '2026-02-27'))
const aWindow = ref(dateWindow('2026-02-25', '2026-02-27'))
const bWindow = ref(dateWindow('2026-02-28', '2026-03-02'))
const datesTouched = ref(false)
function markDateEdit(event: Event) {
  if (event.target instanceof HTMLInputElement && ['date', 'datetime-local'].includes(event.target.type)) datesTouched.value = true
}
const direction = ref<'' | 'inbound' | 'outbound'>('')
const selectedTypes = ref<string[]>([])
const restoreAllTypes = ref(false)
const meta = ref<ApiPassageMeta | null>(null)
const metaError = ref('')

const typeOptions = computed(() => meta.value?.ship_type_options ?? [])
const allTypeValues = computed(() => typeOptions.value.map(option => option.value))
const allTypesSelected = computed(() => allTypeValues.value.length > 0 && allTypeValues.value.every(value => selectedTypes.value.includes(value)))
const canQueryTypes = computed(() => !typeOptions.value.length || selectedTypes.value.length > 0)

// ------------------------------------------------------------- 结果状态
const loading = ref(false)
const error = ref('')
const singleResult = ref<ApiPassageStatistics | null>(null)
const compareResult = ref<ApiPassageCompare | null>(null)
// 结果与条件的绑定：展示统计摘要时必须连同发起条件一起，防止旧响应覆盖新条件。
const resultStamp = ref<{ key: string; at: number } | null>(null)
let requestController: AbortController | null = null
let requestSeq = 0

function currentConditionsKey(): string {
  const windows = mode.value === 'single' ? [singleWindow.value] : [aWindow.value, bWindow.value]
  return JSON.stringify([mode.value, ...windows.map(passageBounds), direction.value, spec().ship_types?.sort() ?? null])
}

function spec() {
  const ship_types = selectedTypes.value.length && !allTypesSelected.value ? [...selectedTypes.value] : null
  return { ship_types, direction: direction.value || null }
}

async function runQuery() {
  if (!canQueryTypes.value) return
  const compare = mode.value === 'compare'
  const first = passageBounds(compare ? aWindow.value : singleWindow.value)
  const second = compare ? passageBounds(bWindow.value) : null
  if (!first || (compare && !second)) { error.value = '请选择完整的查询时段。'; return }
  const days = [first, ...(second ? [second] : [])].map(({ start, end }) => passageDurationDays(start, end))
  if (days.some((value) => value <= 0 || !Number.isFinite(value))) {
    error.value = '请检查查询时段的起止顺序。'
    return
  }
  if (days.some((value) => value > 7)) { error.value = '每个时段最长 7 天。'; return }
  requestController?.abort()
  const controller = new AbortController()
  requestController = controller
  const seq = ++requestSeq
  const key = currentConditionsKey()
  loading.value = true
  error.value = ''
  evidence.value = null
  evidenceError.value = ''
  try {
    if (!second) {
      const result = await fetchPassageStatistics(first.start, first.end, spec(), controller.signal)
      if (seq !== requestSeq) return
      singleResult.value = result
      compareResult.value = null
    } else {
      const result = await fetchPassageCompare(
        first.start, first.end, second.start, second.end,
        spec(), controller.signal)
      if (seq !== requestSeq) return
      compareResult.value = result
      singleResult.value = null
    }
    if (!evidenceOptions.value.some((option) => option.value === evidenceDay.value)) {
      resultStamp.value = null
      evidenceDay.value = compare ? evidenceOptions.value.find((option) => option.value.startsWith('b:'))?.value ?? '' : ''
    }
    resultStamp.value = { key, at: Date.now() }
    await nextEvidencePage(1)
  } catch (e) {
    if (seq === requestSeq && !controller.signal.aborted) {
      error.value = describeApiError(e, '通行统计查询失败')
      singleResult.value = null
      compareResult.value = null
    }
  } finally {
    if (seq === requestSeq) { loading.value = false; requestController = null }
  }
}

function cancelQuery() {
  requestSeq++
  requestController?.abort()
  requestController = null
  loading.value = false
}

function restoreSingleFromSummary(summary: Record<string, unknown>, startAt: string, endAt: string): ApiPassageStatistics {
  return {
    status: (summary.status as ApiPassageStatistics['status']) ?? 'ok',
    start_at: startAt,
    end_at: endAt,
    requested_days: passageDurationDays(startAt, endAt),
    ship_types: (summary.ship_types as string[] | null) ?? null,
    direction: (summary.direction as string | null) ?? null,
    daily: (summary.daily as ApiDailyStats[]) ?? [],
    window: summary.window as ApiPassageStatistics['window'],
    determination_version: String(summary.determination_version ?? ''),
    schema_version: '4',
    data_source: 'nnu_ais',
    limitations: (summary.limitations as string[]) ?? [],
  }
}

function restoreCompareFromSummary(summary: Record<string, unknown>, aStart: string, aEnd: string, bStart: string, bEnd: string): ApiPassageCompare {
  const period = (value: unknown, startAt: string, endAt: string): ApiPassageStatistics => {
    const record = (value ?? {}) as Record<string, unknown>
    return {
      status: (record.status as ApiPassageStatistics['status']) ?? 'ok',
      start_at: startAt,
      end_at: endAt,
      requested_days: passageDurationDays(startAt, endAt), ship_types: null, direction: null,
      daily: (record.daily as ApiPassageStatistics['daily']) ?? [],
      window: record.window as ApiPassageStatistics['window'],
      determination_version: String(summary.determination_version ?? ''),
      schema_version: '4', data_source: 'nnu_ais', limitations: (summary.limitations as string[]) ?? [],
    }
  }
  const a = period(summary.a_period, aStart, aEnd)
  const b = period(summary.b_period, bStart, bEnd)
  return {
    status: (summary.status as ApiPassageCompare['status']) ?? 'ok',
    ship_types: (summary.ship_types as string[] | null) ?? null,
    direction: (summary.direction as string | null) ?? null,
    a, b,
    metrics: (summary.metrics as ApiPassageCompare['metrics']) ?? [],
    a_period_days: a.requested_days, b_period_days: b.requested_days,
    a_avg_passages_per_day: Number(summary.a_avg_passages_per_day ?? 0),
    b_avg_passages_per_day: Number(summary.b_avg_passages_per_day ?? 0),
    windows_overlap: Boolean(summary.windows_overlap),
    comparability_notes: (summary.comparability_notes as string[]) ?? [],
    determination_version: String(summary.determination_version ?? ''),
  }
}

// ------------------------------------------------------------- 证据明细
const evidence = ref<ApiPassageEvidence | null>(null)
const evidenceError = ref('')
const evidenceDay = ref('')
const evidencePage = ref(1)
const includeUncertain = ref(false)
const mapMessage = ref('')
const mapBusyKey = ref('')
let evidenceSeq = 0
const evidenceOptions = computed(() => {
  if (!compareResult.value) {
    return (singleResult.value?.daily ?? []).map((day) => ({ value: day.day, label: `${day.day}（${DAY_STATUS_LABEL[day.status]}）` }))
  }
  const { a, b } = compareResult.value
  return ([['a', a], ['b', b]] as const).flatMap(([period, result]) => result.daily.map((day) => ({
    value: `${period}:${day.day}`, label: `${period.toUpperCase()} 段 ${day.day}（${DAY_STATUS_LABEL[day.status]}）`,
  })))
})

// ------------------------------------------------------------- 恢复（智能体交接）
// 首次挂载时 restore 可能已就位，立即监听以完成首帧回填。
watch(() => props.restore, (action) => {
  if (!action) return
  const query = action.query
  cancelQuery()
  resultStamp.value = null
  evidenceSeq++
  evidence.value = null
  evidenceError.value = ''
  evidenceDay.value = ''
  error.value = ''
  singleResult.value = null
  compareResult.value = null
  mode.value = query.mode
  // 方向兼容门线侧别别名（east_to_west=入湾 / west_to_east=出湾），后端已规范为 inbound/outbound。
  const rawDirection = query.direction as string | undefined
  direction.value = rawDirection === 'inbound' || rawDirection === 'east_to_west'
    ? 'inbound'
    : rawDirection === 'outbound' || rawDirection === 'west_to_east' ? 'outbound' : ''
  restoreAllTypes.value = query.ship_types == null
  selectedTypes.value = query.ship_types ? [...query.ship_types] : [...allTypeValues.value]
  if (query.mode === 'single') {
    const { start_at: start, end_at: end } = query
    if (!start || !end) return
    singleWindow.value = restorePassageWindow(start, end)
    if (action.summary?.window) singleResult.value = restoreSingleFromSummary(action.summary, start, end)
  } else {
    const { a_start_at: aStart, a_end_at: aEnd, b_start_at: bStart, b_end_at: bEnd } = query
    if (!aStart || !aEnd || !bStart || !bEnd) return
    aWindow.value = restorePassageWindow(aStart, aEnd)
    bWindow.value = restorePassageWindow(bStart, bEnd)
    if (action.summary && Array.isArray(action.summary.metrics)) {
      compareResult.value = restoreCompareFromSummary(action.summary, aStart, aEnd, bStart, bEnd)
      evidenceDay.value = evidenceOptions.value.find((option) => option.value.startsWith('b:'))?.value ?? ''
    }
  }
  if (singleResult.value || compareResult.value) {
    resultStamp.value = { key: currentConditionsKey(), at: Date.now() }
    void nextEvidencePage(1)
  }
}, { immediate: true })

function activeQueryWindow(): { start: string; end: string } | null {
  if (singleResult.value) return { start: singleResult.value.start_at, end: singleResult.value.end_at }
  if (compareResult.value && evidenceDay.value) {
    const period = evidenceDay.value.startsWith('a:') ? compareResult.value.a : compareResult.value.b
    return { start: period.start_at, end: period.end_at }
  }
  return null
}

const evidenceOffset = computed(() => passageOffset(activeQueryWindow()?.start ?? ''))

async function nextEvidencePage(page: number) {
  const window = activeQueryWindow()
  const key = resultStamp.value?.key
  if (!window || key !== currentConditionsKey()) return
  const seq = ++evidenceSeq
  evidencePage.value = page
  evidenceError.value = ''
  try {
    const result = await fetchPassageEvidence(window.start, window.end, {
      day: evidenceDay.value.split(':').at(-1) || undefined,
      ship_types: spec().ship_types,
      direction: spec().direction,
      include_uncertain: includeUncertain.value,
      page,
      page_size: 10,
    })
    if (seq !== evidenceSeq || key !== currentConditionsKey()) return
    evidence.value = result
  } catch (e) {
    if (seq !== evidenceSeq || key !== currentConditionsKey()) return
    evidenceError.value = describeApiError(e, '证据明细加载失败')
    evidence.value = null
  }
}

watch([evidenceDay, includeUncertain], () => { if (resultStamp.value) void nextEvidencePage(1) }, { flush: 'sync' })

async function showEvidenceOnMap(item: ApiPassageEvidence['items'][number]) {
  const window = activeQueryWindow()
  if (!window) return
  mapMessage.value = ''
  mapBusyKey.value = item.stable_key
  // 证据时段：完成观测时间前后各 6 小时，裁剪到查询窗口内；与地图回放时段分别标明。
  const completionMs = Date.parse(item.observed_completion_at)
  const startMs = Math.max(Date.parse(window.start), completionMs - 6 * 3600_000)
  const endMs = Math.min(Date.parse(window.end), completionMs + 6 * 3600_000)
  const controller = new AbortController()
  try {
    const result = await props.executeMapAction({
      type: 'ship_track', trigger: 'suggested', ship_id: item.ship_id,
      start_at: new Date(startMs).toISOString(), end_at: new Date(endMs).toISOString(),
      source: 'nnu_ais', window_source: '通行分析证据时段（非回放时段）', clamp_to_coverage: true,
    }, controller.signal)
    mapMessage.value = result.message
  } catch (e) {
    mapMessage.value = describeApiError(e, '地图加载失败')
  } finally {
    mapBusyKey.value = ''
  }
}

// ------------------------------------------------------------- 图表
const chartColors = useChartColors()
const chartEl = ref<HTMLElement | null>(null)
let chart: ReturnType<typeof echarts.init> | null = null
let resizeObserver: ResizeObserver | null = null

function singleSeries(): { option: ChartOption; empty: boolean } {
  const daily = singleResult.value?.daily ?? []
  const empty = daily.every((day) => day.status === 'no_observation')
  return {
    empty,
    option: {
      animation: false,
      grid: { top: 24, right: 16, bottom: 24, left: 40 },
      tooltip: {
        trigger: 'axis',
        formatter: (params) => {
          const list = (Array.isArray(params) ? params : [params]) as unknown as Array<{ dataIndex: number }>
          const day = daily[list[0]?.dataIndex ?? 0]
          if (!day) return ''
          return [
            `${day.day} ${offsetLabel(passageOffset(singleResult.value?.start_at ?? ''))}`,
            `确定通行 <b>${day.passage_count}</b> 次 · 去重 <b>${day.unique_ship_count}</b> 艘`,
            `入湾 ${day.inbound_count} · 出湾 ${day.outbound_count} · 候选 ${day.uncertain_candidate_count}`,
            `状态：${DAY_STATUS_LABEL[day.status] ?? day.status}`,
          ].join('<br/>')
        },
      },
      xAxis: { type: 'category', data: daily.map((day) => day.day.slice(5)), axisLabel: { color: chartColors.value.label, fontSize: 10 } },
      yAxis: { type: 'value', minInterval: 1, axisLabel: { color: chartColors.value.label, fontSize: 10 }, splitLine: { lineStyle: { color: chartColors.value.grid } } },
      series: [{
        type: 'bar', name: '确定通行次数', barMaxWidth: 28,
        data: daily.map((day) => day.passage_count),
        itemStyle: {
          color: (params) => {
            const status = daily[params.dataIndex]?.status
            if (status === 'no_observation') return '#3a4552'
            if (status === 'zero') return '#5b6b7d'
            return '#5AA2E8'
          },
        },
      }],
    },
  }
}

function compareSeries(): { option: ChartOption; empty: boolean } {
  const a = compareResult.value?.a.daily ?? []
  const b = compareResult.value?.b.daily ?? []
  const count = Math.max(a.length, b.length)
  const empty = count === 0
  const axis = Array.from({ length: count }, (_, index) => `第${index + 1}天`)
  return {
    empty,
    option: {
      animation: false,
      grid: { top: 24, right: 16, bottom: 24, left: 40 },
      tooltip: {
        trigger: 'axis',
        formatter: (params) => {
          const list = (Array.isArray(params) ? params : [params]) as unknown as Array<{ seriesIndex: number; dataIndex: number }>
          const index = list[0]?.dataIndex ?? 0
          const lines = [`按各自窗口第 ${index + 1} 天对齐（两期不一定同时发生）`]
          for (const point of list) {
            const day = point.seriesIndex === 0 ? a[index] : b[index]
            const label = point.seriesIndex === 0 ? 'A 期' : 'B 期'
            const startAt = (point.seriesIndex === 0 ? compareResult.value?.a : compareResult.value?.b)?.start_at
            lines.push(day
              ? `${label} <b>${day.passage_count}</b> 次（${day.day} ${offsetLabel(passageOffset(startAt ?? ''))}）`
              : `${label} 无该日`)
          }
          return lines.join('<br/>')
        },
      },
      xAxis: { type: 'category', data: axis, axisLabel: { color: chartColors.value.label, fontSize: 10 } },
      yAxis: { type: 'value', minInterval: 1, axisLabel: { color: chartColors.value.label, fontSize: 10 }, splitLine: { lineStyle: { color: chartColors.value.grid } } },
      series: [
        { type: 'bar', name: 'A 期', barMaxWidth: 20, itemStyle: { color: '#5AA2E8' }, data: a.map((day) => day.passage_count) },
        { type: 'bar', name: 'B 期', barMaxWidth: 20, itemStyle: { color: '#E8B14E' }, data: b.map((day) => day.passage_count) },
      ],
    },
  }
}

function renderChart() {
  if (!chartEl.value) return
  const built = singleResult.value ? singleSeries() : compareSeries()
  if (chart?.getDom() !== chartEl.value) {
    chart?.dispose()
    chart = echarts.init(chartEl.value)
    resizeObserver?.disconnect()
    resizeObserver?.observe(chartEl.value)
  }
  chart.setOption(built.option, { replaceMerge: ['series', 'xAxis', 'yAxis'] })
}

watch([singleResult, compareResult, mode, chartColors], async () => {
  await nextTick()
  if (chartEl.value) renderChart()
})

function resizeChart() {
  if (!chartEl.value) return
  if (!chart) { chart = echarts.init(chartEl.value); renderChart() }
  else chart.resize()
}

// ------------------------------------------------------------- 元数据
onMounted(() => {
  resizeObserver = new ResizeObserver(resizeChart)
  if (chartEl.value) resizeObserver.observe(chartEl.value)
  void fetchPassageMeta()
    .then((result) => {
      meta.value = result
      // issue #47：元数据到达晚于智能体回填时，不得用默认条件覆盖已恢复的条件与结果。
      if (props.restore) {
        if (restoreAllTypes.value) selectedTypes.value = [...allTypeValues.value]
        return
      }
      if (resultStamp.value) return
      selectedTypes.value = result.ship_type_options.map((option) => option.value)
      const sevenDay = result.coverage.filter((batch) => batch.kind === 'seven_day_batch')
      if (sevenDay.length) {
        const starts = sevenDay.map((batch) => batch.coverage_start).filter((value): value is string => !!value).sort()
        const ends = sevenDay.map((batch) => batch.coverage_end).filter((value): value is string => !!value).sort()
        if (starts.length && ends.length && !datesTouched.value) {
          // coverage 为含首尾时刻；首日常为部分日窗（如 02-24T16:00 起），
          // 默认窗口取首日起 7 个含首尾 UTC 日，避免超后端 7 天上限。
          const firstMs = Date.parse(starts[0]!)
          const first = new Date(firstMs).toISOString().slice(0, 10)
          const capped = new Date(firstMs + 6 * 86400_000).toISOString().slice(0, 10)
          const lastInstantDay = new Date(Date.parse(ends.at(-1)!)).toISOString().slice(0, 10)
          const last = capped < lastInstantDay ? capped : lastInstantDay
          singleWindow.value = dateWindow(first, last)
          aWindow.value = dateWindow(first, new Date(firstMs + 2 * 86400_000).toISOString().slice(0, 10))
          bWindow.value = dateWindow(new Date(Date.parse(`${last}T00:00:00Z`) - 2 * 86400_000).toISOString().slice(0, 10), last)
        }
      }
    })
    .catch((e) => { metaError.value = describeApiError(e, '元数据加载失败') })
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
  chart?.dispose()
  chart = null
  requestController?.abort()
})

// ------------------------------------------------------------- 展示辅助
const summaryCards = computed(() => {
  const window = singleResult.value?.window
  if (!window) return []
  return [
    { label: '确定通行次数', value: window.passage_count },
    { label: '去重艘数（全窗）', value: window.unique_ship_count },
    { label: '入湾次数', value: window.inbound_count },
    { label: '出湾次数', value: window.outbound_count },
    { label: '不确定候选', value: window.uncertain_candidate_count },
  ]
})

const noObservationDays = computed(() => {
  if (singleResult.value) return singleResult.value.daily.filter((day) => day.status === 'no_observation').length
  if (compareResult.value)
    return [...compareResult.value.a.daily, ...compareResult.value.b.daily].filter((day) => day.status === 'no_observation').length
  return 0
})

const activeLimitations = computed<string[]>(() => {
  if (singleResult.value) return singleResult.value.limitations
  if (compareResult.value) return [...compareResult.value.a.limitations, ...compareResult.value.b.limitations]
    .filter((item, index, list) => list.indexOf(item) === index)
  return []
})

function formatRate(value: number | null): string {
  return value === null ? '—' : `${value > 0 ? '+' : ''}${(value * 100).toFixed(1)}%`
}

function formatFix(fix: { recorded_at: string; longitude: number; latitude: number }): string {
  return `${passageObservationTime(fix.recorded_at, evidenceOffset.value)} · ${fix.longitude.toFixed(2)}°E ${fix.latitude.toFixed(2)}°N`
}
</script>

<template>
  <section class="passage-analysis" aria-label="通行分析">
    <div class="analysis-controls" @input="markDateEdit">
      <div class="mode-switch segmented" role="group" aria-label="分析模式">
        <button :class="{ active: mode === 'single' }" :aria-pressed="mode === 'single'" @click="mode = 'single'">单时段</button>
        <button :class="{ active: mode === 'compare' }" :aria-pressed="mode === 'compare'" @click="mode = 'compare'">A/B 比较</button>
      </div>
      <div v-if="mode === 'single'" class="date-row">
        <label>开始（{{ offsetLabel(singleWindow.offset) }}）<input v-model="singleWindow.start" :type="singleWindow.timed ? 'datetime-local' : 'date'" step="any" required /></label>
        <label>结束（{{ singleWindow.timed ? '时刻不含' : '含当天' }}）<input v-model="singleWindow.end" :type="singleWindow.timed ? 'datetime-local' : 'date'" step="any" required /></label>
      </div>
      <div v-else class="date-row">
        <fieldset><legend>A 段（{{ offsetLabel(aWindow.offset) }}）</legend>
          <input v-model="aWindow.start" aria-label="A 段开始" :type="aWindow.timed ? 'datetime-local' : 'date'" step="any" required />
          <span>至</span><input v-model="aWindow.end" :aria-label="aWindow.timed ? 'A 段结束时刻（不含）' : 'A 段结束日期（含当天）'" :type="aWindow.timed ? 'datetime-local' : 'date'" step="any" required />
        </fieldset>
        <fieldset><legend>B 段（{{ offsetLabel(bWindow.offset) }}）</legend>
          <input v-model="bWindow.start" aria-label="B 段开始" :type="bWindow.timed ? 'datetime-local' : 'date'" step="any" required />
          <span>至</span><input v-model="bWindow.end" :aria-label="bWindow.timed ? 'B 段结束时刻（不含）' : 'B 段结束日期（含当天）'" :type="bWindow.timed ? 'datetime-local' : 'date'" step="any" required />
        </fieldset>
      </div>
      <label class="direction-select">方向
        <select v-model="direction">
          <option v-for="item in DIRECTIONS" :key="item.value" :value="item.value">{{ item.label }}</option>
        </select>
      </label>
      <AnalysisShipTypeFilter v-model="selectedTypes" :options="typeOptions" />
      <p v-if="metaError" class="analysis-note error" role="status">{{ metaError }}</p>
      <div class="query-row">
        <button class="primary" type="button" :disabled="loading || !canQueryTypes" @click="runQuery">
          {{ loading ? '查询中…' : '查询' }}
        </button>
        <button v-if="loading" type="button" @click="cancelQuery">取消</button>
        <p v-if="!canQueryTypes" class="analysis-note" role="status">请选择船型。</p>
      </div>
    </div>

    <p v-if="error" class="analysis-note error" role="alert">{{ error }}</p>
    <p v-if="resultStamp && resultStamp.key !== currentConditionsKey()" class="analysis-note" role="status">条件已修改，显示上次结果。</p>

    <div v-if="singleResult" class="analysis-result">
      <p class="analysis-note">{{ passageWindowLabel(singleResult.start_at, singleResult.end_at) }}</p>
      <p v-if="singleResult.status === 'no_data'" class="analysis-note" role="status">时段内无门线观测。</p>
      <div v-else class="summary-cards">
        <div v-for="card in summaryCards" :key="card.label" class="summary-card">
          <strong>{{ card.value }}</strong><span>{{ card.label }}</span>
        </div>
      </div>
      <div v-if="singleResult.status !== 'no_data'" ref="chartEl" class="analysis-chart" role="img" aria-label="按日通行次数柱状图"></div>
    </div>

    <div v-if="compareResult" class="analysis-result">
      <p class="analysis-note">
        A 段 {{ passageWindowLabel(compareResult.a.start_at, compareResult.a.end_at) }} · {{ Number(compareResult.a_period_days.toFixed(2)) }} 天，日均 {{ compareResult.a_avg_passages_per_day.toFixed(2) }} 次<br />
        B 段 {{ passageWindowLabel(compareResult.b.start_at, compareResult.b.end_at) }} · {{ Number(compareResult.b_period_days.toFixed(2)) }} 天，日均 {{ compareResult.b_avg_passages_per_day.toFixed(2) }} 次
      </p>
      <table class="compare-table">
        <thead><tr><th>指标</th><th>A 段</th><th>B 段</th><th>差值</th><th>变化率</th></tr></thead>
        <tbody>
          <tr v-for="metric in compareResult.metrics" :key="metric.metric">
            <td>{{ METRIC_LABEL[metric.metric] ?? metric.metric }}</td>
            <td>{{ metric.a_value }}</td><td>{{ metric.b_value }}</td>
            <td>{{ metric.delta > 0 ? '+' + metric.delta : metric.delta }}</td>
            <td :title="metric.change_rate === null ? 'A 段为零，无法计算变化率' : undefined">{{ formatRate(metric.change_rate) }}</td>
          </tr>
        </tbody>
      </table>
      <div ref="chartEl" class="analysis-chart" role="img" aria-label="两期按日通行次数对比柱状图"></div>
      <p v-if="compareResult.windows_overlap" class="analysis-note">A/B 时段有重叠。</p>
    </div>
    <p v-if="noObservationDays && singleResult?.status !== 'no_data'" class="analysis-note">{{ noObservationDays }} 天无门线观测。</p>

    <details v-if="singleResult?.window.passage_count || singleResult?.window.uncertain_candidate_count || compareResult" class="analysis-disclosure">
      <summary>通行证据</summary>
      <div class="evidence-block">
      <div class="evidence-head">
        <label>
          <select v-model="evidenceDay" aria-label="证据日期">
            <option v-if="singleResult" value="">全部日期</option>
            <option v-for="day in evidenceOptions" :key="day.value" :value="day.value">{{ day.label }}</option>
          </select>
        </label>
        <label><input v-model="includeUncertain" type="checkbox" />含不确定候选</label>
      </div>
      <p v-if="evidenceError" class="analysis-note error" role="alert">{{ evidenceError }}</p>
      <p v-else-if="evidence" class="analysis-note">
        确定通行 {{ evidence.confirmed_count }} 次{{ evidence.uncertain_candidate_count ? `，不确定候选 ${evidence.uncertain_candidate_count} 条` : '' }}
        · 第 {{ evidence.page }}/{{ evidence.page_count || 1 }} 页
        <template v-if="evidence.matched_count > evidence.returned_count">
          <button type="button" :disabled="evidencePage <= 1" @click="nextEvidencePage(evidencePage - 1)">上一页</button>
          <button type="button" :disabled="evidencePage >= evidence.page_count" @click="nextEvidencePage(evidencePage + 1)">下一页</button>
        </template>
      </p>
      <div v-if="evidence?.items.length" class="evidence-scroll" role="region" aria-label="通行证据表" tabindex="0">
      <table class="evidence-table">
        <thead><tr><th>船舶</th><th>方向</th><th>起始侧报位</th><th>完成侧报位</th><th>地图</th></tr></thead>
        <tbody>
          <tr v-for="item in evidence.items" :key="item.stable_key" :class="{ uncertain: item.uncertain }">
            <td :title="`船舶 ID ${item.ship_id}`">{{ item.ship_name ?? '—' }}</td>
            <td>{{ item.direction === 'east_to_west' ? '入湾' : '出湾' }}</td>
            <td>{{ formatFix(item.start_fix) }}</td>
            <td>{{ formatFix(item.completion_fix) }}</td>
            <td>
              <button type="button" :disabled="mapBusyKey === item.stable_key" @click="showEvidenceOnMap(item)">
                {{ mapBusyKey === item.stable_key ? '加载中…' : '查看轨迹' }}
              </button>
            </td>
          </tr>
        </tbody>
      </table>
      </div>
      <p v-else-if="evidence" class="analysis-note">
        {{ evidence.confirmed_count === 0 && evidence.uncertain_candidate_count > 0 ? '仅有不确定候选，勾选「含不确定候选」查看。' : '该筛选条件下没有确定通行证据。' }}
      </p>
      <p v-if="mapMessage" class="analysis-note" role="status">{{ mapMessage }}</p>
      </div>
    </details>

    <details v-if="singleResult || compareResult" class="analysis-disclosure">
      <summary>统计口径</summary>
      <ul>
        <li v-for="item in activeLimitations" :key="item">{{ item }}</li>
        <li v-for="note in compareResult?.comparability_notes ?? []" :key="note">{{ note }}</li>
      </ul>
    </details>
  </section>
</template>

<style scoped>
.passage-analysis { display: flex; flex-direction: column; gap: 12px; }
.analysis-controls { display: flex; flex-direction: column; gap: 10px; }
.mode-switch { display: inline-flex; gap: var(--space-1); width: fit-content; }
.mode-switch button { padding: 6px 14px; background: transparent; color: var(--ink); border: 0; cursor: pointer; font-size: 13px; }
.date-row { display: flex; flex-wrap: wrap; gap: 10px 18px; align-items: center; }
.date-row label, .direction-select { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); }
.date-row fieldset { display: inline-flex; flex-wrap: wrap; min-width: 0; align-items: center; gap: 6px; border: 1px solid var(--line); border-radius: 8px; padding: 6px 10px; }
.date-row legend { font-size: 11px; color: var(--muted); padding: 0 4px; }
.passage-analysis input[type="date"], .passage-analysis input[type="datetime-local"], .passage-analysis select {
  background: var(--panel); color: var(--ink); border: 1px solid var(--line); border-radius: 6px; padding: 5px 8px; font-size: 12px;
}
.query-row { display: flex; align-items: center; gap: 10px; flex-wrap: wrap; }
.query-row .primary { padding: 7px 18px; border-radius: 8px; border: 0; background: var(--control-strong); color: var(--on-accent); font-weight: 600; cursor: pointer; }
.query-row .primary:disabled { opacity: 0.6; cursor: default; }
.query-row button:not(.primary) { padding: 6px 12px; border-radius: 8px; border: 1px solid var(--line); background: transparent; color: var(--ink); cursor: pointer; }
.analysis-note { font-size: 12px; color: var(--muted); margin: 0; }
.analysis-note.error { color: #E5A54B; }
.analysis-result { display: flex; flex-direction: column; gap: 10px; border-top: 1px solid var(--line); padding-top: 12px; }
.summary-cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(110px, 1fr)); gap: 8px; }
.summary-card { border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; display: flex; flex-direction: column; }
.summary-card strong { font-size: 20px; color: var(--ink); }
.summary-card span { font-size: 11px; color: var(--muted); }
.analysis-chart { width: 100%; height: 188px; }
.compare-table, .evidence-table { width: 100%; border-collapse: collapse; font-size: 12px; }
.compare-table th, .compare-table td, .evidence-table th, .evidence-table td {
  border: 1px solid var(--line); padding: 5px 8px; text-align: left; color: var(--ink);
}
.compare-table th, .evidence-table th { background: var(--panel); color: var(--muted); font-weight: 600; }
.evidence-table { min-width: max-content; }
.evidence-scroll { max-width: 100%; overflow-x: auto; }
.evidence-table tr.uncertain td { color: var(--muted); }
.evidence-table button, .evidence-head button {
  padding: 3px 10px; border-radius: 6px; border: 1px solid var(--line); background: transparent; color: var(--ink); cursor: pointer; font-size: 12px;
}
.evidence-block { display: flex; flex-direction: column; gap: 8px; padding-top: 10px; }
.evidence-head { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
.evidence-head label { display: inline-flex; align-items: center; gap: 6px; font-size: 12px; color: var(--muted); }
.analysis-disclosure { border-top: 1px solid var(--line); padding-top: 8px; }
.analysis-disclosure summary { width: fit-content; cursor: pointer; font-size: 12px; color: var(--muted); }
.analysis-disclosure summary:focus-visible, .evidence-scroll:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.analysis-disclosure ul { margin: 6px 0 0; padding-left: 18px; font-size: 12px; color: var(--muted); display: flex; flex-direction: column; gap: 4px; }
.analysis-note button { margin-left: 8px; padding: 2px 10px; border-radius: 6px; border: 1px solid var(--line); background: transparent; color: var(--ink); cursor: pointer; font-size: 12px; }
@media (max-width: 640px) {
  .summary-cards { grid-template-columns: repeat(2, 1fr); }
  .evidence-table { font-size: 11px; }
  .evidence-table th, .evidence-table td { padding: 4px 5px; }
}
</style>
