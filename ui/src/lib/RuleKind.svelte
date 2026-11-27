<script lang="ts">
  import { TIME_KIND_LABEL } from './format';

  // Icon vor jeder Regel: Zahnrad/Verzweigung = regelbasiert (Zustand/Ereignis), Uhr = zeitbasiert.
  // Bei zeitbasierten Regeln kommt je Auslöser-Art ein weiteres Icon dazu (gestapelt):
  // Intervall, Sonnenstand, Cron/Muster, Datum.
  let { kinds: given }: { kinds?: string[] } = $props();
  const kinds = $derived(given ?? []);
  const timed = $derived(kinds.length > 0);
  const icons = $derived(timed ? ['clock', ...kinds.filter((k) => k !== 'clock')] : ['rule']);
  const title = $derived(
    timed ? 'Zeitbasiert: ' + kinds.map((k) => TIME_KIND_LABEL[k] ?? k).join(', ') : 'Regelbasiert (Zustand/Ereignis)'
  );
</script>

<span class="rk" class:stack={icons.length > 1} {title} data-testid="rule-kind" data-kind={timed ? 'time' : 'rule'}>
  {#each icons as k (k)}
    <svg class="t-{k}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
      {#if k === 'clock'}
        <circle cx="12" cy="12" r="9" /><path d="M12 7v5l3 2" />
      {:else if k === 'sun'}
        <circle cx="12" cy="12" r="4" /><path d="M12 2v3M12 19v3M2 12h3M19 12h3M5 5l2 2M17 17l2 2M19 5l-2 2M7 17l-2 2" />
      {:else if k === 'interval'}
        <path d="M4 12a8 8 0 0 1 14-5l2 2M20 4v5h-5M20 12a8 8 0 0 1-14 5l-2-2M4 20v-5h5" />
      {:else if k === 'pattern'}
        <rect x="4" y="4" width="16" height="16" rx="2" /><path d="M4 9h16M4 14h16M9 4v16M14 4v16" />
      {:else if k === 'date'}
        <rect x="4" y="5" width="16" height="15" rx="2" /><path d="M4 10h16M8 3v4M16 3v4" />
      {:else}
        <circle cx="6" cy="5" r="2" /><circle cx="6" cy="19" r="2" /><circle cx="18" cy="9" r="2" /><path d="M6 7v10M6 13c0-4 12 0 12-4" />
      {/if}
    </svg>
  {/each}
</span>
