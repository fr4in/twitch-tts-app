<script lang="ts">
  import {
    Check,
    CircleAlert,
    Coins,
    ExternalLink,
    LoaderCircle,
    Plus,
    RefreshCw,
    Trash2,
  } from '@lucide/svelte'
  import Modal from './Modal.svelte'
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
  let createOpen = $state(false)
  let createBusy = $state(false)
  let createError = $state('')
  let createDraft = $state({
    title: '',
    cost: 500,
    prompt: '',
    background_color: '#9146ff',
    global_cooldown_seconds: 0,
  })
  let deleteOpen = $state(false)
  let deleteBusy = $state(false)
  let deleteError = $state('')

  const channelPoints = $derived(
    app.config?.channel_points ?? {
      enabled: false,
      reward_id: '',
      reward_title: '',
      skip_repeated_token: true,
      skip_consecutive_repeats: true,
    },
  )
  const auth = $derived(app.auth)
  const flowWaiting = $derived(auth?.flow?.state === 'waiting')
  const tokenScopes = $derived(auth?.tokens.scopes ?? [])
  const channelLogin = $derived(
    (app.config?.channel || '').trim().replace(/^#/, '').toLowerCase(),
  )
  const tokenLogin = $derived((auth?.tokens.login || '').trim().toLowerCase())
  const accountMismatch = $derived(
    Boolean(auth?.tokens.authorized && channelLogin && tokenLogin && channelLogin !== tokenLogin),
  )
  const hasReadAccess = $derived(
    Boolean(auth?.tokens.authorized) &&
      (tokenScopes.includes('channel:read:redemptions') ||
        tokenScopes.includes('channel:manage:redemptions')),
  )
  const hasManageAccess = $derived(
    Boolean(auth?.tokens.authorized) && tokenScopes.includes('channel:manage:redemptions'),
  )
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
    if (!accountMismatch && hasReadAccess && !rewardsAttempted) {
      void loadRewards()
    }
  })

  function errorText(error: unknown): string {
    return error instanceof Error ? error.message : String(error)
  }

  async function loadRewards(manual = false): Promise<void> {
    if (rewardsLoading) return
    rewardsAttempted = true
    rewardsLoading = true
    rewardsError = ''
    try {
      rewards = await app.refreshChannelPointRewards()
      if (manual) app.toast('Список наград обновлён', 'success')
    } catch (error) {
      rewardsError = errorText(error)
      if (manual) app.toast(rewardsError, 'error')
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

  function onToggleRepeatedToken(value: boolean): void {
    void savePatch({ skip_repeated_token: value })
  }

  function onToggleConsecutiveRepeats(value: boolean): void {
    void savePatch({ skip_consecutive_repeats: value })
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

  function openCreate(): void {
    createDraft = {
      title: '',
      cost: 500,
      prompt: '',
      background_color: '#9146ff',
      global_cooldown_seconds: 0,
    }
    createError = ''
    createOpen = true
  }

  async function submitCreate(): Promise<void> {
    if (createBusy) return
    const title = createDraft.title.trim()
    if (!title || title.length > 45) {
      createError = 'Название награды должно быть от 1 до 45 символов.'
      return
    }
    const cost = Number(createDraft.cost)
    if (!Number.isInteger(cost) || cost < 1 || cost > 1_000_000_000) {
      createError = 'Цена награды — целое число от 1 до 1 000 000 000 баллов.'
      return
    }
    const prompt = createDraft.prompt.trim()
    if (prompt.length > 200) {
      createError = 'Подсказка зрителю — не длиннее 200 символов.'
      return
    }
    const cooldown = Number(createDraft.global_cooldown_seconds)
    if (!Number.isInteger(cooldown) || cooldown < 0 || cooldown > 86400) {
      createError = 'Кулдаун — целое число от 0 до 86 400 секунд (0 — выключен).'
      return
    }
    if (!/^#[0-9a-fA-F]{6}$/.test(createDraft.background_color)) {
      createError = 'Цвет фона должен быть в формате #RRGGBB.'
      return
    }
    createBusy = true
    createError = ''
    try {
      const result = await app.createChannelPointReward({
        title,
        cost,
        prompt,
        background_color: createDraft.background_color,
        global_cooldown_seconds: cooldown,
      })
      rewards = result.rewards
      rewardsAttempted = true
      createOpen = false
      app.toast(`Награда «${result.reward.title}» создана`, 'success')
    } catch (error) {
      createError = errorText(error)
    } finally {
      createBusy = false
    }
  }

  function openDelete(): void {
    if (!selectedReward?.is_manageable || !hasManageAccess) return
    deleteError = ''
    deleteOpen = true
  }

  async function confirmDelete(): Promise<void> {
    if (!selectedReward || deleteBusy) return
    const target = selectedReward
    deleteBusy = true
    deleteError = ''
    try {
      const result = await app.deleteChannelPointReward(target.id)
      rewards = result.rewards
      deleteOpen = false
      app.toast(
        result.selected_reset
          ? 'Награда удалена, озвучка за баллы выключена'
          : `Награда «${target.title}» удалена`,
        'success',
      )
    } catch (error) {
      deleteError = errorText(error)
    } finally {
      deleteBusy = false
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
      <p class="text-[13px] font-medium text-zinc-200">Включить озвучку за баллы</p>
      <p class="mt-0.5 text-[11.5px] text-zinc-500">
        Работает, пока бот запущен. Команда и роли из чата не нужны.
      </p>
    </div>
    <div class="flex shrink-0 items-center gap-2">
      {#if saving}
        <LoaderCircle size={14} class="animate-spin text-zinc-400" />
      {/if}
      <Toggle checked={channelPoints.enabled} disabled={saving || !app.config} onchange={onToggle} />
    </div>
  </div>

  {#if accountMismatch}
    <div class="mt-3 rounded-xl border border-amber-400/25 bg-amber-400/[0.05] px-3.5 py-3">
      <div class="flex items-start gap-2.5">
        <CircleAlert size={15} class="mt-0.5 shrink-0 text-amber-300/80" />
        <div class="min-w-0">
          <p class="text-[12.5px] font-medium text-amber-100/90">
            Награды Channel Points доступны только под аккаунтом канала
          </p>
          <p class="mt-0.5 text-[11.5px] leading-relaxed text-zinc-400">
            Вход выполнен как «{auth?.tokens.login}», а канал — «{app.config?.channel}». Войдите под
            аккаунтом стримера или выберите свой канал в настройках. Вход в чат при этом продолжает работать.
          </p>
        </div>
      </div>
    </div>
  {:else if !hasReadAccess}
    <div class="mt-3 rounded-xl border border-amber-400/25 bg-amber-400/[0.05] px-3.5 py-3">
      <div class="flex flex-wrap items-center justify-between gap-3">
        <div class="flex min-w-0 flex-1 items-start gap-2.5">
          <CircleAlert size={15} class="mt-0.5 shrink-0 text-amber-300/80" />
          <div class="min-w-0">
            <p class="text-[12.5px] font-medium text-amber-100/90">Нужен доступ к чтению наград</p>
            <p class="mt-0.5 text-[11.5px] leading-relaxed text-zinc-400">
              Запросим чтение и управление наградами — текущий вход в чат и настройки не сбрасываются.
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
          {flowWaiting
            ? 'Ожидаем подтверждение…'
            : auth?.tokens.authorized
              ? 'Разрешить доступ к наградам'
              : 'Войти с Twitch'}
        </button>
      </div>
      {#if flowWaiting && auth?.flow?.user_code}
        <p class="mt-2.5 text-[11.5px] text-zinc-400">
          Код подтверждения: <code class="mono text-zinc-100">{auth.flow.user_code}</code> — он также показан в блоке «Вход в Twitch» выше.
        </p>
      {/if}
    </div>
  {:else}
    {#if !hasManageAccess}
      <div class="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-400/20 bg-amber-400/[0.04] px-3.5 py-2.5">
        <div class="min-w-0 flex-1">
          <p class="text-[12.5px] font-medium text-amber-100/90">Нужен доступ к управлению наградами</p>
          <p class="mt-0.5 text-[11.5px] leading-relaxed text-zinc-400">
            Чтение уже работает; создание, удаление и авто-возврат баллов появятся после подтверждения.
          </p>
        </div>
        <button
          type="button"
          class="btn btn-outline btn-sm"
          disabled={authStarting || flowWaiting}
          onclick={() => void authorizePoints()}
        >
          {#if authStarting || flowWaiting}
            <LoaderCircle size={14} class="animate-spin" />
          {:else}
            <ExternalLink size={14} />
          {/if}
          {flowWaiting ? 'Ожидаем подтверждение…' : 'Разрешить управление наградами'}
        </button>
      </div>
    {/if}

    <div class="mt-3 rounded-xl border border-white/[0.06] bg-white/[0.02] p-3.5">
      <div class="mb-2 flex flex-wrap items-center justify-between gap-2">
        <label class="label block" for="set-channel-point-reward">Награда Twitch</label>
        <div class="flex flex-wrap items-center gap-2">
          {#if hasManageAccess}
            <button
              type="button"
              class="btn btn-outline btn-sm"
              disabled={rewardsLoading || saving}
              onclick={openCreate}
            >
              <Plus size={13} /> Создать награду
            </button>
          {/if}
          <button
            type="button"
            class="inline-flex items-center gap-1.5 text-[11.5px] font-medium text-[#c4a7ff] transition-colors hover:text-white disabled:opacity-50"
            disabled={rewardsLoading || saving}
            onclick={() => void loadRewards(true)}
          >
            <RefreshCw size={13} class={rewardsLoading ? 'animate-spin' : ''} />
            Обновить список
          </button>
        </div>
      </div>

      <select
        id="set-channel-point-reward"
        class="select w-full"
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
          Кастомные награды не найдены. Создайте награду в панели Twitch или кнопкой «Создать награду».
        </p>
      {/if}
      {#if selectedMissing}
        <p class="mt-2 text-[11.5px] leading-relaxed text-amber-300/90">
          Сохранённая награда не найдена в списке — возможно, она удалена. Выберите другую награду.
        </p>
      {/if}

      {#if selectedReward}
        <div class="mt-2 flex flex-wrap items-center justify-between gap-2">
          <p class="text-[11px] leading-relaxed text-zinc-500">
            {#if selectedReward.is_manageable}
              {hasManageAccess
                ? 'Создана в приложении · авто-возврат баллов и удаление доступны'
                : 'Создана в приложении · для удаления и авто-возврата разрешите управление'}
            {:else}
              Создана вручную в Twitch · удаление и авто-возврат недоступны
            {/if}
          </p>
          {#if selectedReward.is_manageable && hasManageAccess}
            <button
              type="button"
              class="inline-flex items-center gap-1 text-[11.5px] font-medium text-rose-300 transition-colors hover:text-rose-200 disabled:opacity-50"
              disabled={saving || deleteBusy}
              onclick={openDelete}
            >
              <Trash2 size={13} /> Удалить
            </button>
          {/if}
        </div>
      {/if}

      {#if selectedReward && !selectedReward.is_user_input_required}
        <p class="mt-2 flex items-start gap-1.5 text-[11.5px] leading-relaxed text-amber-300/90">
          <CircleAlert size={14} class="mt-0.5 shrink-0" />
          <span>
            У этой награды выключено «Запрашивать у зрителя текст» — озвучивать нечего. Включите эту настройку
            в панели Twitch и нажмите «Обновить список».
          </span>
        </p>
      {/if}
      {#if selectedReward && selectedReward.is_user_input_required}
        <p class="mt-2 flex items-center gap-1.5 text-[11.5px] text-emerald-300/80">
          <Check size={13} /> Текст зрителя будет озвучен выбранным голосом.
        </p>
      {/if}

      <p class="mt-2.5 text-[11px] leading-relaxed text-zinc-500">
        Выбор награды сохраняется сразу; бот переподключается к EventSub. Для награды, созданной вручную,
        включите в панели Twitch «Запрашивать у зрителя текст».
      </p>
    </div>
  {/if}

  <div class="mt-4 border-t border-white/[0.06] pt-3.5">
    <div class="flex flex-col gap-2.5">
      <div class="flex items-center justify-between gap-3">
        <div class="flex flex-wrap items-center gap-2">
          <span class="text-[12.5px] text-zinc-300">Пропускать повторы слов, смайлов и фраз</span>
          <span class="chip chip-gray">награды</span>
        </div>
        <Toggle
          checked={channelPoints.skip_repeated_token}
          disabled={saving || !app.config}
          onchange={onToggleRepeatedToken}
        />
      </div>
      <div class="h-px bg-white/[0.05]"></div>
      <div class="flex items-center justify-between gap-3">
        <div class="flex flex-wrap items-center gap-2">
          <span class="text-[12.5px] text-zinc-300">Пропускать одинаковые сообщения подряд</span>
          <span class="chip chip-gray">награды</span>
        </div>
        <Toggle
          checked={channelPoints.skip_consecutive_repeats}
          disabled={saving || !app.config}
          onchange={onToggleConsecutiveRepeats}
        />
      </div>
    </div>
    <p class="mt-2.5 text-[11px] leading-relaxed text-zinc-500">
      Лимиты и окно берутся из фильтров чата. Выключенный тумблер разрешает такие повторы в наградах.
    </p>
    <p class="mt-1.5 text-[11px] leading-relaxed text-zinc-500">
      Если награда создана в приложении, при пропуске по фильтру или повтору заявка отменяется — баллы возвращаются зрителю. Для наград, созданных вручную в Twitch, авто-возврата нет.
    </p>
  </div>
</section>

{#if createOpen}
  <Modal
    title="Создать награду"
    onclose={() => {
      if (!createBusy) createOpen = false
    }}
  >
    <form
      class="flex flex-col gap-3"
      onsubmit={(event) => {
        event.preventDefault()
        void submitCreate()
      }}
    >
      <div>
        <label class="label mb-1.5 block" for="cp-title">Название</label>
        <input
          id="cp-title"
          class="input"
          maxlength="45"
          bind:value={createDraft.title}
          placeholder="Например: Озвучка сообщения"
          autocomplete="off"
          disabled={createBusy}
        />
      </div>
      <div class="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <div>
          <label class="label mb-1.5 block" for="cp-cost">Цена, баллы</label>
          <input
            id="cp-cost"
            class="input mono"
            type="number"
            min="1"
            max="1000000000"
            step="1"
            bind:value={createDraft.cost}
            disabled={createBusy}
          />
        </div>
        <div>
          <label class="label mb-1.5 block" for="cp-cooldown">Кулдаун, сек (0 — выкл.)</label>
          <input
            id="cp-cooldown"
            class="input mono"
            type="number"
            min="0"
            max="86400"
            step="1"
            bind:value={createDraft.global_cooldown_seconds}
            disabled={createBusy}
          />
        </div>
      </div>
      <div>
        <label class="label mb-1.5 block" for="cp-prompt">Подсказка зрителю (необязательно)</label>
        <textarea
          id="cp-prompt"
          class="input min-h-[68px] resize-y"
          maxlength="200"
          rows="2"
          bind:value={createDraft.prompt}
          placeholder="Например: Введите текст для озвучки"
          disabled={createBusy}
        ></textarea>
      </div>
      <div class="flex items-center gap-3">
        <div>
          <label class="label mb-1.5 block" for="cp-color">Цвет</label>
          <input
            id="cp-color"
            class="h-9 w-16 cursor-pointer rounded-lg border border-white/10 bg-transparent p-1"
            type="color"
            bind:value={createDraft.background_color}
            disabled={createBusy}
          />
        </div>
        <span class="mono mt-5 text-[12px] text-zinc-400">{createDraft.background_color}</span>
      </div>
      <p class="text-[11px] leading-relaxed text-zinc-500">
        Награда создаётся с включённым «Запрашивать у зрителя текст»; заявки не пропускают очередь.
      </p>
      {#if createError}
        <p class="text-[11.5px] leading-relaxed text-rose-300/90">{createError}</p>
      {/if}
      <div class="flex justify-end gap-2 pt-1">
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          disabled={createBusy}
          onclick={() => (createOpen = false)}
        >
          Отмена
        </button>
        <button type="submit" class="btn btn-primary btn-sm" disabled={createBusy}>
          {#if createBusy}
            <LoaderCircle size={14} class="animate-spin" />
          {/if}
          Создать
        </button>
      </div>
    </form>
  </Modal>
{/if}

{#if deleteOpen}
  <Modal
    title="Удалить награду?"
    onclose={() => {
      if (!deleteBusy) deleteOpen = false
    }}
  >
    <div class="flex flex-col gap-3">
      <p class="text-[13px] leading-relaxed text-zinc-300">
        Удалить награду «{selectedReward?.title || channelPoints.reward_title}»?
      </p>
      <p class="text-[11.5px] leading-relaxed text-amber-300/90">
        Необработанные заявки на эту награду будут отменены Twitch. Вернуть награду после удаления нельзя.
      </p>
      {#if deleteError}
        <p class="text-[11.5px] leading-relaxed text-rose-300/90">{deleteError}</p>
      {/if}
      <div class="flex justify-end gap-2 pt-1">
        <button
          type="button"
          class="btn btn-ghost btn-sm"
          disabled={deleteBusy}
          onclick={() => (deleteOpen = false)}
        >
          Отмена
        </button>
        <button
          type="button"
          class="btn btn-danger btn-sm"
          disabled={deleteBusy}
          onclick={() => void confirmDelete()}
        >
          {#if deleteBusy}
            <LoaderCircle size={14} class="animate-spin" />
          {/if}
          Удалить
        </button>
      </div>
    </div>
  </Modal>
{/if}
