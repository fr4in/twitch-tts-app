<script lang="ts">
  import { Play, LoaderCircle, Cloud } from '@lucide/svelte'
  import FishVoiceSettings from './FishVoiceSettings.svelte'
  import { app } from '../lib/state.svelte'
  import type { FishLibraryEntry, Voice } from '../lib/types'

  let {
    voice,
    providerId,
    entry = undefined,
    defaultVoice,
    testText,
    bypassFx = false,
  }: {
    voice: Voice
    providerId: string
    entry?: FishLibraryEntry
    defaultVoice: string
    testText: string
    bypassFx?: boolean
  } = $props()

  const loading = $derived(app.voiceTestLoading)
</script>

<article class="card card-hover flex flex-col gap-3 p-4 {defaultVoice === voice.alias ? '!border-[#9146ff]/50' : ''}">
  <div class="flex items-start gap-3">
    <div class="flex h-11 w-11 shrink-0 items-center justify-center rounded-2xl bg-indigo-400/10 text-indigo-300">
      <Cloud size={20} />
    </div>
    <div class="min-w-0 flex-1">
      <div class="flex items-center gap-2">
        <h3 class="truncate text-sm font-semibold text-zinc-100">{voice.label}</h3>
        {#if defaultVoice === voice.alias}
          <span class="chip chip-purple">по умолчанию</span>
        {/if}
      </div>
      <p class="mt-0.5 text-[11.5px] text-zinc-500">{voice.description}</p>
      <p class="mt-1 text-[11px] text-zinc-600">
        Команда в чате: <span class="mono text-zinc-400">!tts {voice.alias} текст</span>
      </p>
    </div>
  </div>

  {#if providerId === 'fish' && entry}
    <div class="rounded-xl border border-white/[0.06] bg-white/[0.02] p-3">
      <FishVoiceSettings {entry} />
    </div>
  {/if}

  <div class="flex items-center gap-2">
    <button
      type="button"
      class="btn btn-outline btn-sm flex-1"
      disabled={loading !== null}
      onclick={() => app.testVoice(voice.alias, testText, bypassFx)}
    >
      {#if loading === voice.alias}
        <LoaderCircle size={14} class="animate-spin" /> Синтез…
      {:else}
        <Play size={14} /> Прослушать
      {/if}
    </button>
    {#if defaultVoice !== voice.alias}
      <button type="button" class="btn btn-ghost btn-sm" onclick={() => app.setDefaultVoice(voice.alias)}>
        Основным
      </button>
    {/if}
  </div>
</article>
