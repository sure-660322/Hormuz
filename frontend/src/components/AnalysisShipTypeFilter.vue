<script setup lang="ts">
import { computed, ref, useId } from 'vue'
import { IconChevronDown } from '@tabler/icons-vue'
import { allShipTypesSelected, groupAreaShipTypes } from '../domain/areaActivity'

const props = defineProps<{ options: readonly { value: string; label: string }[] }>()
const selected = defineModel<string[]>({ required: true })
const expanded = ref(false)
const otherListId = useId()
const groups = computed(() => groupAreaShipTypes(props.options))
const allValues = computed(() => props.options.map(option => option.value))
const otherValues = computed(() => groups.value.other.map(option => option.value))
const allChecked = computed(() => allShipTypesSelected(selected.value, allValues.value))
const otherChecked = computed(() => allShipTypesSelected(selected.value, otherValues.value))
const otherMixed = computed(() => !otherChecked.value && otherValues.value.some(value => selected.value.includes(value)))

function selectAll(event: Event) {
  selected.value = (event.target as HTMLInputElement).checked ? [...allValues.value] : []
}

function selectOther(event: Event) {
  const primary = selected.value.filter(value => !otherValues.value.includes(value))
  selected.value = (event.target as HTMLInputElement).checked ? [...primary, ...otherValues.value] : primary
}
</script>

<template>
  <fieldset v-if="options.length" class="ship-type-filter">
    <legend>船型</legend>
    <div class="primary-types">
      <label class="type-option" :class="{ selected: allChecked }">
        <input type="checkbox" aria-label="全部船型" :checked="allChecked" @change="selectAll" /> 全部
      </label>
      <label v-for="option in groups.primary" :key="option.value" class="type-option" :class="{ selected: selected.includes(option.value) }">
        <input v-model="selected" type="checkbox" :value="option.value" /> {{ option.label }}
      </label>
      <div v-if="groups.other.length" class="other-control" :class="{ selected: otherChecked || otherMixed }">
        <label class="type-option">
          <input type="checkbox" aria-label="其他船型" :checked="otherChecked" :indeterminate="otherMixed" @change="selectOther" /> 其他
        </label>
        <button type="button" :aria-controls="otherListId" :aria-expanded="expanded"
                :aria-label="expanded ? '收起其他船型' : '展开其他船型'" @click="expanded = !expanded">
          <IconChevronDown :size="16" aria-hidden="true" />
        </button>
      </div>
    </div>
    <div v-if="groups.other.length" v-show="expanded" :id="otherListId" class="other-types">
      <label v-for="option in groups.other" :key="option.value" class="secondary-option">
        <input v-model="selected" type="checkbox" :value="option.value" /> {{ option.label }}
      </label>
    </div>
  </fieldset>
</template>

<style scoped>
.ship-type-filter { min-width: 0; margin: 0; padding: 0; border: 0; }
legend { padding: 0 0 5px; color: var(--muted); font-size: 12px; }
.primary-types { display: flex; flex-wrap: wrap; gap: 6px; }
.type-option, .secondary-option { display: inline-flex; align-items: center; gap: 6px; cursor: pointer; }
.type-option, .other-control { border: 1px solid var(--line); border-radius: 8px; }
.type-option { min-height: 32px; padding: 4px 8px; color: var(--ink); font-size: 12px; }
.selected { background: color-mix(in srgb, var(--accent) 10%, transparent); border-color: color-mix(in srgb, var(--accent) 52%, var(--line)); }
input { flex: none; margin: 0; accent-color: var(--accent); }
.other-control { display: inline-flex; }
.other-control .type-option { border: 0; }
.other-control button {
  display: grid; place-items: center; padding: 0 6px; border: 0; border-left: 1px solid var(--line);
  border-radius: 0 7px 7px 0; color: var(--muted); background: transparent; cursor: pointer;
}
.other-control button:hover { color: var(--ink); background: var(--wash); }
.other-control button[aria-expanded="true"] svg { transform: rotate(180deg); }
.other-types { display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 138px), 1fr)); gap: 6px 10px; margin-top: 8px; padding: 8px 0; border-top: 1px solid var(--line); }
.secondary-option { min-width: 0; min-height: 26px; color: var(--ink); font-size: 12px; overflow-wrap: anywhere; }
button:focus-visible, input:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
</style>
