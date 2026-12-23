import { describe, expect, it } from 'vitest'
import {
  botStateTone,
  connectionStateLabel,
  formatClock,
  formatHotkey,
  formatMs,
  jobTone,
  latencyTone,
  pluralize,
  queueWaitMs,
  segmentsText,
  timingsBreakdown,
  voiceLabel,
} from './format'

describe('format helpers', () => {
  it('formats durations', () => {
    expect(formatMs(null)).toBe('—')
    expect(formatMs(Number.NaN)).toBe('—')
    expect(formatMs(999)).toBe('999 мс')
    expect(formatMs(1500)).toBe('1,50 с')
    expect(formatClock(65_000)).toBe('1:05')
    expect(formatClock(Number.NaN)).toBe('0:00')
  })

  it('formats hotkeys', () => {
    expect(formatHotkey('')).toBe('')
    expect(formatHotkey('ctrl+kp_5')).toBe('Ctrl+Num 5')
    expect(formatHotkey('ctrl+alt+k')).toBe('Ctrl+Alt+K')
    expect(formatHotkey('ctrl++')).toBe('Ctrl++')
    expect(formatHotkey('f9')).toBe('F9')
    expect(formatHotkey('space')).toBe('Space')
  })

  it('pluralizes russian nouns', () => {
    expect(pluralize(1, 'запись', 'записи', 'записей')).toBe('запись')
    expect(pluralize(2, 'запись', 'записи', 'записей')).toBe('записи')
    expect(pluralize(5, 'запись', 'записи', 'записей')).toBe('записей')
    expect(pluralize(11, 'запись', 'записи', 'записей')).toBe('записей')
    expect(pluralize(21, 'запись', 'записи', 'записей')).toBe('запись')
    expect(pluralize(22, 'запись', 'записи', 'записей')).toBe('записи')
    expect(pluralize(0, 'голос', 'голоса', 'голосов')).toBe('голосов')
  })

  it('builds timings breakdown with optional first sound', () => {
    const base = { queue_ms: 10, synth_ms: 250, fx_ms: 5, play_wait_ms: 20, total_ms: 300 }
    expect(timingsBreakdown(base)).toBe('синтез 250 мс · обработка 5 мс · очередь 10 мс · плеер 20 мс')
    expect(timingsBreakdown({ ...base, first_sound_ms: 320 })).toContain('первый звук 320 мс')
    expect(timingsBreakdown(null)).toBe('')
    expect(queueWaitMs(base)).toBe(30)
    expect(queueWaitMs(null)).toBe(0)
  })

  it('builds full text from segments and falls back to plain text', () => {
    expect(
      segmentsText(
        [
          { text: 'Kappa', spoken: false },
          { text: 'привет', spoken: true },
        ],
        'привет',
      ),
    ).toBe('Kappa привет')
    expect(segmentsText([], 'привет')).toBe('привет')
    expect(segmentsText(null, 'привет')).toBe('привет')
  })

  it('maps states and tones', () => {
    expect(botStateTone('connected')).toBe('green')
    expect(botStateTone('reconnecting')).toBe('amber')
    expect(botStateTone('unauthorized')).toBe('red')
    expect(botStateTone('stopped')).toBe('gray')
    expect(connectionStateLabel('connected')).toBe('Подключено')
    expect(connectionStateLabel('connecting')).toBe('Переподключение')
    expect(connectionStateLabel('stopped')).toBe('Отключено')
    expect(jobTone('playing')).toBe('purple')
    expect(jobTone('error')).toBe('red')
    expect(latencyTone(1499)).toBe('green')
    expect(latencyTone(1500)).toBe('amber')
    expect(latencyTone(3000)).toBe('red')
    expect(latencyTone(1000, 4000)).toBe('green')
    expect(latencyTone(2500, 4000)).toBe('amber')
    expect(latencyTone(4000, 4000)).toBe('red')
    expect(latencyTone(null)).toBe('gray')
  })

  it('resolves voice labels', () => {
    const voices = [{ alias: 'f1', label: 'Supertonic F1' }]
    expect(voiceLabel(voices, 'f1')).toBe('Supertonic F1')
    expect(voiceLabel(voices, 'custom')).toBe('custom')
    expect(voiceLabel(voices, null)).toBe('По умолчанию')
  })
})
