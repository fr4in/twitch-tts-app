import type { Job, JobTextSegment, JobTimings } from './types'

export const LEVEL_LABELS: Record<string, string> = {
  all: 'Без роли',
  subscriber: 'Подписчики',
  vip: 'VIP',
  mod: 'Модераторы',
  broadcaster: 'Стример',
  whitelist: 'Whitelist',
}

export const LEVEL_ORDER = ['all', 'subscriber', 'vip', 'mod', 'broadcaster', 'whitelist'] as const

export const STATUS_LABELS: Record<string, string> = {
  queued: 'В очереди',
  synthesizing: 'Синтез',
  ready: 'Готово',
  playing: 'Играет',
  done: 'Озвучено',
  skipped: 'Пропущено',
  error: 'Ошибка',
}

export const BOT_STATE_LABELS: Record<string, string> = {
  connected: 'Подключено',
  connecting: 'Подключение',
  reconnecting: 'Переподключение',
  unauthorized: 'Нет авторизации',
  error: 'Ошибка',
  stopped: 'Остановлен',
}

export function botStateLabel(state: string): string {
  return BOT_STATE_LABELS[state] || state
}

export function botStateTone(state: string): 'green' | 'amber' | 'red' | 'gray' {
  if (state === 'connected') return 'green'
  if (state === 'connecting' || state === 'reconnecting') return 'amber'
  if (state === 'unauthorized' || state === 'error') return 'red'
  return 'gray'
}

export function connectionStateLabel(state: string): string {
  if (state === 'connected') return 'Подключено'
  if (state === 'connecting' || state === 'reconnecting') return 'Переподключение'
  return 'Отключено'
}

const HOTKEY_MODIFIERS: Record<string, string> = {
  ctrl: 'Ctrl',
  control: 'Ctrl',
  alt: 'Alt',
  shift: 'Shift',
  win: 'Win',
  super: 'Win',
}

const HOTKEY_KEYS: Record<string, string> = {
  space: 'Space',
  enter: 'Enter',
  return: 'Enter',
  tab: 'Tab',
  esc: 'Esc',
  escape: 'Esc',
  backspace: 'Backspace',
  delete: 'Delete',
  del: 'Delete',
  insert: 'Insert',
  home: 'Home',
  end: 'End',
  pgup: 'PgUp',
  pageup: 'PgUp',
  pgdn: 'PgDn',
  pagedown: 'PgDn',
  left: '←',
  up: '↑',
  right: '→',
  down: '↓',
  plus: '+',
  minus: '-',
  comma: ',',
  period: '.',
}

export function pluralize(count: number, one: string, few: string, many: string): string {
  const value = Math.abs(Math.trunc(Number(count) || 0)) % 100
  if (value >= 11 && value <= 14) return many
  const last = value % 10
  if (last === 1) return one
  if (last === 2 || last === 3 || last === 4) return few
  return many
}

export function formatHotkey(value: string | null | undefined): string {
  const raw = String(value || '').trim()
  if (!raw) return ''
  const lower = raw.toLowerCase()
  const parts = lower.endsWith('++')
    ? [
        ...lower
          .slice(0, -2)
          .split('+')
          .map((part) => part.trim())
          .filter(Boolean),
        'plus',
      ]
    : lower
        .split('+')
        .map((part) => part.trim())
        .filter(Boolean)
  if (parts.length === 0) return ''
  const key = parts[parts.length - 1]
  let keyLabel = ''
  const numpad = /^(?:kp_|num)(\d)$/.exec(key)
  if (numpad) keyLabel = `Num ${numpad[1]}`
  else if (/^f([1-9]|1[0-9]|2[0-4])$/.test(key)) keyLabel = key.toUpperCase()
  else if (key.length === 1) keyLabel = key.toUpperCase()
  else keyLabel = HOTKEY_KEYS[key] || key.charAt(0).toUpperCase() + key.slice(1)
  const mods = parts
    .slice(0, -1)
    .map((part) => HOTKEY_MODIFIERS[part] || part.charAt(0).toUpperCase() + part.slice(1))
  return [...mods, keyLabel].join('+')
}

export function formatClock(ms: number | null | undefined): string {
  const value = Number.isFinite(Number(ms)) ? Math.max(0, Number(ms)) : 0
  const totalSeconds = Math.floor(value / 1000)
  const minutes = Math.floor(totalSeconds / 60)
  const seconds = totalSeconds % 60
  return `${minutes}:${String(seconds).padStart(2, '0')}`
}

export function jobTone(status: string): 'green' | 'amber' | 'red' | 'gray' | 'purple' {
  if (status === 'done') return 'green'
  if (status === 'playing') return 'purple'
  if (status === 'queued' || status === 'synthesizing' || status === 'ready') return 'amber'
  if (status === 'error') return 'red'
  return 'gray'
}

export function formatTime(ts: number): string {
  try {
    return new Date(ts * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  } catch {
    return ''
  }
}

export function formatAgo(job: Job): string {
  return formatTime(job.created_at)
}

export function voiceLabel(voices: { alias: string; label: string }[], alias: string | null | undefined): string {
  if (!alias) return 'По умолчанию'
  return voices.find((voice) => voice.alias === alias)?.label || alias
}

export function formatMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return '—'
  const value = Math.max(0, ms)
  if (value < 1000) return `${Math.round(value)} мс`
  return `${(value / 1000).toFixed(2).replace('.', ',')} с`
}

export function latencyTone(
  ms: number | null | undefined,
  warnMs = 3000,
): 'green' | 'amber' | 'red' | 'gray' {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) return 'gray'
  const threshold = warnMs > 0 ? warnMs : 3000
  if (ms < threshold / 2) return 'green'
  if (ms < threshold) return 'amber'
  return 'red'
}

export function segmentsText(
  segments: JobTextSegment[] | null | undefined,
  fallback = '',
): string {
  if (!segments || segments.length === 0) return fallback
  return segments.map((segment) => segment.text).join(' ')
}

export function queueWaitMs(timings: JobTimings | null | undefined): number {
  if (!timings) return 0
  return Math.max(0, (timings.queue_ms ?? 0) + (timings.play_wait_ms ?? 0))
}

export function timingsBreakdown(timings: JobTimings | null | undefined): string {
  if (!timings) return ''
  const parts = [
    `синтез ${formatMs(timings.synth_ms)}`,
    `обработка ${formatMs(timings.fx_ms)}`,
    `очередь ${formatMs(timings.queue_ms)}`,
    `плеер ${formatMs(timings.play_wait_ms)}`,
  ]
  if (timings.first_sound_ms !== undefined && timings.first_sound_ms !== null) {
    parts.push(`первый звук ${formatMs(timings.first_sound_ms)}`)
  }
  return parts.join(' · ')
}
