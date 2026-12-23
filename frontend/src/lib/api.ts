async function readErrorMessage(response: Response): Promise<string> {
  let message = `HTTP ${response.status}`
  try {
    const data = await response.json()
    if (typeof data?.detail === 'string') message = data.detail
    else if (Array.isArray(data?.detail)) {
      message = data.detail
        .map((item: { msg?: string }) => item.msg || JSON.stringify(item))
        .join('; ')
    } else if (data?.detail) message = JSON.stringify(data.detail)
  } catch {
    /* not json */
  }
  return message
}

export async function api<T = unknown>(path: string, init?: RequestInit): Promise<T> {
  const headers: Record<string, string> = { ...(init?.headers as Record<string, string> | undefined) }
  if (init?.body !== undefined && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json'
  }
  const response = await fetch(path, { ...init, headers })
  if (!response.ok) {
    throw new Error(await readErrorMessage(response))
  }
  const contentType = response.headers.get('content-type') || ''
  if (contentType.includes('application/json')) {
    return (await response.json()) as T
  }
  return response as unknown as T
}

export interface EventStreamOptions {
  onOpen?: () => void
  onError?: () => void
  events?: Record<string, (event: MessageEvent) => void>
}

export interface EventStreamSubscription {
  close(): void
}

export function subscribeEvents(options: EventStreamOptions): EventStreamSubscription {
  const source = new EventSource('/api/events')
  source.onopen = () => options.onOpen?.()
  source.onerror = () => options.onError?.()
  for (const [type, handler] of Object.entries(options.events ?? {})) {
    source.addEventListener(type, handler as EventListener)
  }
  return {
    close() {
      source.close()
    },
  }
}

export async function fetchVoiceTest(
  voice: string,
  text: string,
  bypassProcessing = false,
): Promise<Blob> {
  const response = await fetch('/api/voices/test', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ voice, text, bypass_processing: bypassProcessing }),
  })
  if (!response.ok) {
    throw new Error(await readErrorMessage(response))
  }
  return response.blob()
}
