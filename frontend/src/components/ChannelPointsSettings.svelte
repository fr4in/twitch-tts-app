<script lang="ts">
  import { Check, CircleAlert, Coins, ExternalLink, LoaderCircle, RefreshCw } from '@lucide/svelte'
  import Toggle from './Toggle.svelte'
  import { app } from '../lib/state.svelte'
  import { pluralize } from '../lib/format'
  import type { ChannelPointReward, Config } from '../lib/types'

  let rewards = $state<ChannelPointReward[]>([])
  let rewardsLoading = $state(false)
  let rewardsAttempted = $state(false)
  let rewardsError = $state('')
  let saving = $state(false)
  let authStarting = $state(false)

  const channelPoints = $derived(
    app.config?.channel_points ?? { enabled: false, reward_id: '', reward_title: '' },
  )
  const auth = $derived(app.auth)
  const flowWaiting = $derived(auth?.flow?.state === 'waiting')
  const scopeGranted = $derived(
    Boolean(auth?.tokens.scope_groups?.channel_points?.granted) ||
      Boolean(auth?.tokens.scopes?.includes('channel:read:redemptions')),
  )
  const canReadRewards = $derived(Boolean(auth?.tokens.authorized) && scopeGranted)
  const selectedReward = $derived(
    rewards.find((reward) => reward.id === channelPoints.reward_id) ?? null,
  )
  const selectedMissing = $derived(
    Boolean(channelPoints.reward_id) &&
      rewardsAttempted &&
      !rewardsLoading &&
      !rewardsError &&
      !selectedReward,
  )

  $effect(() => {
    if (channelPoints.enabled && canReadRewards && !rewardsAttempted) {
      void loadRewards()
    }
  })

  function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error)
  }

  async function loadRewards(): Promise<void> {
    if (rewardsLoading) return
    rewardsAttempted = true
    rewardsLoading = true
    rewardsError = ''
    try {
      rewards = await app.refreshChannelPointRewards()
    } catch (error) {
      rewardsError = errorText(error)
    } finally {
      rewardsLoading = false
    }
  }

  async function savePatch(patch: Partial<Config['channel_points']>): Promise<void> {
    if (saving) return
    saving = true
    try {
      await app.updateChannelPoints(patch)
    } catch (error) {
      app.toast(errorText(error), 'error')
    } finally {
      saving = false
    }
  }

  function onToggle(value: boolean): void {
    void savePatch({ enabled: value })
  }

  function onRewardChange(value: string): void {
    const reward = rewards.find((item) => item.id === value)
    void savePatch({ reward_id: value, reward_title: reward?.title ?? '' })
  }

  async function authorizePoints(): Promise<void> {
    if (authStarting || flowWaiting) return
    authStarting = true
    try {
      await app.startAuth(['channel_points'])
    } finally {
      authStarting = false
    }
  }

  function rewardCost(cost: number): string {
    const value = Number.isFinite(cost) ? Math.max(0, cost) : 0
    return `${value.toLocaleString('ru-RU')} ${pluralize(value, 'балл', 'балла', 'баллов')}`
  }
</script>

<section class="card p-5">
  <div class="mb-4 flex items-center gap-2.5">
    <div class="flex h-9 w-9 items-center justify-center rounded-xl bg-amber-400/10 text-amber-300">
      <Coins size={17} />
    </div>
    <div>
      <h2 class="text-sm font-semibold text-zinc-100">Награды Channel Points</h2>
      <p class="text-xs text-zinc-500">Озвучка текста, который зритель вводит при награде за баллы канала</p>
    </div>
  </div>

  <div class="flex items-center justify-between gap-4 rounded-xl border border-white/[0.06] bg-white/[0.02] px-3.5 py-3">
    <div>
      <p class="text-[13px] font-medium text-zinc-200">Озвучивать награды Channel Points</p>
      <p class="mt-0.5 text-[11.5px] text-zinc-500">
        Работает, пока бот запущен. Команда и роли из чата для награды не нужны.
      </p>
    </div>
    <div class="flex shrink-0 items-center gap-2">
      {#if saving}
        <LoaderCircle size={14} class="animate-spin text-zinc-400" />
      {/if}
      <Toggle checked={channelPoints.enabled} disabled={saving || !app.config} onchange={onToggle} />
    </div>
  </div>

  {#if channelPoints.enabled}
    {#if !canReadRewards}
      <div class="mt-3 rounded-xl border border-amber-400/25 bg-amber-400/[0.05] px-3.5 py-3">
        <div class="flex flex-wrap items-center justify-between gap-3">
          <div class="flex min-w-0 flex-1 items-start gap-2.5">
            <CircleAlert size={15} class="mt-0.5 shrink-0 text-amber-300/80" />
            <div class="min-w-0">
              <p class="text-[12.5px] font-medium text-amber-100/90">Нужен доступ к наградам Channel Points</p>
              <p class="mt-0.5 text-[11.5px] leading-relaxed text-zinc-400">
                Запросим только чтение наград — текущий вход в чат и настройки не сбрасываются.
              </p>
            </div>
          </div>
          <button
            type="button"
            class="btn btn-primary btn-sm"
            disabled={authStarting || flowWaiting}
            onclick={() => void authorizePoints()}
          >
            {#if authStarting || flowWaiting}
              <LoaderCircle size={14} class="animate-spin" />
            {:else}
              <ExternalLink size={14} />
            {/if}
            {flowWaiting ? 'Ожидаем подтверждение…' : auth?.tokens.authorized ? 'Разрешить доступ к наградам' : 'Войти с Twitch'}
          </button>
        </div>
        {#if flowWaiting && auth?.flow?.user_code}
          <p class="mt-2.5 text-[11.5px] text-zinc-400">
            Код подтверждения: <code class="mono text-zinc-100">{auth.flow.user_code}</code> — он также показан в блоке «Вход в Twitch» выше.
          </p>
        {/if}
      </div>
    {:else}
      <div class="mt-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
        <div class="mb-2 flex flex-wrap items-center justify-between gap-2">
          <label class="label block" for="set-channel-point-reward">Награда Twitch</label>
          <button
            type="button"
            class="inline-flex items-center gap-1.5 text-[11.5px] font-medium text-[#c4a7ff] transition-colors hover:text-white disabled:opacity-50"
            disabled={rewardsLoading || saving}
            onclick={() => void loadRewards()}
          >
            <RefreshCw size={13} class={rewardsLoading ? 'animate-spin' : ''} />
            Обновить список
          </button>
        </div>

        <select
          id="set-channel-point-reward"
          class="select max-w-lg"
          value={channelPoints.reward_id}
          disabled={rewardsLoading || saving}
          onchange={(event) => onRewardChange(event.currentTarget.value)}
        >
          <option value="">Выберите награду…</option>
          {#each rewards as reward (reward.id)}
            <option value={reward.id}>
              {reward.title} · {rewardCost(reward.cost)}{reward.is_enabled ? '' : ' · выключена'}
            </option>
          {/each}
          {#if channelPoints.reward_id && !rewards.some((reward) => reward.id === channelPoints.reward_id)}
            <option value={channelPoints.reward_id}>
              {channelPoints.reward_title || channelPoints.reward_id} (не найдена)
            </option>
          {/if}
        </select>

        {#if rewardsLoading}
          <p class="mt-2 flex items-center gap-1.5 text-[11.5px] text-zinc-500">
            <LoaderCircle size={13} class="animate-spin" /> Загружаю награды…
          </p>
        {/if}
        {#if rewardsError}
          <p class="mt-2 text-[11.5px] leading-relaxed text-rose-300/90">{rewardsError}</p>
        {/if}
        {#if rewardsAttempted && !rewardsLoading && !rewardsError && rewards.length === 0}
          <p class="mt-2 text-[11.5px] leading-relaxed text-zinc-500">
            Кастомные награды не найдены. Создайте награду в панели Twitch и включите у неё запрос текста у зрителя.
          </p>
        {/if}
        {#if selectedMissing}
          <p class="mt-2 text-[11.5px] leading-relaxed text-amber-300/90">
            Сохранённая награда не найдена в списке — возможно, она удалена. Выберите другую награду.
          </p>
        {/if}
        {#if selectedReward && !selectedReward.is_user_input_required}
          <p class="mt-2 flex items-start gap-1.5 text-[11.5px] leading-relaxed text-amber-300/90">
            <CircleAlert size={14} class="mt-0.5 shrink-0" />
            <span>
              У этой награды не запрашивается текст у зрителя — озвучивать нечего. Включите в настройках награды Twitch
              поле ввода текста и обновите список.
            </span>
          </p>
        {/if}
        {#if selectedReward && selectedReward.is_user_input_required}
          <p class="mt-2 flex items-center gap-1.5 text-[11.5px] text-emerald-300/80">
            <Check size={13} /> Текст зрителя будет озвучен выбранным голосом.
          </p>
        {/if}

        <p class="mt-2.5 text-[11px] leading-relaxed text-zinc-500">
          Награда создаётся в панели Twitch; здесь выбирается существующая. В настройках награды включите
          «Запрашивать у зрителя текст». После сохранения настроек бот переподключится к EventSub.
        </p>
      </div>
    {/if}
  {/if}
</section>
