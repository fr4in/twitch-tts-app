<script lang="ts">
  import { onDestroy, onMount } from 'svelte'
  import { Play, SkipForward, Square, Volume2, VolumeX } from '@lucide/svelte'
  import { dock } from '../lib/dock.svelte'
  import {
    activeQueue,
    dockPhase,
    dockStatusLabel,
    historyJobs,
    isBotRunning,
    nextJobs,
  } from '../lib/dock'

  onMount(() => {
    void dock.init()
  })

  onDestroy(() => {
    dock.destroy()
  })

  const RECONNECT_TEXT = 'Нет связи с ботом — переподключение…'

  const phase = $derived(dockPhase(dock.connected, dock.status))
  const statusLabel = $derived(dockStatusLabel(phase))
  const disconnected = $derived(phase === 'disconnected')
  const running = $derived(isBotRunning(dock.status))
  const muted = $derived(Boolean(dock.status?.audio?.muted))
  const active = $derived(activeQueue(dock.jobs))
  const next = $derived(nextJobs(dock.jobs, 2))
  const history = $derived(historyJobs(dock.jobs, 5))
  const volume = $derived(dock.volumeDraft ?? dock.status?.audio?.volume ?? 100)
  const busy = $derived(dock.busyAction !== null)
  const playingJob = $derived(
    dock.status?.current_job ?? active.find((job) => job.status === 'playing') ?? null,
  )
  const phraseJob = $derived(playingJob ?? active[0] ?? null)
  const phraseText = $derived(
    phraseJob ? `${phraseJob.display_name || phraseJob.nick}: ${phraseJob.text}` : '',
  )
  const compactText = $derived(
    disconnected ? RECONNECT_TEXT : dock.notice ? dock.notice : phraseText,
  )
  const compactIsError = $derived(!disconnected && Boolean(dock.notice))
</script>

<div class={{ dock: true, disconnected }}>
  <header class="dock-bar">
    <div class="status-group" title={statusLabel}>
      <span class="status-dot dot-{phase}" aria-hidden="true"></span>
      <span class="status-label">{statusLabel}</span>
      <span
        class={{ 'queue-count': true, zero: active.length === 0 }}
        aria-label={`Активная очередь: ${active.length}`}
      >{active.length}</span>
    </div>
    <div class="dock-actions">
      {#if running}
        <button
          type="button"
          class="icon-btn danger"
          onclick={() => dock.stop()}
          disabled={busy || disconnected}
          title="Остановить бота"
          aria-label="Остановить бота"
        >
          <Square size={12} />
        </button>
      {:else}
        <button
          type="button"
          class="icon-btn primary"
          onclick={() => dock.start()}
          disabled={busy || disconnected}
          title="Запустить бота"
          aria-label="Запустить бота"
        >
          <Play size={14} />
        </button>
      {/if}
      <button
        type="button"
        class="icon-btn"
        onclick={() => dock.skip()}
        disabled={busy || disconnected || active.length === 0}
        title="Пропустить текущую озвучку и очистить очередь"
        aria-label="Пропустить"
      >
        <SkipForward size={15} />
      </button>
      <button
        type="button"
        class={{ 'icon-btn': true, muted }}
        aria-pressed={muted}
        onclick={() => dock.toggleMute()}
        disabled={disconnected}
        title={muted ? 'Включить звук' : 'Выключить звук'}
        aria-label="Без звука"
      >
        {#if muted}
          <VolumeX size={15} />
        {:else}
          <Volume2 size={15} />
        {/if}
      </button>
    </div>
  </header>

  {#if compactText}
    <div class={{ 'compact-line': true, error: compactIsError }} title={compactText}>{compactText}</div>
  {/if}

  {#if disconnected}
    <div class="reconnect-row" role="status">{RECONNECT_TEXT}</div>
  {:else if dock.notice}
    <div class="notice-row error" role="status">{dock.notice}</div>
  {/if}

  <div class="volume-row">
    <input
      type="range"
      min="0"
      max="100"
      step="1"
      value={volume}
      style={`--dock-volume: ${volume}%`}
      disabled={disconnected}
      aria-label="Громкость"
      aria-valuetext={`${volume}%`}
      oninput={(event) => dock.previewVolume(Number(event.currentTarget.value))}
      onchange={(event) => void dock.commitVolume(Number(event.currentTarget.value))}
    />
    <span class="volume-value">{volume}%</span>
  </div>

  <section class="queue-preview">
    <div class="section-head">
      <h2>Далее в очереди</h2>
      <button
        type="button"
        class="link-btn"
        onclick={() => dock.skip()}
        disabled={busy || disconnected || active.length === 0}
        title="Очистить очередь и пропустить текущую фразу"
      >Очистить</button>
    </div>
    {#if next.length === 0}
      <p class="empty">Очередь пуста</p>
    {:else}
      <ul class="job-list">
        {#each next as job (job.id)}
          <li>
            <span class="job-nick" title={job.display_name || job.nick}>{job.display_name || job.nick}</span>
            {#if job.source === 'channel_points'}
              <span class="chip chip-amber">Баллы</span>
            {/if}
            <span class="job-text" title={job.text}>{job.text}</span>
          </li>
        {/each}
      </ul>
    {/if}
  </section>

  <section class="queue-full">
    <div class="section-head">
      <h2>Активная очередь</h2>
      <button
        type="button"
        class="link-btn"
        onclick={() => dock.skip()}
        disabled={busy || disconnected || active.length === 0}
        title="Очистить очередь и пропустить текущую фразу"
      >Очистить</button>
    </div>
    {#if active.length === 0}
      <p class="empty">Очередь пуста</p>
    {:else}
      <ul class="job-list queue-scroll">
        {#each active as job (job.id)}
          <li class={{ playing: job.status === 'playing' }}>
            <span class="job-nick" title={job.display_name || job.nick}>{job.display_name || job.nick}</span>
            {#if job.source === 'channel_points'}
              <span class="chip chip-amber">Баллы</span>
            {/if}
            <span class="job-text" title={job.text}>{job.text}</span>
          </li>
        {/each}
      </ul>
    {/if}
  </section>

  <section class="history">
    <div class="section-head">
      <h2>История</h2>
    </div>
    {#if history.length === 0}
      <p class="empty">Пока пусто</p>
    {:else}
      <ul class="job-list">
        {#each history as job (job.id)}
          <li>
            <span class="job-nick" title={job.display_name || job.nick}>{job.display_name || job.nick}</span>
            {#if job.source === 'channel_points'}
              <span class="chip chip-amber">Баллы</span>
            {/if}
            <span class="job-text" title={job.text}>{job.text}</span>
            {#if job.status === 'skipped'}
              <span class="chip chip-gray skip" title={job.skip_reason || 'Пропущено'}>Пропущено</span>
            {:else if job.status === 'error'}
              <span class="chip chip-red skip" title={job.error || 'Ошибка'}>Ошибка</span>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}
  </section>
</div>

<style>
  .dock {
    --dock-bg: #0e0e10;
    --dock-line: rgba(255, 255, 255, 0.07);
    --dock-text: #efeff1;
    --dock-muted: #9898a6;
    --dock-accent: #9146ff;
    display: flex;
    flex-direction: column;
    gap: 4px;
    height: 100%;
    min-width: 0;
    padding: 7px 8px;
    overflow: hidden;
    background: var(--dock-bg);
    color: var(--dock-text);
    font-size: 12px;
    line-height: 1.3;
  }

  .dock-bar {
    display: flex;
    align-items: center;
    gap: 6px;
    flex: 0 0 auto;
    min-width: 0;
  }

  .status-group {
    display: flex;
    align-items: center;
    gap: 6px;
    flex: 1 1 auto;
    min-width: 0;
    overflow: hidden;
  }

  .status-dot {
    width: 8px;
    height: 8px;
    flex: 0 0 auto;
    border-radius: 50%;
    background: #6b6b7a;
  }

  .dot-ready {
    background: #34d399;
  }

  .dot-speaking {
    background: var(--dock-accent);
  }

  .dot-muted {
    background: #fbbf24;
  }

  .dot-stopped,
  .dot-disconnected {
    background: #6b6b7a;
  }

  .status-label {
    flex: 0 1 auto;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
    font-size: 12px;
    font-weight: 600;
    color: #e4e4ea;
  }

  .queue-count {
    flex: 0 0 auto;
    min-width: 20px;
    padding: 1px 6px;
    border: 1px solid var(--dock-line);
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.05);
    color: #cfcfda;
    font-size: 10.5px;
    font-variant-numeric: tabular-nums;
    text-align: center;
  }

  .queue-count.zero {
    opacity: 0.55;
  }

  .dock-actions {
    display: flex;
    align-items: center;
    gap: 3px;
    flex: 0 0 auto;
  }

  .icon-btn {
    display: inline-flex;
    align-items: center;
    justify-content: center;
    flex: 0 0 auto;
    width: 28px;
    height: 28px;
    padding: 0;
    border: 1px solid transparent;
    border-radius: 8px;
    background: transparent;
    color: #c8c8d4;
    cursor: pointer;
    transition:
      background-color 0.12s ease,
      border-color 0.12s ease,
      color 0.12s ease;
  }

  .icon-btn:hover:not(:disabled) {
    background: rgba(255, 255, 255, 0.08);
    color: #fff;
  }

  .icon-btn:disabled {
    opacity: 0.4;
    cursor: not-allowed;
  }

  .icon-btn.primary {
    background: var(--dock-accent);
    color: #fff;
  }

  .icon-btn.primary:hover:not(:disabled) {
    background: #a366ff;
  }

  .icon-btn.danger {
    border-color: rgba(244, 63, 94, 0.28);
    background: rgba(244, 63, 94, 0.14);
    color: #fda4af;
  }

  .icon-btn.danger:hover:not(:disabled) {
    background: rgba(244, 63, 94, 0.24);
    color: #fecdd3;
  }

  .icon-btn.muted {
    border-color: rgba(251, 191, 36, 0.3);
    background: rgba(251, 191, 36, 0.14);
    color: #fcd34d;
  }

  .icon-btn.muted:hover:not(:disabled) {
    background: rgba(251, 191, 36, 0.22);
    color: #fde68a;
  }

  .icon-btn:focus-visible,
  .link-btn:focus-visible,
  .volume-row input[type='range']:focus-visible {
    outline: 2px solid #c4a7ff;
    outline-offset: 2px;
  }

  .compact-line,
  .reconnect-row,
  .notice-row {
    display: none;
    flex: 0 0 auto;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
  }

  .compact-line {
    padding-top: 1px;
    font-size: 11.5px;
    color: #c8c8d4;
  }

  .compact-line.error,
  .notice-row.error {
    color: #fda4af;
  }

  .reconnect-row {
    padding: 3px 6px;
    border: 1px solid var(--dock-line);
    border-radius: 6px;
    background: rgba(255, 255, 255, 0.03);
    color: var(--dock-muted);
    font-size: 11.5px;
  }

  .notice-row {
    font-size: 11.5px;
  }

  .volume-row {
    display: none;
    align-items: center;
    gap: 8px;
    flex: 0 0 auto;
    min-width: 0;
    padding: 0 2px;
  }

  .volume-row input[type='range'] {
    -webkit-appearance: none;
    appearance: none;
    flex: 1 1 auto;
    width: 100%;
    min-width: 0;
    height: 16px;
    margin: 0;
    background: transparent;
    cursor: pointer;
  }

  .volume-row input[type='range']::-webkit-slider-runnable-track {
    height: 4px;
    border-radius: 999px;
    background: linear-gradient(
      to right,
      var(--dock-accent) 0 var(--dock-volume, 100%),
      rgba(255, 255, 255, 0.12) var(--dock-volume, 100%) 100%
    );
  }

  .volume-row input[type='range']::-webkit-slider-thumb {
    -webkit-appearance: none;
    width: 12px;
    height: 12px;
    margin-top: -4px;
    border: 0;
    border-radius: 50%;
    background: var(--dock-accent);
  }

  .volume-row input[type='range']:disabled {
    opacity: 0.45;
    cursor: not-allowed;
  }

  .volume-value {
    flex: 0 0 auto;
    min-width: 34px;
    text-align: right;
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    color: #c8c8d4;
  }

  .queue-preview,
  .queue-full,
  .history {
    display: none;
    flex-direction: column;
    min-width: 0;
    min-height: 0;
  }

  .section-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    flex: 0 0 auto;
    min-height: 18px;
  }

  .section-head h2 {
    margin: 0;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    color: #8b8b9c;
  }

  .link-btn {
    flex: 0 0 auto;
    padding: 0 2px;
    border: 0;
    border-radius: 4px;
    background: transparent;
    color: #c4a7ff;
    font: inherit;
    font-size: 11px;
    font-weight: 500;
    cursor: pointer;
  }

  .link-btn:hover:not(:disabled) {
    color: #fff;
    text-decoration: underline;
    text-underline-offset: 2px;
  }

  .link-btn:disabled {
    opacity: 0.35;
    cursor: not-allowed;
    text-decoration: none;
  }

  .empty {
    margin: 2px 0 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
    font-size: 11.5px;
    color: var(--dock-muted);
  }

  .job-list {
    min-width: 0;
    margin: 0;
    padding: 0;
    list-style: none;
  }

  .job-list li {
    display: flex;
    align-items: center;
    gap: 6px;
    height: 22px;
    min-width: 0;
    border-top: 1px solid rgba(255, 255, 255, 0.05);
  }

  .job-list li:first-child {
    border-top: 0;
  }

  .job-nick {
    flex: 0 1 auto;
    max-width: 42%;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
    font-size: 11.5px;
    font-weight: 600;
    color: #d9d9e3;
  }

  .job-text {
    flex: 1 1 auto;
    min-width: 0;
    overflow: hidden;
    white-space: nowrap;
    text-overflow: ellipsis;
    font-size: 11.5px;
    color: #a8a8b6;
  }

  .job-list .chip {
    flex: 0 0 auto;
    padding: 1px 6px;
    font-size: 10px;
    line-height: 1.35;
  }

  .job-list .chip.skip {
    max-width: 40%;
    overflow: hidden;
    text-overflow: ellipsis;
  }

  .queue-scroll {
    flex: 0 1 auto;
    min-height: 0;
    overflow-x: hidden;
    overflow-y: auto;
    overscroll-behavior: contain;
  }

  .queue-scroll li {
    border-left: 2px solid transparent;
    padding-left: 5px;
  }

  .queue-scroll li.playing {
    border-left-color: var(--dock-accent);
  }

  .history .job-list li {
    height: 23px;
  }

  .dock.disconnected .volume-row,
  .dock.disconnected .queue-preview,
  .dock.disconnected .queue-full,
  .dock.disconnected .history {
    opacity: 0.45;
  }

  /* Компактный режим: < 160px */
  @media (min-height: 90px) and (max-height: 159.98px) {
    .compact-line {
      display: block;
    }
  }

  /* Средний и расширенный: >= 160px */
  @media (min-height: 160px) {
    .volume-row {
      display: flex;
    }

    .reconnect-row,
    .notice-row {
      display: block;
    }
  }

  /* Средний режим: 160–320px */
  @media (min-height: 160px) and (max-height: 320px) {
    .queue-preview {
      display: flex;
      flex: 1 1 auto;
      overflow: hidden;
    }
  }

  @media (max-height: 199.98px) {
    .queue-preview .job-list li:nth-child(n + 2) {
      display: none;
    }
  }

  /* Расширенный режим: > 320px */
  @media (min-height: 320.02px) {
    .queue-full {
      display: flex;
      flex: 0 1 auto;
      min-height: 0;
      margin-top: 2px;
      overflow: hidden;
    }

    .history {
      display: flex;
      flex: 0 0 auto;
      min-height: 0;
      margin-top: 2px;
      padding-top: 4px;
      border-top: 1px solid var(--dock-line);
    }
  }
</style>
