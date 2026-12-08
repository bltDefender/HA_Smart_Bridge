<script lang="ts">
  import Devices from './lib/Devices.svelte';
  import AdminView from './lib/AdminView.svelte';
  import ProxyView from './lib/ProxyView.svelte';
  import StreamsView from './lib/StreamsView.svelte';
  import FilterView from './lib/FilterView.svelte';
  import OverviewView from './lib/OverviewView.svelte';
  import RuleDetail from './lib/RuleDetail.svelte';
  import RuleList from './lib/RuleList.svelte';
  import { live } from './lib/live.svelte';

  // Hash-Routing: keine serverseitigen Fallback-Routen nötig, nur GET auf statische Dateien.
  let hash = $state(location.hash.slice(1) || '/');
  $effect(() => {
    const on = () => (hash = location.hash.slice(1) || '/');
    window.addEventListener('hashchange', on);
    live.start();
    return () => window.removeEventListener('hashchange', on);
  });
  const parts = $derived(hash.split('/').filter(Boolean).map(decodeURIComponent));
  const view = $derived(parts[0] ?? 'rules-list');
</script>

<div class="lcars">
  <div class="l-elbow">smart-bridge</div>
  <div class="l-top">
    <div class="l-title">Bridge-Kontrolle</div>
    <div class="l-cap" class:on={live.connected} title="Live-Updates (SSE)">{live.connected ? 'live' : 'offline'}</div>
    <div class="l-cap" class:alert={live.alerts.length > 0} data-testid="alert-count">{live.alerts.length} Alert(s)</div>
  </div>
  <nav class="l-side">
    <a href="#/" class:on={view === 'rules-list'}>Regeln</a>
    <a href="#/devices" class:on={view === 'devices'}>Geräte</a>
    <a href="#/overview" class:on={view === 'overview'}>Übersicht</a>
    <a href="#/streams" class:on={view === 'streams'}>Streams</a>
    <a href="#/filter" class:on={view === 'filter'}>Filter</a>
    <a href="#/proxy" class:on={view === 'proxy'}>Proxy</a>
    <a href="#/admin" class:on={view === 'admin'}>Administration</a>
    <div class="l-fill"></div>
  </nav>
<main>
  {#if view === 'rules'}
    {#key parts[1]}<RuleDetail id={parts[1] ?? ''} />{/key}
  {:else if view === 'devices'}
    <Devices id={parts[1] ? parts.slice(1).join('/') : ''} />
  {:else if view === 'overview'}
    <OverviewView />
  {:else if view === 'streams'}
    <StreamsView />
  {:else if view === 'filter'}
    <FilterView />
  {:else if view === 'proxy'}
    <ProxyView />
  {:else if view === 'admin'}
    <AdminView />
  {:else}
    <RuleList />
  {/if}
</main>
</div>
