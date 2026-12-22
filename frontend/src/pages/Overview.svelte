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
  import {
    STATUS_LABELS,
    botStateLabel,
    botStateTone,
    formatMs,
    formatTime,
    jobTone,
    latencyTone,
    timingsBreakdown,
    voiceLabel,
  } from '../lib/format'

  const status = $derived(app.status)
  const current = $derived(status?.current_job ?? null)
  const active = $derived(status?.active_jobs ?? [])
  const recentJobs = $derived([...app.jobs].reverse().slice(0, 8))
  const recentLogs = $derived(app.logs.slice(-8).reverse())
  const voices = $derived(app.voices)
  const auth = $derived(app.auth)
  const flowWaiting = $derived(auth?.flow?.state === 'waiting')

  const toneDot: Record<string, string> = {
    green: 'bg-emerald-400',
    amber: 'bg-amber-400',
    red: 'bg-rose-400',
    gray: 'bg-zinc-500',
  }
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
    <div class="pointer-events-none absolute -right-24 -top-24 h-64 w-64 rounded-full bg-[#9146ff]/15 blur-3xl"></div>
    <div class="flex items-start justify-between gap-4">
      <div>
        <p class="text-xs font-medium uppercase tracking-wider text-zinc-500">Сейчас в озвучке</p>
        {#if current}
          <div class="mt-3 flex items-start gap-4">
            <div class="flex h-12 items-end gap-[3px] pt-1">
              {#each [0, 1, 2, 3, 4, 5, 6, 7, 8, 9] as index}
                <span class="wave-bar" style={`animation-delay: ${index * 90}ms`}></span>
              {/each}
            </div>
            <div class="min-w-0">
              <div class="flex flex-wrap items-center gap-2">
                <span class="font-semibold text-zinc-100">{current.display_name || current.nick}</span>
                <span class="chip chip-purple">{voiceLabel(voices, current.voice)}</span>
                <span class="chip chip-gray">{current.level}</span>
                {#if current.timings}
                  <span
                    class="chip chip-{latencyTone(current.timings.total_ms)} tabular-nums"
                    title={`Всего до старта: ${formatMs(current.timings.total_ms)} · ${timingsBreakdown(current.timings)}`}
                  >
                    <Clock3 size={11} /> {formatMs(current.timings.total_ms)}
                  </span>
                {/if}
              </div>
              <p class="mt-1.5 break-words text-[15px] leading-snug text-zinc-200">{current.text}</p>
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
                  Бот слушает чат #{status.channel} — команда {app.config?.command || '!tts'} запустит озвучку.
                {:else}
                  Запустите бота, чтобы он начал читать чат.
                {/if}
              </p>
            </div>
          </div>
        {/if}
      </div>
      <div class="hidden shrink-0 sm:block">
        <span class="chip" class:chip-green={botStateTone(status?.bot_state || 'stopped') === 'green'}>
          <span
            class="h-1.5 w-1.5 rounded-full {toneDot[botStateTone(status?.bot_state || 'stopped')]}"
            class:pulse-dot={status?.bot_state === 'connected'}
          ></span>
          {botStateLabel(status?.bot_state || 'stopped')}
        </span>
      </div>
    </div>
  </section>

  <!-- Статистика -->
  <section class="grid grid-cols-2 gap-3 lg:grid-cols-4">
    <div class="card flex items-center gap-3 p-4">
      <div class="flex h-10 w-10 items-center justify-center rounded-xl bg-amber-400/10 text-amber-300">
        <ListMusic size={19} />
      </div>
      <div>
        <p class="text-2xl font-semibold leading-none tabular-nums">{active.length}</p>
        <p class="mt-1 text-xs text-zinc-500">В очереди</p>
      </div>
    </div>
    <div class="card flex items-center gap-3 p-4">
      <div class="flex h-10 w-10 items-center justify-center rounded-xl bg-emerald-400/10 text-emerald-300">
        <Volume2 size={19} />
      </div>
      <div>
        <p class="text-2xl font-semibold leading-none tabular-nums">{status?.stats.spoken ?? 0}</p>
        <p class="mt-1 text-xs text-zinc-500">Озвучено за сессию</p>
      </div>
    </div>
    <div class="card flex items-center gap-3 p-4">
      <div class="flex h-10 w-10 items-center justify-center rounded-xl bg-zinc-400/10 text-zinc-300">
        <SkipForward size={19} />
      </div>
      <div>
        <p class="text-2xl font-semibold leading-none tabular-nums">{status?.stats.skipped ?? 0}</p>
        <p class="mt-1 text-xs text-zinc-500">Пропущено</p>
      </div>
    </div>
    <div class="card flex items-center gap-3 p-4">
      <div class="flex h-10 w-10 items-center justify-center rounded-xl bg-rose-400/10 text-rose-300">
        <TriangleAlert size={19} />
      </div>
      <div>
        <p class="text-2xl font-semibold leading-none tabular-nums">{status?.stats.errors ?? 0}</p>
        <p class="mt-1 text-xs text-zinc-500">Ошибок</p>
      </div>
    </div>
  </section>

  <div class="grid grid-cols-1 gap-4 xl:grid-cols-2">
    <!-- Последние сообщения -->
    <section class="card flex flex-col p-4">
      <div class="mb-3 flex items-center justify-between">
        <h2 class="text-sm font-semibold text-zinc-200">Последние сообщения</h2>
        <button type="button" class="btn btn-ghost btn-sm" onclick={() => app.navigate('queue')}>
          Вся очередь <ArrowRight size={14} />
        </button>
      </div>
      {#if recentJobs.length === 0}
        <p class="py-7 text-center text-sm text-zinc-500">Сообщений пока не было</p>
      {:else}
        <ul class="flex flex-col gap-1.5">
          {#each recentJobs as job (job.id)}
            <li class="flex items-center gap-3 rounded-xl px-2 py-1.5 hover:bg-white/[0.03]">
              <span class="chip chip-{jobTone(job.status)} w-[92px] justify-center">{STATUS_LABELS[job.status] || job.status}</span>
              <div class="min-w-0 flex-1">
                <p class="truncate text-[13px] text-zinc-200">
                  <span class="font-medium text-zinc-100">{job.nick}:</span> {job.text}
                </p>
                <p class="truncate text-[11px] text-zinc-500">
                  {voiceLabel(voices, job.voice)}
                  {#if job.timings}
                    <span title={timingsBreakdown(job.timings)}> · ⏱ {formatMs(job.timings.total_ms)}</span>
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
        <p class="py-7 text-center text-sm text-zinc-500">Логов пока нет</p>
      {:else}
        <ul class="mono flex flex-col gap-1 text-[11.5px] leading-relaxed">
          {#each recentLogs as entry, index (entry.ts + '-' + index)}
            <li class="flex gap-2">
              <span class="shrink-0 text-zinc-600">{entry.time}</span>
              <span
                class="min-w-0 break-words"
                class:text-rose-300={entry.level === 'error'}
                class:text-amber-300={entry.level === 'warning'}
                class:text-zinc-300={entry.level !== 'error' && entry.level !== 'warning'}
              >{entry.message}</span>
            </li>
          {/each}
        </ul>
      {/if}
    </section>
  </div>
</div>
