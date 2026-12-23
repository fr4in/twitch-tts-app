<script lang="ts">
  import { matchNicks } from '../lib/nicks'

  let {
    value = $bindable(''),
    suggestions = [],
    disabled = false,
    id = '',
    placeholder = '',
  }: {
    value?: string
    suggestions?: string[]
    disabled?: boolean
    id?: string
    placeholder?: string
  } = $props()

  let open = $state(false)
  let activeIndex = $state(-1)
  let container: HTMLDivElement | undefined = $state()
  let inputEl: HTMLInputElement | undefined = $state()

  const matches = $derived(disabled ? [] : matchNicks(suggestions, value, 8))
  const showList = $derived(open && !disabled && matches.length > 0)
  const highlighted = $derived(
    activeIndex >= 0 && activeIndex < matches.length ? activeIndex : 0,
  )
  const listId = $derived(`${id || 'nick'}-suggestions`)

  function normalizeCurrent(): string {
    return value.trim().replace(/^[@#]+/, '').toLowerCase()
  }

  function openList(): void {
    if (disabled) return
    open = true
    if (activeIndex < 0) activeIndex = 0
  }

  function choose(index: number): void {
    const picked = matches[index]
    if (!picked) return
    value = picked
    open = false
    activeIndex = -1
    inputEl?.focus()
  }

  function handleInput(event: Event): void {
    value = (event.currentTarget as HTMLInputElement).value
    open = true
    activeIndex = 0
  }

  function handleKeydown(event: KeyboardEvent): void {
    if (disabled) return
    if (event.key === 'ArrowDown') {
      if (!matches.length) return
      event.preventDefault()
      if (!showList) {
        open = true
        activeIndex = 0
      } else {
        activeIndex = (highlighted + 1) % matches.length
      }
      return
    }
    if (event.key === 'ArrowUp') {
      if (!matches.length) return
      event.preventDefault()
      if (!showList) {
        open = true
        activeIndex = matches.length - 1
      } else {
        activeIndex = (highlighted - 1 + matches.length) % matches.length
      }
      return
    }
    if (event.key === 'Escape') {
      if (open) {
        event.preventDefault()
        event.stopPropagation()
        open = false
        activeIndex = -1
      }
      return
    }
    if (event.key === 'Tab' && !event.shiftKey) {
      if (!showList) return
      const picked = matches[highlighted]
      if (!picked || picked === normalizeCurrent()) return
      event.preventDefault()
      choose(highlighted)
      return
    }
    if (event.key === 'Enter') {
      if (!showList) return
      const picked = matches[highlighted]
      if (!picked || picked === normalizeCurrent()) return
      event.preventDefault()
      event.stopPropagation()
      choose(highlighted)
    }
  }

  function handleWindowPointerDown(event: PointerEvent): void {
    if (!open) return
    const target = event.target
    if (container && target instanceof Node && container.contains(target)) return
    open = false
    activeIndex = -1
  }
</script>

<svelte:window onpointerdown={handleWindowPointerDown} />

<div class="relative" bind:this={container}>
  <input
    {id}
    bind:this={inputEl}
    type="text"
    class="input"
    {placeholder}
    {disabled}
    autocomplete="off"
    spellcheck="false"
    role="combobox"
    aria-autocomplete="list"
    aria-expanded={showList}
    aria-controls={showList ? listId : undefined}
    aria-activedescendant={showList ? `${listId}-${highlighted}` : undefined}
    value={value}
    oninput={handleInput}
    onfocus={openList}
    onclick={openList}
    onkeydown={handleKeydown}
  />
  {#if showList}
    <ul
      id={listId}
      role="listbox"
      class="absolute left-0 right-0 top-full z-30 mt-1 max-h-56 overflow-y-auto rounded-xl border border-white/10 bg-[#17171f] p-1 shadow-2xl"
    >
      {#each matches as nick, index (nick)}
        <li id={`${listId}-${index}`} role="option" aria-selected={index === highlighted}>
          <button
            type="button"
            class="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-[13px] {index === highlighted ? 'bg-[#9146ff]/20 text-[#e5d8ff]' : 'text-zinc-300 hover:bg-white/[0.05]'}"
            onmousedown={(event) => event.preventDefault()}
            onclick={() => choose(index)}
            onmouseenter={() => (activeIndex = index)}
          >
            <span class="truncate">{nick}</span>
            {#if index === highlighted}
              <span class="shrink-0 text-[10px] text-zinc-500">Tab</span>
            {/if}
          </button>
        </li>
      {/each}
    </ul>
  {/if}
</div>
