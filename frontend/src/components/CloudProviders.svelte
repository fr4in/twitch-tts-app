<script lang="ts">
  import { onMount } from 'svelte'
  import {
    Activity,
    Check,
    CircleAlert,
    Cloud,
    KeyRound,
    LoaderCircle,
    RefreshCw,
    Trash2,
  } from '@lucide/svelte'
  import Toggle from './Toggle.svelte'
  import { app } from '../lib/state.svelte'
  import { formatMs, formatTime, pluralize } from '../lib/format'
  import type { ProviderInfo } from '../lib/types'

  const LANGUAGES = ['ru-RU', 'en-US', 'en-GB', 'de-DE', 'fr-FR', 'es-ES']

  let keyDrafts = $state<Record<string, string>>({})
  let busy = $state<Record<string, string>>({})
  let cacheBusy = $state(false)
  let limitOpen = $state<Record<string, boolean>>({})
  let limitDrafts = $state<Record<string, string>>({})

  onMount(() => {
    if (app.providers.length === 0) void app.refreshProviders()
  })

  function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error)
  }

  function isBusy(id: string, action?: string): boolean {
    return action ? busy[id] === action : Boolean(busy[id])
  }

  function setBusy(id: string, action: string | null): void {
    busy = { ...busy, [id]: action || '' }
  }

  function statusChip(provider: ProviderInfo): string {
    if (provider.status === 'ready') return 'chip-green'
    if (provider.status === 'needs_setup') return 'chip-amber'
    return 'chip-gray'
  }

  async function saveKey(provider: ProviderInfo): Promise<void> {
    const value = (keyDrafts[provider.id] || '').trim()
    if (!value) return
    setBusy(provider.id, 'key')
    try {
      await app.updateProvider(provider.id, { api_key: value })
      keyDrafts = { ...keyDrafts, [provider.id]: '' }
      app.toast(`Ключ ${provider.name} сохранён`, 'success')
    } catch (error) {
      app.toast(errorText(error), 'error')
    } finally {
      setBusy(provider.id, null)
    }
  }

  async function removeKey(provider: ProviderInfo): Promise<void> {
    setBusy(provider.id, 'key')
    try {
      await app.updateProvider(provider.id, { api_key: '' })
      keyDrafts = { ...keyDrafts, [provider.id]: '' }
      app.toast(`Ключ ${provider.name} удалён`, 'info')
    } catch (error) {
      app.toast(errorText(error), 'error')
      await app.refreshProviders()
    } finally {
      setBusy(provider.id, null)
    }
  }

  async function toggleEnabled(provider: ProviderInfo, value: boolean): Promise<void> {
    setBusy(provider.id, 'enabled')
    try {
      await app.updateProvider(provider.id, { enabled: value })
    } catch (error) {
      app.toast(errorText(error), 'error')
      await app.refreshProviders()
    } finally {
      setBusy(provider.id, null)
    }
  }

  async function saveField(provider: ProviderInfo, field: string, value: string | boolean): Promise<void> {
    setBusy(provider.id, field)
    try {
      await app.updateProvider(provider.id, { [field]: value })
    } catch (error) {
      app.toast(errorText(error), 'error')
      await app.refreshProviders()
    } finally {
      setBusy(provider.id, null)
    }
  }

  function openLimit(provider: ProviderInfo): void {
    limitDrafts = { ...limitDrafts, [provider.id]: String(provider.monthly_char_limit) }
    limitOpen = { ...limitOpen, [provider.id]: true }
  }

  function closeLimit(providerId: string): void {
    const nextOpen = { ...limitOpen }
    delete nextOpen[providerId]
    limitOpen = nextOpen
    const nextDrafts = { ...limitDrafts }
    delete nextDrafts[providerId]
    limitDrafts = nextDrafts
  }

  async function saveLimit(provider: ProviderInfo): Promise<void> {
    const raw = limitDrafts[provider.id] ?? String(provider.monthly_char_limit)
    const value = Number.parseInt(raw, 10)
    if (!Number.isFinite(value) || value < 0) {
      app.toast('Лимит символов — целое число не меньше 0', 'error')
      return
    }
    setBusy(provider.id, 'monthly_char_limit')
    try {
      await app.updateProvider(provider.id, { monthly_char_limit: value })
      closeLimit(provider.id)
    } catch (error) {
      app.toast(errorText(error), 'error')
      await app.refreshProviders()
    } finally {
      setBusy(provider.id, null)
    }
  }

  function formatNumber(value: number | null | undefined): string {
    return Number(value ?? 0).toLocaleString('ru-RU')
  }

  function percentValue(value: number | null | undefined): number {
    const number = Number(value ?? 0)
    return Math.round(Number.isFinite(number) ? number : 0)
  }

  function formatPercent(value: number | null | undefined): string {
    return `${percentValue(value)}%`
  }

  function monthName(month: string | null | undefined): string {
    if (!month) return 'текущий месяц'
    const match = /^(\d{4})-(\d{2})$/.exec(month)
    if (!match) return month
    const monthNumber = Number(match[2])
    if (monthNumber < 1 || monthNumber > 12) return month
    const date = new Date(Number(match[1]), monthNumber - 1, 1)
    return date.toLocaleString('ru-RU', { month: 'long' })
  }

  function progressTone(percent: number | null | undefined, overLimit: boolean): string {
    const value = percentValue(percent)
    if (overLimit || value >= 100) return 'bg-rose-400/75'
    if (value >= 80) return 'bg-amber-400'
    return 'bg-[#9146ff]'
  }

  function usageTextTone(percent: number | null | undefined, overLimit: boolean): string {
    const value = percentValue(percent)
    if (overLimit || value >= 100) return 'text-rose-300'
    if (value >= 80) return 'text-amber-300'
    return 'text-zinc-400'
  }

  async function toggleCache(value: boolean): Promise<void> {
    cacheBusy = true
    try {
      await app.updateCache(value)
    } catch (error) {
      app.toast(errorText(error), 'error')
      await app.refreshProviders()
    } finally {
      cacheBusy = false
    }
  }

  async function checkHealth(provider: ProviderInfo): Promise<void> {
    setBusy(provider.id, 'check')
    try {
      const updated = await app.checkProvider(provider.id)
      if (updated.health?.ok) app.toast(`${provider.name}: ${updated.health.message}`, 'success')
      else app.toast(`${provider.name}: ${updated.health?.message || 'проверка не удалась'}`, 'error')
    } catch (error) {
      app.toast(errorText(error), 'error')
    } finally {
      setBusy(provider.id, null)
    }
  }

  async function refreshVoices(provider: ProviderInfo): Promise<void> {
    setBusy(provider.id, 'refresh')
    try {
      const updated = await app.refreshProviderVoices(provider.id)
      app.toast(`${provider.name}: ${(updated as ProviderInfo & { message?: string }).message || 'голоса обновлены'}`, 'success')
    } catch (error) {
      app.toast(errorText(error), 'error')
    } finally {
      setBusy(provider.id, null)
    }
  }

  async function updateFallbackVoice(voice: string): Promise<void> {
    try {
      await app.updateFallback({ voice })
    } catch (error) {
      app.toast(errorText(error), 'error')
      await app.refreshProviders()
    }
  }

  async function updateFallbackToggle(value: boolean): Promise<void> {
    try {
      await app.updateFallback({ to_local: value })
    } catch (error) {
      app.toast(errorText(error), 'error')
      await app.refreshProviders()
    }
  }

  function languageOptions(provider: ProviderInfo): string[] {
    const list = [...LANGUAGES]
    if (provider.language && !list.includes(provider.language)) list.unshift(provider.language)
    return list
  }
</script>

<div class="flex flex-col gap-4">
  {#each app.providers as provider (provider.id)}
    <div class="rounded-2xl border border-white/[0.07] bg-white/[0.02] p-4">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="min-w-0 flex-1">
          <div class="flex flex-wrap items-center gap-2">
            <h3 class="text-[13.5px] font-semibold text-zinc-100">{provider.name}</h3>
            {#if !provider.health?.ok}
              <span class="chip {statusChip(provider)}">{provider.status_text}</span>
            {/if}
            {#if provider.experimental}
              <span class="chip chip-amber">Экспериментально</span>
            {/if}
            {#if provider.voices.length > 0 && provider.configured}
              <span class="chip chip-gray">
                {provider.voices.length} {pluralize(provider.voices.length, 'голос', 'голоса', 'голосов')}
              </span>
            {/if}
          </div>
          {#if provider.hint}
            <p class="mt-1 text-[11.5px] leading-relaxed text-zinc-500">{provider.hint}</p>
          {/if}
        </div>
        <div class="flex items-center gap-2">
          {#if isBusy(provider.id, 'enabled')}
            <LoaderCircle size={14} class="animate-spin text-zinc-400" />
          {/if}
          <span class="text-[11.5px] text-zinc-500">{provider.enabled ? 'Включён' : 'Выключен'}</span>
          <Toggle checked={provider.enabled} disabled={isBusy(provider.id)} onchange={(value) => toggleEnabled(provider, value)} />
        </div>
      </div>

      <div class="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-2">
        {#if provider.needs_base_url}
          <div class="sm:col-span-2">
            <label class="label mb-1.5 block" for={`base-url-${provider.id}`}>Адрес сервера</label>
            <input
              id={`base-url-${provider.id}`}
              class="input mono"
              value={provider.base_url}
              placeholder="http://127.0.0.1:8001"
              autocomplete="off"
              spellcheck="false"
              onchange={(event) => saveField(provider, 'base_url', event.currentTarget.value.trim())}
            />
            <p class="mt-1.5 text-[11px] text-zinc-500">
              Локально — http://127.0.0.1 или http://localhost; внешний адрес — только https://. Путь /v1 указывать не обязательно.
            </p>
          </div>
        {/if}

        {#if provider.requires_key || provider.key_optional}
          <div class="sm:col-span-2">
            <label class="label mb-1.5 block" for={`key-${provider.id}`}>
              {provider.requires_key ? 'API-ключ' : 'API-ключ (необязательно)'}
            </label>
            <div class="flex flex-wrap gap-2">
              <input
                id={`key-${provider.id}`}
                class="input mono min-w-[220px] flex-1"
                type="password"
                autocomplete="off"
                spellcheck="false"
                placeholder={provider.has_key
                  ? 'Ключ сохранён (скрыт) — введите новый, чтобы заменить'
                  : provider.key_optional
                    ? 'Оставьте пустым, если сервер без ключа'
                    : 'Вставьте API-ключ'}
                value={keyDrafts[provider.id] || ''}
                oninput={(event) => (keyDrafts = { ...keyDrafts, [provider.id]: event.currentTarget.value })}
                onkeydown={(event) => {
                  if (event.key === 'Enter') void saveKey(provider)
                }}
              />
              <button
                type="button"
                class="btn btn-primary btn-sm"
                disabled={!keyDrafts[provider.id]?.trim() || isBusy(provider.id)}
                onclick={() => saveKey(provider)}
              >
                {#if isBusy(provider.id, 'key')}
                  <LoaderCircle size={14} class="animate-spin" />
                {:else}
                  <KeyRound size={14} />
                {/if}
                Сохранить ключ
              </button>
              {#if provider.has_key}
                <button
                  type="button"
                  class="btn btn-ghost btn-sm"
                  disabled={isBusy(provider.id)}
                  onclick={() => removeKey(provider)}
                >
                  <Trash2 size={14} /> Удалить
                </button>
              {/if}
            </div>
            <p class="mt-1.5 text-[11px] text-zinc-500">
              Ключ хранится локально в <span class="mono text-zinc-400">data/cloud_tts.json</span> и не показывается в панели.
            </p>
          </div>
        {/if}

        {#if provider.models.length > 0}
          <div>
            <label class="label mb-1.5 block" for={`model-${provider.id}`}>Модель</label>
            <select
              id={`model-${provider.id}`}
              class="select"
              value={provider.model}
              disabled={isBusy(provider.id)}
              onchange={(event) => saveField(provider, 'model', event.currentTarget.value)}
            >
              {#each provider.models as model (model.id)}
                <option value={model.id}>{model.label}</option>
              {/each}
            </select>
            {#if provider.models.find((model) => model.id === provider.model)?.note}
              <p class="mt-1.5 text-[11px] text-zinc-500">
                {provider.models.find((model) => model.id === provider.model)?.note}
              </p>
            {/if}
          </div>
        {:else if provider.model_editable}
          <div>
            <label class="label mb-1.5 block" for={`model-text-${provider.id}`}>Модель</label>
            <input
              id={`model-text-${provider.id}`}
              class="input mono"
              value={provider.model}
              placeholder="идентификатор модели на сервере"
              autocomplete="off"
              spellcheck="false"
              onchange={(event) => saveField(provider, 'model', event.currentTarget.value.trim())}
            />
          </div>
        {/if}

        {#if provider.voice_editable}
          <div>
            <label class="label mb-1.5 block" for={`voice-${provider.id}`}>Голос</label>
            <input
              id={`voice-${provider.id}`}
              class="input mono"
              value={provider.voice}
              placeholder="имя голоса на сервере"
              autocomplete="off"
              spellcheck="false"
              onchange={(event) => saveField(provider, 'voice', event.currentTarget.value.trim())}
            />
          </div>
        {/if}

        {#if provider.needs_region}
          <div>
            <label class="label mb-1.5 block" for={`region-${provider.id}`}>Регион Azure</label>
            <input
              id={`region-${provider.id}`}
              class="input mono"
              value={provider.region}
              placeholder="например, eastus или westeurope"
              autocomplete="off"
              spellcheck="false"
              onchange={(event) => saveField(provider, 'region', event.currentTarget.value.trim())}
            />
          </div>
        {/if}

        {#if provider.needs_folder}
          <div>
            <label class="label mb-1.5 block" for={`folder-${provider.id}`}>folder_id (необязательно)</label>
            <input
              id={`folder-${provider.id}`}
              class="input mono"
              value={provider.folder_id}
              placeholder="идентификатор каталога Yandex Cloud"
              autocomplete="off"
              spellcheck="false"
              onchange={(event) => saveField(provider, 'folder_id', event.currentTarget.value.trim())}
            />
          </div>
        {/if}

        {#if provider.language_editable}
          <div>
            <label class="label mb-1.5 block" for={`lang-${provider.id}`}>Язык голосов</label>
            <select
              id={`lang-${provider.id}`}
              class="select"
              value={provider.language}
              disabled={isBusy(provider.id)}
              onchange={(event) => saveField(provider, 'language', event.currentTarget.value)}
            >
              {#each languageOptions(provider) as language}
                <option value={language}>{language}</option>
              {/each}
            </select>
          </div>
        {/if}
      </div>

      {#if provider.character_billed}
        <div class="mt-3">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div class="min-w-0 text-[11.5px] text-zinc-400">
              {#if provider.monthly_char_limit > 0}
                {#if provider.usage}
                  <span title={provider.usage.month}>
                    За {monthName(provider.usage.month)}:
                    <span class="mono text-zinc-200">{formatNumber(provider.usage.chars)} / {formatNumber(provider.usage.limit)}</span>
                    <span
                      class={usageTextTone(provider.usage.percent, provider.usage.over_limit)}
                    > · {formatPercent(provider.usage.percent)}</span>
                  </span>
                {:else}
                  <span>Лимит: <span class="mono text-zinc-200">{formatNumber(provider.monthly_char_limit)}</span></span>
                {/if}
              {:else}
                <span class="text-zinc-500">Лимит не задан</span>
              {/if}
            </div>
            {#if !limitOpen[provider.id]}
              <button
                type="button"
                class="text-[11.5px] font-medium text-[#c4a7ff] transition-colors hover:text-white disabled:opacity-50"
                disabled={isBusy(provider.id)}
                onclick={() => openLimit(provider)}
              >
                {provider.monthly_char_limit > 0 ? 'Изменить' : 'Задать лимит'}
              </button>
            {/if}
          </div>
          {#if provider.monthly_char_limit > 0 && provider.usage}
            <div class="mt-1.5 h-1 overflow-hidden rounded-full bg-white/[0.06]">
              <div
                class="h-full rounded-full {progressTone(provider.usage.percent, provider.usage.over_limit)}"
                style={`width: ${Math.min(100, Math.max(0, provider.usage.percent ?? 0))}%`}
              ></div>
            </div>
          {/if}
          {#if limitOpen[provider.id]}
            <div class="mt-2 flex flex-wrap items-center gap-2">
              <input
                id={`limit-${provider.id}`}
                class="input mono h-8 w-32"
                type="number"
                min="0"
                step="1000"
                aria-label="Лимит символов в месяц"
                value={limitDrafts[provider.id] ?? String(provider.monthly_char_limit)}
                placeholder="0 — без лимита"
                disabled={isBusy(provider.id)}
                oninput={(event) => (limitDrafts = { ...limitDrafts, [provider.id]: event.currentTarget.value })}
                onkeydown={(event) => {
                  if (event.key === 'Enter') void saveLimit(provider)
                  if (event.key === 'Escape') closeLimit(provider.id)
                }}
              />
              <button
                type="button"
                class="btn btn-primary btn-sm"
                disabled={isBusy(provider.id)}
                onclick={() => saveLimit(provider)}
              >
                {#if isBusy(provider.id, 'monthly_char_limit')}
                  <LoaderCircle size={13} class="animate-spin" />
                {/if}
                Сохранить
              </button>
              <button
                type="button"
                class="btn btn-ghost btn-sm"
                disabled={isBusy(provider.id)}
                onclick={() => closeLimit(provider.id)}
              >
                Отмена
              </button>
              <span class="text-[10.5px] text-zinc-500">0 — без лимита</span>
            </div>
          {/if}
        </div>
      {/if}

      <div class="mt-3.5 flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="btn btn-outline btn-sm"
          disabled={isBusy(provider.id) || (provider.requires_key && !provider.has_key)}
          onclick={() => checkHealth(provider)}
        >
          {#if isBusy(provider.id, 'check')}
            <LoaderCircle size={14} class="animate-spin" />
          {:else}
            <Activity size={14} />
          {/if}
          Проверить связь
        </button>
        {#if provider.supports_refresh}
          <button
            type="button"
            class="btn btn-outline btn-sm"
            disabled={isBusy(provider.id) || (provider.requires_key && !provider.has_key)}
            onclick={() => refreshVoices(provider)}
          >
            {#if isBusy(provider.id, 'refresh')}
              <LoaderCircle size={14} class="animate-spin" />
            {:else}
              <RefreshCw size={14} />
            {/if}
            Обновить голоса
          </button>
        {/if}
        <span class="ml-auto text-[11px] tabular-nums text-zinc-500">
          Синтезов: {provider.stats.spoken} · ошибок: {provider.stats.failed}
          {#if provider.latency && provider.stats.spoken > 0 && provider.latency.last_ms > 0}
            · синтез: {formatMs(provider.latency.last_ms)} · среднее: {formatMs(provider.latency.avg_ms)}
          {/if}
        </span>
      </div>

      {#if provider.health}
        {#if provider.health.ok}
          <p class="mt-3 flex items-center gap-1.5 text-[11.5px] text-zinc-500">
            <Check size={13} class="shrink-0 text-emerald-400/70" />
            <span class="min-w-0 flex-1 truncate" title={provider.health.message}>{provider.health.message}</span>
            {#if provider.checked_at}
              <span class="shrink-0 tabular-nums text-zinc-600">{formatTime(provider.checked_at)}</span>
            {/if}
          </p>
        {:else}
          <div class="mt-3 flex items-start gap-2 rounded-xl border border-rose-400/25 bg-rose-400/[0.06] px-3 py-2 text-[12px] leading-relaxed text-rose-200">
            <CircleAlert size={14} class="mt-0.5 shrink-0" />
            <span class="min-w-0 flex-1 break-words">
              {provider.health.message}
              {#if provider.checked_at}
                <span class="text-[11px] opacity-60"> · {formatTime(provider.checked_at)}</span>
              {/if}
            </span>
          </div>
        {/if}
      {/if}

      {#if provider.failures.length > 0}
        <p class="mt-2 truncate text-[11px] text-rose-300/80" title={provider.failures[0].error}>
          Последняя ошибка: {provider.failures[0].error}
        </p>
      {/if}
    </div>
  {/each}

  {#if app.providers.length > 0}
    <section class="flex flex-col gap-2">
      <div class="px-0.5">
        <h2 class="text-[13px] font-semibold text-zinc-200">Расходы и резерв</h2>
        <p class="mt-0.5 text-[11px] text-zinc-500">Кэш коротких фраз и голос на случай сбоя облака или лимита</p>
      </div>
      <div class="rounded-2xl border border-white/[0.07] bg-white/[0.02] px-4">
        <div class="flex items-start justify-between gap-4 py-3.5">
          <div class="min-w-0">
            <p class="text-[13px] font-medium text-zinc-200">Кэш коротких фраз</p>
            <p class="mt-0.5 text-[11.5px] text-zinc-500">
              В памяти, до 128 фраз (~20 МБ). Экономит лимиты платных облаков.
            </p>
          </div>
          <div class="flex shrink-0 items-center gap-2 pt-0.5">
            {#if cacheBusy}
              <LoaderCircle size={14} class="animate-spin text-zinc-400" />
            {/if}
            <Toggle checked={app.cache.enabled} disabled={cacheBusy} onchange={(value) => toggleCache(value)} />
          </div>
        </div>
        <div class="h-px bg-white/[0.06]"></div>
        <div class="py-3.5">
          <div class="flex flex-wrap items-center justify-between gap-3">
            <div class="min-w-0 flex-1">
              <p class="text-[13px] font-medium text-zinc-200">Резервный бесплатный голос</p>
              <p class="mt-0.5 text-[11.5px] text-zinc-500">
                Сработает при сбое облака или лимите. Тест в панели идёт напрямую.
              </p>
            </div>
            <div class="flex shrink-0 items-center gap-2">
              <select
                id="set-fallback-voice"
                class="select w-72 max-w-xs"
                aria-label="Резервный бесплатный голос"
                value={app.fallback.voice}
                disabled={!app.fallback.to_local}
                onchange={(event) => updateFallbackVoice(event.currentTarget.value)}
              >
                <option value="">Автоматически (локальный или Edge)</option>
                {#each app.freeVoices as voice (voice.alias)}
                  <option value={voice.alias}>{voice.label}</option>
                {/each}
              </select>
              <Toggle checked={app.fallback.to_local} onchange={(value) => updateFallbackToggle(value)} />
            </div>
          </div>
        </div>
      </div>
    </section>
  {/if}

  {#if app.providers.length === 0}
    <div class="flex items-center gap-3 rounded-2xl border border-white/[0.07] bg-white/[0.02] p-4 text-sm text-zinc-500">
      <Cloud size={18} /> Загружаю список сервисов…
    </div>
  {/if}
</div>
