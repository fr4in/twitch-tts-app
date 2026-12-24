<script lang="ts">
  let {
    checked = false,
    onchange,
    disabled = false,
    ariaLabel = '',
  }: {
    checked?: boolean
    onchange?: (value: boolean) => void
    disabled?: boolean
    ariaLabel?: string
  } = $props()
</script>

<button
  type="button"
  class={checked ? 'toggle on' : 'toggle'}
  disabled={disabled}
  aria-label={ariaLabel}
  aria-pressed={checked}
  onclick={() => onchange?.(!checked)}
></button>
