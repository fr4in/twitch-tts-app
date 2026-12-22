import { afterEach, describe, expect, it, vi } from 'vitest'
import { api, fetchVoiceTest } from './api'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('api', () => {
  it('parses JSON responses and sends JSON content type with body', async () => {
    const fetchMock = vi.fn(async (_path: string, init?: RequestInit) => {
      expect((init?.headers as Record<string, string>)['Content-Type']).toBe('application/json')
      return new Response(JSON.stringify({ ok: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      })
    })
    vi.stubGlobal('fetch', fetchMock)
    await expect(api('/api/test', { method: 'POST', body: '{}' })).resolves.toEqual({ ok: true })
    expect(fetchMock).toHaveBeenCalledOnce()
  })

  it('uses string detail from error response', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ detail: 'Не авторизовано' }), { status: 401 })),
    )
    await expect(api('/api/test')).rejects.toThrow('Не авторизовано')
  })

  it('joins validation error details', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(
        async () =>
          new Response(JSON.stringify({ detail: [{ msg: 'bad port' }, { msg: 'bad channel' }] }), {
            status: 422,
          }),
      ),
    )
    await expect(api('/api/test')).rejects.toThrow('bad port; bad channel')
  })

  it('falls back to HTTP status for non-JSON errors', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => new Response('oops', { status: 500 })))
    await expect(api('/api/test')).rejects.toThrow('HTTP 500')
  })

  it('fetchVoiceTest sends flags and surfaces detail', async () => {
    const fetchMock = vi.fn(async (_path: string, init?: RequestInit) => {
      expect(JSON.parse(String(init?.body))).toEqual({
        voice: 'f1',
        text: 'привет',
        bypass_processing: true,
      })
      return new Response(new Blob(['wav']), { status: 200 })
    })
    vi.stubGlobal('fetch', fetchMock)
    const blob = await fetchVoiceTest('f1', 'привет', true)
    expect(await blob.text()).toBe('wav')

    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response(JSON.stringify({ detail: 'Ошибка синтеза' }), { status: 502 })),
    )
    await expect(fetchVoiceTest('f1', 'привет')).rejects.toThrow('Ошибка синтеза')
  })
})
