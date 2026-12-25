import { api, subscribeEvents, type EventStreamSubscription } from './api'
import { clampVolume } from './dock'
import type { Job, Status } from './types'

const RECONNECT_MIN_MS = 1500
const RECONNECT_MAX_MS = 4000
const NOTICE_TIMEOUT_MS = 4000

class DockState {
  status = $state<Status | null>(null)
  jobs = $state<Job[]>([])
  connected = $state(false)
  busyAction = $state<string | null>(null)
  volumeDraft = $state<number | null>(null)
  notice = $state<string | null>(null)
  private source: EventStreamSubscription | null = null
  private retryTimer: number | null = null
  private noticeTimer: number | null = null
  private retryDelay = RECONNECT_MIN_MS
  private destroyed = false

  async init(): Promise<void> {
    this.destroyed = false
    await Promise.allSettled([this.refreshStatus(), this.refreshJobs()])
    this.connect()
  }

  destroy(): void {
    this.destroyed = true
    this.closeSource()
    this.clearRetry()
    if (this.noticeTimer !== null) {
      window.clearTimeout(this.noticeTimer)
      this.noticeTimer = null
    }
  }

  private closeSource(): void {
    if (this.source) {
      this.source.close()
      this.source = null
    }
  }

  private clearRetry(): void {
    if (this.retryTimer !== null) {
      window.clearTimeout(this.retryTimer)
      this.retryTimer = null
    }
  }

  private scheduleReconnect(): void {
    if (this.destroyed || this.retryTimer !== null) return
    const delay = this.retryDelay
    this.retryDelay = Math.min(RECONNECT_MAX_MS, Math.round(this.retryDelay * 1.4))
    this.retryTimer = window.setTimeout(() => {
      this.retryTimer = null
      this.connect()
    }, delay)
  }

  private connect(): void {
    if (this.destroyed) return
    this.closeSource()
    this.source = subscribeEvents({
      onOpen: () => {
        this.connected = true
        this.retryDelay = RECONNECT_MIN_MS
        void this.refreshStatus()
        void this.refreshJobs()
      },
      onError: () => {
        this.connected = false
        this.closeSource()
        this.scheduleReconnect()
      },
      events: {
        status: (event) => {
          const data = this.parse<Status>(event)
          if (!data) return
          this.connected = true
          this.status = data
        },
        jobs: (event) => {
          const data = this.parse<Job[]>(event)
          if (data) this.jobs = data
        },
      },
    })
  }

  private parse<T>(event: Event): T | null {
    try {
      return JSON.parse((event as MessageEvent).data) as T
    } catch {
      return null
    }
  }

  private async refreshStatus(): Promise<void> {
    try {
      this.status = await api<Status>('/api/status')
    } catch {
      /* сервер ещё поднимается */
    }
  }

  private async refreshJobs(): Promise<void> {
    try {
      const data = await api<{ jobs: Job[] }>('/api/jobs')
      this.jobs = data.jobs
    } catch {
      /* ignore */
    }
  }

  private setNotice(message: string | null): void {
    this.notice = message
    if (this.noticeTimer !== null) {
      window.clearTimeout(this.noticeTimer)
      this.noticeTimer = null
    }
    if (message) {
      this.noticeTimer = window.setTimeout(() => {
        this.noticeTimer = null
        this.notice = null
      }, NOTICE_TIMEOUT_MS)
    }
  }

  private errorMessage(error: unknown): string {
    return error instanceof Error ? error.message : String(error)
  }

  private async runAction<T>(name: string, request: () => Promise<T>): Promise<T | null> {
    if (this.busyAction !== null) return null
    this.busyAction = name
    try {
      const result = await request()
      this.setNotice(null)
      return result
    } catch (error) {
      this.setNotice(this.errorMessage(error))
      return null
    } finally {
      this.busyAction = null
    }
  }

  async start(): Promise<void> {
    if (!this.connected) return
    const status = await this.runAction('start', () =>
      api<Status>('/api/bot/start', { method: 'POST' }),
    )
    if (status) this.status = status
  }

  async stop(): Promise<void> {
    if (!this.connected) return
    const status = await this.runAction('stop', () =>
      api<Status>('/api/bot/stop', { method: 'POST' }),
    )
    if (status) this.status = status
  }

  async skip(): Promise<void> {
    if (!this.connected) return
    await this.runAction('skip', () => api('/api/skip', { method: 'POST' }))
  }

  private async pushAudioState(patch: { volume?: number; muted?: boolean }): Promise<boolean> {
    if (!this.connected) return false
    try {
      this.status = await api<Status>('/api/audio/state', {
        method: 'POST',
        body: JSON.stringify(patch),
      })
      this.setNotice(null)
      return true
    } catch (error) {
      this.setNotice(this.errorMessage(error))
      return false
    }
  }

  async toggleMute(): Promise<void> {
    if (!this.status) return
    await this.pushAudioState({ muted: !this.status.audio.muted })
  }

  previewVolume(value: number): void {
    this.volumeDraft = clampVolume(value)
  }

  async commitVolume(value: number): Promise<void> {
    const volume = clampVolume(value)
    this.volumeDraft = volume
    try {
      await this.pushAudioState({ volume })
    } finally {
      if (this.volumeDraft === volume) this.volumeDraft = null
    }
  }
}

export const dock = new DockState()
