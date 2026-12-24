import { api, fetchVoiceTest, subscribeEvents } from './api'
import { formatMs, queueWaitMs, timingsBreakdown } from './format'
import type {
  AuthStatus,
  AutostartStatus,
  CacheSettings,
  ChannelPointReward,
  ChannelPointRewardCreate,
  Config,
  Device,
  FallbackSettings,
  Job,
  JobTimings,
  LocalVoiceOption,
  LogItem,
  ModelsStatus,
  ProviderInfo,
  ProvidersResponse,
  Status,
  UpdateStatus,
  UserEntry,
  Voice,
} from './types'

export type PageId = 'overview' | 'voices' | 'users' | 'queue' | 'logs' | 'settings'
export type SettingsSection = 'chat' | 'sound' | 'connections' | 'app'

export interface Toast {
  id: number
  kind: 'info' | 'success' | 'error'
  message: string
}

let toastSeq = 0

class AppState {
  status = $state<Status | null>(null)
  jobs = $state<Job[]>([])
  logs = $state<LogItem[]>([])
  config = $state<Config | null>(null)
  voices = $state<Voice[]>([])
  modelsStatus = $state<ModelsStatus | null>(null)
  users = $state<UserEntry[]>([])
  chatters = $state<string[]>([])
  devices = $state<Device[]>([])
  autostart = $state<AutostartStatus | null>(null)
  auth = $state<AuthStatus | null>(null)
  providers = $state<ProviderInfo[]>([])
  updates = $state<UpdateStatus | null>(null)
  dismissedUpdateVersion = $state<string | null>(null)
  updatePromptVersion = $state<string | null>(null)
  fallback = $state<FallbackSettings>({ to_local: true, voice: '' })
  localVoices = $state<LocalVoiceOption[]>([])
  freeVoices = $state<LocalVoiceOption[]>([])
  cache = $state<CacheSettings>({
    enabled: false,
    max_entries: 128,
    max_bytes: 20 * 1024 * 1024,
    max_text_chars: 160,
  })
  page = $state<PageId>('overview')
  settingsSection = $state<SettingsSection>('chat')
  sseConnected = $state(false)
  toasts = $state<Toast[]>([])
  busyAction = $state<string | null>(null)
  voiceTestLoading = $state<string | null>(null)
  private source: { close(): void } | null = null
  private audio: HTMLAudioElement | null = null
  private voiceAudioUrl: string | null = null
  private hashHandler: (() => void) | null = null
  private sseHadError = false

  async init(): Promise<void> {
    await this.refreshConfig()
    await Promise.allSettled([
      this.refreshStatus(),
      this.refreshJobs(),
      this.refreshVoices(),
      this.refreshUsers(),
      this.refreshChatters(),
      this.refreshDevices(),
      this.refreshAutostart(),
      this.refreshAuth(),
      this.refreshProviders(),
      this.refreshUpdates(),
      this.refreshLogs(),
    ])
    this.connectEvents()
    this.watchHash()
  }

  private watchHash(): void {
    const apply = () => {
      const hash = window.location.hash.replace('#', '')
      const pages: PageId[] = ['overview', 'voices', 'users', 'queue', 'logs', 'settings']
      if (pages.includes(hash as PageId)) this.page = hash as PageId
    }
    this.hashHandler = apply
    window.addEventListener('hashchange', apply)
    apply()
  }

  destroy(): void {
    if (this.source) {
      this.source.close()
      this.source = null
    }
    if (this.hashHandler) {
      window.removeEventListener('hashchange', this.hashHandler)
      this.hashHandler = null
    }
    if (this.audio) {
      this.audio.pause()
      this.audio = null
    }
    this.releaseVoiceAudioUrl()
  }

  private releaseVoiceAudioUrl(): void {
    if (this.voiceAudioUrl) {
      URL.revokeObjectURL(this.voiceAudioUrl)
      this.voiceAudioUrl = null
    }
  }

  private parseEvent<T>(event: Event): T | null {
    try {
      return JSON.parse((event as MessageEvent).data) as T
    } catch {
      return null
    }
  }

  navigate(page: PageId): void {
    this.page = page
    if (window.location.hash !== `#${page}`) {
      history.replaceState(null, '', `#${page}`)
    }
  }

  openSettingsSection(section: SettingsSection): void {
    this.settingsSection = section
    this.navigate('settings')
  }

  connectEvents(): void {
    if (this.source) this.source.close()
    this.sseHadError = false
    this.source = subscribeEvents({
      onOpen: () => {
        const reconnected = this.sseHadError
        this.sseHadError = false
        this.sseConnected = true
        if (reconnected) {
          void this.refreshStatus()
          void this.refreshJobs()
        }
      },
      onError: () => {
        this.sseConnected = false
        this.sseHadError = true
      },
      events: {
        status: (event) => {
          const data = this.parseEvent<Status>(event)
          if (data) this.status = data
        },
        jobs: (event) => {
          const data = this.parseEvent<Job[]>(event)
          if (data) this.jobs = data
        },
        log: (event) => {
          const item = this.parseEvent<LogItem>(event)
          if (item) this.logs = [...this.logs.slice(-499), item]
        },
        auth: (event) => {
          const data = this.parseEvent<AuthStatus>(event)
          if (data) this.auth = data
        },
        config: (event) => {
          const data = this.parseEvent<Config>(event)
          if (data) this.config = data
        },
        users: () => {
          void this.refreshUsers()
        },
        providers: () => {
          void this.refreshProviders()
          void this.refreshVoices()
        },
        update: (event) => {
          try {
            this.applyUpdateStatus(JSON.parse((event as MessageEvent).data) as UpdateStatus)
          } catch {
            /* ignore */
          }
        },
        latency: (event) => {
          try {
            const data = JSON.parse((event as MessageEvent).data) as {
              job_id?: string
              nick?: string
              voice?: string
              engine?: string
              engine_label?: string
              timings?: JobTimings
              slow_synth?: boolean
            }
            const cfg = this.config?.latency
            const timings = data?.timings
            if (!cfg || !timings) return
            const synthMs = timings.synth_ms ?? 0
            const slowSynth = Boolean(
              cfg.warn_enabled &&
                (typeof data.slow_synth === 'boolean' ? data.slow_synth : synthMs >= cfg.warn_ms),
            )
            if (!slowSynth && !cfg.show_after_each) return
            const who =
              (data.nick ? `${data.nick} → ` : '') + (data.engine_label || data.engine || '—')
            if (slowSynth) {
              this.toast(
                `Медленный синтез ${formatMs(synthMs)} · ${who}: ${timingsBreakdown(timings)}`,
                'error',
              )
            } else {
              this.toast(
                `Синтез ${formatMs(synthMs)} · ожидание ${formatMs(queueWaitMs(timings))} · ${who}: ${timingsBreakdown(timings)}`,
                'info',
              )
            }
          } catch {
            /* некорректное событие — игнорируем */
          }
        },
      },
    })
  }

  toast(message: string, kind: Toast['kind'] = 'info'): void {
    const id = ++toastSeq
    this.toasts = [...this.toasts, { id, kind, message }]
    window.setTimeout(() => this.dismissToast(id), 4200)
  }

  dismissToast(id: number): void {
    this.toasts = this.toasts.filter((toast) => toast.id !== id)
  }

  async refreshStatus(): Promise<void> {
    try {
      this.status = await api<Status>('/api/status')
    } catch {
      /* сервер ещё поднимается */
    }
  }

  async refreshJobs(): Promise<void> {
    try {
      const data = await api<{ jobs: Job[] }>('/api/jobs')
      this.jobs = data.jobs
    } catch {
      /* ignore */
    }
  }

  async refreshConfig(): Promise<void> {
    try {
      this.config = await api<Config>('/api/config')
    } catch {
      /* ignore */
    }
  }

  async refreshVoices(): Promise<void> {
    try {
      const data = await api<{ default: string; voices: Voice[]; models?: ModelsStatus }>('/api/voices')
      this.voices = data.voices
      this.modelsStatus = data.models ?? null
    } catch {
      /* ignore */
    }
  }

  async refreshUsers(): Promise<void> {
    try {
      const data = await api<{ users: UserEntry[] }>('/api/users')
      this.users = data.users
    } catch {
      /* ignore */
    }
  }

  async refreshChatters(): Promise<void> {
    try {
      const data = await api<{ chatters: string[] }>('/api/chatters?limit=300')
      this.chatters = Array.isArray(data.chatters) ? data.chatters : []
    } catch {
      /* ignore */
    }
  }

  async refreshDevices(): Promise<void> {
    try {
      const data = await api<{ devices: Device[] }>('/api/audio/devices')
      this.devices = data.devices
    } catch {
      /* ignore */
    }
  }

  async refreshAutostart(): Promise<void> {
    try {
      this.autostart = await api<AutostartStatus>('/api/autostart')
    } catch {
      /* ignore */
    }
  }

  async refreshAuth(): Promise<void> {
    try {
      this.auth = await api<AuthStatus>('/api/auth/status')
    } catch {
      /* ignore */
    }
  }

  async refreshLogs(): Promise<void> {
    try {
      const data = await api<{ logs: LogItem[] }>('/api/logs?limit=300')
      this.logs = data.logs
    } catch {
      /* ignore */
    }
  }

  async refreshProviders(): Promise<void> {
    try {
      const data = await api<ProvidersResponse>('/api/tts/providers')
      this.providers = data.providers
      this.fallback = data.fallback
      this.localVoices = data.local_voices
      this.freeVoices = data.free_voices ?? data.local_voices
      if (data.cache) this.cache = data.cache
    } catch {
      /* ignore */
    }
  }

  private applyUpdateStatus(status: UpdateStatus): void {
    this.updates = status
    if (this.config?.updates?.auto_install) {
      return
    }
    if (
      status.state === 'available' &&
      status.latest_version &&
      status.latest_version !== this.dismissedUpdateVersion
    ) {
      this.updatePromptVersion = status.latest_version
    }
  }

  async refreshUpdates(): Promise<void> {
    try {
      this.applyUpdateStatus(await api<UpdateStatus>('/api/updates'))
    } catch {
      /* ignore */
    }
  }

  async checkUpdates(): Promise<void> {
    try {
      this.applyUpdateStatus(await api<UpdateStatus>('/api/updates/check', { method: 'POST' }))
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
    }
  }

  async downloadUpdate(): Promise<void> {
    try {
      this.applyUpdateStatus(await api<UpdateStatus>('/api/updates/download', { method: 'POST' }))
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
      void this.refreshUpdates()
    }
  }

  async installUpdate(): Promise<void> {
    try {
      this.applyUpdateStatus(await api<UpdateStatus>('/api/updates/install', { method: 'POST' }))
      this.toast('Приложение перезапустится для установки обновления', 'info')
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
      void this.refreshUpdates()
    }
  }

  async dismissUpdatePrompt(): Promise<void> {
    const version = this.updates?.latest_version || ''
    if (version) this.dismissedUpdateVersion = version
    this.updatePromptVersion = null
    try {
      this.applyUpdateStatus(await api<UpdateStatus>('/api/updates/dismiss', { method: 'POST' }))
    } catch {
      /* локальная ошибка не должна мешать работе приложения */
    }
  }

  private replaceProvider(provider: ProviderInfo): void {
    this.providers = this.providers.map((item) => (item.id === provider.id ? provider : item))
  }

  async updateProvider(id: string, patch: Record<string, unknown>): Promise<ProviderInfo> {
    const providerId = encodeURIComponent(id)
    const provider = await api<ProviderInfo>(`/api/tts/providers/${providerId}`, {
      method: 'PATCH',
      body: JSON.stringify(patch),
    })
    this.replaceProvider(provider)
    await Promise.all([this.refreshVoices(), this.refreshStatus()])
    return provider
  }

  async checkProvider(id: string): Promise<ProviderInfo> {
    const providerId = encodeURIComponent(id)
    const provider = await api<ProviderInfo>(`/api/tts/providers/${providerId}/check`, { method: 'POST' })
    this.replaceProvider(provider)
    return provider
  }

  async refreshProviderVoices(id: string): Promise<ProviderInfo> {
    const providerId = encodeURIComponent(id)
    const provider = await api<ProviderInfo>(`/api/tts/providers/${providerId}/refresh-voices`, {
      method: 'POST',
    })
    this.replaceProvider(provider)
    await this.refreshVoices()
    return provider
  }

  async updateFallback(patch: Partial<FallbackSettings>): Promise<void> {
    this.fallback = await api<FallbackSettings>('/api/tts/fallback', {
      method: 'PATCH',
      body: JSON.stringify(patch),
    })
  }

  async updateCache(enabled: boolean): Promise<CacheSettings> {
    this.cache = await api<CacheSettings>('/api/tts/cache', {
      method: 'PATCH',
      body: JSON.stringify({ enabled }),
    })
    return this.cache
  }

  async addFishVoice(name: string, voiceId: string): Promise<ProviderInfo> {
    const provider = await api<ProviderInfo>('/api/tts/providers/fish/voices', {
      method: 'POST',
      body: JSON.stringify({ name, voice_id: voiceId }),
    })
    this.replaceProvider(provider)
    await Promise.all([this.refreshVoices(), this.refreshStatus()])
    return provider
  }

  async removeFishVoice(alias: string): Promise<ProviderInfo> {
    const provider = await api<ProviderInfo>(
      `/api/tts/providers/fish/voices/${encodeURIComponent(alias)}`,
      { method: 'DELETE' },
    )
    this.replaceProvider(provider)
    await Promise.all([this.refreshVoices(), this.refreshStatus()])
    return provider
  }

  async updateFishVoice(alias: string, patch: Record<string, unknown>): Promise<ProviderInfo> {
    const provider = await api<ProviderInfo>(
      `/api/tts/providers/fish/voices/${encodeURIComponent(alias)}`,
      { method: 'PATCH', body: JSON.stringify(patch) },
    )
    this.replaceProvider(provider)
    return provider
  }

  async calibrateFishVoice(alias: string): Promise<ProviderInfo> {
    const provider = await api<ProviderInfo>(
      `/api/tts/providers/fish/voices/${encodeURIComponent(alias)}/calibrate`,
      { method: 'POST' },
    )
    this.replaceProvider(provider)
    return provider
  }

  async patchConfig(patch: Record<string, unknown>): Promise<Config> {
    const cfg = await api<Config>('/api/config', { method: 'PATCH', body: JSON.stringify(patch) })
    this.config = cfg
    return cfg
  }

  async updateChannelPoints(patch: Partial<Config['channel_points']>): Promise<Config> {
    const current = this.config?.channel_points ?? { enabled: false, reward_id: '', reward_title: '' }
    return this.patchConfig({ channel_points: { ...current, ...patch } })
  }

  async refreshChannelPointRewards(): Promise<ChannelPointReward[]> {
    const response = await api<{ rewards: ChannelPointReward[] }>('/api/channel_points/rewards')
    return response.rewards
  }

  async createChannelPointReward(
    payload: ChannelPointRewardCreate,
  ): Promise<{ reward: ChannelPointReward; rewards: ChannelPointReward[] }> {
    const response = await api<{ reward: ChannelPointReward; rewards: ChannelPointReward[] }>(
      '/api/channel_points/rewards',
      { method: 'POST', body: JSON.stringify(payload) },
    )
    await this.refreshConfig()
    return response
  }

  async deleteChannelPointReward(
    rewardId: string,
  ): Promise<{ ok: boolean; rewards: ChannelPointReward[]; selected_reset: boolean }> {
    const response = await api<{
      ok: boolean
      rewards: ChannelPointReward[]
      selected_reset: boolean
    }>(`/api/channel_points/rewards/${encodeURIComponent(rewardId)}`, { method: 'DELETE' })
    await this.refreshConfig()
    return response
  }

  async startBot(): Promise<void> {
    this.busyAction = 'start'
    try {
      this.status = await api<Status>('/api/bot/start', { method: 'POST' })
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
    } finally {
      this.busyAction = null
    }
  }

  async stopBot(): Promise<void> {
    this.busyAction = 'stop'
    try {
      this.status = await api<Status>('/api/bot/stop', { method: 'POST' })
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
    } finally {
      this.busyAction = null
    }
  }

  async skip(): Promise<void> {
    try {
      await api('/api/skip', { method: 'POST' })
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
    }
  }

  async startAuth(groups?: string[]): Promise<void> {
    try {
      const init: RequestInit = { method: 'POST' }
      if (groups && groups.length > 0) {
        init.headers = { 'Content-Type': 'application/json' }
        init.body = JSON.stringify({ groups })
      }
      const response = await api<{ flow: AuthStatus['flow']; status?: AuthStatus }>(
        '/api/auth/start',
        init,
      )
      if (response.status) this.auth = response.status
      else await this.refreshAuth()
      if (response.flow?.state === 'waiting') {
        this.toast('Открыл Twitch — подтвердите код, показанный в панели', 'info')
      } else if (groups?.includes('channel_points')) {
        this.toast('Доступ к управлению наградами выдан', 'success')
      }
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
    }
  }

  async cancelAuth(): Promise<void> {
    try {
      this.auth = await api<AuthStatus>('/api/auth/cancel', { method: 'POST' })
      this.toast('Вход отменён', 'info')
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
    }
  }

  async logout(): Promise<void> {
    try {
      this.auth = await api<AuthStatus>('/api/auth/logout', { method: 'POST' })
      await this.refreshStatus()
      this.toast('Авторизация сброшена', 'info')
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
    }
  }

  async testVoice(voice: string, text: string, bypassProcessing = false): Promise<void> {
    if (this.voiceTestLoading) return
    this.voiceTestLoading = voice
    try {
      const blob = await fetchVoiceTest(voice, text || 'Привет! Это проверка голоса.', bypassProcessing)
      if (this.audio) {
        this.audio.pause()
        this.audio.src = ''
        this.audio = null
      }
      this.releaseVoiceAudioUrl()
      const url = URL.createObjectURL(blob)
      this.voiceAudioUrl = url
      const audio = new Audio(url)
      this.audio = audio
      const cleanup = () => {
        if (this.voiceAudioUrl === url) this.releaseVoiceAudioUrl()
      }
      audio.onended = cleanup
      audio.onerror = cleanup
      await audio.play()
    } catch (error) {
      if (this.audio) {
        this.audio.pause()
        this.audio.src = ''
        this.audio = null
      }
      this.releaseVoiceAudioUrl()
      this.toast(error instanceof Error ? error.message : String(error), 'error')
      void this.refreshProviders()
      void this.refreshVoices()
    } finally {
      this.voiceTestLoading = null
    }
  }

  async setDefaultVoice(voice: string): Promise<void> {
    try {
      await this.patchConfig({ default_voice: voice, default_voice_random: false })
      this.toast('Голос по умолчанию изменён', 'success')
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
    }
  }

  async saveUser(user: UserEntry): Promise<void> {
    await api('/api/users', { method: 'POST', body: JSON.stringify(user) })
    await this.refreshUsers()
  }

  async deleteUser(nick: string): Promise<void> {
    await api(`/api/users/${encodeURIComponent(nick)}`, { method: 'DELETE' })
    await this.refreshUsers()
  }

  async setAutostart(enabled: boolean): Promise<void> {
    try {
      this.autostart = await api<AutostartStatus>('/api/autostart', {
        method: 'POST',
        body: JSON.stringify({ enabled }),
      })
      this.toast(enabled ? 'Автозапуск включён' : 'Автозапуск выключен', 'success')
    } catch (error) {
      this.toast(error instanceof Error ? error.message : String(error), 'error')
    }
  }
}

export const app = new AppState()
