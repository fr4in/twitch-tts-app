<script lang="ts">
  import { SkipForward, LoaderCircle, Clock3 } from '@lucide/svelte'
  import JobStatusIcon from '../components/JobStatusIcon.svelte'
  import MessageText from '../components/MessageText.svelte'
  import { app } from '../lib/state.svelte'
  import {
    LEVEL_LABELS,
    STATUS_LABELS,
    formatMs,
    formatTime,
    jobTone,
    latencyTone,
    queueWaitMs,
    segmentsText,
    timingsBreakdown,
    voiceLabel,
  } from '../lib/format'

  const activeStatuses = ['queued', 'synthesizing', 'ready', 'playing']
  const active = $derived(app.jobs.filter((job) => activeStatuses.includes(job.status)))
  const history = $derived(
    app.jobs.filter((job) => !activeStatuses.includes(job.status)).slice().reverse(),
  )
  const voices = $derived(app.voices)
  const warnMs = $derived(app.config?.latency.warn_ms ?? 3000)
  const queueInfo = $derived(app.status?.queue ?? null)
  const queueBacklogMs = $derived(Math.max(0, queueInfo?.backlog_ms ?? 0))
  const queuePressure = $derived(
    Boolean(queueInfo && (queueInfo.fast_chat_active || active.length > 1)),
  )

  function latencyColorClass(synthMs: number | null | undefined): string {
    const tone = latencyTone(synthMs, warnMs)
    if (tone === 'green') return 'text-emerald-300'
    if (tone === 'amber') return 'text-amber-300'
    if (tone === 'red') return 'text-rose-300'
    return 'text-zinc-500'
  }
</script>

<div class="mx-auto flex max-w-6xl flex-col gap-5">
  {#if queuePressure}
    <div class="rounded-xl border border-amber-400/20 bg-amber-400/[0.06] px-4 py-3 text-[12px] leading-relaxed text-amber-100/90">
      <span class="font-medium">
        Чат идёт быстрее озвучки{queueBacklogMs > 0 ? ` — ожидание ~${formatMs(queueBacklogMs)}` : ''}.
      </span>
      Лишние сообщения пропускаются, остальные могут озвучиваться с задержкой.
    </div>
  {/if}
  <section class="card p-4">
    <div class="mb-3 flex items-center justify-between gap-3">
      <div class="flex items-center gap-2">
        <h2 class="text-sm font-semibold text-zinc-200">Активная очередь</h2>
        <span class="chip {active.length === 0 ? 'chip-gray' : 'chip-amber'}">{active.length}</span>
      </div>
      <button type="button" class="btn btn-outline btn-sm" onclick={() => app.skip()} disabled={active.length === 0}>
        <SkipForward size={14} /> Пропустить всё
      </button>
    </div>
    {#if active.length === 0}
      <p class="py-6 text-center text-sm text-zinc-500">Очередь пуста</p>
    {:else}
      <div class="flex flex-col gap-2">
        {#each active as job (job.id)}
          <div class="flex items-start gap-3 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3">
            <div class="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-[#9146ff]/15 text-[#c4a7ff]">
              <JobStatusIcon
                status={job.status}
                class={job.status === 'playing' || job.status === 'synthesizing' ? 'animate-spin' : ''}
              />
            </div>
            <div class="min-w-0 flex-1">
              <div class="flex flex-wrap items-center gap-2">
                <span class="text-[13px] font-semibold text-zinc-100">{job.display_name || job.nick}</span>
                {#if job.source === 'channel_points'}
                  <span class="chip chip-amber">Баллы</span>
                {/if}
                <span class="chip chip-purple">{voiceLabel(voices, job.voice)}</span>
                {#if job.fallback_from && job.fallback_voice}
                  <span class="chip chip-amber" title={job.fallback_reason === 'limit' ? 'Лимит символов' : (job.fallback_error || '')}>резерв: {voiceLabel(voices, job.fallback_voice)}</span>
                {/if}
                {#if job.timings}
                  <span
                    class="chip chip-{latencyTone(job.timings.synth_ms, warnMs)} tabular-nums"
                    title={`Синтез ${formatMs(job.timings.synth_ms)} · ${timingsBreakdown(job.timings)}`}
                  >
                    <Clock3 size={11} /> синтез {formatMs(job.timings.synth_ms)}
                  </span>
                  {#if queueWaitMs(job.timings) >= 100}
                    <span class="text-[11px] tabular-nums text-zinc-500" title={timingsBreakdown(job.timings)}>
                      ожидание {formatMs(queueWaitMs(job.timings))}
                    </span>
                  {/if}
                {/if}
                <span class="chip chip-{jobTone(job.status)}">{STATUS_LABELS[job.status] || job.status}</span>
                <span class="text-[11px] text-zinc-500">{LEVEL_LABELS[job.level] || job.level}</span>
              </div>
              <p class="mt-1 break-words text-[13.5px] leading-snug text-zinc-200">
                <MessageText text={job.text} segments={job.text_segments} />
              </p>
              {#if job.fallback_from && job.fallback_error}
                <p class="mt-1 break-words text-[11.5px] text-amber-300/80">Облако не ответило: {job.fallback_error}</p>
              {/if}
            </div>
            <span class="shrink-0 text-[11px] tabular-nums text-zinc-500">{formatTime(job.created_at)}</span>
          </div>
        {/each}
      </div>
    {/if}
  </section>

  <section class="card overflow-hidden">
    <div class="flex items-center gap-2 border-b border-white/[0.06] px-4 py-3.5">
      <h2 class="text-sm font-semibold text-zinc-200">История</h2>
      <span class="chip chip-gray">{history.length}</span>
    </div>
    {#if history.length === 0}
      <p class="py-8 text-center text-sm text-zinc-500">Здесь появятся озвученные сообщения</p>
    {:else}
      <div class="overflow-x-auto">
        <table class="w-full text-left text-[13px]">
          <thead>
            <tr class="border-b border-white/[0.06] text-[11px] uppercase tracking-wider text-zinc-500">
              <th class="px-4 py-2.5 font-medium">Время</th>
              <th class="px-4 py-2.5 font-medium">Ник</th>
              <th class="px-4 py-2.5 font-medium">Голос</th>
              <th class="px-4 py-2.5 font-medium">Текст</th>
              <th class="px-4 py-2.5 font-medium">Статус</th>
            </tr>
          </thead>
          <tbody>
            {#each history as job (job.id)}
              <tr class="border-b border-white/[0.04] last:border-0 hover:bg-white/[0.02]">
                <td class="whitespace-nowrap px-4 py-2.5 tabular-nums text-zinc-500">{formatTime(job.created_at)}</td>
                <td class="px-4 py-2.5 font-medium text-zinc-200">
                  <span class="inline-flex flex-wrap items-center gap-1.5">
                    {job.nick}
                    {#if job.source === 'channel_points'}
                      <span class="chip chip-amber">Баллы</span>
                    {/if}
                  </span>
                </td>
                <td class="whitespace-nowrap px-4 py-2.5 text-zinc-400">{job.voice ? voiceLabel(voices, job.voice) : '—'}</td>
                <td class="max-w-md px-4 py-2.5">
                  <p class="truncate text-zinc-300" title={segmentsText(job.text_segments, job.text)}>
                    <MessageText text={job.text} segments={job.text_segments} />
                  </p>
                  {#if job.error}
                    <p class="mt-0.5 truncate text-[11.5px] text-rose-300" title={job.error}>{job.error}</p>
                  {/if}
                  {#if job.fallback_from && job.fallback_voice}
                    <p class="mt-0.5 truncate text-[11.5px] text-amber-300/80" title={job.fallback_reason === 'limit' ? 'Лимит символов' : (job.fallback_error || '')}>
                      {#if job.fallback_reason === 'limit'}
                        Резерв по лимиту: {voiceLabel(voices, job.fallback_voice)} (лимит символов для {voiceLabel(voices, job.fallback_from)})
                      {:else}
                        Резерв: {voiceLabel(voices, job.fallback_voice)} (облачный {job.fallback_from} не ответил)
                      {/if}
                    </p>
                  {/if}
                </td>
                <td class="max-w-[240px] px-4 py-2.5 align-top">
                  <span class="chip chip-{jobTone(job.status)}">{STATUS_LABELS[job.status] || job.status}</span>
                  {#if job.skip_reason}
                    <p class="mt-1 text-[11px] leading-snug text-zinc-500" title={job.skip_reason}>{job.skip_reason}</p>
                  {/if}
                  {#if job.timings}
                    <p
                      class="mt-1 flex flex-wrap items-center gap-1 text-[11px] tabular-nums"
                      title={`Синтез ${formatMs(job.timings.synth_ms)} · всего ${formatMs(job.timings.total_ms)} · ${timingsBreakdown(job.timings)}`}
                    >
                      <span class="inline-flex items-center gap-1 {latencyColorClass(job.timings.synth_ms)}">
                        <Clock3 size={11} />
                        синтез {formatMs(job.timings.synth_ms)}
                      </span>
                      {#if queueWaitMs(job.timings) >= 100}
                        <span class="text-zinc-500">· ожидание {formatMs(queueWaitMs(job.timings))}</span>
                      {/if}
                    </p>
                  {/if}
                </td>
              </tr>
            {/each}
          </tbody>
        </table>
      </div>
    {/if}
  </section>
</div>
