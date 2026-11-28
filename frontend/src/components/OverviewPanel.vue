<script setup lang="ts">
import { computed } from 'vue'
import type { ApiEvent, ApiMapShip } from '../api'
import { eventKind, formatTime, zoneLabel } from '../domain/maritime'
import { BRENT_SOURCE_URL } from '../domain/brentPrices'
import KeyEventBand from './KeyEventBand.vue'
import { shipComposition, type ShipGroup } from '../domain/overview'
import MarketTrendChart from './MarketTrendChart.vue'
import ShipCompositionChart from './ShipCompositionChart.vue'
const props = defineProps<{
  time: string | null
  viewShips: ApiMapShip[]
  viewEvents: ApiEvent[]
  events: ApiEvent[]
  allEvents: ApiEvent[]
  rangeStart: string | undefined
  rangeEnd: string | undefined
  totalShips: number
  totalEvents: number
  averageSpeed: string
  eventsLoading: boolean
}>()
const emit = defineEmits<{
  selectEvent: [event: ApiEvent]
  openEvents: []
  openShips: []
  openShipGroup: [group: ShipGroup]
  selectKeyEvent: [event: ApiEvent]
}>()
// 热点事件：报道数 coverage_count 降序，并列时按首次报道日期新的在前。
const hotEvents = computed(() =>
  [...props.events]
    .sort(
      (a, b) =>
        b.coverage_count - a.coverage_count ||
        (b.publish_date_min ?? '').localeCompare(a.publish_date_min ?? ''),
    )
    .slice(0, 5),
)
const composition = computed(() => shipComposition(props.viewShips))
</script>
<template>
  <section class="panel-content overview-panel">
    <header class="panel-heading">
      <p>
        {{ totalShips }} 艘船舶 · {{ totalEvents }} 条新闻事件 · 快照
        {{ formatTime(time, true) }}
      </p>
    </header>
    <div class="overview-chips">
      <span
        ><strong>{{ viewShips.length }}</strong> 快照船舶</span
      ><span
        ><strong>{{ viewEvents.length }}</strong> 可定位新闻</span
      ><span
        >平均航速 <strong>{{ averageSpeed }}</strong> kn</span
      >
    </div>
    <section class="overview-section overview-chart" aria-label="油价与油轮通行量">
      <div class="section-title">
        <h3>油价 · 油轮通行量</h3>
      </div>
      <MarketTrendChart :time="time" :range-start="rangeStart" :range-end="rangeEnd" />
      <details class="chart-source">
        <summary>数据来源与口径</summary>
        <p>布伦特现货价来自 <a :href="BRENT_SOURCE_URL" target="_blank" rel="noopener noreferrer">美国能源信息署（EIA）</a>，工作日发布。</p>
        <p>油轮通行量按 UTC 日期统计，取自固定复核批次。2 月 24 日和 3 月 3 日仅覆盖部分时段，3 月 3 日未确认通行。</p>
      </details>
      <KeyEventBand :events="allEvents" :start="rangeStart" :end="rangeEnd" :loading="eventsLoading" @select="emit('selectKeyEvent', $event)" />
    </section>
    <section class="overview-section" aria-label="热点事件">
      <div class="section-title">
        <h3>热点事件</h3>
      </div>
      <p v-if="eventsLoading" class="empty compact" role="status">正在加载事件…</p>
      <template v-else>
        <button
          v-for="event in hotEvents"
          :key="event.event_id"
          class="overview-row"
          @click="emit('selectEvent', event)"
        >
          <time>{{ event.publish_date_min?.slice(5) || '—' }}</time>
          <span class="event-dot" :style="{ color: eventKind(event.event_type).color }"><img :src="eventKind(event.event_type).icon" alt=""></span>
          <span class="overview-row-title">{{ event.title }}</span>
          <small>{{ event.coverage_count }} 篇</small>
        </button>
        <p v-if="!hotEvents.length" class="empty compact">暂无新闻事件。</p>
        <button class="overview-more" @click="emit('openEvents')">
          查看全部 {{ totalEvents }} 条 ›
        </button>
      </template>
    </section>
    <section class="overview-section composition-section" aria-label="船舶构成">
      <div class="section-title"><h3>船舶构成</h3><span>{{ viewShips.length }} 艘</span></div>
      <p class="composition-time">{{ formatTime(time, true) }} {{ zoneLabel() }}</p>
      <ShipCompositionChart :groups="composition" @select="emit('openShipGroup', $event)" />
      <button class="overview-more" @click="emit('openShips')">查看全部船舶 ›</button>
    </section>
  </section>
</template>
