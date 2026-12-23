<script lang="ts">
  import {
    AudioLines,
    ListMusic,
    Volume2,
    SkipForward,
    TriangleAlert,
    ShieldAlert,
    ArrowRight,
    LoaderCircle,
    Terminal,
    Clock3,
  } from '@lucide/svelte'
  import { app } from '../lib/state.svelte'
  import MessageText from '../components/MessageText.svelte'
  import {
    STATUS_LABELS,
    formatClock,
    formatMs,
    formatTime,
    jobTone,
    latencyTone,
    queueWaitMs,
    timingsBreakdown,
    voiceLabel,
  } from '../lib/format'
  import type { LogItem } from '../lib/types'

  interface ParsedLog {
    ts: number
    time: string
    level: string
    tag: string
    text: string
  }

  const status = $derived(app.status)
  const current = $derived(status?.current_job ?? null)
  const active = $derived(status?.active_jobs ?? [])
  const queuedJobs = $derived(active.slice(0, 8))
  const voices = $derived(app.voices)
  const auth = $derived(app.auth)
  const flowWaiting = $derived(auth?.flow?.state === 'waiting')
  const command = $derived(app.config?.command || '!tts')
  const warnMs = $derived(app.config?.latency.warn_ms ?? 3000)

  let nowMs = $state(Date.now())
  let pageVisible = $state(
    typeof document === 'undefined' ? true : document.visibilityState === 'visible',
  )
  $effect(() => {
    const update = () => {
      pageVisible = document.visibilityState === 'visible'
    }
    document.addEventListener('visibilitychange', update)
    update()
    return () => document.removeEventListener('visibilitychange', update)
  })
  $effect(() => {
    if (!current || !pageVisible) return
    nowMs = Date.now()
    const timer = window.setInterval(() => {
      nowMs = Date.now()
    }, 250)
    return () => window.clearInterval(timer)
  })

  const isSpeaking = $derived(Boolean(current && current.play_started_at))
  const durationMs = $derived(current ? Math.max(0, Number(current.duration_ms ?? 0)) : 0)
  const positionMs = $derived.by(() => {
    if (!current || !current.play_started_at) return 0
    const elapsed = nowMs - Number(current.play_started_at) * 1000
    return Math.min(durationMs, Math.max(0, elapsed))
  })

  function lowerFirst(text: string): string {
    if (!text) return text
    return text.charAt(0).toLowerCase() + text.slice(1)
  }

  function parseLog(entry: LogItem): ParsedLog {
    const match = /^\[([^\]]+)\]\s*([\s\S]*)$/.exec(entry.message)
    if (!match) {
      return { ts: entry.ts, time: entry.time, level: entry.level, tag: '', text: lowerFirst(entry.message) }
    }
    return {
      ts: entry.ts,
      time: entry.time,
      level: entry.level,
      tag: `[${match[1]}]`,
      text: lowerFirst(match[2] ?? ''),
    }
  }

  function logTextClass(entry: ParsedLog): string {
    if (entry.level === 'error') return 'text-rose-300'
    if (entry.level === 'warning') return 'text-amber-300'
    return 'text-zinc-300'
  }

  function logTagClass(entry: ParsedLog): string {
    if (entry.level === 'error') return 'text-rose-300/90'
    if (entry.level === 'warning') return 'text-amber-300/90'
    if (entry.tag === '[twitch]') return 'text-[#c4a7ff]'
    return 'text-zinc-500'
  }

  const recentLogs = $derived(app.logs.slice(-8).reverse().map(parseLog))
</script>

<div class="mx-auto flex max-w-6xl flex-col gap-5">
  {#if status && !status.auth.authorized && !flowWaiting}
    <div class="flex flex-wrap items-center gap-3 rounded-2xl border border-amber-400/25 bg-amber-400/[0.07] px-4 py-3">
      <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-400/15 text-amber-300">
        <ShieldAlert size={18} />
      </div>
      <div class="min-w-0 flex-1">
        <p class="text-sm font-medium text-amber-100">Twitch ещё не авторизован</p>
        <p class="text-xs text-amber-200/70">
          Без входа бот не сможет читать чат через EventSub. Войдите под аккаунтом стримера или модератора.
        </p>
      </div>
      <button type="button" class="btn btn-primary btn-sm" onclick={() => app.startAuth()}>
        Войти с Twitch
      </button>
    </div>
  {:else if flowWaiting}
    <div class="flex flex-wrap items-center gap-3 rounded-2xl border border-[#9146ff]/30 bg-[#9146ff]/[0.08] px-4 py-3">
      <LoaderCircle size={18} class="animate-spin text-[#b48cff]" />
      <div class="min-w-0 flex-1">
        <p class="text-sm font-medium text-zinc-100">Подтвердите вход на Twitch</p>
        <p class="text-xs text-zinc-400">
          {auth?.flow?.message || 'Откройте Twitch, подтвердите код и вернитесь в панель.'}
        </p>
        {#if auth?.flow?.user_code}
          <div class="mt-2 flex flex-wrap items-center gap-2">
            <code class="mono rounded-lg border border-white/10 bg-[#0d0d12] px-2.5 py-1 text-[15px] font-semibold tracking-[0.18em] text-zinc-100">
              {auth.flow.user_code}
            </code>
            <span class="text-[11px] text-zinc-500">Код также показан в «Настройках»</span>
          </div>
        {/if}
      </div>
      {#if auth?.flow?.verification_uri}
        <a class="btn btn-outline btn-sm" href={auth.flow.verification_uri} target="_blank" rel="noopener noreferrer">
          Открыть Twitch
        </a>
      {/if}
      <button type="button" class="btn btn-ghost btn-sm" onclick={() => app.cancelAuth()}>
        Отмена
      </button>
    </div>
  {/if}

  <!-- Сейчас играет -->
  <section class="card relative overflow-hidden p-5">
    {#if isSpeaking}
      <div class="pointer-events-none absolute -right-24 -top-24 h-64 w-64 rounded-full bg-[#9146ff]/15 blur-3xl"></div>
    {/if}
    <div class="relative flex flex-wrap items-start justify-between gap-4">
      <div class="min-w-0 flex-1">
        <p class="text-xs font-medium uppercase tracking-wider text-zinc-500">Сейчас в озвучке</p>
        {#if current}
          <div class="mt-3 flex items-start gap-4">
            {#if isSpeaking}
              <div class="flex h-12 shrink-0 items-end gap-[3px] pt-1">
                {#each [0, 1, 2, 3, 4, 5, 6, 7, 8, 9] as index}
                  <span class="wave-bar" style={`animation-delay: ${index * 90}ms`}></span>
                {/each}
              </div>
            {:else}
              <div class="flex h-12 w-11 shrink-0 items-center justify-center rounded-2xl bg-white/[0.04] text-zinc-500">
                <AudioLines size={22} />
              </div>
            {/if}
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-semibold text-zinc-100">{current.display_name || current.nick}</span>
                <span class="chip chip-purple">{voiceLabel(voices, current.voice)}</span>
                <span class="chip chip-gray">{current.level}</span>
                {#if current.timings}
                  <span
                    class="chip chip-{latencyTone(current.timings.synth_ms, warnMs)} tabular-nums"
                    title={`Синтез ${formatMs(current.timings.synth_ms)} · всего ${formatMs(current.timings.total_ms)} · ${timingsBreakdown(current.timings)}`}
                  >
                    <Clock3 size={11} /> синтез {formatMs(current.timings.synth_ms)}
                  </span>
                  {#if queueWaitMs(current.timings) >= 100}
                    <span class="text-[11px] tabular-nums text-zinc-500">
                      ожидание {formatMs(queueWaitMs(current.timings))}
                    </span>
                  {/if}
                {/if}
              </div>
              <p class="mt-1.5 break-words text-[15px] leading-snug text-zinc-200">
                <MessageText text={current.text} segments={current.text_segments} />
              </p>
              {#if current.timings}
                <p class="mt-1 text-[11px] text-zinc-500">{timingsBreakdown(current.timings)}</p>
              {/if}
            </div>
          </div>
        {:else}
          <div class="mt-3 flex items-center gap-3 text-zinc-500">
            <div class="flex h-11 w-11 items-center justify-center rounded-2xl bg-white/[0.04]">
              <AudioLines size={22} />
            </div>
            <div>
              <p class="text-[15px] font-medium text-zinc-300">Тишина в эфире</p>
              <p class="text-xs text-zinc-500">
                {#if status?.running}
                  Бот слушает чат #{status.channel} — команда {command} запустит озвучку.
                {:else}
                  Запустите бота, чтобы он начал читать чат.
                {/if}
              </p>
            </div>
          </div>
        {/if}
      </div>
      <div class="flex shrink-0 flex-col items-end gap-1.5 text-right">
        <p class="mono flex items-baseline gap-1.5 text-[20px] font-semibold leading-none tabular-nums text-zinc-100">
          <span>{formatClock(positionMs)}</span>
          <span class="text-zinc-500">/ {formatClock(durationMs)}</span>
        </p>
        <p class="text-[11.5px] {isSpeaking ? 'text-[#c4a7ff]' : 'text-zinc-500'}">
          {isSpeaking ? 'Говорит' : 'Ожидание'}
        </p>
      </div>
    </div>
  </section>

  <!-- Статистика -->
  <section class="grid grid-cols-2 gap-3 lg:grid-cols-4">
    <div class="card flex items-center gap-3 p-4">
      <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.02] text-amber-300">
        <ListMusic size={19} />
      </div>
      <div>
        <p class="text-2xl font-semibold leading-none tabular-nums">{active.length}</p>
        <p class="mt-1 text-xs text-zinc-500">В очереди</p>
      </div>
    </div>
    <div class="card flex items-center gap-3 p-4">
      <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.02] text-emerald-300">
        <Volume2 size={19} />
      </div>
      <div>
        <p class="text-2xl font-semibold leading-none tabular-nums">{status?.stats.spoken ?? 0}</p>
        <p class="mt-1 text-xs text-zinc-500">Озвучено за сессию</p>
      </div>
    </div>
    <div class="card flex items-center gap-3 p-4">
      <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.02] text-zinc-300">
        <SkipForward size={19} />
      </div>
      <div>
        <p class="text-2xl font-semibold leading-none tabular-nums">{status?.stats.skipped ?? 0}</p>
        <p class="mt-1 text-xs text-zinc-500">Пропущено</p>
      </div>
    </div>
    <div class="card flex items-center gap-3 p-4">
      <div class="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-white/[0.08] bg-white/[0.02] text-rose-300">
        <TriangleAlert size={19} />
      </div>
      <div>
        <p class="text-2xl font-semibold leading-none tabular-nums">{status?.stats.errors ?? 0}</p>
        <p class="mt-1 text-xs text-zinc-500">Ошибок</p>
      </div>
    </div>
  </section>

  <div class="grid grid-cols-1 gap-4 xl:grid-cols-2">
    <!-- Очередь сообщений -->
    <section class="card flex flex-col p-4">
      <div class="mb-3 flex items-center justify-between">
        <h2 class="text-sm font-semibold text-zinc-200">Очередь сообщений</h2>
        <button type="button" class="btn btn-ghost btn-sm" onclick={() => app.navigate('queue')}>
          Вся очередь <ArrowRight size={14} />
        </button>
      </div>
      {#if queuedJobs.length === 0}
        <p class="py-4 text-center text-sm text-zinc-500">
          Очередь пуста. Команда <span class="mono text-zinc-400">{command} &lt;текст&gt;</span> добавит сообщение в очередь.
        </p>
      {:else}
        <ul class="flex flex-col gap-1.5">
          {#each queuedJobs as job (job.id)}
            <li class="flex items-center gap-3 rounded-xl px-2 py-1.5 hover:bg-white/[0.03]">
              <span class="chip chip-{jobTone(job.status)} w-[92px] justify-center">{STATUS_LABELS[job.status] || job.status}</span>
              <div class="min-w-0 flex-1">
                <p class="truncate text-[13px] text-zinc-200">
                  <span class="font-medium text-zinc-100">{job.nick}:</span>{' '}
                  <MessageText text={job.text} segments={job.text_segments} />
                </p>
                <p class="truncate text-[11px] text-zinc-500">
                  {voiceLabel(voices, job.voice)}
                  {#if job.timings}
                    <span title={timingsBreakdown(job.timings)}>
                      · синтез {formatMs(job.timings.synth_ms)}
                      {#if queueWaitMs(job.timings) >= 100}
                        · ожидание {formatMs(queueWaitMs(job.timings))}
                      {/if}
                    </span>
                  {/if}
                </p>
              </div>
              <span class="shrink-0 text-[11px] tabular-nums text-zinc-500">{formatTime(job.created_at)}</span>
            </li>
          {/each}
        </ul>
      {/if}
    </section>

    <!-- Живой лог -->
    <section class="card flex flex-col p-4">
      <div class="mb-3 flex items-center justify-between">
        <h2 class="flex items-center gap-2 text-sm font-semibold text-zinc-200">
          <Terminal size={15} class="text-zinc-500" /> Живой лог
        </h2>
        <button type="button" class="btn btn-ghost btn-sm" onclick={() => app.navigate('logs')}>
          Все логи <ArrowRight size={14} />
        </button>
      </div>
      {#if recentLogs.length === 0}
        <p class="py-4 text-center text-sm text-zinc-500">Логов пока нет</p>
      {:else}
        <ul class="mono flex flex-col gap-1 text-[11.5px] leading-relaxed">
          {#each recentLogs as entry, index (entry.ts + '-' + index)}
            <li class="flex items-start gap-2">
              <span class="w-[52px] shrink-0 tabular-nums text-zinc-600">{entry.time}</span>
              <span class="w-[88px] shrink-0 truncate {logTagClass(entry)}" title={entry.tag}>{entry.tag}</span>
              <span class="min-w-0 flex-1 break-words {logTextClass(entry)}">{entry.text}</span>
            </li>
          {/each}
        </ul>
      {/if}
    </section>
  </div>
</div>
