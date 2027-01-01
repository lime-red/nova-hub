<script setup lang="ts">
// One row per BBS per league: when its client last polled the league, what is
// waiting for it, and what the hub's copy of the game says about it. Shared by
// the client page (a row per league) and the league page (a row per member).
import { ref } from 'vue'
import { apiError, gameResetApi, leaguesApi, type IgnoredPacket, type LeagueStatusRow } from '@/services/api'
import { useAuthStore } from '@/stores/auth'

defineProps<{
  rows: LeagueStatusRow[]
  trackingSince: string | null
  by: 'league' | 'client'
  loading?: boolean
}>()
// A dismissal changed what the rows say: the page reloads them.
const emit = defineEmits<{ changed: [] }>()

const auth = useAuthStore()
const dismissing = ref<Set<string>>(new Set())
const dismissError = ref('')
const DISMISS_BATCH = 500   // the API's limit per request

// Admin: stop showing these ignored or refused packets (#417). The rows keep
// them; only Member Status lets them go.
async function dismiss(r: LeagueStatusRow, packets: IgnoredPacket[]) {
  const ids = packets.map((p) => p.id).filter((i): i is number => typeof i === 'number')
  if (!ids.length) return
  const k = key(r)
  dismissing.value = new Set(dismissing.value).add(k)
  dismissError.value = ''
  let changed = false
  try {
    // In batches the API takes; reload after any that landed (#420 F6).
    for (let i = 0; i < ids.length; i += DISMISS_BATCH) {
      await gameResetApi.dismissIgnored(r.league_id, ids.slice(i, i + DISMISS_BATCH))
      changed = true
    }
  } catch (e) {
    dismissError.value = apiError(e, 'Could not dismiss that')
  } finally {
    if (changed) emit('changed')
    const next = new Set(dismissing.value)
    next.delete(k)
    dismissing.value = next
  }
}

const expanded = ref<Set<string>>(new Set())
const key = (r: LeagueStatusRow) => `${r.league_id}:${r.client_id}`

function toggle(r: LeagueStatusRow) {
  const k = key(r)
  const next = new Set(expanded.value)
  if (next.has(k)) next.delete(k)
  else next.add(k)
  expanded.value = next
}

function at(iso: string | null): string {
  return iso ? new Date(iso).toLocaleString() : ''
}

function ago(iso: string | null): string {
  if (!iso) return ''
  const secs = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
  if (secs < 90) return 'just now'
  if (secs < 3600) return `${Math.round(secs / 60)} min ago`
  if (secs < 2 * 86400) return `${Math.round(secs / 3600)} h ago`
  return `${Math.round(secs / 86400)} days ago`
}

function index(r: LeagueStatusRow): string {
  return r.bbs_index == null ? '-' : r.bbs_index.toString(16).toUpperCase().padStart(2, '0')
}

const STATE_BADGE: Record<string, string> = {
  ok: 'badge-success',
  out_of_date: 'badge-info',
  rules_pending: 'badge-info',
  other_rules: 'badge-warning',
  game_silent: 'badge-warning',
  routes_around_hub: 'badge-warning',
  backlog: 'badge-warning',
  not_member: 'badge-info',
}

function badge(r: LeagueStatusRow): string {
  return STATE_BADGE[r.state] ?? 'badge-danger'
}

function gameText(r: LeagueStatusRow): string {
  const g = r.game
  if (!g || (g.source === 'bbsinfo' && !g.as_of)) return 'No listing yet'
  if (!g.heard) return g.source === 'bbsinfo' ? 'No recons received' : 'No TimeCheck answered'
  return `Last ${g.source === 'bbsinfo' ? 'recon' : 'TimeCheck'} ${ago(g.last_heard)}`
}

function gameTitle(r: LeagueStatusRow): string {
  const g = r.game
  if (!g) return 'The hub has no BBSINFO for this league yet'
  const lines = []
  if (g.line) lines.push(g.line.trim())
  if (g.last_heard) lines.push(`Last heard ${at(g.last_heard)}`)
  if (g.as_of) lines.push(`As of ${at(g.as_of)}`)
  if (g.routing_missing) lines.push('ROUTEINFO: information missing')
  if (g.bypasses?.length) lines.push(`ROUTEINFO: routes around the hub ${g.bypasses.join(', ')}`)
  if (g.direct_packets) lines.push(`${g.direct_packets} packet(s) sent straight to another member this week`
    + (g.direct_newest ? `, newest ${g.direct_newest}` : ''))
  if (g.last_accepted) lines.push(`Hub last accepted a packet from it ${at(g.last_accepted)}`)
  if (g.ruleset) lines.push(`Plays rules ${g.ruleset}` + (g.league_ruleset ? `, league ${g.league_ruleset}` : ''))
  if (g.min_version) lines.push(`League requires v${g.min_version}`)
  if (g.round_trip_days != null) lines.push(`Round trip ${roundTrip(g.round_trip_days)}`
    + (g.round_trip_seen ? `, last probe home ${at(g.round_trip_seen)}` : ''))
  if (g.notice) lines.push(`Told ${at(g.notice_at ?? null)}: ${g.notice}`)
  return lines.join('\n')
}

// The game's own average, in days; a LAN link comes back in under a minute.
function roundTrip(days: number): string {
  const mins = days * 1440
  if (mins < 90) return `${Math.max(1, Math.round(mins))} min`
  if (days < 2) return `${(days * 24).toFixed(1)} h`
  return `${days.toFixed(1)} days`
}

</script>

<template>
  <div v-if="dismissError" class="alert alert-danger dismiss-error" role="alert">{{ dismissError }}</div>
  <table class="table league-status">
    <thead>
      <tr>
        <th v-if="by === 'client'">League</th>
        <th v-else>BBS</th>
        <th>Index</th>
        <th>Polled</th>
        <th>Waiting</th>
        <th>Downloaded</th>
        <th>Uploaded</th>
        <th>Hub game's view</th>
        <th>State</th>
      </tr>
    </thead>
    <tbody>
      <tr v-if="loading && !rows.length">
        <td colspan="8" class="text-center text-muted" style="padding: 2rem;">Loading…</td>
      </tr>
      <tr v-else-if="!rows.length">
        <td colspan="8" class="text-center text-muted" style="padding: 2rem;">
          {{ by === 'client' ? 'Not a member of any leagues' : 'No members' }}
        </td>
      </tr>
      <template v-for="r in rows" :key="key(r)">
        <tr>
          <td v-if="by === 'client'">
            <router-link :to="`/leagues/${r.league_id}`">{{ r.league_name }} ({{ r.full_id }})</router-link>
            <div v-if="r.member" class="sub">
              <a class="font-mono" :href="leaguesApi.nodelistUrl(r.league_id)" download>nodelist</a>
            </div>
          </td>
          <td v-else>
            <router-link v-if="!r.restricted" :to="`/clients/${r.client_id}`">{{ r.bbs_name }}</router-link>
            <span v-else>{{ r.bbs_name }}</span>
          </td>
          <td class="font-mono" :title="r.fidonet_address ? `FTN address ${r.fidonet_address}` : ''">
            {{ index(r) }}
          </td>
          <td class="nowrap">
            <span v-if="r.restricted" class="text-muted">-</span>
            <span v-else-if="r.last_poll_at" :title="[at(r.last_poll_at), r.user_agent].filter(Boolean).join('\n')">
              {{ ago(r.last_poll_at) }}
            </span>
            <span v-else class="text-danger" :title="trackingSince ? `Polls recorded since ${at(trackingSince)}` : ''">
              Never
            </span>
          </td>
          <td class="nowrap">
            <span v-if="r.waiting == null" class="text-muted">-</span>
            <a v-else-if="r.waiting > 0" href="#" @click.prevent="toggle(r)"
               :class="{ 'text-warning': r.state === 'backlog' || r.state === 'not_polling' }">
              {{ r.waiting }}, oldest {{ ago(r.oldest_waiting_at) }}
            </a>
            <span v-else>0</span>
          </td>
          <td class="nowrap" :title="at(r.last_downloaded_at)">{{ r.restricted ? '-' : ago(r.last_downloaded_at) || 'Never' }}</td>
          <td class="nowrap" :title="at(r.last_uploaded_at)">{{ r.restricted ? '-' : ago(r.last_uploaded_at) || 'Never' }}</td>
          <td :title="gameTitle(r)">
            {{ gameText(r) }}
            <div v-if="r.game?.version" class="sub font-mono">{{ r.game.version }}</div>
            <div v-if="r.game?.round_trip_days != null" class="sub">
              round trip {{ roundTrip(r.game.round_trip_days) }}
              <span v-if="r.game.round_trip_seen">({{ ago(r.game.round_trip_seen) }})</span>
            </div>
          </td>
          <td>
            <span class="badge" :class="badge(r)">{{ r.state_label }}</span>
            <div v-if="r.state_detail" class="sub diagnostic">{{ r.state_detail }}</div>
            <div v-if="auth.isAdmin && (r.game?.ignored?.length ?? 0) > 1" class="sub">
              <button class="btn btn-sm btn-secondary dismiss-all" :disabled="dismissing.has(key(r))"
                      title="Stop showing all of these here. Nothing is deleted."
                      @click="dismiss(r, r.game?.ignored ?? [])">Dismiss all {{ r.game?.ignored?.length }}</button>
            </div>
            <details v-for="p in r.game?.ignored ?? []" :key="p.filename + p.run_id" class="sub ignored">
              <summary>
                What <span class="font-mono">{{ p.filename }}</span> held
                <span v-if="p.run_id">(<router-link :to="`/processing/${p.run_id}`">run #{{ p.run_id }}</router-link>)</span>
                <button v-if="auth.isAdmin && p.id != null" class="btn btn-sm btn-secondary dismiss"
                        :disabled="dismissing.has(key(r))"
                        title="Stop showing this here. Nothing is deleted."
                        @click.prevent="dismiss(r, [p])">Dismiss</button>
              </summary>
              <div v-if="p.reason" class="diagnostic">
                {{ p.reason }}
                <span v-if="p.processed_at" :title="at(p.processed_at)">({{ ago(p.processed_at) }})</span>
              </div>
              <div v-else>
                Ignored as a duplicate of
                <span v-if="p.duplicate_of" class="font-mono">{{ p.duplicate_of }}</span>
                <span v-else>a file the game had already read</span>
                <span v-if="p.processed_at" :title="at(p.processed_at)">, {{ ago(p.processed_at) }}</span>
              </div>
              <table class="ignored-records">
                <tr v-for="(rec, n) in p.records" :key="n">
                  <td>{{ rec.type }}</td>
                  <td v-if="rec.src != null" class="font-mono">{{ rec.src }}&rarr;{{ rec.dst }}</td>
                  <td v-if="rec.size != null" class="font-mono text-right">{{ rec.size }} bytes</td>
                  <td v-else-if="rec.count != null" class="font-mono text-right">&times;{{ rec.count }}</td>
                </tr>
              </table>
            </details>
          </td>
        </tr>
        <tr v-if="expanded.has(key(r))" class="waiting">
          <td colspan="8">
            <span v-for="p in r.waiting_packets" :key="p.filename" class="font-mono waiting-packet"
                  :title="`Ready since ${at(p.processed_at)}`">{{ p.filename }}</span>
            <span v-if="(r.waiting ?? 0) > r.waiting_packets.length" class="text-muted">
              and {{ (r.waiting ?? 0) - r.waiting_packets.length }} more
            </span>
          </td>
        </tr>
      </template>
    </tbody>
  </table>
</template>

<style scoped>
.sub {
  font-size: 0.8rem;
  color: var(--color-text-muted);
}
.nowrap {
  white-space: nowrap;
}
/* IB's names can differ only in their spaces (#408 F8). */
.diagnostic {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.ignored summary {
  cursor: pointer;
}
.ignored summary .dismiss {
  margin-left: 0.5rem;
  padding: 0 0.4rem;
  font-size: 0.75rem;
}
.dismiss-all {
  padding: 0 0.4rem;
  font-size: 0.75rem;
}
.dismiss-error {
  margin: 0.5rem;
}
.ignored-records td {
  padding: 0 0.75rem 0 0;
  border: none;
}
.waiting td {
  background: var(--color-bg);
}
.waiting-packet {
  display: inline-block;
  margin-right: 1rem;
}
</style>
