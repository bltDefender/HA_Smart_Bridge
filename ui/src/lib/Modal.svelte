<script lang="ts">
  import type { Snippet } from 'svelte';

  let { title, onclose, children, footer }: { title: string; onclose: () => void; children: Snippet; footer?: Snippet } = $props();
</script>

<svelte:window onkeydown={(e) => e.key === 'Escape' && onclose()} />
<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="lc-modal-bg" onclick={(e) => e.target === e.currentTarget && onclose()}>
  <div class="lc-modal" role="dialog" aria-modal="true" aria-label={title}>
    <header>{title}</header>
    <div class="body">{@render children()}</div>
    {#if footer}<footer>{@render footer()}</footer>{/if}
  </div>
</div>
