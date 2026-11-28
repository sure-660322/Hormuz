import { onBeforeUnmount, onMounted, shallowRef } from 'vue'

// Canvas charts need resolved CSS colors. Re-read only when the workspace theme changes.
export function useChartColors() {
  const root = document.documentElement
  function readColors() {
    const tokens = getComputedStyle(root)
    return {
      label: tokens.getPropertyValue('--muted').trim(),
      grid: tokens.getPropertyValue('--line').trim(),
    }
  }
  const colors = shallowRef(readColors())
  const observer = new MutationObserver(() => { colors.value = readColors() })
  onMounted(() => observer.observe(root, { attributes: true, attributeFilter: ['data-theme'] }))
  onBeforeUnmount(() => observer.disconnect())
  return colors
}
