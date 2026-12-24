import { describe, expect, it } from 'vitest'
import type {
  AuthStatus,
  CacheSettings,
  Config,
  FallbackSettings,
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
    expect(fish?.monthly_char_limit).toBe(50000)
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
      body: JSON.stringify({ monthly_char_limit: 50000 }),
    })
    await api('/api/tts/fallback', {
      method: 'PATCH',
      body: JSON.stringify({ to_local: true, voice: '' }),
    })
  })
})
