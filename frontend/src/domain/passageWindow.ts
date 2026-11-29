const DAY_MS = 86_400_000
const MIDNIGHT = 'T00:00:00.000'

export interface PassageWindowForm {
  start: string
  end: string
  offset: string
  timed: boolean
}

export function dateWindow(start: string, end: string): PassageWindowForm {
  return { start, end, offset: 'Z', timed: false }
}

export function passageOffset(startAt: string): string {
  const offset = /[+-]\d{2}:\d{2}$/.exec(startAt)?.[0]
  return !offset || offset === '+00:00' || offset === '-00:00' ? 'Z' : offset
}

export function offsetLabel(offset: string): string {
  if (offset === 'Z') return 'UTC'
  return offset === '+08:00' ? '北京时间' : `UTC${offset}`
}

function localTimestamp(at: number, offset: string): string {
  const origin = Date.parse(`1970-01-01T00:00:00${offset}`)
  return new Date(at - origin).toISOString().slice(0, -1)
}

export function restorePassageWindow(startAt: string, endAt: string): PassageWindowForm {
  const offset = passageOffset(startAt)
  const start = localTimestamp(Date.parse(startAt), offset)
  const end = localTimestamp(Date.parse(endAt), offset)
  if (!start.endsWith(MIDNIGHT) || !end.endsWith(MIDNIGHT)) {
    return { start, end, offset, timed: true }
  }
  // The API's exclusive midnight corresponds to the preceding inclusive date in the picker.
  return { start: start.slice(0, 10), end: localTimestamp(Date.parse(endAt) - 1, offset).slice(0, 10),
           offset, timed: false }
}

export function passageBounds(form: PassageWindowForm): { start: string; end: string } | null {
  if (!form.start || !form.end) return null
  if (form.timed) return { start: `${form.start}${form.offset}`, end: `${form.end}${form.offset}` }
  const nextDay = new Date(Date.parse(`${form.end}${MIDNIGHT}Z`) + DAY_MS).toISOString().slice(0, 10)
  return { start: `${form.start}${MIDNIGHT}${form.offset}`, end: `${nextDay}${MIDNIGHT}${form.offset}` }
}

export function passageDurationDays(startAt: string, endAt: string): number {
  return (Date.parse(endAt) - Date.parse(startAt)) / DAY_MS
}

export function passageWindowLabel(startAt: string, endAt: string): string {
  const { start, end, offset, timed } = restorePassageWindow(startAt, endAt)
  const format = (value: string) => value.replace('T', ' ').replace(/\.000$/, '').replace(/:00$/, '')
  return `${format(start)} 至 ${format(end)}（${offsetLabel(offset)}${timed ? '，终点不含' : ''}）`
}

export function passageObservationTime(at: string, offset: string): string {
  return `${localTimestamp(Date.parse(at), offset).slice(0, 19).replace('T', ' ')} ${offsetLabel(offset)}`
}
