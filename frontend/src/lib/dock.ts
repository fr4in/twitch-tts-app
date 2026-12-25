import type { Job, Status } from './types'

export type DockPhase = 'disconnected' | 'stopped' | 'muted' | 'speaking' | 'ready'

export const ACTIVE_JOB_STATUSES: Job['status'][] = ['queued', 'synthesizing', 'ready', 'playing']

export const DOCK_STATUS_LABELS: Record<DockPhase, string> = {
  disconnected: 'Нет связи',
  stopped: 'Остановлен',
  muted: 'Мут',
  speaking: 'Говорит',
  ready: 'Готов',
}

export function isBotRunning(status: Status | null): boolean {
  if (!status) return false
  return (
    Boolean(status.running) ||
    ['connecting', 'reconnecting', 'connected'].includes(status.bot_state)
  )
}

export function dockPhase(connected: boolean, status: Status | null): DockPhase {
  if (!connected || !status) return 'disconnected'
  if (!isBotRunning(status)) return 'stopped'
  if (status.audio?.muted) return 'muted'
  if (status.current_job || status.active_jobs?.some((job) => job.status === 'playing')) {
    return 'speaking'
  }
  return 'ready'
}

export function dockStatusLabel(phase: DockPhase): string {
  return DOCK_STATUS_LABELS[phase]
}

export function isActiveJob(job: Job): boolean {
  return ACTIVE_JOB_STATUSES.includes(job.status)
}

export function activeQueue(jobs: Job[]): Job[] {
  return jobs.filter(isActiveJob)
}

export function nextJobs(jobs: Job[], limit = 2): Job[] {
  return jobs
    .filter((job) => isActiveJob(job) && job.status !== 'playing')
    .slice(0, limit)
}

export function historyJobs(jobs: Job[], limit = 5): Job[] {
  return jobs
    .filter((job) => !isActiveJob(job))
    .slice()
    .reverse()
    .slice(0, limit)
}

export function clampVolume(value: number): number {
  const num = Number(value)
  if (!Number.isFinite(num)) return 100
  return Math.max(0, Math.min(100, Math.round(num)))
}
