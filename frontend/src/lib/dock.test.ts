import { describe, expect, it } from 'vitest'
import type { Job, Status } from './types'
import {
  activeQueue,
  clampVolume,
  dockPhase,
  dockStatusLabel,
  historyJobs,
  isBotRunning,
  nextJobs,
} from './dock'

function makeJob(overrides: Partial<Job> = {}): Job {
  return {
    id: 'job-1',
    message_id: 'msg-1',
    nick: 'viewer',
    display_name: 'Viewer',
    level: 'all',
    voice: 'f1',
    text: 'привет',
    status: 'queued',
    error: null,
    created_at: 0,
    updated_at: 0,
    ...overrides,
  }
}

function makeStatus(overrides: Partial<Status> = {}): Status {
  return {
    version: '0.0.0-test',
    running: true,
    bot_state: 'connected',
    bot_message: '',
    channel: 'demo_channel',
    overlay_url: 'http://127.0.0.1:52741/overlay',
    dock_url: 'http://127.0.0.1:52741/dock',
    auth: { authorized: true, login: '', flow_state: 'idle', flow_message: '' },
    audio: { output: 'device', device: null, volume: 100, muted: false },
    queue: { generation: 0, playback: 0, active: 0, backlog_ms: 0, fast_chat_active: false },
    active_jobs: [],
    current_job: null,
    stats: { accepted: 0, spoken: 0, skipped: 0, errors: 0, started_at: 0 },
    voices: 0,
    default_voice: 'f1',
    hotkeys: { enabled: false, start: '', stop: '', skip: '' },
    ...overrides,
  }
}

describe('dock status', () => {
  it('chooses the phase by priority', () => {
    expect(dockPhase(false, makeStatus())).toBe('disconnected')
    expect(dockPhase(true, null)).toBe('disconnected')
    expect(dockPhase(true, makeStatus({ running: false, bot_state: 'stopped' }))).toBe('stopped')
    expect(
      dockPhase(true, makeStatus({ audio: { output: 'device', device: null, volume: 50, muted: true } })),
    ).toBe('muted')
    expect(dockPhase(true, makeStatus({ current_job: makeJob({ status: 'playing' }) }))).toBe(
      'speaking',
    )
    expect(dockPhase(true, makeStatus())).toBe('ready')
  })

  it('treats connecting states as running and maps labels', () => {
    expect(isBotRunning(makeStatus({ running: false, bot_state: 'connecting' }))).toBe(true)
    expect(isBotRunning(makeStatus({ running: false, bot_state: 'stopped' }))).toBe(false)
    expect(isBotRunning(null)).toBe(false)
    expect(
      [
        dockStatusLabel('disconnected'),
        dockStatusLabel('stopped'),
        dockStatusLabel('muted'),
        dockStatusLabel('speaking'),
        dockStatusLabel('ready'),
      ],
    ).toEqual(['Нет связи', 'Остановлен', 'Мут', 'Говорит', 'Готов'])
  })
})

describe('dock queues', () => {
  const playing = makeJob({ id: 'playing', status: 'playing' })
  const ready = makeJob({ id: 'ready', status: 'ready' })
  const queued = makeJob({ id: 'queued', status: 'queued' })
  const done = makeJob({ id: 'done', status: 'done' })
  const skipped = makeJob({ id: 'skipped', status: 'skipped', skip_reason: 'Только смайлы' })

  it('filters active queue preserving order', () => {
    expect(activeQueue([queued, done, playing, skipped, ready]).map((job) => job.id)).toEqual([
      'queued',
      'playing',
      'ready',
    ])
  })

  it('returns only upcoming phrases for the medium preview', () => {
    const jobs = [playing, ready, queued, done, makeJob({ id: 'third' })]
    expect(nextJobs(jobs).map((job) => job.id)).toEqual(['ready', 'queued'])
    expect(nextJobs(jobs, 1).map((job) => job.id)).toEqual(['ready'])
  })

  it('returns newest terminal jobs for history', () => {
    const jobs = [done, queued, skipped, playing, makeJob({ id: 'done-2', status: 'error' })]
    expect(historyJobs(jobs, 5).map((job) => job.id)).toEqual(['done-2', 'skipped', 'done'])
    expect(historyJobs(jobs, 2).map((job) => job.id)).toEqual(['done-2', 'skipped'])
  })

  it('clamps volume to 0..100', () => {
    expect(clampVolume(-10)).toBe(0)
    expect(clampVolume(150)).toBe(100)
    expect(clampVolume(42.6)).toBe(43)
    expect(clampVolume(Number.NaN)).toBe(100)
  })
})
