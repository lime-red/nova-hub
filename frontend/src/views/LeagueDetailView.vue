<script setup lang="ts">
import { onMounted, onUnmounted, ref, computed, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { useLeaguesStore, type LeagueMember } from '@/stores/leagues'
import { useAuthStore } from '@/stores/auth'
import AppLayout from '@/components/AppLayout.vue'
import ResetHistory from '@/components/ResetHistory.vue'
import ResetProgress from '@/components/ResetProgress.vue'
import LeagueStatusTable from '@/components/LeagueStatusTable.vue'
import IbHubGame from '@/components/IbHubGame.vue'
import LeagueScores from '@/components/LeagueScores.vue'
import LeagueTurnaround from '@/components/LeagueTurnaround.vue'
import {
  apiError, gameResetApi, leaguesApi, type LeagueOrderKind, type LeagueStatusResponse, type ResetDetail,
  type ResetField,
} from '@/services/api'
import { gameForLetter, gameTypeName } from '@/games'

const route = useRoute()
const router = useRouter()
const leaguesStore = useLeaguesStore()
const authStore = useAuthStore()

const leagueId = computed(() => Number(route.params.id))

const showAddMemberModal = ref(false)
const showEditModal = ref(false)
const showDeleteModal = ref(false)
// The hub is node 1 of this league but has no membership row, so its nodelist
// entry is configured here rather than being derived from a client.
const editName = ref('')
const editDescription = ref('')
const editHubFidonet = ref('')
const editHubRoutesMail = ref(true)
// BRE and FE: the hub's game asks every board for a Recon Update on a timer.
const editReconRequest = ref(false)
const editReconHours = ref(6)
// Immortal Barons: the roster marks the hub's board RELAY (#243).
const editHubRelay = ref(false)
const editIsTest = ref(false)
// As the dialog opened: is_test is sent only if the admin changed it, so a
// stale dialog saving something else can't undo a mark made meanwhile (#291).
const originalIsTest = ref(false)
const deleteConfirmInput = ref('')
const selectedClientId = ref<number | null>(null)
const newBbsIndex = ref('')
// FTN addresses belong to the BBS and are assigned on its client page; a
// membership picks one of them, so two BBSes can never share an address.
const newFtnAddressId = ref<number | null>(null)
const editingMember = ref<LeagueMember | null>(null)
const editMemberIndex = ref('')
const editMemberFtnAddressId = ref<number | null>(null)
const editMemberBoardKey = ref('')
// Immortal Barons: no FTN address needed, and each board has a signing key
const isImmortalBarons = computed(() => leaguesStore.currentLeague?.game_type === 'I')
// IB: realms played on the hub's own board, which RELAY shuts out (#243).
const hubPlayers = computed(() => leaguesStore.currentLeague?.ib_hub_players ?? [])
const hubPlayersText = computed(() => {
  const n = hubPlayers.value.length
  return `${n} realm${n === 1 ? '' : 's'} (${hubPlayers.value.join(', ')})`
})

function hoursLabel(minutes: number): string {
  const h = minutes / 60
  return Number.isInteger(h) ? `${h} h` : `${minutes} min`
}

// "Every 6 h, last 12/12/2026, 02:00:00", or "Off".
const reconRequestLine = computed(() => {
  const league = leaguesStore.currentLeague
  if (!league?.recon_request) return 'Off'
  const every = `Every ${hoursLabel(league.recon_request_minutes ?? 360)}`
  return league.recon_requested_at
    ? `${every}, last ${new Date(league.recon_requested_at).toLocaleString()}`
    : `${every}, not sent yet`
})
const historyKey = ref(0) // bumped when the Coordinator card starts or finishes an order
const boardKeyValid = computed(() => /^[0-9a-fA-F]{64}$/.test(editMemberBoardKey.value.trim()) || editMemberBoardKey.value.trim() === '')

const selectedClientAddresses = computed(() => {
  const client = leaguesStore.currentLeague?.available_clients.find(
    (c) => c.id === selectedClientId.value
  )
  return client?.ftn_addresses ?? []
})

// One address is the usual case; pick it rather than make the admin do so.
watch(selectedClientAddresses, (addresses) => {
  newFtnAddressId.value = addresses.length === 1 ? addresses[0].id : null
})

// A BBS keeps the same index in every league. When its other leagues agree,
// start from that; the admin can still change it.
const selectedClientOtherLeagues = computed(() => {
  const client = leaguesStore.currentLeague?.available_clients.find(
    (c) => c.id === selectedClientId.value
  )
  return client?.other_leagues ?? []
})
const otherIndexes = computed(() => [...new Set(selectedClientOtherLeagues.value.map((l) => l.bbs_index))])
watch(selectedClientId, () => {
  newBbsIndex.value = otherIndexes.value.length === 1 ? String(otherIndexes.value[0]) : ''
})

// What the rest of the league already holds, so an index or address can be
// picked without remembering it. Excludes the member being edited.
const inUse = computed(() => {
  const league = leaguesStore.currentLeague
  if (!league) return []
  return league.members
    .filter((m) => m.is_active && m.membership_id !== editingMember.value?.membership_id)
    .sort((a, b) => a.bbs_index - b.bbs_index)
})

const confirmationName = computed(() => {
  if (!leaguesStore.currentLeague) return ''
  const gameName = gameForLetter(leaguesStore.currentLeague.game_type)?.code ?? leaguesStore.currentLeague.game_type
  return `${gameName}_${leaguesStore.currentLeague.league_id}`
})

const deleteConfirmValid = computed(() => deleteConfirmInput.value === confirmationName.value)

// Line 1 of the hub's nodes.dat entry, exactly as the generator will write it.
const hubEntryLine = computed(() => {
  const league = leaguesStore.currentLeague
  if (!league) return ''
  // The hub's node number is [hub] bbs_index, not always 1 (#379); a member
  // on it is left out, as the generator leaves it out.
  const hub = league.hub_index ?? 1
  if (league.hub_routes_mail === false) return `${hub}`
  const targets = league.members
    .filter((m) => m.is_active && m.bbs_index && m.bbs_index !== hub)
    .map((m) => m.bbs_index)
    .sort((a, b) => a - b)
  return targets.length ? `${hub} HOST ${targets.join(' ')}` : `${hub} HOST (no members)`
})

// The reset history needs the game's fields to label its diffs; the reset
// API is admin-only, so the card is too.
const resetFields = ref<ResetField[] | null>(null)
const resetGameType = ref('B')
// The reset (or other league order) running now, wherever it was started (#188).
const underWay = ref<ResetDetail | null>(null)
async function loadResetFields() {
  if (!authStore.isAdmin) return
  try {
    const { data } = await gameResetApi.form(leagueId.value)
    resetFields.value = data.fields
    resetGameType.value = data.game_type
    followUnderWay(data.under_way)
  } catch {
    resetFields.value = null // a game the reset editor doesn't know: no card
  }
}

const UNDER_WAY: Record<LeagueOrderKind, string> = {
  reset: 'Reset under way',
  rules: 'Rules change under way',
  freeze: 'Freeze under way',
  thaw: 'Thaw under way',
  setup: 'Being set up',
}

// The reset page follows a reset step by step; this page follows whether one
// is running (#188): a short poll while one is, a slow one to notice the next.
// When one starts or ends, the game, the history and the members are reloaded.
const UNDER_WAY_POLL = 3000
const IDLE_POLL = 15000
let resetPoll: ReturnType<typeof setTimeout> | null = null
function followUnderWay(next: ResetDetail | null) {
  const was = underWay.value?.id ?? null
  underWay.value = next
  if (was !== (next?.id ?? null)) {
    historyKey.value++
    if (was !== null) {
      leaguesStore.loadLeague(leagueId.value)
      loadMemberStatus()
    }
  }
  if (resetPoll) clearTimeout(resetPoll)
  resetPoll = setTimeout(loadResetFields, next ? UNDER_WAY_POLL : IDLE_POLL)
}
onUnmounted(() => { if (resetPoll) clearTimeout(resetPoll) })

function openReset(resetId: number) {
  router.push({ path: `/leagues/${leagueId.value}/reset`, query: { reset: String(resetId) } })
}

// Each member's polls, queue and the hub game's view; null while loading.
const memberStatus = ref<LeagueStatusResponse | null>(null)

// Only the newest call may fill it, and only for the page still shown: since
// #369 the hub answers in parallel, so a slow answer for the last page can land
// after this one's (#397).
let statusGeneration = 0

async function loadMemberStatus() {
  const mine = ++statusGeneration
  const id = leagueId.value
  try {
    const { data } = await leaguesApi.memberStatus(id)
    if (mine === statusGeneration && id === leagueId.value) memberStatus.value = data
  } catch {
    if (mine === statusGeneration && id === leagueId.value) {
      memberStatus.value = { tracking_since: null, rows: [] }
    }
  }
}

async function load() {
  memberStatus.value = null
  statusGeneration++   // an answer still on its way is for the league before
  await leaguesStore.loadLeague(leagueId.value)
  loadResetFields()
  loadMemberStatus()
}

onMounted(load)
// The same page, another league: Vue keeps the view, so load it afresh.
watch(leagueId, load)

function openEditModal() {
  if (leaguesStore.currentLeague) {
    editName.value = leaguesStore.currentLeague.name
    editDescription.value = leaguesStore.currentLeague.description || ''
    editHubFidonet.value = leaguesStore.currentLeague.hub_fidonet_address || ''
    editHubRoutesMail.value = leaguesStore.currentLeague.hub_routes_mail !== false
    editReconRequest.value = leaguesStore.currentLeague.recon_request === true
    editReconHours.value = (leaguesStore.currentLeague.recon_request_minutes ?? 360) / 60
    editHubRelay.value = leaguesStore.currentLeague.ib_hub_relay === true
    originalIsTest.value = leaguesStore.currentLeague.is_test === true
    editIsTest.value = originalIsTest.value
    leaguesStore.clearError()
    showEditModal.value = true
  }
}

async function handleEdit() {
  const success = await leaguesStore.updateLeague(leagueId.value, {
    name: editName.value,
    description: editDescription.value,
    hub_fidonet_address: editHubFidonet.value,
    hub_routes_mail: editHubRoutesMail.value,
    ...(editIsTest.value !== originalIsTest.value ? { is_test: editIsTest.value } : {}),
    ...(isImmortalBarons.value ? { ib_hub_relay: editHubRelay.value } : {
      recon_request: editReconRequest.value,
      recon_request_minutes: Math.round(editReconHours.value * 60),
    }),
  })
  if (success) {
    showEditModal.value = false
  }
}

function formatBbsIndex(index: number): string {
  return index.toString().padStart(2, '0')
}

function openAddMemberModal() {
  selectedClientId.value = null
  newBbsIndex.value = ''
  newFtnAddressId.value = null
  leaguesStore.clearError()
  showAddMemberModal.value = true
}

function openDeleteModal() {
  deleteConfirmInput.value = ''
  leaguesStore.clearError()
  showDeleteModal.value = true
}

async function handleAddMember() {
  if (!selectedClientId.value || !newBbsIndex.value || !newFtnAddressId.value) return

  const success = await leaguesStore.addMember(leagueId.value, {
    client_id: selectedClientId.value,
    bbs_index: parseInt(newBbsIndex.value),
    ftn_address_id: newFtnAddressId.value
  })
  if (success) {
    showAddMemberModal.value = false
  }
}

function openEditMemberModal(member: LeagueMember) {
  editingMember.value = member
  editMemberIndex.value = String(member.bbs_index)
  editMemberFtnAddressId.value = member.ftn_address_id ?? null
  editMemberBoardKey.value = member.board_key ?? ''
  leaguesStore.clearError()
}

function closeEditMemberModal() {
  editingMember.value = null
}

async function handleEditMember() {
  if (!editingMember.value || !editMemberIndex.value) return
  if (!editMemberFtnAddressId.value && !isImmortalBarons.value) return

  const change: { bbs_index: number, ftn_address_id?: number, board_key?: string } = {
    bbs_index: parseInt(editMemberIndex.value)
  }
  if (editMemberFtnAddressId.value) change.ftn_address_id = editMemberFtnAddressId.value
  if (isImmortalBarons.value) change.board_key = editMemberBoardKey.value.trim()
  const success = await leaguesStore.updateMember(leagueId.value, editingMember.value.membership_id, change)
  if (success) {
    closeEditMemberModal()
  }
}

// The last Generate Nodelist: what was written and any warnings, or why not.
const nodelistResult = ref<{ filename: string, members: number, changed: boolean, warnings: string[] } | null>(null)
const nodelistError = ref<string | null>(null)
const generatingNodelist = ref(false)

async function handleGenerateNodelist() {
  generatingNodelist.value = true
  nodelistResult.value = null
  nodelistError.value = null
  nodelistResult.value = await leaguesStore.generateNodelist(leagueId.value)
  if (!nodelistResult.value) nodelistError.value = leaguesStore.error
  generatingNodelist.value = false
}

// Send a recon request now (#265), timer or no timer; the timer keeps its schedule.
const sendingRecon = ref(false)
const reconSent = ref<string | null>(null)
const reconError = ref<string | null>(null)

async function handleSendReconRequest() {
  sendingRecon.value = true
  reconSent.value = null
  reconError.value = null
  reconSent.value = await leaguesStore.sendReconRequest(leagueId.value)
  if (!reconSent.value) reconError.value = leaguesStore.error
  sendingRecon.value = false
}

// The nodelist and the Coordinator key open in modals (#333): the nodelist's
// text is fetched when its modal opens, and again after Regenerate.
const showHubBoardInfo = ref(false)
const showNodelistModal = ref(false)
const showCoordKeyModal = ref(false)
const nodelistText = ref<string | null>(null)
// When the file shown was written, from its own response: the league's
// nodelist.modified_at can be older than the file just fetched.
const previewWrittenAt = ref<string | null>(null)
const nodelistTextError = ref<string | null>(null)
const loadingNodelistText = ref(false)

// Only the newest request may change the preview: an earlier one answering
// late (say, the open's fetch after a Regenerate's) is dropped.
let previewRequest = 0

async function loadNodelistText() {
  const request = ++previewRequest
  const id = leagueId.value
  loadingNodelistText.value = true
  nodelistTextError.value = null
  previewWrittenAt.value = null
  try {
    const response = await leaguesApi.nodelistText(id)
    if (request !== previewRequest || id !== leagueId.value) return
    nodelistText.value = response.data
    previewWrittenAt.value = response.headers['last-modified'] ?? null
  } catch (e: any) {
    if (request !== previewRequest || id !== leagueId.value) return
    nodelistText.value = null
    nodelistTextError.value = apiError(e, 'Could not load the nodelist.')
  } finally {
    if (request === previewRequest) loadingNodelistText.value = false
  }
}

// The Generate address check is for BRE and FE: IB writes its roster with a
// dash where the hub address would be.
const needsHubAddress = computed(() =>
  !isImmortalBarons.value && !leaguesStore.currentLeague?.hub_fidonet_address?.trim())

// This view is reused across league routes: another league's modals close.
watch(leagueId, () => {
  previewRequest++
  loadingNodelistText.value = false
  nodelistTextError.value = null
  showNodelistModal.value = false
  showCoordKeyModal.value = false
  nodelistText.value = null
  previewWrittenAt.value = null
})

async function openNodelist() {
  nodelistResult.value = null
  nodelistError.value = null
  showNodelistModal.value = true
  if (leaguesStore.currentLeague?.nodelist) await loadNodelistText()
  else nodelistText.value = null
}

// No nodelist yet: open the modal on the result of generating the first one.
async function generateFirstNodelist() {
  nodelistText.value = null
  nodelistTextError.value = null
  showNodelistModal.value = true
  await regenerateNodelist()
}

async function regenerateNodelist() {
  await handleGenerateNodelist()
  if (leaguesStore.currentLeague?.nodelist) await loadNodelistText()
}

// Run Preflight on the hub's game; its result replaces the game on the page.
const preflightRunning = ref(false)
const preflightError = ref<string | null>(null)

async function handleRunPreflight() {
  preflightRunning.value = true
  preflightError.value = null
  if (!await leaguesStore.runPreflight(leagueId.value)) preflightError.value = leaguesStore.error
  preflightRunning.value = false
}

const GAME_STATES: Record<string, string> = {
  provisioning: 'Being made',
  installed: 'Waiting for its first reset',
  ready: 'Ready',
  failed: 'Failed to be made',
}

async function handleRemoveMember(clientId: number) {
  if (confirm('Remove this member from the league?')) {
    await leaguesStore.removeMember(leagueId.value, clientId)
  }
}

// A league with a game of the hub's is enabled only once that game is ready
// and passed preflight; the hub refuses otherwise, and says why.
const toggleError = ref<string | null>(null)
const enableBlocked = computed(() => {
  const l = leaguesStore.currentLeague
  return !!l && !l.is_active && !!l.game && !l.game.can_enable
})

async function handleToggleActive() {
  if (leaguesStore.currentLeague) {
    toggleError.value = null
    const ok = await leaguesStore.updateLeague(leagueId.value, {
      is_active: !leaguesStore.currentLeague.is_active
    })
    if (!ok) toggleError.value = leaguesStore.error
  }
}

// New League's setup runs in the background: while the game is being made,
// the page follows it.
let setupPoll: ReturnType<typeof setInterval> | null = null
watch(() => leaguesStore.currentLeague?.game?.state, (state) => {
  if (state === 'provisioning' && !setupPoll) {
    setupPoll = setInterval(() => leaguesStore.loadLeague(leagueId.value), 3000)
  } else if (state !== 'provisioning' && setupPoll) {
    clearInterval(setupPoll)
    setupPoll = null
  }
}, { immediate: true })
onUnmounted(() => { if (setupPoll) clearInterval(setupPoll) })

const settingUpAgain = ref(false)
const setupAgainError = ref<string | null>(null)

async function handleSetUpAgain() {
  settingUpAgain.value = true
  setupAgainError.value = null
  try {
    await leaguesApi.setUpAgain(leagueId.value)
    await leaguesStore.loadLeague(leagueId.value)
  } catch (e: unknown) {
    setupAgainError.value = apiError(e, 'Could not set the league up again.')
  } finally {
    settingUpAgain.value = false
  }
}

async function handleDelete() {
  if (!deleteConfirmValid.value) return
  const success = await leaguesStore.deleteLeague(leagueId.value, confirmationName.value)
  if (success) {
    router.push('/leagues')
  }
}
</script>

<template>
  <AppLayout>
    <div class="page">
      <!-- Loading -->
      <div v-if="leaguesStore.loading && !leaguesStore.currentLeague" class="loading-state">
        <div class="spinner"></div>
        <p>Loading league...</p>
      </div>

      <!-- Error -->
      <div v-else-if="leaguesStore.error && !leaguesStore.currentLeague" class="alert alert-error">
        {{ leaguesStore.error }}
        <router-link to="/leagues" class="btn btn-sm btn-secondary mt-2">Back to Leagues</router-link>
      </div>

      <!-- League Details -->
      <template v-else-if="leaguesStore.currentLeague">
        <header class="page-header">
          <div>
            <div class="breadcrumb">
              <router-link to="/leagues">Leagues</router-link>
              <span>/</span>
              <span>{{ leaguesStore.currentLeague.full_id }}</span>
            </div>
            <h1>{{ leaguesStore.currentLeague.name }}</h1>
            <p class="text-muted">
              {{ gameTypeName(leaguesStore.currentLeague.game_type) }} League {{ leaguesStore.currentLeague.league_id }}
            </p>
          </div>
          <div v-if="authStore.isAdmin" class="actions">
            <router-link :to="`/leagues/${leagueId}/reset`" class="btn btn-secondary">
              Game reset
            </router-link>
            <button class="btn btn-secondary" @click="openEditModal">Edit</button>
            <button
              class="btn"
              :class="leaguesStore.currentLeague.is_active ? 'btn-secondary' : 'btn-primary'"
              :disabled="enableBlocked"
              :title="enableBlocked ? 'The hub’s game must be ready, and pass preflight, first' : ''"
              @click="handleToggleActive"
            >
              {{ leaguesStore.currentLeague.is_active ? 'Disable' : 'Enable' }}
            </button>
            <button class="btn btn-danger" @click="openDeleteModal">Delete</button>
          </div>
        </header>

        <div v-if="toggleError" class="alert alert-error mb-4">{{ toggleError }}</div>

        <div class="content-grid">
          <!-- Info Card -->
          <div class="card">
            <div class="card-header">
              <h3>League Information</h3>
            </div>
            <div class="card-body">
              <dl class="info-list">
                <div class="info-item">
                  <dt>Full ID</dt>
                  <dd class="font-mono">{{ leaguesStore.currentLeague.full_id }}</dd>
                </div>
                <div class="info-item">
                  <dt>Status</dt>
                  <dd>
                    <span
                      class="badge"
                      :class="leaguesStore.currentLeague.is_active ? 'badge-success' : 'badge-danger'"
                    >
                      {{ leaguesStore.currentLeague.is_active ? 'Active' : 'Inactive' }}
                    </span>
                  </dd>
                </div>
                <div class="info-item">
                  <dt>Game Type</dt>
                  <dd>{{ gameTypeName(leaguesStore.currentLeague.game_type) }}</dd>
                </div>
                <div v-if="leaguesStore.currentLeague.description" class="info-item">
                  <dt>Description</dt>
                  <dd>{{ leaguesStore.currentLeague.description }}</dd>
                </div>
                <div class="info-item">
                  <dt>Hub Address</dt>
                  <dd>
                    <span v-if="leaguesStore.currentLeague.hub_fidonet_address" class="font-mono">
                      {{ leaguesStore.currentLeague.hub_fidonet_address }}
                    </span>
                    <span v-else class="badge badge-warning">Not set</span>
                  </dd>
                </div>
                <div v-if="isImmortalBarons" class="info-item">
                  <dt>Hub's Board</dt>
                  <dd>
                    <span class="font-mono">{{ leaguesStore.currentLeague.ib_hub_relay ? '1 RELAY' : '1' }}</span>
                    <button
                      type="button"
                      class="info-toggle"
                      :aria-expanded="showHubBoardInfo"
                      aria-label="What this means"
                      title="What this means"
                      @click="showHubBoardInfo = !showHubBoardInfo"
                    >&#9432;</button>
                    <p v-if="showHubBoardInfo" class="form-hint mt-1">
                      <template v-if="leaguesStore.currentLeague.ib_hub_relay">
                        The hub's board is written into the roster as <code>1 RELAY</code>: it
                        passes mail between boards but takes no realms, and players see it only
                        in Travel Times, not as a planet they can play on.
                      </template>
                      <template v-else>
                        The hub's board is written into the roster as <code>1</code>: players see it
                        as a planet like any other board's, and can make realms on it.
                      </template>
                      Change it under Edit League.
                    </p>
                    <div v-if="hubPlayers.length" class="alert alert-warning mt-2">
                      <template v-if="leaguesStore.currentLeague.ib_hub_relay">
                        The hub's board still has {{ hubPlayersText }}. As a relay it
                        takes no realms, so they can no longer be played.
                      </template>
                      <template v-else>
                        The hub's board has {{ hubPlayersText }}. Marking it a relay
                        would stop them from being played.
                      </template>
                    </div>
                  </dd>
                </div>
                <div v-else class="info-item">
                  <dt>Hub Routes Mail</dt>
                  <dd class="font-mono">{{ hubEntryLine }}</dd>
                </div>
                <div v-if="!isImmortalBarons" class="info-item">
                  <dt>Recon Request</dt>
                  <dd>
                    {{ reconRequestLine }}
                    <button
                      v-if="authStore.isAdmin"
                      class="btn btn-secondary btn-sm nodelist-generate"
                      :disabled="sendingRecon"
                      title="Ask every board for a recon now. The timed request keeps its own schedule."
                      @click="handleSendReconRequest"
                    >{{ sendingRecon ? 'Sending…' : 'Send now' }}</button>
                  </dd>
                </div>
                <div class="info-item">
                  <dt>Nodelist</dt>
                  <dd>
                    <button
                      v-if="leaguesStore.currentLeague.nodelist"
                      type="button"
                      class="link-button font-mono"
                      @click="openNodelist"
                    >{{ leaguesStore.currentLeague.nodelist.filename }}</button>
                    <template v-else>
                      <span class="badge badge-warning">Not generated yet</span>
                      <button
                        v-if="authStore.isAdmin"
                        class="btn btn-secondary btn-sm nodelist-generate"
                        :disabled="generatingNodelist"
                        @click="generateFirstNodelist"
                      >{{ generatingNodelist ? 'Generating…' : 'Generate' }}</button>
                    </template>
                  </dd>
                </div>
                <div v-if="isImmortalBarons" class="info-item">
                  <dt>Coordinator Key</dt>
                  <dd>
                    <button
                      v-if="leaguesStore.currentLeague.coordinator_key"
                      type="button"
                      class="link-button font-mono"
                      title="Show the whole key"
                      @click="showCoordKeyModal = true"
                    >{{ leaguesStore.currentLeague.coordinator_key.slice(0, 12) }}…</button>
                    <span v-else class="badge badge-warning">None yet</span>
                  </dd>
                </div>
              </dl>
              <p v-if="isImmortalBarons && !leaguesStore.currentLeague.coordinator_key
                         && leaguesStore.currentLeague.coordinator_key_problem" class="form-hint mt-2">
                {{ leaguesStore.currentLeague.coordinator_key_problem }}
              </p>
              <div v-if="reconError" class="alert alert-error mt-2">{{ reconError }}</div>
              <p v-else-if="reconSent" class="form-hint mt-2">{{ reconSent }}.</p>
              <p v-if="needsHubAddress" class="form-hint mt-2">
                Nodelist generation is blocked for this league until the hub's
                FidoNet address is set. The previous nodelist is left untouched.
              </p>
            </div>
          </div>

          <!-- The hub's own game -->
          <div v-if="authStore.isAdmin" class="card">
            <div class="card-header">
              <h3>Hub's Game</h3>
              <button
                v-if="leaguesStore.currentLeague.game"
                class="btn btn-secondary btn-sm"
                :disabled="preflightRunning || leaguesStore.currentLeague.game.state === 'failed'"
                title="Read-only checks of the hub's game: changes nothing in the game, safe on a league under way"
                @click="handleRunPreflight"
              >{{ preflightRunning ? 'Checking…' : 'Run Preflight' }}</button>
            </div>
            <div class="card-body">
              <p v-if="!leaguesStore.currentLeague.game" class="form-hint">
                The hub has no game for this league, so its packets wait unprocessed.
              </p>
              <dl v-else class="info-list">
                <div class="info-item">
                  <dt>Folder</dt>
                  <dd class="font-mono">{{ leaguesStore.currentLeague.game.path ?? leaguesStore.currentLeague.game.folder }}</dd>
                </div>
                <div class="info-item">
                  <dt>State</dt>
                  <dd>
                    <span
                      class="badge"
                      :class="leaguesStore.currentLeague.game.state === 'ready' ? 'badge-success'
                        : leaguesStore.currentLeague.game.state === 'failed' ? 'badge-danger' : 'badge-warning'"
                    >{{ GAME_STATES[leaguesStore.currentLeague.game.state] ?? leaguesStore.currentLeague.game.state }}</span>
                    <span v-if="underWay" class="badge badge-info under-way">{{ UNDER_WAY[underWay.kind] }}</span>
                    <span class="text-muted game-runs">
                      {{ leaguesStore.currentLeague.game.runs ? 'runs with each processing run'
                        : 'not run until it is ready and the league is active' }}
                    </span>
                  </dd>
                </div>
                <div v-if="leaguesStore.currentLeague.game.image" class="info-item">
                  <dt>Made From</dt>
                  <dd class="font-mono">{{ leaguesStore.currentLeague.game.image }}</dd>
                </div>
                <div class="info-item">
                  <dt>Preflight</dt>
                  <dd>
                    <span v-if="leaguesStore.currentLeague.game.preflight_ok === null" class="badge badge-warning">Not run</span>
                    <span v-else-if="leaguesStore.currentLeague.game.preflight_ok" class="badge badge-success">Passed</span>
                    <span v-else class="badge badge-danger">Failed</span>
                    <span v-if="leaguesStore.currentLeague.game.preflight_at" class="text-muted game-runs">
                      {{ new Date(leaguesStore.currentLeague.game.preflight_at).toLocaleString() }}
                    </span>
                  </dd>
                </div>
              </dl>
              <div v-if="underWay" class="mt-2">
                <ResetProgress
                  :key="underWay.id"
                  :league-id="leagueId"
                  :reset-id="underWay.id"
                  :game-type="resetGameType"
                  embedded
                  @finished="loadResetFields"
                />
                <p class="form-hint">
                  <a href="#" @click.prevent="openReset(underWay.id)">Follow it on the Game reset page</a>
                </p>
              </div>
              <template v-if="leaguesStore.currentLeague.game">
                <div v-if="leaguesStore.currentLeague.game.state === 'provisioning'" class="alert alert-warning mt-2">
                  The hub is making this league's game from its image. This page follows it.
                </div>
                <div v-else-if="leaguesStore.currentLeague.game.state === 'installed' && !underWay"
                     class="alert alert-warning mt-2">
                  Set up. Nothing runs in the game until its first reset: choose its settings on
                  <router-link :to="`/leagues/${leagueId}/reset`">Game reset</router-link> and perform it.
                  That run is checked against every other league's files; once it passes, the
                  game is ready and the league can be enabled.
                </div>
                <div v-else-if="leaguesStore.currentLeague.game.state === 'failed'" class="alert alert-error mt-2">
                  <div>The game could not be set up, and the folder it was making was removed.</div>
                  <div v-if="leaguesStore.currentLeague.game.setup_error">{{ leaguesStore.currentLeague.game.setup_error }}</div>
                  <button class="btn btn-secondary btn-sm mt-2" :disabled="settingUpAgain" @click="handleSetUpAgain">
                    {{ settingUpAgain ? 'Starting…' : 'Set up again' }}
                  </button>
                </div>
                <div v-else-if="!leaguesStore.currentLeague.is_active && leaguesStore.currentLeague.game.can_enable"
                     class="alert alert-success mt-2">
                  The game is ready. Enable the league to have it run, then add its members and
                  generate its nodelist.
                </div>
                <p v-if="leaguesStore.currentLeague.game.setup_id" class="form-hint mt-2">
                  <a href="#" @click.prevent="openReset(leaguesStore.currentLeague.game.setup_id)">The setup's transcript</a>
                  is in the league's reset history.
                </p>
              </template>
              <div v-if="setupAgainError" class="alert alert-error mt-2">{{ setupAgainError }}</div>
              <div v-if="preflightError" class="alert alert-error mt-2">{{ preflightError }}</div>
              <div v-if="leaguesStore.currentLeague.game?.preflight_problems.length" class="alert alert-error mt-2">
                <div>The game could touch the wrong packets, or not run:</div>
                <div v-for="p in leaguesStore.currentLeague.game.preflight_problems" :key="p">{{ p }}</div>
              </div>
            </div>
          </div>

          <!-- Stats Card -->
          <div class="card">
            <div class="card-header">
              <h3>Statistics</h3>
            </div>
            <div class="card-body">
              <div class="stats-grid">
                <div class="stat">
                  <div class="stat-value">{{ leaguesStore.currentLeague.members.length }}</div>
                  <div class="stat-label">Members</div>
                </div>
                <div class="stat">
                  <div class="stat-value">{{ leaguesStore.currentLeague.stats.total_packets }}</div>
                  <div class="stat-label">Total Packets</div>
                </div>
                <div class="stat">
                  <div class="stat-value">{{ leaguesStore.currentLeague.stats.processed_packets }}</div>
                  <div class="stat-label">Processed</div>
                </div>
                <router-link :to="`/processing?league=${leagueId}`" class="stat stat-link">
                  <div class="stat-value">{{ leaguesStore.currentLeague.stats.processing_runs }}</div>
                  <div class="stat-label">Processing Runs</div>
                </router-link>
              </div>
              <p class="league-links">
                See this league's
                <router-link :to="`/processing?league=${leagueId}`">processing runs</router-link>
                <template v-if="authStore.isAdmin">,
                  <router-link :to="`/movements?league=${leagueId}`">movements</router-link>
                  and <router-link :to="`/attacks?league=${leagueId}`">attacks &amp; traffic</router-link>
                </template>
              </p>
            </div>
          </div>
        </div>

        <!-- Members -->
        <div class="card mt-4">
          <div class="card-header">
            <h3>League Members</h3>
            <button
              v-if="authStore.isAdmin"
              class="btn btn-primary btn-sm"
              @click="openAddMemberModal"
            >
              Add Member
            </button>
          </div>
          <div class="card-body" style="padding: 0;">
            <table class="table">
              <thead>
                <tr>
                  <th>BBS Index</th>
                  <th>BBS Name</th>
                  <th>Fidonet Address</th>
                  <th v-if="isImmortalBarons">Signing Key</th>
                  <th>Status</th>
                  <th>Joined</th>
                  <th v-if="authStore.isAdmin"></th>
                </tr>
              </thead>
              <tbody>
                <tr v-if="leaguesStore.currentLeague.members.length === 0">
                  <td :colspan="(authStore.isAdmin ? 6 : 5) + (isImmortalBarons ? 1 : 0)" class="text-center text-muted" style="padding: 2rem;">
                    No members in this league
                  </td>
                </tr>
                <tr v-for="member in leaguesStore.currentLeague.members" :key="member.membership_id">
                  <td class="font-mono">{{ formatBbsIndex(member.bbs_index) }}</td>
                  <td>
                    <router-link v-if="authStore.canSeeClient(member.client_id)" :to="`/clients/${member.client_id}`">{{ member.bbs_name }}</router-link>
                    <template v-else>{{ member.bbs_name }}</template>
                  </td>
                  <td class="font-mono">{{ member.fidonet_address || '-' }}</td>
                  <td v-if="isImmortalBarons" class="font-mono" :title="member.board_key || 'No key: this board\'s packets are not checked'">
                    {{ member.board_key ? member.board_key.slice(0, 12) + '…' : '-' }}
                  </td>
                  <td>
                    <span class="badge" :class="member.is_active ? 'badge-success' : 'badge-danger'">
                      {{ member.is_active ? 'Active' : 'Inactive' }}
                    </span>
                  </td>
                  <td class="text-muted">{{ member.joined_at || '-' }}</td>
                  <td v-if="authStore.isAdmin" class="actions">
                    <button
                      class="btn btn-sm btn-secondary"
                      @click="openEditMemberModal(member)"
                    >
                      Edit
                    </button>
                    <button
                      class="btn btn-sm btn-danger"
                      @click="handleRemoveMember(member.client_id)"
                    >
                      Remove
                    </button>
                  </td>
                </tr>
              </tbody>
            </table>
          </div>
        </div>

        <!-- Member Status -->
        <div class="card mt-4">
          <div class="card-header">
            <h3>Member Status</h3>
          </div>
          <div class="card-body" style="padding: 0;">
            <LeagueStatusTable
              by="league"
              @changed="loadMemberStatus"
              :rows="memberStatus?.rows ?? []"
              :tracking-since="memberStatus?.tracking_since ?? null"
              :loading="memberStatus === null"
            />
          </div>
        </div>

        <LeagueTurnaround v-if="!isImmortalBarons" :league-id="leagueId" />

        <LeagueScores v-if="!isImmortalBarons" :league-id="leagueId" />

        <IbHubGame
          v-if="isImmortalBarons && authStore.isAdmin"
          :league-id="leagueId"
          :full-id="`${leaguesStore.currentLeague.league_id}I`"
          @ordered="historyKey++; loadMemberStatus()"
          @discarded="loadMemberStatus"
        />

        <ResetHistory
          v-if="resetFields"
          class="mt-4"
          :league-id="leagueId"
          :fields="resetFields"
          :game-type="resetGameType"
          :refresh-key="historyKey"
          @open="openReset"
        />
      </template>

      <!-- Edit Modal -->
      <!-- Nodelist Modal (#333) -->
      <div v-if="showNodelistModal && leaguesStore.currentLeague" class="modal-overlay" @click.self="showNodelistModal = false">
        <div class="modal modal-wide">
          <div class="modal-header">
            <h3>Nodelist{{ leaguesStore.currentLeague.nodelist ? ` ${leaguesStore.currentLeague.nodelist.filename}` : '' }}</h3>
            <button class="modal-close" @click="showNodelistModal = false">&times;</button>
          </div>
          <div class="modal-body">
            <p v-if="leaguesStore.currentLeague.nodelist" class="form-hint">
              Written {{ new Date(previewWrittenAt ?? leaguesStore.currentLeague.nodelist.modified_at).toLocaleString() }}.
              The hub's game sends it to every member when it changes.
            </p>
            <p v-else class="form-hint">No nodelist has been generated for this league yet.</p>
            <p v-if="loadingNodelistText" class="text-muted">Loading…</p>
            <div v-else-if="nodelistTextError" class="alert alert-error">{{ nodelistTextError }}</div>
            <textarea
              v-else-if="nodelistText !== null"
              class="form-input font-mono nodelist-text"
              readonly
              rows="16"
              :value="nodelistText"
            ></textarea>
              <div v-if="nodelistError" class="alert alert-error mt-2">{{ nodelistError }}</div>
              <div v-else-if="nodelistResult?.warnings.length" class="alert alert-warning mt-2">
                <div v-if="nodelistResult.changed">Wrote {{ nodelistResult.filename }} ({{ nodelistResult.members }} members), but:</div>
                <div v-else>{{ nodelistResult.filename }} is already up to date ({{ nodelistResult.members }} members), but:</div>
                <div v-for="w in nodelistResult.warnings" :key="w">{{ w }}</div>
              </div>
              <p v-else-if="nodelistResult?.changed" class="form-hint mt-2">
                Wrote {{ nodelistResult.filename }} with {{ nodelistResult.members }} members.
                The hub's game sends it to every member on its next run.
              </p>
              <p v-else-if="nodelistResult" class="form-hint mt-2">
                Checked: {{ nodelistResult.filename }} already matches the {{ nodelistResult.members }}
                members, so it was left as it is (hence the unchanged time). Members are sent a
                nodelist only when it changes.
              </p>
          </div>
          <div class="modal-footer">
            <a
              v-if="leaguesStore.currentLeague.nodelist"
              class="btn btn-secondary"
              :href="leaguesApi.nodelistUrl(leaguesStore.currentLeague.id)"
              download
            >Download</a>
            <button
              v-if="authStore.isAdmin"
              type="button"
              class="btn btn-primary"
              :disabled="generatingNodelist || loadingNodelistText || needsHubAddress"
              :title="needsHubAddress ? 'Set the hub\'s FidoNet address first' : ''"
              @click="regenerateNodelist"
            >{{ generatingNodelist ? 'Generating…' : 'Regenerate' }}</button>
          </div>
        </div>
      </div>

      <!-- Coordinator Key Modal (#333) -->
      <div v-if="showCoordKeyModal && leaguesStore.currentLeague?.coordinator_key" class="modal-overlay" @click.self="showCoordKeyModal = false">
        <div class="modal modal-wide">
          <div class="modal-header">
            <h3>Coordinator Key</h3>
            <button class="modal-close" @click="showCoordKeyModal = false">&times;</button>
          </div>
          <div class="modal-body">
            <textarea
              class="form-input font-mono coord-key-text"
              readonly
              rows="3"
              :value="leaguesStore.currentLeague.coordinator_key"
            ></textarea>
            <p class="form-hint mt-2">
              Members' clients fetch the Coordinator key from the hub and record it themselves.
              A board without a client records it by hand:
            </p>
            <textarea
              class="form-input font-mono coord-key-text"
              readonly
              rows="3"
              :value="`immortal-barons -coord-key ${leaguesStore.currentLeague.coordinator_key}`"
            ></textarea>
          </div>
        </div>
      </div>

      <div v-if="showEditModal" class="modal-overlay" @click.self="showEditModal = false">
        <div class="modal">
          <div class="modal-header">
            <h3>Edit League</h3>
            <button class="modal-close" @click="showEditModal = false">&times;</button>
          </div>
          <form @submit.prevent="handleEdit">
            <div class="modal-body">
              <div v-if="leaguesStore.error" class="alert alert-error mb-4">
                {{ leaguesStore.error }}
              </div>
              <div class="form-group">
                <label for="editName">League Name</label>
                <input id="editName" v-model="editName" type="text" maxlength="100" required />
                <small class="form-hint">
                  Only shown in the console. The league's number and game are
                  what the games and nodelists use, and they don't change.
                </small>
              </div>
              <div class="form-group">
                <label for="editDescription">Description (optional)</label>
                <textarea
                  id="editDescription"
                  v-model="editDescription"
                  placeholder="Brief description of the league"
                  rows="2"
                ></textarea>
              </div>
              <div class="form-group">
                <label for="editHubFidonet">Hub FidoNet Address</label>
                <input
                  id="editHubFidonet"
                  v-model="editHubFidonet"
                  type="text"
                  class="font-mono"
                  placeholder="135:1/1"
                />
                <small v-if="isImmortalBarons" class="form-hint">
                  Optional for Immortal Barons: the hub's own address <em>in this
                  league</em>, shown in the roster. Left empty, the roster shows
                  a dash in its place and is still generated.
                </small>
                <small v-else class="form-hint">
                  The hub's own address <em>in this league</em> — it differs
                  between leagues. The hub has no client record, so its nodes.dat
                  entry comes from here. Nodelist generation is blocked while this
                  is empty, which leaves the existing nodelist in place.
                </small>
              </div>
              <div class="form-group">
                <label class="checkbox-label">
                  <input v-model="editIsTest" type="checkbox" />
                  <span>Test league</span>
                </label>
                <small class="form-hint">
                  Not for the public. Sysops can still apply for it, but the join form
                  labels it "Test" ("For testing. It may be reset without notice.") and
                  lists it after the public leagues.
                </small>
              </div>
              <div v-if="isImmortalBarons" class="form-group">
                <label class="checkbox-label">
                  <input v-model="editHubRelay" type="checkbox" />
                  <span>Mark the hub's board as a relay</span>
                </label>
                <small class="form-hint">
                  Writes the hub's roster line as <code>1 RELAY</code>: a board with no
                  players. Players then see it only in Travel Times, not in the planet
                  list, scores or diplomacy, and it takes no realms. The league stays
                  a mesh.
                </small>
                <div v-if="editHubRelay && hubPlayers.length" class="alert alert-warning mt-2">
                  The hub's board has {{ hubPlayersText }}. As a relay they can no
                  longer be played.
                </div>
              </div>
              <div v-else class="form-group">
                <label class="checkbox-label">
                  <input v-model="editHubRoutesMail" type="checkbox" />
                  <span>Hub routes mail for this league</span>
                </label>
                <small class="form-hint">
                  Writes the game's routing directive on line 1 of the hub's
                  entry — <code>{{ hubEntryLine }}</code> — instead of a bare
                  index. With no route.cfg present this line is the whole routing
                  configuration, so only change it if you know the league's games
                  expect the other form.
                </small>
              </div>
              <div v-if="!isImmortalBarons" class="form-group">
                <label class="checkbox-label">
                  <input v-model="editReconRequest" type="checkbox" />
                  <span>Ask every board for a recon on a timer</span>
                </label>
                <div v-if="editReconRequest" class="recon-every">
                  <label for="editReconHours">Every</label>
                  <input
                    id="editReconHours"
                    v-model.number="editReconHours"
                    type="number"
                    min="0.5"
                    max="168"
                    step="0.5"
                  />
                  <span>hours</span>
                </div>
                <small class="form-hint">
                  The hub's game runs <code>REQUEST</code>, then a processing run
                  that sends every board a Recon Request. Each board answers
                  with a Recon Update at its next maintenance, so a quiet board
                  shows up as alive. Half an hour to a week; 6 hours by default.
                </small>
              </div>
            </div>
            <div class="modal-footer">
              <button type="button" class="btn btn-secondary" @click="showEditModal = false">
                Cancel
              </button>
              <button
                type="submit"
                class="btn btn-primary"
                :disabled="leaguesStore.loading || !editName.trim()"
              >
                Save Changes
              </button>
            </div>
          </form>
        </div>
      </div>

      <!-- Add Member Modal -->
      <div v-if="showAddMemberModal" class="modal-overlay" @click.self="showAddMemberModal = false">
        <div class="modal">
          <div class="modal-header">
            <h3>Add League Member</h3>
            <button class="modal-close" @click="showAddMemberModal = false">&times;</button>
          </div>
          <form @submit.prevent="handleAddMember">
            <div class="modal-body">
              <div v-if="leaguesStore.error" class="alert alert-error mb-4">
                {{ leaguesStore.error }}
              </div>
              <template v-if="leaguesStore.currentLeague?.available_clients?.length">
                <div class="form-group">
                  <label for="client">Select Client</label>
                  <select id="client" v-model="selectedClientId" required>
                    <option :value="null" disabled>Choose a client...</option>
                    <option
                      v-for="client in leaguesStore.currentLeague?.available_clients"
                      :key="client.id"
                      :value="client.id"
                    >
                      {{ client.bbs_name }} ({{ client.client_id }})
                    </option>
                  </select>
                </div>
              <div class="form-group">
                <label for="bbsIndex">BBS Index</label>
                <input
                  id="bbsIndex"
                  v-model="newBbsIndex"
                  type="number"
                  min="1"
                  max="255"
                  placeholder="1-255"
                  required
                />
                <small v-if="otherIndexes.length > 1" class="index-hint index-hint-warn">
                  This BBS's index differs between its leagues:
                  {{ selectedClientOtherLeagues.map((l) => `#${l.bbs_index} in ${l.full_id}`).join(', ') }}
                </small>
                <small v-else-if="otherIndexes.length === 1" class="index-hint">
                  #{{ otherIndexes[0] }}, as in
                  {{ selectedClientOtherLeagues.map((l) => l.full_id).join(', ') }}
                </small>
                <small v-else class="text-muted">Unique identifier for this BBS in the league (1-255)</small>
              </div>
              <div v-if="selectedClientId" class="form-group">
                <label for="ftnAddress">FTN Address</label>
                <select
                  v-if="selectedClientAddresses.length"
                  id="ftnAddress"
                  v-model="newFtnAddressId"
                  class="font-mono"
                  required
                >
                  <option :value="null" disabled>Choose an address...</option>
                  <option v-for="a in selectedClientAddresses" :key="a.id" :value="a.id">
                    {{ a.address }}
                  </option>
                </select>
                <p v-else class="form-hint">
                  This BBS has no FTN address yet.
                  <router-link :to="`/clients/${selectedClientId}`">Assign one on its page</router-link>,
                  then add it here.
                </p>
              </div>
              <div v-if="inUse.length" class="in-use">
                <div class="in-use-title">Already in use in this league</div>
                <table class="in-use-table font-mono">
                  <tr v-for="m in inUse" :key="m.membership_id">
                    <td>{{ formatBbsIndex(m.bbs_index) }}</td>
                    <td>{{ m.fidonet_address || '-' }}</td>
                    <td class="in-use-name">{{ m.bbs_name }}</td>
                  </tr>
                </table>
              </div>
              </template>
              <p v-else class="text-muted">All active clients are already members of this league.</p>
            </div>
            <div class="modal-footer">
              <button type="button" class="btn btn-secondary" @click="showAddMemberModal = false">
                Cancel
              </button>
              <button
                v-if="leaguesStore.currentLeague?.available_clients?.length"
                type="submit"
                class="btn btn-primary"
                :disabled="leaguesStore.loading || !selectedClientId || !newBbsIndex || !newFtnAddressId"
              >
                Add Member
              </button>
            </div>
          </form>
        </div>
      </div>

      <!-- Edit Member Modal -->
      <div v-if="editingMember" class="modal-overlay" @click.self="closeEditMemberModal">
        <div class="modal">
          <div class="modal-header">
            <h3>Edit {{ editingMember.bbs_name }}</h3>
            <button class="modal-close" @click="closeEditMemberModal">&times;</button>
          </div>
          <form @submit.prevent="handleEditMember">
            <div class="modal-body">
              <div v-if="leaguesStore.error" class="alert alert-error mb-4">
                {{ leaguesStore.error }}
              </div>
              <div class="form-group">
                <label for="editMemberIndex">BBS Index</label>
                <input
                  id="editMemberIndex"
                  v-model="editMemberIndex"
                  type="number"
                  min="1"
                  max="255"
                  required
                />
              </div>
              <div class="form-group">
                <label for="editMemberFtnAddress">FTN Address</label>
                <select
                  id="editMemberFtnAddress"
                  v-model="editMemberFtnAddressId"
                  class="font-mono"
                  :required="!isImmortalBarons"
                >
                  <option :value="null" disabled>Choose an address...</option>
                  <option v-for="a in editingMember.client_ftn_addresses" :key="a.id" :value="a.id">
                    {{ a.address }}
                  </option>
                </select>
                <small class="form-hint">
                  Only this BBS's own addresses.
                  <router-link :to="`/clients/${editingMember.client_id}`">Assign or renumber them on its page</router-link>.
                  <template v-if="isImmortalBarons">Optional in an Immortal Barons league.</template>
                </small>
              </div>
              <div v-if="isImmortalBarons" class="form-group">
                <label for="editMemberBoardKey">Signing Key</label>
                <input
                  id="editMemberBoardKey"
                  v-model="editMemberBoardKey"
                  class="font-mono"
                  maxlength="64"
                  placeholder="64 hex characters"
                />
                <small class="form-hint">
                  The line the board's <code>immortal-barons -gen-board-key</code> printed.
                  With it, the other boards refuse packets that only claim to be from
                  this one. Leave empty for none.
                </small>
              </div>
              <div v-if="inUse.length" class="in-use">
                <div class="in-use-title">Already in use in this league</div>
                <table class="in-use-table font-mono">
                  <tr v-for="m in inUse" :key="m.membership_id">
                    <td>{{ formatBbsIndex(m.bbs_index) }}</td>
                    <td>{{ m.fidonet_address || '-' }}</td>
                    <td class="in-use-name">{{ m.bbs_name }}</td>
                  </tr>
                </table>
              </div>
              <small class="form-hint">
                The league's nodelist picks this up when it is next regenerated,
                at the next processing run. The node's own game files are not
                changed by the hub.
              </small>
            </div>
            <div class="modal-footer">
              <button type="button" class="btn btn-secondary" @click="closeEditMemberModal">
                Cancel
              </button>
              <button
                type="submit"
                class="btn btn-primary"
                :disabled="leaguesStore.loading || !editMemberIndex
                  || (!editMemberFtnAddressId && !isImmortalBarons) || !boardKeyValid"
              >
                Save Changes
              </button>
            </div>
          </form>
        </div>
      </div>

      <!-- Delete Modal -->
      <div v-if="showDeleteModal" class="modal-overlay" @click.self="showDeleteModal = false">
        <div class="modal modal-danger">
          <div class="modal-header">
            <h3>Delete League</h3>
            <button class="modal-close" @click="showDeleteModal = false">&times;</button>
          </div>
          <div class="modal-body">
            <div v-if="leaguesStore.error" class="alert alert-error mb-4">
              {{ leaguesStore.error }}
            </div>
            <div class="danger-zone-banner">
              <span class="danger-zone-label">&#9888; DANGER ZONE</span>
            </div>
            <p class="mt-2">This will <strong>permanently delete</strong> the <strong>{{ leaguesStore.currentLeague?.name }}</strong> league and all associated data:</p>
            <ul class="delete-consequences">
              <li>All league members and associations</li>
              <li>All packets (database records and files on disk)</li>
              <li>All processing runs and generated files</li>
              <li>All sequence alerts</li>
              <li>Nodelist files on disk</li>
            </ul>
            <p class="mt-2">
              The hub's game for this league and its reset backups are kept: archived in the
              hub's <code>league_archives</code> folder, and the game folder leaves
              <code>[games] root</code> so the number can be set up again.
            </p>
            <p class="delete-warning mt-2">This action cannot be undone.</p>
            <div class="form-group mt-3">
              <label>To confirm, type <code class="confirm-code">{{ confirmationName }}</code> below:</label>
              <input
                v-model="deleteConfirmInput"
                type="text"
                class="confirm-input"
                :placeholder="confirmationName"
                autocomplete="off"
                spellcheck="false"
              />
            </div>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-secondary" @click="showDeleteModal = false">
              Cancel
            </button>
            <button
              type="button"
              class="btn btn-danger"
              @click="handleDelete"
              :disabled="leaguesStore.loading || !deleteConfirmValid"
            >
              I understand, delete this league
            </button>
          </div>
        </div>
      </div>
    </div>
  </AppLayout>
</template>

<style scoped>
.recon-every {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  margin: 0.5rem 0 0.25rem;
}

.recon-every input {
  width: 6rem;
}

.under-way {
  margin-left: 0.5rem;
}

.game-runs,
.nodelist-age {
  margin-left: 0.5rem;
  font-size: 0.85em;
}

.nodelist-generate {
  margin-left: 0.75rem;
}

.info-toggle,
.link-button {
  background: none;
  border: none;
  padding: 0;
  cursor: pointer;
  font: inherit;
}

.info-toggle {
  margin-left: 0.4rem;
  color: var(--color-text-muted, #6b7280);
}

.link-button {
  color: var(--color-primary, #2563eb);
  text-decoration: underline;
}

/* More specific than .modal, so its 480px doesn't win; bounded by the
   viewport and scrolling, so Close and the actions stay reachable. */
.modal.modal-wide {
  width: 100%;
  max-width: 48rem;
  max-height: calc(100dvh - 2rem);
  overflow-y: auto;
}

.nodelist-text,
.coord-key-text {
  width: 100%;
  resize: vertical;
  white-space: pre;
  overflow: auto;
}

.coord-key-text {
  white-space: pre-wrap;
  word-break: break-all;
}

.page {
  max-width: 1200px;
  margin: 0 auto;
}

.page-header {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  margin-bottom: 1.5rem;
}

.page-header h1 {
  margin: 0.25rem 0;
}

.breadcrumb {
  display: flex;
  align-items: center;
  gap: 0.5rem;
  font-size: 0.875rem;
  color: var(--color-text-muted);
  margin-bottom: 0.25rem;
}

.breadcrumb a {
  color: var(--color-primary);
}

.actions {
  display: flex;
  gap: 0.5rem;
}

.loading-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  padding: 4rem;
  gap: 1rem;
}

.content-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(300px, 1fr));
  gap: 1.5rem;
}

.info-list {
  margin: 0;
}

.info-item {
  display: flex;
  justify-content: space-between;
  padding: 0.75rem 0;
  border-bottom: 1px solid var(--color-border);
}

.info-item:last-child {
  border-bottom: none;
}

.info-item dt {
  color: var(--color-text-muted);
}

.info-item dd {
  margin: 0;
  font-weight: 500;
}

.stats-grid {
  display: grid;
  grid-template-columns: repeat(2, 1fr);
  gap: 1rem;
}

.stat {
  text-align: center;
  padding: 1rem;
  background: var(--color-bg);
  border-radius: var(--radius-md);
}

.stat-value {
  font-size: 1.5rem;
  font-weight: 700;
  color: var(--color-primary);
}

.stat-label {
  font-size: 0.75rem;
  color: var(--color-text-muted);
  margin-top: 0.25rem;
}

.mt-4 {
  margin-top: 1rem;
}

.mb-4 {
  margin-bottom: 1rem;
}

.form-group {
  margin-bottom: 1rem;
}

.form-group label {
  display: block;
  font-weight: 500;
  margin-bottom: 0.375rem;
}

.form-group small {
  display: block;
  margin-top: 0.25rem;
}

.form-hint {
  display: block;
  margin-top: 0.375rem;
  color: var(--color-text-muted);
  font-size: 0.8125rem;
  line-height: 1.4;
}

.form-hint code {
  font-family: var(--font-mono, ui-monospace, monospace);
  background: rgba(127, 127, 127, 0.12);
  padding: 0.05rem 0.3rem;
  border-radius: 3px;
}

/* The label wraps the checkbox, so it must not be a block with a bottom gap. */
.checkbox-label {
  display: flex !important;
  align-items: center;
  gap: 0.5rem;
  font-weight: 500;
  margin-bottom: 0 !important;
}

.checkbox-label input {
  width: auto;
  margin: 0;
}

table .actions {
  justify-content: flex-end;
}

.index-hint {
  display: block;
  font-size: 0.85em;
  color: var(--color-text-muted, #64748b);
}

.index-hint-warn {
  color: var(--color-warning, #b45309);
}

.in-use {
  margin-top: 0.5rem;
  padding: 0.75rem;
  background: var(--color-bg);
  border-radius: var(--radius-md);
}

.in-use-title {
  font-size: 0.75rem;
  font-weight: 600;
  color: var(--color-text-muted);
  margin-bottom: 0.375rem;
}

.in-use-table {
  font-size: 0.8125rem;
  border-collapse: collapse;
}

.in-use-table td {
  padding: 0.125rem 1rem 0.125rem 0;
}

.in-use-name {
  font-family: inherit;
  color: var(--color-text-muted);
}

/* Danger modal */
.modal-danger {
  border: 1px solid #f85149;
}

.danger-zone-banner {
  background: rgba(248, 81, 73, 0.12);
  border: 1px solid #f85149;
  border-radius: var(--radius-md);
  padding: 0.5rem 0.875rem;
}

.danger-zone-label {
  font-size: 0.75rem;
  font-weight: 700;
  text-transform: uppercase;
  letter-spacing: 0.08em;
  color: #f85149;
}

.delete-consequences {
  margin: 0.75rem 0 0 1.25rem;
  padding: 0;
  font-size: 0.875rem;
  color: var(--color-text-muted);
}

.delete-consequences li {
  margin-bottom: 0.25rem;
}

.delete-warning {
  font-weight: 600;
  color: #f85149;
}

.confirm-code {
  background: var(--color-bg);
  border: 1px solid var(--color-border);
  border-radius: var(--radius-sm);
  padding: 0.125rem 0.375rem;
  font-size: 0.9em;
  color: #f85149;
  user-select: all;
}

.confirm-input {
  margin-top: 0.5rem;
  font-family: monospace;
}

.mt-2 {
  margin-top: 0.5rem;
}

.mt-3 {
  margin-top: 0.75rem;
}

/* Modal styles */
.modal-overlay {
  position: fixed;
  top: 0;
  left: 0;
  right: 0;
  bottom: 0;
  background-color: rgba(0, 0, 0, 0.5);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
}

.modal {
  background: var(--color-surface);
  border-radius: var(--radius-lg);
  box-shadow: var(--shadow-lg);
  width: 100%;
  max-width: 480px;
}

.modal-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 1rem 1.5rem;
  border-bottom: 1px solid var(--color-border);
}

.modal-header h3 {
  margin: 0;
}

.modal-close {
  background: none;
  border: none;
  font-size: 1.5rem;
  cursor: pointer;
  color: var(--color-text-muted);
  line-height: 1;
}

.modal-close:hover {
  color: var(--color-text);
}

.modal-body {
  padding: 1.5rem;
}

.modal-footer {
  display: flex;
  justify-content: flex-end;
  gap: 0.75rem;
  padding: 1rem 1.5rem;
  border-top: 1px solid var(--color-border);
}

.stat-link {
  color: inherit;
  text-decoration: none;
}

.stat-link:hover .stat-value {
  color: var(--color-primary);
}

.league-links {
  margin: 1rem 0 0;
  font-size: 0.875rem;
}
</style>
