<script setup lang="ts">
import type { LayerState } from '../domain/maritime'
defineProps<{
  harbourStatus: string
  countryStatus: string
  effectiveVector: number
}>()
const layers = defineModel<LayerState>('layers', { required: true })
const vectorMinutes = defineModel<number>('vectorMinutes', { required: true })
const vectorLinked = defineModel<boolean>('vectorLinked', { required: true })
const emit = defineEmits<{
  close: []
}>()
const layerOptions: { key: keyof LayerState; label: string }[] = [
  { key: 'countries', label: '国界与中文国名' },
  { key: 'ships', label: '船位' },
  { key: 'tracks', label: '选中船舶轨迹' },
  { key: 'events', label: '海事事件' },
  { key: 'seamarks', label: '航标与海事参考' },
  { key: 'harbours', label: '港口' },
  { key: 'dwell', label: '停留识别（锚泊/漂航/慢速）' },
  { key: 'encounters', label: '相遇分析' },
]
</script>
<template>
  <section class="layers-popover" role="dialog" aria-label="地图图层">
    <header class="popover-head">
      <h2>图层</h2>
      <button aria-label="关闭图层面板" @click="emit('close')">×</button>
    </header>
    <div class="popover-body">
      <h3 class="group-label">业务与参考图层</h3>
      <label v-for="item in layerOptions" :key="item.key" class="layer-row"
        ><input
          type="checkbox"
          :aria-label="item.label"
          :checked="layers[item.key]"
          @change="
            layers = {
              ...layers,
              [item.key]: ($event.target as HTMLInputElement).checked,
            }
          "
        /><span
          ><strong>{{ item.label }}</strong
          ><small v-if="item.key === 'countries' && layers.countries" role="status">{{ countryStatus }}</small>
          <small
            v-if="item.key === 'harbours' && layers.harbours"
            role="status"
            >{{ harbourStatus }}</small
          ></span
        ></label
      >
      <h3 class="group-label">待接入数据</h3>
      <div
        v-for="name in ['航道边界', '风险区域', 'AIS 密度']"
        :key="name"
        class="layer-row unavailable"
      >
        <input type="checkbox" disabled :aria-label="name + '尚未接入'" /><span
          ><strong>{{ name }}</strong
          ></span
        >
      </div>
      <h3 class="group-label">显示设置</h3>
      <div class="popover-settings">
        <label>速度矢量 <select v-model.number="vectorMinutes"><option :value="3">3 分钟</option><option :value="6">6 分钟</option><option :value="12">12 分钟</option></select></label>
        <label><input type="checkbox" v-model="vectorLinked" /> 随回放倍率调整（当前 {{ effectiveVector }} 分钟）</label>
        <p class="caption">实线为船首向，虚线为航向外推。</p>
      </div>
      <div class="detail-section">
        <h3>底图来源</h3>
        <p class="caption">
          OpenStreetMap / OpenSeaMap
        </p>
      </div>
    </div>
  </section>
</template>
