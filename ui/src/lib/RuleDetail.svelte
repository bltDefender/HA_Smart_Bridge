<script lang="ts">
  import { get, post } from './api';
  import Flow from './Flow.svelte';
  import { COND_LABEL, STATUS_LABEL, condLeaves, diffClass, highlightYaml, when } from './format';
  import Modal from './Modal.svelte';
  import RuleKind from './RuleKind.svelte';
  import { live } from './live.svelte';
  import type { ConditionCheck, Graph, RuleDecisionResult, RuleDetail, RuleTriggerResult, RunRow } from './types';

  let { id }: { id: string } = $props();
  let detail = $state<RuleDetail | null>(null);
  let graph = $state<Graph | null>(null);
  let runs = $state<RunRow[]>([]);
  let runId = $state('');
  let diff = $state('');
  let diffFrom = $state(0);
  let diffTo = $state(0);
  let error = $state('');
  let deciding = $state(false);
  let triggering = $state(false);
  let dialog = $state<'' | 'test' | 'delete' | 'check'>('');
  let busy = $state(false);
  let check = $state<ConditionCheck | null>(null);
  let triggerPhase = $state<'actions' | 'on_activate' | 'on_clear'>('actions');
  let triggerInstance = $state('');
  let triggerResult = $state<RuleTriggerResult | null>(null);

  async function loadGraph() {
    graph = await get<Graph>(`/rules/${encodeURIComponent(id)}/graph`, { run_id: runId });
  }

  async function load() {
    try {
      detail = await get<RuleDetail>(`/rules/${encodeURIComponent(id)}`);
      runs = (await get<{ runs: RunRow[] }>(`/rules/${encodeURIComponent(id)}/runs`, { limit: 20 })).runs;
      const vs = detail.versions.map((v) => v.version);
      diffTo = Math.max(0, ...vs);
      diffFrom = vs.length > 1 ? Math.min(...vs) : 0;
      triggerInstance = detail.instance_ids[0] ?? id;
      await loadGraph();
    } catch (e) {
      error = String(e);
    }
  }

  async function showDiff() {
    const res = await get<{ diff: string }>(`/rules/${encodeURIComponent(id)}/diff`, { from: diffFrom, to: diffTo });
    diff = res.diff || '(keine Änderung)';
  }

  async function decide(decision: 'approved' | 'rejected') {
    deciding = true;
    try {
      await post<RuleDecisionResult>(`/rules/${encodeURIComponent(id)}/decision`, { decision });
      await load();
    } catch (e) {
      error = String(e);
    } finally {
      deciding = false;
    }
  }

  async function runTrigger() {
    triggering = true;
    try {
      triggerResult = await post<RuleTriggerResult>(`/rules/${encodeURIComponent(id)}/trigger`, {
        phase: triggerPhase,
        instance_id: triggerInstance
      });
      error = '';
    } catch (e) {
      error = String(e);
    } finally {
      triggering = false;
    }
  }

  async function toggleEnabled() {
    if (!detail) return;
    busy = true;
    try {
      await post(`/rules/${encodeURIComponent(id)}/enabled`, { enabled: detail.status === 'disabled' });
      error = '';
      await load();
    } catch (e) {
      error = String(e);
    } finally {
      busy = false;
    }
  }

  async function deleteRule() {
    busy = true;
    try {
      await post(`/rules/${encodeURIComponent(id)}/delete`);
      location.hash = '#/';
    } catch (e) {
      error = String(e);
      dialog = '';
    } finally {
      busy = false;
    }
  }

  async function openCheck() {
    dialog = 'check';
    check = null;
    try {
      check = await get<ConditionCheck>(`/rules/${encodeURIComponent(id)}/conditions`);
    } catch (e) {
      error = String(e);
      dialog = '';
    }
  }

  const leaves = $derived((check?.instances ?? []).map((i) => ({ id: i.instance_id, items: condLeaves(i.trace) })));
  const mark = (r: boolean | null) => (r === true ? '✔' : r === false ? '✘' : '?');

  $effect(() => {
    id;
    runId = '';
    triggerResult = null;
    dialog = '';
    load();
  });
  $effect(() => {
    runId;
    if (detail) loadGraph().catch((e) => (error = String(e)));
  });
  $effect(() => {
    // neuer Lauf dieser Regel: Liste nachladen
    if (live.runTick && live.lastRun?.rule === id) {
      get<{ runs: RunRow[] }>(`/rules/${encodeURIComponent(id)}/runs`, { limit: 20 }).then((r) => (runs = r.runs));
    }
  });
</script>

<p><a href="#/">← Regeln</a></p>
{#if error}<p class="err">{error}</p>{/if}
{#if detail}
  <h2><RuleKind kinds={detail.time_kinds} />{detail.title ?? detail.id}</h2>
  <p class="meta">
    <span class="badge st-{detail.status}">{STATUS_LABEL[detail.status] ?? detail.status}</span>
    {#if detail.alert_active}<span class="badge sev-{detail.severity}">Alert aktiv</span>{/if}
    <span class="sub">{detail.id} · v{detail.version} · {detail.created_by} · zuletzt {when(detail.last_fired)}</span>
  </p>
  {#if detail.intent}<blockquote data-testid="intent">{detail.intent}</blockquote>{/if}

  {#if detail.status === 'shadow'}
    <div class="callout pending-banner" data-testid="decision-panel">
      <strong>Wartet auf Freigabe.</strong>
      <button disabled={deciding} onclick={() => decide('approved')}>Freigeben</button>
      <button disabled={deciding} onclick={() => decide('rejected')}>Ablehnen</button>
    </div>
  {/if}

  <div class="lc-actions" data-testid="action-bar">
    <button class="b-off" class:b-on={detail.status === 'disabled'} disabled={busy} onclick={toggleEnabled} data-testid="btn-toggle">
      {detail.status === 'disabled' ? 'Aktivieren' : 'Deaktivieren'}
    </button>
    <button class="b-test" disabled={busy || !detail.has_actions} onclick={() => (dialog = 'test')} data-testid="btn-test">Testen</button>
    <button class="b-check" disabled={busy} onclick={openCheck} data-testid="btn-check">Bedingungen prüfen</button>
    <button class="b-del" disabled={busy} onclick={() => (dialog = 'delete')} data-testid="btn-delete">Löschen</button>
  </div>
  {#if triggerResult}
    <p class="hint" data-testid="trigger-result">
      Lauf {triggerResult.run_id} ({triggerResult.phase}): {triggerResult.result}
      {#if triggerResult.shadow}<span class="badge st-shadow">Schattenlauf</span>{/if}
    </p>
  {/if}

  {#if dialog === 'test'}
    <Modal title="Aktionen testen" onclose={() => (dialog = '')}>
      <p>Feuert die Aktionen sofort über den Executor, ohne auf Trigger/Bedingung zu warten. Noch nicht freigegebene Regeln feuern dabei nur als Schattenlauf (keine echte Aktion).</p>
      <div class="filters" data-testid="trigger-panel">
        <select bind:value={triggerPhase}>
          <option value="actions">actions</option>
          <option value="on_activate">on_activate</option>
          <option value="on_clear">on_clear</option>
        </select>
        {#if detail.instance_ids.length > 1}
          <select bind:value={triggerInstance}>
            {#each detail.instance_ids as inst}<option value={inst}>{inst}</option>{/each}
          </select>
        {/if}
      </div>
      {#snippet footer()}
        <button disabled={triggering} onclick={() => (dialog = '')}>Abbrechen</button>
        <button disabled={triggering} onclick={async () => { await runTrigger(); dialog = ''; }}>Jetzt auslösen</button>
      {/snippet}
    </Modal>
  {:else if dialog === 'delete'}
    <Modal title="Regel löschen?" onclose={() => (dialog = '')}>
      <p>„{detail.title ?? detail.id}“ wird gelöscht. Die Versionshistorie bleibt erhalten, die Regel kann per Rollback wiederhergestellt werden.</p>
      {#snippet footer()}
        <button disabled={busy} onclick={() => (dialog = '')}>Abbrechen</button>
        <button class="b-del" disabled={busy} onclick={deleteRule} data-testid="confirm-delete">Endgültig löschen</button>
      {/snippet}
    </Modal>
  {:else if dialog === 'check'}
    <Modal title="Bedingungen prüfen" onclose={() => (dialog = '')}>
      {#if !check}
        <p class="hint">Prüfe …</p>
      {:else if !check.has_conditions}
        <p class="verdict ok">Keine Bedingung definiert – die Regel feuert bei jedem Trigger.</p>
      {:else if !leaves.length}
        <p class="verdict unk">Regel ist nicht geladen (deaktiviert oder fehlerhaft) – keine Auswertung möglich.</p>
      {:else}
        {#each leaves as inst (inst.id)}
          {@const met = inst.items.filter((l) => l.result === true).length}
          {@const miss = inst.items.filter((l) => l.result === false).length}
          {#if leaves.length > 1}<h3>{inst.id}</h3>{/if}
          <p class="verdict" class:ok={miss === 0 && met === inst.items.length} class:no={miss > 0} class:unk={miss === 0 && met < inst.items.length} data-testid="check-verdict">
            {met} von {inst.items.length} Bedingungen getroffen
          </p>
          <ul class="cond" data-testid="check-list">
            {#each inst.items as l}
              <li class:t={l.result === true} class:f={l.result === false} class:u={l.result === null}>
                <span class="mark">{mark(l.result)}</span>
                <span>
                  {COND_LABEL[l.kind] ?? l.kind}{#if l.detail}: {l.detail}{/if}
                  {#if l.path.length}<div class="path">unter {l.path.join(' › ')}</div>{/if}
                </span>
              </li>
            {/each}
          </ul>
        {/each}
        <p class="hint">Stand {when(check.at)} · ✔ getroffen · ✘ nicht getroffen · ? unbekannt</p>
      {/if}
      {#snippet footer()}<button onclick={() => (dialog = '')}>Schließen</button>{/snippet}
    </Modal>
  {/if}

  <h3>Flow {#if runId}<span class="hint">(Lauf {runId})</span>{/if}</h3>
  {#if graph}<Flow {graph} />{/if}

  <h3>Läufe</h3>
  <table data-testid="run-table">
    <thead><tr><th>Zeit</th><th>Phase</th><th>Trigger</th><th>Ergebnis</th><th>Dauer</th><th>Executor</th><th></th></tr></thead>
    <tbody>
      {#each runs as r (r.run_id)}
        <tr class:sel={r.run_id === runId}>
          <td>{when(r.started_at)}</td><td>{r.phase}</td><td>{r.trigger.type}{r.trigger.entity_id ? ` · ${r.trigger.entity_id}` : ''}</td>
          <td>{r.result}</td><td>{r.duration_ms} ms</td><td>{r.executor ?? '–'}</td>
          <td>
            <button onclick={() => (runId = r.run_id === runId ? '' : r.run_id)}>
              {r.run_id === runId ? 'Trace aus' : 'Trace'}
            </button>
          </td>
        </tr>
      {:else}
        <tr><td colspan="7" class="hint">Noch keine Läufe.</td></tr>
      {/each}
    </tbody>
  </table>

  <h3>YAML</h3>
  <pre class="yaml" data-testid="yaml">{@html highlightYaml(detail.yaml)}</pre>

  <h3>Versionen</h3>
  {#if detail.versions.length}
    <div class="filters">
      <select bind:value={diffFrom}>{#each detail.versions as v}<option value={v.version}>v{v.version}</option>{/each}</select>
      →
      <select bind:value={diffTo}>{#each detail.versions as v}<option value={v.version}>v{v.version}</option>{/each}</select>
      <button onclick={showDiff}>Diff anzeigen</button>
    </div>
    {#if diff}
      <pre class="diff">{#each diff.split('\n') as line}<span class={diffClass(line)}>{line}
</span>{/each}</pre>
    {/if}
  {:else}<p class="hint">Keine Versionshistorie.</p>{/if}
{/if}
