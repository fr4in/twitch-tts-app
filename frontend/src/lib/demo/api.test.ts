import { describe, expect, it } from 'vitest'
import type {
  AuthStatus,
  CacheSettings,
  ChannelPointReward,
  Config,
  FallbackSettings,
  Job,
  ProviderInfo,
  ProvidersResponse,
  Status,
  UserEntry,
} from '../types'
import { api, subscribeEvents } from './api'

describe('demo api', () => {
  it('serves initial data and persists config patches', async () => {
    const status = await api<Status>('/api/status')
    expect(status.version).toContain('demo')
    expect(status.channel).toBe('demo_channel')
    expect(status.running).toBe(false)
    expect(status.auth.authorized).toBe(true)
    expect(status.overlay_url).toBe('http://127.0.0.1:52741/overlay')
    expect(status.dock_url).toBe('http://127.0.0.1:52741/dock')

    const audio = await api<Status>('/api/audio/state', {
      method: 'POST',
      body: JSON.stringify({ volume: 65, muted: true }),
    })
    expect(audio.audio.volume).toBe(65)
    expect(audio.audio.muted).toBe(true)
    await expect(
      api('/api/audio/state', { method: 'POST', body: JSON.stringify({ volume: 101 }) }),
    ).rejects.toThrow('Громкость')
    const audioReset = await api<Status>('/api/audio/state', {
      method: 'POST',
      body: JSON.stringify({ volume: 100, muted: false }),
    })
    expect(audioReset.audio.volume).toBe(100)
    expect(audioReset.audio.muted).toBe(false)

    const auth = await api<AuthStatus>('/api/auth/status')
    expect(auth.tokens.required_scopes).toEqual(['user:read:chat', 'chat:read'])
    expect(auth.tokens.extra_scopes).toEqual([])

    const config = await api<Config>('/api/config')
    expect(config.channel).toBe('demo_channel')
    const patched = await api<Config>('/api/config', {
      method: 'PATCH',
      body: JSON.stringify({ command: '!say' }),
    })
    expect(patched.command).toBe('!say')
    await api('/api/config', {
      method: 'PATCH',
      body: JSON.stringify({ command: '!tts' }),
    })

    const users = await api<{ users: UserEntry[] }>('/api/users')
    expect(users.users.some((user) => user.blocked)).toBe(true)
    const chatters = await api<{ chatters: string[] }>('/api/chatters?limit=3')
    expect(chatters.chatters).toHaveLength(3)
  })

  it('emits events and handles bot start/stop and users', async () => {
    const events: string[] = []
    let opened = false
    const subscription = subscribeEvents({
      onOpen: () => {
        opened = true
      },
      events: {
        status: () => events.push('status'),
        jobs: () => events.push('jobs'),
        log: () => events.push('log'),
        users: () => events.push('users'),
      },
    })
    await new Promise((resolve) => setTimeout(resolve, 10))
    expect(opened).toBe(true)

    const started = await api<Status>('/api/bot/start', { method: 'POST' })
    expect(started.running).toBe(true)
    expect(started.bot_state).toBe('connected')
    expect(events).toContain('status')
    expect(events).toContain('log')

    const saved = await api<UserEntry>('/api/users', {
      method: 'POST',
      body: JSON.stringify({
        nick: 'NewViewer',
        level: 'whitelist',
        voice: null,
        speak_nick: false,
        no_command: false,
        blocked: false,
      }),
    })
    expect(saved.nick).toBe('newviewer')
    expect(events).toContain('users')

    const stopped = await api<Status>('/api/bot/stop', { method: 'POST' })
    expect(stopped.running).toBe(false)
    await api('/api/users/newviewer', { method: 'DELETE' })
    subscription.close()
  })

  it('serves provider limits, usage, cache and free fallback voices', async () => {
    const snapshot = await api<ProvidersResponse>('/api/tts/providers')
    expect(snapshot.cache).toEqual({
      enabled: false,
      max_entries: 128,
      max_bytes: 20 * 1024 * 1024,
      max_text_chars: 160,
    })
    expect(snapshot.free_voices.some((voice) => voice.alias === 'edge_svetlana')).toBe(true)
    const fish = snapshot.providers.find((provider) => provider.id === 'fish')
    expect(fish?.character_billed).toBe(true)
    expect(fish?.monthly_char_limit).toBe(0)
    expect(fish?.usage?.chars).toBeGreaterThan(0)

    const patched = await api<ProviderInfo>('/api/tts/providers/fish', {
      method: 'PATCH',
      body: JSON.stringify({ monthly_char_limit: 100000 }),
    })
    expect(patched.monthly_char_limit).toBe(100000)
    expect(patched.usage?.limit).toBe(100000)

    const cacheOn = await api<CacheSettings>('/api/tts/cache', {
      method: 'PATCH',
      body: JSON.stringify({ enabled: true }),
    })
    expect(cacheOn.enabled).toBe(true)
    const fallback = await api<FallbackSettings>('/api/tts/fallback', {
      method: 'PATCH',
      body: JSON.stringify({ to_local: true, voice: 'edge_svetlana' }),
    })
    expect(fallback.voice).toBe('edge_svetlana')

    await api('/api/tts/cache', { method: 'PATCH', body: JSON.stringify({ enabled: false }) })
    await api('/api/tts/providers/fish', {
      method: 'PATCH',
      body: JSON.stringify({ monthly_char_limit: 0 }),
    })
    await api('/api/tts/fallback', {
      method: 'PATCH',
      body: JSON.stringify({ to_local: true, voice: '' }),
    })
  })

  it('serves channel points scopes, rewards and saved reward settings', async () => {
    // Стартовое состояние: чат-токен есть, озвучка выключена, прав на награды нет.
    const initialAuth = await api<AuthStatus>('/api/auth/status')
    expect(initialAuth.tokens.authorized).toBe(true)
    expect(initialAuth.tokens.scope_groups?.channel_points?.granted).toBe(false)
    const initialConfig = await api<Config>('/api/config')
    expect(initialConfig.channel_points).toEqual({
      enabled: false,
      reward_id: 'demo-tts',
      reward_title: 'Озвучка сообщения',
      skip_repeated_token: true,
      skip_consecutive_repeats: true,
    })
    await expect(api('/api/channel_points/rewards')).rejects.toThrow('нет доступа')

    const started = await api<{ flow: AuthStatus['flow']; status: AuthStatus }>('/api/auth/start', {
      method: 'POST',
      body: JSON.stringify({ groups: ['channel_points'] }),
    })
    expect(started.status.tokens.scopes).toEqual(
      expect.arrayContaining(['channel:read:redemptions', 'channel:manage:redemptions']),
    )
    expect(started.status.tokens.scope_groups?.channel_points?.granted).toBe(true)

    const auth = await api<AuthStatus>('/api/auth/status')
    expect(auth.tokens.scope_groups?.channel_points?.granted).toBe(true)
    expect(auth.tokens.extra_scopes).toEqual([])

    const rewards = await api<{ rewards: ChannelPointReward[] }>('/api/channel_points/rewards')
    expect(rewards.rewards).toHaveLength(3)
    expect(rewards.rewards.find((reward) => reward.id === 'demo-tts')).toMatchObject({
      is_manageable: true,
      is_user_input_required: true,
      should_redemptions_skip_request_queue: false,
    })
    expect(rewards.rewards.find((reward) => reward.id === 'demo-manual-tts')).toMatchObject({
      is_manageable: false,
      is_user_input_required: true,
    })
    expect(rewards.rewards.find((reward) => reward.id === 'demo-shout')).toMatchObject({
      is_manageable: false,
      is_user_input_required: false,
    })

    const jobs = await api<{ jobs: Job[] }>('/api/jobs')
    expect(jobs.jobs.filter((job) => job.source === 'channel_points')).toHaveLength(1)

    const enabled = await api<Config>('/api/config', {
      method: 'PATCH',
      body: JSON.stringify({
        channel_points: { enabled: true, reward_id: 'demo-tts', reward_title: 'Озвучка сообщения' },
      }),
    })
    expect(enabled.channel_points.enabled).toBe(true)

    const created = await api<{ reward: ChannelPointReward; rewards: ChannelPointReward[] }>(
      '/api/channel_points/rewards',
      {
        method: 'POST',
        body: JSON.stringify({
          title: 'Новая награда',
          cost: 900,
          prompt: 'Введите текст',
          background_color: '#112233',
          global_cooldown_seconds: 15,
        }),
      },
    )
    expect(created.reward).toMatchObject({
      title: 'Новая награда',
      cost: 900,
      is_manageable: true,
      is_user_input_required: true,
      should_redemptions_skip_request_queue: false,
    })
    expect(created.rewards).toHaveLength(4)
    const selected = await api<Config>('/api/config')
    expect(selected.channel_points.reward_id).toBe(created.reward.id)
    expect(selected.channel_points.reward_title).toBe('Новая награда')

    await expect(
      api('/api/channel_points/rewards', {
        method: 'POST',
        body: JSON.stringify({ title: 'новая награда', cost: 100 }),
      }),
    ).rejects.toThrow('таким названием')
    await expect(
      api('/api/channel_points/rewards/demo-manual-tts', { method: 'DELETE' }),
    ).rejects.toThrow('вручную')

    const deleted = await api<{
      ok: boolean
      rewards: ChannelPointReward[]
      selected_reset: boolean
    }>(`/api/channel_points/rewards/${created.reward.id}`, { method: 'DELETE' })
    expect(deleted.selected_reset).toBe(true)
    expect(deleted.rewards).toHaveLength(3)
    const afterDelete = await api<Config>('/api/config')
    expect(afterDelete.channel_points).toEqual({
      enabled: false,
      reward_id: '',
      reward_title: '',
      skip_repeated_token: true,
      skip_consecutive_repeats: true,
    })

    const repeatOff = await api<Config>('/api/config', {
      method: 'PATCH',
      body: JSON.stringify({
        channel_points: { skip_repeated_token: false, skip_consecutive_repeats: false },
      }),
    })
    expect(repeatOff.channel_points.skip_repeated_token).toBe(false)
    expect(repeatOff.channel_points.skip_consecutive_repeats).toBe(false)
  })
})
