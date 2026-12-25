<script lang="ts">
  import { onMount } from 'svelte'
  import Dock from './Dock.svelte'
  import ObsDemo from './ObsDemo.svelte'

  let narrow = $state(typeof window !== 'undefined' && window.innerWidth < 900)

  onMount(() => {
    const update = () => {
      narrow = window.innerWidth < 900
    }
    update()
    window.addEventListener('resize', update)
    return () => window.removeEventListener('resize', update)
  })
</script>

{#if narrow}
  <Dock />
{:else}
  <ObsDemo />
{/if}
