<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import MarkdownIt from 'markdown-it'
import DOMPurify from 'dompurify'
import {
  IconChevronDown, IconCopy, IconRefresh, IconSend, IconSettings,
  IconSquareFilled, IconTrash,
} from '@tabler/icons-vue'
import {
  fetchAgentAnalyze,
  describeApiError,
  AgentRequestError,
  type AgentAnalysisAction,
  type AgentAnalyzeResponse,
  type AgentMapAction,
  type AgentAreaAnalysisAction,
  type AgentEvidence,
  type AgentTurn,
  type AgentToolEventContextResult,
  type AgentToolShipSearchResult,
  type AgentToolShipTrackResult,
  type AgentToolAnalyticsResult,
  type AgentToolVesselPassageResult,
} from '../api'
import { eventKind, safeNewsUrl } from '../domain/maritime'

// 智能体问答是独立异步请求：不放入 computed，由本组件管理加载/取消/超时/错误状态。
// 前端 75 秒超时覆盖后端 60 秒预算，与新闻查询的 20 秒惯例无关（见 api.ts fetchAgentAnalyze）。
// 多轮：已完成轮次保留在 turns 中，提交时携带最近 10 轮 history（契约 v4）。
const emit = defineEmits<{
  'locate-ship': [shipId: number]
  'locate-event': [eventId: string]
  // issue #40：打开总览「通行分析」面板并恢复该次统计/比较调用的条件与结果。
  'open-analysis': [action: AgentAnalysisAction]
  // issue #41：本轮回答产生的「查看区域分析」动作，交给 App 暂存并显示入口。
  'area-analysis-suggested': [action: AgentAreaAnalysisAction]
}>()
const props = defineProps<{
  executeMapAction: (action: AgentMapAction, signal: AbortSignal) => Promise<{ message: string; outcome: 'ok' | 'error' | 'cancelled' }>
  cancelMapAction: () => void
  playbackAt: string | null
  caseContext?: { ship_id: number; title: string; start_at: string; end_at: string } | null
  selectedShip?: { id: number; name: string | null } | null
  // issue #41：当前选定的分析区域；作为本请求区域的权威值传给后端，模型不得悄悄改写。
  areaContext?: { west: number; south: number; east: number; north: number; area_id?: string | null; label?: string | null } | null
  // issue #41：把区域面板的条件带入对话（只填入输入框，不自动发送）。
  pendingDraft?: { text: string; version: number } | null
}>()

interface AgentTurnState {
  question: string
  response: AgentAnalyzeResponse | null
  mapMessage?: string
  mapOutcome?: 'ok' | 'error' | 'cancelled'
}

const markdown = new MarkdownIt({ html: false, linkify: false, breaks: true })
markdown.renderer.rules.link_open = (tokens, index, options, _env, renderer) => {
  tokens[index]!.attrSet('target', '_blank')
  tokens[index]!.attrSet('rel', 'noopener noreferrer')
  return renderer.renderToken(tokens, index, options)
}

function passageAnalysisActions(response: AgentAnalyzeResponse): AgentAnalysisAction[] {
  return (response.analysis_actions ?? []).filter(
    (action): action is AgentAnalysisAction => action.type === 'passage_analysis',
  )
}

function areaAnalysisActions(response: AgentAnalyzeResponse): AgentAreaAnalysisAction[] {
  return (response.analysis_actions ?? []).filter(
    (action): action is AgentAreaAnalysisAction => action.type === 'area_activity',
  )
}

function renderAnswer(value: string): string {
  return DOMPurify.sanitize(markdown.render(value), { USE_PROFILES: { html: true }, ADD_ATTR: ['target'] })
}

const question = ref('')
const closureAt = ref('')
const endAt = ref('')
const loading = ref(false)
const turns = ref<AgentTurnState[]>([])
const error = ref('')
const notice = ref('')
const elapsedSeconds = ref(0)
const messageFlow = ref<HTMLElement | null>(null)
const userReadingHistory = ref(false)
let request: AbortController | null = null
let mapRequest: AbortController | null = null
const mapLoadingTurn = ref<number | null>(null)
let elapsedTimer: ReturnType<typeof setInterval> | null = null

const canSubmit = computed(() => question.value.trim().length > 0 && !loading.value)

// issue #36：空状态示例问题，与当前案例/船舶上下文相关；点击只填入输入框，由用户主动发送。
const exampleQuestions = computed<string[]>(() => props.caseContext
  ? [
      '这艘船有哪些通行记录和新闻？',
      '当前阶段内这艘船有哪些报位？',
      '这艘船在当前阶段的实测航速如何变化？',
    ]
  : [
      props.selectedShip ? '这艘船有哪些通行记录和新闻？' : '查一下中海北冰洋号的通行记录和新闻。',
      '过去 24 小时有多少艘油轮通过海峡？',
      '当前回放时刻附近有哪些新闻事件？',
    ])
function fillExample(text: string) { question.value = text }

function stopClock() {
  if (elapsedTimer) clearInterval(elapsedTimer)
  elapsedTimer = null
}

async function scrollToLatest(force = false) {
  await nextTick()
  const flow = messageFlow.value
  if (flow && (force || !userReadingHistory.value)) {
    flow.scrollTop = flow.scrollHeight
    userReadingHistory.value = false
    newContentPending.value = false
  } else if (flow) {
    // 用户正在阅读历史：不抢滚动，提供可点击的新回答提示。
    newContentPending.value = true
  }
}

function trackScroll() {
  const flow = messageFlow.value
  if (!flow) return
  userReadingHistory.value = flow.scrollHeight - flow.scrollTop - flow.clientHeight > 72
  if (!userReadingHistory.value) newContentPending.value = false
}
const newContentPending = ref(false)

function onQuestionKeydown(event: KeyboardEvent) {
  if (event.key !== 'Enter' || event.shiftKey || event.isComposing || event.keyCode === 229) return
  event.preventDefault()
  void submit()
}

function agentErrorMessage(e: unknown): string {
  if (e instanceof AgentRequestError) {
    const friendly: Record<string, string> = {
      INVALID_REQUEST: '请检查问题长度和查询时段。时间须带时区，面板时段最长 24 小时。',
      AGENT_UNAVAILABLE: '智能体模型未配置或暂不可用，请稍后重试。',
      AGENT_TIMEOUT: '智能体处理超时，请缩小问题范围或稍后重试。',
      AGENT_INVALID_RESPONSE: '智能体回答不符合契约，请重试。',
      DATA_QUERY_FAILED: '数据查询失败，请稍后重试。',
      AGENT_QUERY_TIMEOUT: '受限分析查询超时，请缩小范围后重新提问。',
      AGENT_QUERY_UNAVAILABLE: '受限分析的只读数据源或安全配置当前不可用。',
    }
    return friendly[e.code] ?? e.message
  }
  return describeApiError(e, '智能体请求失败')
}

function buildHistory(): AgentTurn[] {
  const history: AgentTurn[] = []
  for (const turn of turns.value) {
    if (!turn.response) continue
    history.push({ role: 'user', content: turn.question })
    history.push({ role: 'assistant', content: turn.response.answer })
  }
  return history.slice(-10)
}

function referenceShip(): number | null {
  const response = turns.value.filter(turn => turn.response).at(-1)?.response
  if (!response) return null
  const actionIds = new Set(response.map_actions?.filter(action => action.type !== 'event').map(action => action.ship_id))
  if (actionIds.size === 1) return [...actionIds][0]!
  const ids = new Set<number>()
  for (const result of Object.values(response.results ?? {})) {
    if (result.tool_name === 'query_strait_passages' && 'ship' in result) {
      ids.add((result as AgentToolVesselPassageResult).ship_id)
    }
    if (result.status !== 'ok') continue
    if (result.tool_name === 'get_ship_track' && 'ship_id' in result) ids.add(result.ship_id as number)
    if (result.tool_name === 'search_ships' && 'matches' in result) {
      const search = result as AgentToolShipSearchResult
      if (search.matched_count !== 1 || search.truncated) return null
      search.matches.forEach(match => ids.add(match.ship_id))
    }
  }
  return ids.size === 1 ? [...ids][0]! : null
}

function parseTime(value: string): string | null {
  const trimmed = value.trim()
  return trimmed ? trimmed : null
}

function explicitTrackWindow(text: string): [string, string] | null {
  if (!text.includes('轨迹')) return null
  const values = text.match(/\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})/g)
  if (values?.length !== 2) return null
  const start = Date.parse(values[0]!), end = Date.parse(values[1]!)
  return Number.isFinite(start) && Number.isFinite(end) && start < end && end - start <= 86400000
    ? [new Date(start).toISOString(), new Date(end).toISOString()] : null
}

async function submit() {
  if (!canSubmit.value) return
  request?.abort()
  cancelMap()
  const controller = new AbortController()
  request = controller
  const asked = question.value.trim()
  const inferredWindow = explicitTrackWindow(asked)
  const scopeEnd = props.caseContext ? (Date.parse(props.playbackAt ?? '') < Date.parse(props.caseContext.start_at) ? Date.parse(props.caseContext.end_at) : Math.min(Date.parse(props.caseContext.end_at), Date.parse(props.playbackAt ?? props.caseContext.end_at))) : NaN
  const scopeStart = props.caseContext ? Math.max(Date.parse(props.caseContext.start_at), scopeEnd - 86400000) : NaN
  const asksVesselOverview = /通行|过航|穿越|报道|新闻/.test(asked) && !/阶段/.test(asked)
  const scopedWindow = !asksVesselOverview && scopeStart < scopeEnd
    ? [new Date(scopeStart).toISOString(), new Date(scopeEnd).toISOString()] : null
  const history = buildHistory()
  const targetShipId = props.caseContext?.ship_id ?? props.selectedShip?.id ?? referenceShip()
  const turnIndex = turns.value.push({ question: asked, response: null }) - 1
  question.value = ''
  loading.value = true
  error.value = ''
  notice.value = ''
  elapsedSeconds.value = 0
  stopClock()
  elapsedTimer = setInterval(() => { elapsedSeconds.value += 1 }, 1000)
  void scrollToLatest()
  try {
    const response = await fetchAgentAnalyze(
      {
        question: asked,
        closure_at: parseTime(closureAt.value) ?? inferredWindow?.[0] ?? scopedWindow?.[0] ?? null,
        end_at: parseTime(endAt.value) ?? inferredWindow?.[1] ?? scopedWindow?.[1] ?? null,
        history,
        ...(props.playbackAt ? { map_context: { playback_at: props.playbackAt, target_ship_id: targetShipId } } : {}),
        ...(props.areaContext ? { area_context: props.areaContext } : {}),
      },
      controller.signal,
    )
    if (request === controller && !controller.signal.aborted) {
      turns.value[turnIndex]!.response = response
      const automatic = response.map_actions?.find(action => action.trigger === 'automatic')
      if (automatic) void runMapAction(turnIndex, automatic)
      // issue #41：本轮若有区域分析动作，交给父组件暂存并给出「查看区域分析」入口；
      // 不自动打开面板，用户点击后才切换视图。
      const areaAction = response.analysis_actions?.find(action => action.type === 'area_activity')
      if (areaAction) emit('area-analysis-suggested', areaAction)
      void scrollToLatest()
    }
  } catch (e) {
    if (request === controller && !controller.signal.aborted) {
      error.value = agentErrorMessage(e)
    }
  } finally {
    if (request === controller) {
      loading.value = false
      request = null
      stopClock()
      void scrollToLatest()
    }
  }
}

async function runMapAction(turnIndex: number, action: AgentMapAction) {
  const turn = turns.value[turnIndex]
  if (!turn) return
  cancelMap()
  const controller = new AbortController()
  mapRequest = controller
  mapLoadingTurn.value = turnIndex
  turn.mapMessage = '正在地图加载并核对目标…'
  turn.mapOutcome = undefined
  try {
    const result = await props.executeMapAction(action, controller.signal)
    if (!controller.signal.aborted) {
      turn.mapMessage = result.message
      turn.mapOutcome = result.outcome
    }
  } catch (e) {
    if (!controller.signal.aborted) {
      turn.mapMessage = describeApiError(e, '地图操作失败')
      turn.mapOutcome = 'error'
    }
  } finally {
    if (mapRequest === controller) { mapRequest = null; mapLoadingTurn.value = null }
  }
}

function cancelMap() {
  if (!mapRequest) return
  mapRequest.abort()
  props.cancelMapAction()
  if (mapLoadingTurn.value !== null) {
    turns.value[mapLoadingTurn.value]!.mapMessage = '地图操作已取消。'
    turns.value[mapLoadingTurn.value]!.mapOutcome = 'cancelled'
  }
  mapRequest = null
  mapLoadingTurn.value = null
}

// 恢复能力：撤销最近一次地图定位/轨迹，回到操作前状态。
function undoMapAction(turnIndex: number) {
  cancelMap()
  props.cancelMapAction()
  const turn = turns.value[turnIndex]
  if (turn) {
    turn.mapMessage = '已撤销地图定位，恢复原地图状态。'
    turn.mapOutcome = undefined
  }
}

function cancel() {
  cancelMap()
  request?.abort()
  request = null
  loading.value = false
  stopClock()
  notice.value = '已取消本次智能体请求。'
  void scrollToLatest()
}

function reset() {
  cancelMap()
  request?.abort()
  request = null
  loading.value = false
  stopClock()
  turns.value = []
  error.value = ''
  notice.value = ''
  userReadingHistory.value = false
}

function retry() {
  const last = turns.value.at(-1)
  if (!last || last.response || loading.value) return
  question.value = last.question
  turns.value.pop()
  void submit()
}

async function copyAnswer(answer: string) {
  try {
    await navigator.clipboard.writeText(answer)
    notice.value = '回答已复制。'
  } catch {
    notice.value = '复制失败，请选中文本复制。'
  }
}

function directionLabel(direction: string): string {
  if (direction === 'west_to_east') return '西向东'
  if (direction === 'east_to_west') return '东向西'
  return direction
}

function fixText(fix: AgentEvidence['start_fix']): string {
  return `${fix.recorded_at.replace('T', ' ').replace('Z', ' UTC')}，${fix.longitude.toFixed(4)}°E / ${fix.latitude.toFixed(4)}°N`
}

function formatUtc(value: string): string {
  return value.replace('T', ' ').replace('Z', ' UTC')
}

function toolResult(response: AgentAnalyzeResponse, toolName: string) {
  return Object.values(response.results ?? {}).find((item) => item.tool_name === toolName)
}

function vesselAnswerFormat(response: AgentAnalyzeResponse) {
  const result = toolResult(response, 'query_strait_passages')
  const format = result && 'ship' in result ? (result as AgentToolVesselPassageResult).answer_format : null
  return format === 'freeform' ? null : format
}

function eventResult(response: AgentAnalyzeResponse): AgentToolEventContextResult | null {
  const result = toolResult(response, 'get_event_context')
  return result && 'events' in result ? (result as AgentToolEventContextResult) : null
}

function searchResult(response: AgentAnalyzeResponse): AgentToolShipSearchResult | null {
  const result = toolResult(response, 'search_ships')
  return result && 'matches' in result ? (result as AgentToolShipSearchResult) : null
}

function trackResult(response: AgentAnalyzeResponse): AgentToolShipTrackResult | null {
  const result = toolResult(response, 'get_ship_track')
  return result && 'fix_count' in result ? (result as AgentToolShipTrackResult) : null
}

function analyticsResult(response: AgentAnalyzeResponse): AgentToolAnalyticsResult | null {
  const result = toolResult(response, 'query_analytics')
  return result && 'columns' in result ? (result as AgentToolAnalyticsResult) : null
}

function cellText(value: unknown): string {
  if (value === null) return 'null'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

watch(() => props.caseContext ? `${props.caseContext.ship_id}|${props.caseContext.start_at}|${props.caseContext.end_at}` : '', () => {
  cancel()
})
// issue #41：「把区域条件带入对话」只填入输入框，不自动发送；version 变化才重放。
watch(() => props.pendingDraft?.version ?? 0, () => {
  const draft = props.pendingDraft
  if (draft?.text) question.value = draft.text
})
onBeforeUnmount(() => { request?.abort(); cancelMap(); stopClock() })
</script>

<template>
  <section class="panel-content agent-panel">
    <header v-if="turns.length || error" class="chat-heading">
      <button type="button" class="icon-button" aria-label="清空对话" title="清空对话" @click="reset"><IconTrash :size="17" aria-hidden="true" /></button>
    </header>
    <div ref="messageFlow" class="message-flow" @scroll.passive="trackScroll">
      <div v-if="!turns.length && !loading" class="chat-empty">
        <div class="example-questions" aria-label="示例问题">
          <button
            v-for="(example, exampleIndex) in exampleQuestions"
            :key="exampleIndex"
            type="button"
            class="example-question"
            @click="fillExample(example)"
          >{{ example }}</button>
        </div>
      </div>
      <article v-for="(turn, turnIndex) in turns" :key="turnIndex" class="chat-turn">
        <p class="turn-question">{{ turn.question }}</p>
        <div v-if="turn.response" class="agent-result">
        <p v-if="turn.response.status === 'needs_clarification' && turn.response.clarification" class="clarification">
          {{ turn.response.clarification }}
        </p>
        <section v-if="turn.response.answer" class="answer-block">
          <div class="answer-text" v-html="renderAnswer(turn.response.answer)"></div>
        </section>
        <section v-if="passageAnalysisActions(turn.response).length" class="facts-block">
          <h3>通行分析</h3>
          <button
            v-for="(action, actionIndex) in passageAnalysisActions(turn.response)"
            :key="`passage-${actionIndex}`"
            type="button"
            class="locate-btn"
            @click="emit('open-analysis', action)"
          >
            {{ action.query.mode === 'compare' ? '查看通行比较分析' : '查看通行分析' }}
          </button>
        </section>

        <section v-if="areaAnalysisActions(turn.response).length" class="facts-block">
          <h3>区域分析</h3>
          <button
            v-for="(action, actionIndex) in areaAnalysisActions(turn.response)"
            :key="`area-${actionIndex}`"
            type="button"
            class="locate-btn"
            @click="emit('area-analysis-suggested', action)"
          >
            {{ action.mode === 'snapshot' ? '查看时刻在场分析' : action.mode === 'compare' ? '查看两时段比较' : '查看时段活动分析' }}
          </button>
        </section>

        <section v-if="turn.response.map_actions?.length" class="facts-block">
          <h3>地图操作</h3>
          <button v-for="(action, actionIndex) in turn.response.map_actions" :key="actionIndex" type="button" class="locate-btn" @click="runMapAction(turnIndex, action)">
            {{ action.type === 'ship_track' ? '在地图显示轨迹' : action.type === 'ship_position' ? '在地图定位船位' : '在地图显示事件' }}
          </button>
          <button v-if="mapLoadingTurn === turnIndex" type="button" class="locate-btn" @click="cancelMap">取消地图操作</button>
          <button v-else-if="turn.mapOutcome === 'ok'" type="button" class="locate-btn" @click="undoMapAction(turnIndex)">撤销地图定位</button>
          <p v-if="turn.mapMessage" role="status" class="caption map-status" :data-tone="mapLoadingTurn === turnIndex ? 'running' : turn.mapOutcome ?? 'info'">{{ turn.mapMessage }}</p>
        </section>

        <section v-if="analyticsResult(turn.response)" class="facts-block analytics-block">
          <h3>受限分析结果</h3>
          <p v-if="analyticsResult(turn.response)!.truncated" class="caption">显示前 {{ analyticsResult(turn.response)!.returned_row_count }} 行。</p>
          <div v-if="analyticsResult(turn.response)!.rows.length" class="analytics-table-wrap">
            <table class="analytics-table">
              <thead><tr><th v-for="column in analyticsResult(turn.response)!.columns" :key="column">{{ column }}</th></tr></thead>
              <tbody>
                <tr v-for="(row, rowIndex) in analyticsResult(turn.response)!.rows" :key="rowIndex">
                  <td v-for="(cell, cellIndex) in row" :key="cellIndex">{{ cellText(cell) }}</td>
                </tr>
              </tbody>
            </table>
          </div>
          <p v-else class="caption">没有匹配的记录。</p>
        </section>

        <section v-if="trackResult(turn.response)" class="facts-block">
          <h3>轨迹查询结果</h3>
          <p class="summary-line">
            {{ trackResult(turn.response)!.ship_name }}
            · 报位 {{ trackResult(turn.response)!.fix_count }} 条
            <template v-if="trackResult(turn.response)!.coverage_start && trackResult(turn.response)!.coverage_end">
              · 覆盖 {{ formatUtc(trackResult(turn.response)!.coverage_start!) }} — {{ formatUtc(trackResult(turn.response)!.coverage_end!) }}
            </template>
          </p>
        </section>

        <section v-if="turn.response.ships.length && !vesselAnswerFormat(turn.response)" class="facts-block">
          <h3>船只（{{ turn.response.ships.length }}）</h3>
          <ul class="ship-list">
            <li v-for="ship in turn.response.ships" :key="ship.ship_id">
              <span class="ship-line">
                <strong>{{ ship.name }}</strong>
                <span>通行 {{ ship.passage_count }} 次</span>
              </span>
              <button type="button" class="locate-btn" @click="emit('locate-ship', ship.ship_id)">地图定位</button>
            </li>
          </ul>
        </section>

        <section v-else-if="searchResult(turn.response)?.matches.length && !vesselAnswerFormat(turn.response)" class="facts-block">
          <h3>检索到的船（{{ searchResult(turn.response)!.returned_count }}）</h3>
          <ul class="ship-list">
            <li v-for="match in searchResult(turn.response)!.matches" :key="match.ship_id">
              <span class="ship-line">
                <strong>{{ match.name }}</strong>
                <span>{{ match.ship_type }} · MMSI {{ match.mmsi }}</span>
              </span>
              <button type="button" class="locate-btn" @click="emit('locate-ship', match.ship_id)">地图定位</button>
            </li>
          </ul>
          <p v-if="searchResult(turn.response)!.truncated" class="caption">
            命中 {{ searchResult(turn.response)!.matched_count }} 条，仅返回前 {{ searchResult(turn.response)!.returned_count }} 条。
          </p>
        </section>

        <section v-if="eventResult(turn.response)?.events.length" class="facts-block">
          <h3>事件（{{ eventResult(turn.response)!.returned_event_count }}）</h3>
          <ul class="event-list">
            <li v-for="event in eventResult(turn.response)!.events" :key="event.event_id">
              <div class="event-head">
                <strong>{{ event.title_zh }}</strong>
                <button type="button" class="locate-btn" @click="emit('locate-event', event.event_id)">地图定位</button>
              </div>
              <p class="summary-line">
                类型 {{ eventKind(event.event_type).label }}
                · 时间 {{ event.event_datetime ? formatUtc(event.event_datetime) : (event.event_time_text ?? '未知') }}
                <template v-if="event.event_location_text"> · 位置 {{ event.event_location_text }}</template>
              </p>
              <p class="event-summary">{{ event.summary_zh }}</p>
              <ul v-if="event.news.length" class="news-list">
                <li v-for="story in event.news" :key="story.story_id">
                  <a v-if="safeNewsUrl(story.url)" :href="safeNewsUrl(story.url)" target="_blank" rel="noopener noreferrer">{{ story.title_zh }}</a>
                  <span v-else>{{ story.title_zh }}</span>
                  <span class="summary-line">
                    {{ story.media_name }}<template v-if="story.publish_date"> · {{ story.publish_date }}</template>
                  </span>
                </li>
              </ul>
            </li>
          </ul>
          <p v-if="eventResult(turn.response)!.truncated" class="caption">
            命中事件超过上限，仅返回前 {{ eventResult(turn.response)!.returned_event_count }} 个。
          </p>
        </section>

        <details v-if="turn.response.evidence.length && vesselAnswerFormat(turn.response) !== 'news'" class="facts-block collapsible-facts">
          <summary>通行证据（{{ turn.response.evidence.length }}）</summary>
          <ul class="evidence-list">
            <li v-for="item in turn.response.evidence" :key="item.evidence_id">
              <div class="event-head">
                <strong>[{{ item.evidence_id }}]</strong> 船 ID {{ item.ship_id }} · 方向 {{ directionLabel(item.direction) }}
                · 观测完成 {{ formatUtc(item.observed_completion_at) }}
                <button type="button" class="locate-btn" @click="emit('locate-ship', item.ship_id)">地图定位</button>
              </div>
              <span class="fix-line">起始侧报位：{{ fixText(item.start_fix) }}</span>
              <span class="fix-line">完成侧报位：{{ fixText(item.completion_fix) }}</span>
            </li>
          </ul>
        </details>
        <div v-if="turn.response.answer" class="answer-actions">
          <button type="button" class="icon-button" aria-label="复制回答" title="复制回答" @click="copyAnswer(turn.response.answer)"><IconCopy :size="16" aria-hidden="true" /></button>
        </div>
        </div>
      </article>
      <div v-if="loading" class="waiting-bubble" role="status">
        <span class="typing-dots" aria-hidden="true"><i></i><i></i><i></i></span>
        <span>正在分析…已等待 {{ elapsedSeconds }} 秒</span>
        <button type="button" @click="cancel">停止</button>
      </div>
      <div v-else-if="error" class="chat-alert error" role="alert">
        <span>{{ error }}</span>
        <button type="button" @click="retry"><IconRefresh :size="15" aria-hidden="true" /> 重试</button>
      </div>
      <p v-if="notice" class="chat-notice" role="status">{{ notice }}</p>
      <button v-if="newContentPending" type="button" class="new-reply-hint" @click="scrollToLatest(true)">有新回答，回到最新 ↓</button>
    </div>
    <form class="agent-form" @submit.prevent="submit">
      <p v-if="caseContext || selectedShip?.name" class="context-chip">{{ caseContext?.title ?? selectedShip?.name }}</p>
      <details class="advanced">
        <summary><IconSettings :size="17" aria-hidden="true" /> 查询时段<IconChevronDown class="chevron" :size="14" aria-hidden="true" /></summary>
        <label>开始时间（带时区）<input v-model="closureAt" type="text" placeholder="2026-03-29T16:00:00Z" /></label>
        <label>结束时间（带时区）<input v-model="endAt" type="text" placeholder="2026-03-30T16:00:00Z" /></label>
      </details>
      <div class="composer">
        <textarea v-model="question" rows="2" maxlength="2000" placeholder="询问海峡通行、船舶轨迹或新闻事件…" aria-label="智能体问题" @keydown="onQuestionKeydown"></textarea>
        <button v-if="loading" type="button" class="send-button" aria-label="停止生成" title="停止生成" @click="cancel"><IconSquareFilled :size="14" aria-hidden="true" /></button>
        <button v-else type="submit" class="send-button" :disabled="!canSubmit" aria-label="发送提问" title="发送提问"><IconSend :size="19" aria-hidden="true" /></button>
      </div>
    </form>
  </section>
</template>

<style scoped>
.agent-form {
  display: flex;
  flex-direction: column;
  gap: 10px;
  padding-bottom: 12px;
  border-bottom: 1px solid var(--line, #68768150);
}
.agent-form label {
  display: flex;
  flex-direction: column;
  gap: 4px;
  font-size: 12px;
  color: var(--muted, #9fc2e0);
}
.agent-form textarea,
.agent-form input {
  font: inherit;
  color: var(--ink);
  background: var(--panel, #12263a);
  border: 1px solid var(--line, #26405a);
  border-radius: 3px;
  padding: 6px 8px;
  resize: vertical;
}
.agent-form textarea:focus-visible,
.agent-form input:focus-visible {
  outline: 2px solid var(--blue, #38bdf8);
  outline-offset: 2px;
}
.advanced summary {
  cursor: pointer;
  font-size: 12px;
  color: var(--muted, #9fc2e0);
  padding: 4px 0;
}
.advanced {
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.agent-result {
  display: flex;
  flex-direction: column;
  gap: 14px;
  padding: 12px 0;
  border-bottom: 1px solid var(--line, #68768150);
}
.turn-question {
  font-weight: 650;
  overflow-wrap: anywhere;
}
.agent-result h3 {
  font-size: 14px;
  font-weight: 650;
  padding-bottom: 4px;
}
.analytics-table-wrap {
  overflow-x: auto;
  margin-top: 8px;
}
.analytics-table {
  width: 100%;
  border-collapse: collapse;
  font-size: 12px;
}
.analytics-table th,
.analytics-table td {
  padding: 5px 7px;
  border: 1px solid var(--line, #26405a);
  text-align: left;
  white-space: nowrap;
}
.analytics-table th {
  color: var(--muted, #9fc2e0);
  font-weight: 650;
}
.answer-text {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  line-height: 1.7;
}
.clarification {
  padding: 8px 10px;
  border: 1px solid var(--line, #26405a);
  border-radius: 3px;
  background: var(--wash, #16324a);
}
.summary-line {
  font-size: 12px;
  line-height: 1.7;
  color: var(--muted, #9fc2e0);
}
.ship-list,
.evidence-list,
.event-list,
.news-list {
  list-style: none;
  padding: 0;
  margin: 0;
}
.ship-list li,
.evidence-list li {
  padding: 8px 0;
  border-bottom: 1px solid var(--line, #68768150);
  font-size: 12px;
  line-height: 1.7;
  overflow-wrap: anywhere;
}
.ship-list li {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.ship-line {
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.ship-list span {
  color: var(--muted, #9fc2e0);
}
.locate-btn {
  font: inherit;
  font-size: 11px;
  padding: 2px 8px;
  border: 1px solid var(--line, #26405a);
  border-radius: 3px;
  background: transparent;
  color: var(--blue, #38bdf8);
  cursor: pointer;
  white-space: nowrap;
}
.locate-btn:hover {
  border-color: var(--blue, #38bdf8);
}
.event-list > li {
  padding: 10px 0;
  border-bottom: 1px solid var(--line, #68768150);
  font-size: 12px;
  line-height: 1.7;
}
.event-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.event-summary {
  margin: 4px 0;
  overflow-wrap: anywhere;
}
.news-list li {
  padding: 4px 0;
}
.news-list a {
  color: var(--blue, #38bdf8);
  overflow-wrap: anywhere;
}
.fix-line {
  display: block;
  color: var(--muted, #9fc2e0);
}
.agent-panel {
  display: flex;
  flex-direction: column;
  overflow: hidden;
  background: var(--panel);
}
.chat-heading {
  flex: none;
  display: flex;
  justify-content: flex-end;
  padding: 5px 16px 0;
}
.icon-button {
  display: grid;
  place-items: center;
  width: 28px;
  height: 28px;
  border: 1px solid transparent;
  border-radius: 7px;
  color: var(--muted);
  background: transparent;
  cursor: pointer;
}
.icon-button:hover, .icon-button:focus-visible { color: var(--ink); background: var(--wash); border-color: var(--line); }
.message-flow {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
  overscroll-behavior: contain;
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 13px;
}
.chat-empty { margin: auto; max-width: 260px; display: grid; gap: 10px; justify-items: center; text-align: center; color: var(--muted); line-height: 1.6; }
.chat-turn { display: flex; flex-direction: column; align-items: stretch; gap: 12px; }
.turn-question {
  align-self: flex-end;
  max-width: 88%;
  padding: 9px 12px;
  border-radius: 14px 14px 4px 14px;
  border: 1px solid var(--line);
  background: var(--wash);
  font-size: 12px;
  line-height: 1.6;
  white-space: pre-wrap;
}
.agent-result {
  gap: 12px;
  padding: 14px;
  border: 1px solid var(--line);
  border-radius: 14px 14px 14px 4px;
  background: var(--panel);
  box-shadow: 0 4px 16px rgb(0 0 0 / .08);
}
.answer-actions { display: flex; justify-content: flex-end; }
.collapsible-facts { margin: 0; border: 1px solid var(--line); border-radius: 8px; padding: 8px 10px; }
.collapsible-facts summary { cursor: pointer; color: var(--muted); font-size: 12px; }
.advanced summary { display: flex; align-items: center; gap: 7px; list-style: none; }
.advanced summary::-webkit-details-marker { display: none; }
.advanced .chevron { margin-left: auto; transition: transform .18s ease; }
.advanced[open] .chevron { transform: rotate(180deg); }
.answer-block { min-width: 0; }
.answer-text { white-space: normal; font-size: 13px; line-height: 1.7; }
.answer-text :deep(p) { margin: 0 0 9px; }
.answer-text :deep(p:last-child) { margin-bottom: 0; }
.answer-text :deep(ul), .answer-text :deep(ol) { padding-left: 20px; margin: 6px 0 10px; }
.answer-text :deep(strong) { color: var(--ink); }
.answer-text :deep(a) { color: var(--blue); text-decoration: underline; text-underline-offset: 2px; }
.answer-text :deep(pre) { overflow-x: auto; padding: 9px; border-radius: 6px; background: var(--wash); }
.answer-text :deep(code) { font-family: ui-monospace, Consolas, monospace; font-size: .92em; }
.answer-text :deep(table) { display: block; max-width: 100%; overflow-x: auto; border-collapse: collapse; font-size: 12px; }
.answer-text :deep(th), .answer-text :deep(td) { padding: 5px 7px; border: 1px solid var(--line); text-align: left; }
.answer-text :deep(blockquote) { margin: 8px 0; padding-left: 10px; border-left: 2px solid var(--blue); color: var(--muted); }
.waiting-bubble, .chat-alert, .chat-notice {
  align-self: flex-start;
  padding: 10px 12px;
  border: 1px solid var(--line);
  border-radius: 12px 12px 12px 4px;
  font-size: 12px;
  line-height: 1.5;
}
.waiting-bubble { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
.waiting-bubble button, .chat-alert button { background: transparent; border: 1px solid var(--line); border-radius: 6px; color: var(--ink); cursor: pointer; padding: 3px 7px; }
.chat-alert button { display: inline-flex; align-items: center; gap: 4px; margin-top: 6px; }
.typing-dots { display: inline-flex; gap: 3px; align-items: center; height: 14px; }
.typing-dots i { width: 5px; height: 5px; border-radius: 50%; background: var(--blue); animation: typing-bounce .75s infinite alternate; }
.typing-dots i:nth-child(2) { animation-delay: .15s; }
.typing-dots i:nth-child(3) { animation-delay: .3s; }
@keyframes typing-bounce { to { transform: translateY(-4px); opacity: .35; } }
.agent-form { flex: none; padding: 10px 12px 8px; border-top: 1px solid var(--line); border-bottom: 0; background: var(--panel); }
.advanced { display: block; }
.advanced[open] { display: grid; }
.advanced label { margin-top: 5px; }
.composer { display: flex; align-items: flex-end; gap: 6px; padding: 5px; border: 1px solid var(--line); border-radius: 11px; background: var(--wash); }
.agent-form .composer textarea { flex: 1; min-height: 43px; max-height: 130px; resize: vertical; border: 0; background: transparent; padding: 8px; font-size: 12px; line-height: 1.5; }
.agent-form .composer textarea:focus-visible { outline: 0; }
.composer:focus-within { outline: 2px solid var(--blue); outline-offset: 1px; }
.send-button { flex: none; display: grid; place-items: center; width: 34px; height: 34px; border: 0; border-radius: 8px; background: var(--blue); color: #062032; cursor: pointer; }
.send-button:disabled { opacity: .45; cursor: not-allowed; }
@media (prefers-reduced-motion: reduce) { .typing-dots i { animation: none; } .chevron { transition: none; } }
/* issue #36：示例问题、上下文摘要、地图动作状态与新回答提示 */
.example-questions { display: flex; flex-direction: column; gap: 7px; width: 100%; margin-top: 4px; }
.example-question { padding: 7px 11px; border: 1px dashed var(--line); border-radius: 9px; background: transparent; color: var(--ink); font-size: 12px; line-height: 1.5; text-align: left; transition: border-color var(--dur-feedback) var(--ease-out), background var(--dur-feedback) var(--ease-out); }
.example-question:hover { border-color: var(--accent, var(--blue)); background: var(--wash); }
.context-chip { margin: 0; padding: 6px 10px; border: 1px solid var(--line); border-radius: 8px; color: var(--muted); font-size: 11px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.map-status[data-tone='running'] { color: var(--accent, var(--blue)); }
.map-status[data-tone='ok'] { color: var(--ok, #7ee2a8); }
.map-status[data-tone='error'] { color: var(--danger, #f2a09b); }
.map-status[data-tone='cancelled'] { color: var(--warn, #f2c14e); }
.new-reply-hint { position: sticky; bottom: 6px; align-self: center; padding: 5px 12px; border: 1px solid var(--accent, var(--blue)); border-radius: 999px; background: var(--panel); color: var(--accent, var(--blue)); font-size: 11px; box-shadow: var(--shadow-overlay); cursor: pointer; }
.message-flow { position: relative; }
@keyframes answer-fade { from { opacity: 0; transform: translateY(6px); } to { opacity: 1; transform: none; } }
.agent-result { animation: answer-fade var(--dur-panel) var(--ease-out); }
@media (prefers-reduced-motion: reduce) { .agent-result { animation: none; } .example-question, .new-reply-hint { transition: none; } }
</style>
