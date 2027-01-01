import axios from 'axios'
import type { LeagueGame } from '@/stores/leagues'

// Create axios instance for Management API
const api = axios.create({
  baseURL: '/management/api/v1',
  withCredentials: true, // Include cookies for session auth
  headers: {
    'Content-Type': 'application/json'
  }
})

// Pages that need no login (the router marks them requiresAuth: false)
const PUBLIC_PATHS = ['/login', '/claim/', '/relink/', '/join', '/how-it-works']

// Response interceptor for handling auth errors
api.interceptors.response.use(
  (response) => response,
  (error) => {
    // Redirect to login on 401 (not authenticated). Not for the "who am I"
    // check every page load makes: a 401 there only means signed out, and
    // the router's guard decides whether this page needs a login. Redirecting
    // here sent anyone opening a public page directly to /login.
    if (error.response?.status === 401 && error.config?.url !== '/auth/me') {
      // Only redirect if not already on a page that needs no login
      const publicPage = PUBLIC_PATHS.some((p) => window.location.pathname.startsWith(p))
      if (!publicPage) {
        window.location.href = '/login'
      }
    }
    return Promise.reject(error)
  }
)

export default api

// What went wrong, as a sentence. FastAPI's own validation (422) answers with
// a list of {loc, msg} objects rather than a string; shown raw, that's a JSON
// dump. Names the field each one is about: "ftn_address: String should
// have at least 1 character".
export function apiError(e: any, fallback: string): string {
  const detail = e?.response?.data?.detail
  if (typeof detail === 'string' && detail) return detail
  if (Array.isArray(detail) && detail.length) {
    return detail
      .map((d: any) => {
        const field = [...(d?.loc ?? [])].reverse().find((part: unknown) => typeof part === 'string' && part !== 'body')
        return field ? `${String(field).replace(/_/g, ' ')}: ${d?.msg}` : d?.msg
      })
      .filter(Boolean)
      .join('; ')
  }
  return fallback
}

// Auth API functions
export const authApi = {
  login: (username: string, password: string) =>
    api.post('/auth/login', { username, password }),

  // Which ways in the login page should offer: { password, sso }
  methods: () =>
    api.get('/auth/methods'),

  // Not an XHR: the browser itself goes to the identity provider and back.
  ssoStartUrl: (next?: string, relink?: string) => {
    const params = new URLSearchParams()
    if (next) params.set('next', next)
    if (relink) params.set('relink', relink)
    const query = params.toString()
    return `/management/api/v1/auth/sso/start${query ? `?${query}` : ''}`
  },

  logout: () =>
    api.post('/auth/logout'),

  me: () =>
    api.get('/auth/me'),

  changePassword: (currentPassword: string, newPassword: string, confirmPassword: string) =>
    api.post('/auth/change-password', {
      current_password: currentPassword,
      new_password: newPassword,
      confirm_password: confirmPassword
    })
}

// Dashboard API functions
export const dashboardApi = {
  getStats: () =>
    api.get('/dashboard/stats'),

  getActivity: (limit = 20) =>
    api.get('/dashboard/activity', { params: { limit } }),

  getAlerts: (limit = 5) =>
    api.get('/dashboard/alerts', { params: { limit } }),

  getActivityChart: () =>
    api.get('/dashboard/charts/activity'),

  getLeagueChart: () =>
    api.get('/dashboard/charts/leagues'),

  getFull: () =>
    api.get('/dashboard')
}

// Clients API functions
export interface WaitingPacket {
  filename: string
  processed_at: string | null
}

// A packet the hub's own BRE or FE threw away as a duplicate (#402), and the
// records it held, as the game's transcript would list them.
export interface IgnoredPacket {
  filename: string
  uploaded_at: string | null
  processed_at: string | null
  run_id: number | null
  duplicate_of: string | null   // null: a file from an earlier run
  reason?: string | null        // IB: why its game refused it (#407)
  id?: number | null            // its packet row: what an admin dismisses (#417)
  // BRE, FE: each record as the transcript lists it; IB: each section and its entries
  records: { type: string; src?: number | null; dst?: number | null; size?: number | null; count?: number | null }[]
}

// What the hub's copy of the game says about a BBS, as the league's players see it.
export interface GameView {
  source: 'bbsinfo' | 'timecheck'
  as_of: string | null
  heard: boolean
  last_heard: string | null
  version: string | null
  hub_version: string | null
  routing_missing: boolean | null
  line: string | null
  // BRE, FE: routes that skip the hub, and packets sent straight to another member
  bypasses?: string[]
  direct_packets?: number
  direct_newest?: string | null
  // Immortal Barons only
  ruleset?: string | null
  league_ruleset?: string | null
  min_version?: string | null
  notice?: string | null
  notice_at?: string | null
  last_accepted?: string | null
  held?: Record<string, number>
  protocol_held?: boolean
  round_trip_days?: number | null
  round_trip_seen?: string | null
  // BRE, FE: its packets the hub's game ignored lately, newest first
  ignored?: IgnoredPacket[]
}

export type LeagueState =
  | 'not_polling' | 'offline' | 'stopped_polling' | 'backlog'
  | 'held' | 'below_min' | 'packet_ignored' | 'packet_refused' | 'game_silent' | 'routes_around_hub' | 'rules_pending' | 'other_rules' | 'out_of_date'
  | 'ok' | 'not_member'

// One BBS in one league. `restricted`: a sysop's view of a BBS they do not
// own, which carries the game's view only.
export interface LeagueStatusRow {
  league_id: number
  full_id: string
  league_name: string
  game_type: string
  client_id: number
  bbs_name: string
  member: boolean
  bbs_index: number | null
  fidonet_address: string | null
  restricted: boolean
  first_poll_at: string | null
  last_poll_at: string | null
  user_agent: string | null
  last_token_at: string | null
  last_active_at: string | null  // last token or last poll of any league
  waiting: number | null
  oldest_waiting_at: string | null
  waiting_packets: WaitingPacket[]
  last_downloaded_at: string | null
  last_uploaded_at: string | null
  game: GameView | null
  state: LeagueState
  state_label: string
  state_detail: string | null
}

// The newest copy of one of a league's score files (#127).
export interface LeagueScoreFile {
  filename: string
  label: string
  generated_at: string
  processing_run_id: number
  file_data_html: string | null
}

export interface LeagueStatusResponse {
  tracking_since: string | null
  rows: LeagueStatusRow[]
}

export const clientsApi = {
  list: () =>
    api.get('/clients'),

  leagueStatus: (id: number) =>
    api.get<LeagueStatusResponse>(`/clients/${id}/league-status`),

  get: (id: number) =>
    api.get(`/clients/${id}`),

  create: (data: {
    bbs_name: string
    client_id: string
    city?: string
    state?: string
    country?: string
  }) =>
    api.post('/clients', data),

  update: (id: number, data: {
    bbs_name?: string
    city?: string
    state?: string
    country?: string
    is_active?: boolean
  }) =>
    api.put(`/clients/${id}`, data),

  delete: (id: number) =>
    api.delete(`/clients/${id}`),

  regenerateSecret: (id: number, overlapHours: number) =>
    api.post(`/clients/${id}/regenerate-secret`, { overlap_hours: overlapHours }),

  addFtnAddress: (id: number, address: string) =>
    api.post(`/clients/${id}/ftn-addresses`, { address }),

  updateFtnAddress: (id: number, addressId: number, address: string) =>
    api.put(`/clients/${id}/ftn-addresses/${addressId}`, { address }),

  deleteFtnAddress: (id: number, addressId: number) =>
    api.delete(`/clients/${id}/ftn-addresses/${addressId}`),

  // userId binds the link to one of the BBS's owners; without it, unbound
  issueClaimLink: (id: number, userId?: number) =>
    api.post(`/clients/${id}/claim-link`, userId ? { user_id: userId } : undefined),

  // A sysop collecting the link the admin issued them: returns a fresh { url }
  collectClaimLink: (id: number) =>
    api.post(`/clients/${id}/claim-link/collect`),

  getClaimLink: (id: number) =>
    api.get(`/clients/${id}/claim-link`),

  // A plain link, like the nodelist: the hub names the file. No secret in it.
  sampleConfigUrl: (id: number, platform: 'linux' | 'windows') =>
    `${api.defaults.baseURL}/clients/${id}/config/${platform}`,

  addOwner: (id: number, userId: number) =>
    api.post(`/clients/${id}/owners`, { user_id: userId }),

  removeOwner: (id: number, userId: number) =>
    api.delete(`/clients/${id}/owners/${userId}`)
}

// Sysops apply to join, or for more leagues; the admin decides.
export interface JoinableLeague {
  id: number
  full_id: string
  name: string
  game: string
  test?: boolean   // a test league (#291)
}

export interface Application {
  id: number
  kind: 'join' | 'leagues'
  status: 'pending' | 'approved' | 'rejected' | 'withdrawn'
  applicant: string
  email: string | null
  client_id: number | null
  bbs_name: string
  sysop_name: string | null
  city: string | null
  state: string | null
  country: string | null
  address: string | null
  os: string | null
  leagues: JoinableLeague[]
  note: string | null
  created_at: string
  reviewed_by: string | null
  reviewed_at: string | null
  decision_note: string | null
  granted: { league_id: number; league: string; bbs_index: number; ftn_address: string | null }[]
}

export interface LeagueSuggestion {
  league_id: number
  full_id: string
  name: string
  hub_address: string | null
  test?: boolean
  bbs_index: number | null
  ftn_address: string | null
  taken: { bbs_index: number; bbs_name: string; ftn_address: string | null }[]
}

export interface ApplicationReview {
  application: Application
  client_id_suggestion: string | null
  client_addresses: string[]
  leagues: LeagueSuggestion[]
}

export interface JoinRequest {
  kind: 'join'
  bbs_name: string
  sysop_name?: string
  city?: string
  state?: string
  country?: string
  address?: string
  os?: 'windows' | 'linux' | null
  league_ids: number[]
  note?: string
}

export const applicationsApi = {
  leagues: () => api.get<JoinableLeague[]>('/applications/leagues'),
  mine: () => api.get<Application[]>('/applications/mine'),
  apply: (body: JoinRequest | { kind: 'leagues'; client_id: number; league_ids: number[]; note?: string }) =>
    api.post<Application>('/applications', body),
  withdraw: (id: number) => api.post<Application>(`/applications/${id}/withdraw`),

  // Admin
  list: (status = 'pending') => api.get<Application[]>('/applications', { params: { status } }),
  review: (id: number) => api.get<ApplicationReview>(`/applications/${id}`),
  approve: (id: number, body: {
    grants: { league_id: number; bbs_index: number; ftn_address: string }[]
    client_id?: string
    bbs_name?: string
    note?: string
  }) => api.post(`/applications/${id}/approve`, body),
  reject: (id: number, note: string) => api.post<Application>(`/applications/${id}/reject`, { note })
}

// Every BBS against every league: index and address in each
export const addressBookApi = {
  get: () => api.get('/address-book')
}

// Claim links, the sysop's side. Public: the link is the credential.
// GET only looks; POST is the claim, and hands back the secret once.
export const claimApi = {
  status: (token: string) =>
    api.get(`/claim/${token}`),

  claim: (token: string) =>
    api.post(`/claim/${token}`)
}

// Re-link links, the sysop's side. Public. Only looks: the link is used by
// signing in through it (authApi.ssoStartUrl with the token).
export const relinkApi = {
  status: (token: string) =>
    api.get(`/relink/${token}`)
}

// The audit log (admin only), newest first
// Golden images (admin only): what leagues' games are made from
export interface GameImageInfo {
  id: number
  dirname: string
  game_type: string
  version: string
  source: string | null
  made_from: string | null
  recipe: number | null
  created_at: string | null
  leagues: string[]
}

export interface ImagesList {
  images: GameImageInfo[]
  waiting: { name: string; size: number }[]
  folder: string
  fetch_from: string | null
  fetch_problems: string[]
}

export interface ImageImported {
  image: GameImageInfo
  created: boolean
}

export const imagesApi = {
  list: () => api.get<ImagesList>('/images'),

  upload: (file: File) => {
    const form = new FormData()
    form.append('file', file)
    return api.post<ImageImported>('/images/upload', form, {
      headers: { 'Content-Type': 'multipart/form-data' },
    })
  },

  importWaiting: (name: string) => api.post<ImageImported>('/images/import', { name }),

  fetch: (name: string) => api.post<ImageImported>('/images/fetch', { name }),

  check: (id: number) => api.post<{ dirname: string; problems: string[] }>(`/images/${id}/check`),

  // A plain link: the browser saves the archive as it comes, however large,
  // with the session cookie for the login. The hub names the file.
  downloadUrl: (id: number) => `${api.defaults.baseURL}/images/${id}/download`,

  remove: (id: number) => api.delete(`/images/${id}`),
}

export const auditApi = {
  list: (params: {
    target_type?: string
    target_id?: number
    action?: string
    before_id?: number
    limit?: number
  } = {}) =>
    api.get('/audit', { params })
}

// Leagues API functions
export interface SetupImage {
  id: number
  dirname: string
  game_type: string
  version: string
}

export interface NewLeagueForm {
  hub_index: number
  images: SetupImage[]  // newest first
  used_ids: string[]  // every league in use, as 015B: a number is unique within its game
  problems: string[]  // why Set Up cannot work on this hub
}

export interface SetupStarted {
  league_id: number
  full_id: string
  setup_id: number
}

// How long each board takes, per UTC day, in minutes (BRE, FE; #185).
export type TurnaroundMeasure = 'journey' | 'cycle' | 'pickup'

export interface TurnaroundDay {
  date: string
  median: number
  min: number
  max: number
  n: number
}

export interface TurnaroundSeries {
  bbs_index: number
  bbs_name: string | null
  n: number
  median: number | null
  dropped: number
  days: TurnaroundDay[]
}

export interface TurnaroundResponse {
  league_id: number
  measure: TurnaroundMeasure
  measure_label: string
  days: number
  ceiling_minutes: number
  series: TurnaroundSeries[]
}

export const leaguesApi = {
  list: () =>
    api.get('/leagues'),

  memberStatus: (id: number) =>
    api.get<LeagueStatusResponse>(`/leagues/${id}/member-status`),

  scores: (id: number) =>
    api.get<LeagueScoreFile[]>(`/leagues/${id}/scores`),

  turnaround: (id: number, measure: TurnaroundMeasure, days: number) =>
    api.get<TurnaroundResponse>(`/leagues/${id}/turnaround`, { params: { measure, days } }),

  get: (id: number) =>
    api.get(`/leagues/${id}`),

  create: (data: {
    league_id: string
    game_type: string
    name: string
    description?: string
    dosemu_path?: string
    game_executable?: string
    hub_fidonet_address?: string
    hub_routes_mail?: boolean
  }) =>
    api.post('/leagues', data),

  update: (id: number, data: {
    name?: string
    description?: string
    dosemu_path?: string
    game_executable?: string
    hub_fidonet_address?: string
    hub_routes_mail?: boolean
    recon_request?: boolean
    recon_request_minutes?: number
    ib_hub_relay?: boolean
    is_test?: boolean
    is_active?: boolean
  }) =>
    api.put(`/leagues/${id}`, data),

  delete: (id: number, confirmationName: string) =>
    api.delete(`/leagues/${id}`, { data: { confirmation_name: confirmationName } }),

  // New League: the form's choices, Set Up, and Set Up again after a failure.
  newLeagueForm: () =>
    api.get<NewLeagueForm>('/leagues/new'),

  setUp: (data: {
    league_id: string
    game_type: string
    name: string
    description?: string
    hub_fidonet_address?: string
    image_id?: number
  }) =>
    api.post<SetupStarted>('/leagues/setup', data),

  setUpAgain: (id: number, imageId?: number) =>
    api.post<SetupStarted>(`/leagues/${id}/setup`, { image_id: imageId ?? null }),

  addMember: (leagueId: number, data: {
    client_id: number
    bbs_index: number
    ftn_address_id: number
  }) =>
    api.post(`/leagues/${leagueId}/members`, data),

  removeMember: (leagueId: number, memberId: number) =>
    api.delete(`/leagues/${leagueId}/members/${memberId}`),

  // A plain link, not an axios call: the session cookie rides along and the
  // browser saves the file under the name the hub gives it.
  nodelistUrl: (leagueId: number) =>
    `${api.defaults.baseURL}/leagues/${leagueId}/nodelist`,

  // The same file as text, for showing in the page.
  // no-cache: opening or regenerating always revalidates the file.
  nodelistText: (leagueId: number) =>
    api.get<string>(`/leagues/${leagueId}/nodelist`, {
      responseType: 'text', transformResponse: (d) => d, headers: { 'Cache-Control': 'no-cache' },
    }),

  generateNodelist: (leagueId: number) =>
    api.post<{ filename: string, members: number, changed: boolean, warnings: string[] }>(
      `/leagues/${leagueId}/generate-nodelist`),

  runPreflight: (leagueId: number) =>
    api.post<LeagueGame>(`/leagues/${leagueId}/preflight`),

  sendReconRequest: (leagueId: number) =>
    api.post<{ message: string }>(`/leagues/${leagueId}/recon-request`),

  updateMember: (leagueId: number, membershipId: number, data: {
    bbs_index?: number
    ftn_address_id?: number
    board_key?: string
  }) =>
    api.patch(`/leagues/${leagueId}/members/${membershipId}`, data)
}

// Game reset: the form (every setting the game's reset editor offers, with
// its help) and the league's one draft. See backend/services/game_reset/.
export type ResetValue = number | string | boolean | null

export interface ResetField {
  id: string
  label: string
  page: number
  group: string
  kind: 'number' | 'choice' | 'toggle' | 'date' | 'text'
  default: ResetValue
  min: number | null
  max: number | null
  choices: { letter: string; name: string }[]
  interbbs: boolean
  advised_min: number | null // ours: below it the form warns but allows
  advised_reason: string | null
  note: string | null
  admin_note: string | null
  depends_on: [string, ResetValue] | null
  help_title: string
  help: string
}

export interface ResetDraft {
  id: number
  version: number
  settings: Record<string, ResetValue>
  warnings: { field: string; message: string }[]
  notes: string | null
  created_by: string | null
  created_at: string | null
  updated_by: string | null
  updated_at: string | null
}

export interface GameResetForm {
  league_id: number
  full_id: string
  game_type: string
  fields: ResetField[]
  defaults: Record<string, ResetValue>
  draft: ResetDraft | null
  last_applied: {
    id: number
    settings: Record<string, ResetValue>
    applied_by: string | null
    applied_at: string | null
    game_start: string | null
  } | null
  observed: {
    game_started_at: string | null
    protection_turns: number | null
    indiv_attacks: number | null
    lost_attack_days: number | null
    settings: Record<string, ResetValue> | null
    seen_at: string | null
  } | null
  under_way: ResetDetail | null
  hub_timezone: { name: string; utc_offset: string; today: string }
  game_state: 'provisioning' | 'installed' | 'ready' | 'failed' | null  // installed: the first reset
}

// One row of a league's reset history. `source` is 'observed' for a reset
// only seen in a Game Start packet, not performed from the console.
// A reset; or, for an Immortal Barons league, the console's other orders.
export type LeagueOrderKind = 'reset' | 'rules' | 'freeze' | 'thaw' | 'setup'

export interface ResetSummary {
  id: number
  kind: LeagueOrderKind
  status: 'applying' | 'applied' | 'failed'
  source: 'console' | 'observed'
  settings: Record<string, ResetValue>
  notes: string | null
  applied_by: string | null
  applied_at: string | null
  game_start: string | null
  ended: string | null
  error: string | null
  confirmed: boolean | null
  mismatches: string[]
}

export interface ResetDetail extends ResetSummary {
  progress: { stage: string; at: string }[]
  warnings: { field: string; message: string }[]
  transcript: string | null
  backup_path: string | null
  processing_run_id: number | null
  sent_config: Record<string, ResetValue | string[]> | null
  members: {
    bbs_index: string
    bbs_name: string | null
    filename: string
    packets: number
    downloaded_at: string | null
  }[]
}

export const gameResetApi = {
  form: (leagueId: number) =>
    api.get<GameResetForm>(`/leagues/${leagueId}/reset`),

  // `version` is the draft version being edited; leave it out for a new draft.
  // 409 means someone else saved in between; 422 lists each failing field.
  saveDraft: (leagueId: number, body: {
    settings: Record<string, ResetValue>
    notes?: string | null
    version?: number | null
  }) =>
    api.put<GameResetForm>(`/leagues/${leagueId}/reset/draft`, body),

  discardDraft: (leagueId: number) =>
    api.delete<GameResetForm>(`/leagues/${leagueId}/reset/draft`),

  // `confirm` is the league code typed by hand. 202 with the reset under way;
  // 409 when another is running or the draft changed, 422 when refused.
  perform: (leagueId: number, body: { version: number; confirm: string }) =>
    api.post<ResetDetail>(`/leagues/${leagueId}/reset/perform`, body),

  // Immortal Barons only: the draft's rules, sent without a reset.
  performRules: (leagueId: number, body: { version: number; confirm: string }) =>
    api.post<ResetDetail>(`/leagues/${leagueId}/rules/perform`, body),

  // Immortal Barons only. 409 when already frozen (or not frozen, to thaw).
  freeze: (leagueId: number, body: { confirm: string; message: string }) =>
    api.post<ResetDetail>(`/leagues/${leagueId}/freeze`, body),

  thaw: (leagueId: number, body: { confirm: string }) =>
    api.post<ResetDetail>(`/leagues/${leagueId}/thaw`, body),

  ibGame: (leagueId: number) =>
    api.get<IbGameState>(`/leagues/${leagueId}/ib-game`),

  // Admin: take a held packet out of the hub's game (#417). 409 while it runs.
  discardHeld: (leagueId: number, file: string) =>
    api.delete<{ file: string; kept_as: string }>(
      `/leagues/${leagueId}/ib-game/held/${encodeURIComponent(file)}`),

  // Admin: stop showing packets the hub's game ignored or refused (#417).
  dismissIgnored: (leagueId: number, packetIds: number[]) =>
    api.post<{ dismissed: number }>(`/leagues/${leagueId}/ignored/dismiss`, { packet_ids: packetIds }),

  history: (leagueId: number) =>
    api.get<ResetSummary[]>(`/leagues/${leagueId}/resets`),

  reset: (leagueId: number, resetId: number) =>
    api.get<ResetDetail>(`/leagues/${leagueId}/resets/${resetId}`)
}

// An Immortal Barons league as the hub, its Coordinator, sees it. The hub
// plays no part in the game.
export interface IbBoard {
  name: string
  bbs_index: number | null
  bbs_name: string | null
  last_packet: string | null
  version: string | null
  ruleset: string | null
  other_rules: boolean
  below_min: boolean
  protocol_held: boolean
  held_version: string | null
  ahead_of_hub: boolean
  behind_hub: boolean
  held: Record<string, number>
  round_trip_days: number | null
  round_trip_seen: string | null
  quiet_since: string | null
}

export interface IbHeldPacket {
  file: string
  reason: 'protocol' | 'rules' | 'signature' | 'unreadable'
  arrived: string | null
  expires: string | null
  from_board: string | null
  bbs_index: number | null
  type: string | null
  protocol: number | null
  ruleset: string | null
  version: string | null
}

export interface IbGameState {
  league_id: number
  full_id: string
  available: boolean
  saved: string | null
  started: string | null
  ruleset: string | null
  min_board_version: string | null
  hub_version: string | null
  hub_protocol: number | null
  frozen: boolean
  freeze_serial: number
  freeze_message: string | null
  frozen_at: string | null
  thawed_at: string | null
  quiet: number
  boards: IbBoard[]
  held: IbHeldPacket[]
  under_way: ResetDetail | null
}

// Processing API functions
export interface ProcessingRunFilters {
  limit?: number
  before_id?: number    // the last id of the page before: keyset paging
  league_id?: number
  status?: string       // "completed", "failed", "running"
  problems?: boolean    // failed, or packets unconsumed or quarantined
  days?: number         // omitted: all time
}

export interface ProcessingRunSummary {
  total: number
  completed: number
  failed: number
  running: number
  problems: number
  // Runs in the window that retention has counted by day only (#223).
  rolled_up: number
}

export const processingApi = {
  listRuns: (params: ProcessingRunFilters = {}) =>
    api.get('/processing/runs', { params }),

  summary: (params: { league_id?: number; days?: number } = {}) =>
    api.get<ProcessingRunSummary>('/processing/runs/summary', { params }),

  getRun: (id: number) =>
    api.get(`/processing/runs/${id}`),

  trigger: () =>
    api.post('/processing/trigger'),
}

// Movements API functions
//
// What the games said moved between nodes, read from each run's /DETAILED
// transcript. Descriptive rather than diagnostic: the hub reports the traffic
// and the sysop judges it.
export interface Movement {
  id: number
  processing_run_id: number | null
  league_id: number | null
  league_name: string | null
  occurred_at: string | null
  direction: 'in' | 'out'
  item_type: string
  src_node: number | null
  dst_node: number | null
  size_before: number | null
  size_after: number | null
  phase: string | null
}

export interface MovementSummary {
  since: string
  total: number
  runs: number
  by_type: Array<{ direction: string; item_type: string; count: number }>
  by_pair: Array<{ src_node: number | null; dst_node: number | null; count: number }>
  by_day: Array<{ day: string; count: number }>
  quiet_nodes: number[]
}

export interface MovementFilters {
  days?: number
  league_id?: number
  direction?: 'in' | 'out'
  item_type?: string
  node?: number
  limit?: number
}

export const movementsApi = {
  list: (params: MovementFilters = {}) =>
    api.get<Movement[]>('/movements/', { params }),

  forRun: (runId: number) =>
    api.get<Movement[]>('/movements/', { params: { run_id: runId } }),

  summary: (params: { days?: number; league_id?: number } = {}) =>
    api.get<MovementSummary>('/movements/summary', { params }),
}

// Attacks API functions
//
// Each BRE individual attack, followed through the hub by the ID its result
// echoes. Never carries unit counts: those are hidden game state.
export interface AttackHop {
  is_result: boolean
  packet_id: number
  filename: string
  source_bbs: number | null
  dest_bbs: number | null
  at_hub: string | null
  taken: string | null
  ignored?: boolean   // the hub's own game threw the packet away (#402)
}

export type AttackStage =
  | 'result delivered'
  | 'result awaiting pickup'
  | 'awaiting result'
  | 'attack awaiting pickup'
  | 'result ignored by the hub game'
  | 'attack ignored by the hub game'
  | 'relay not held'
  | 'not seen'

export interface AttackJourney {
  attack_id: string
  league_id: number
  league_name: string | null
  from_planet: number
  to_planet: number
  // Realm letters (none for an IB realm), and the names the hub knew them by
  // when it read the packets: who held the slot then, not now.
  attacker: string | null
  target: string | null
  attacker_name: string | null
  target_name: string | null
  attack_type: string | null
  launched: string | null
  resolved: string | null
  attack_at_hub: string | null
  attack_delivered: string | null
  result_at_hub: string | null
  result_delivered: string | null
  stage: AttackStage
  lost_attack_days: number
  mit_due_local: string | null
  mit_due: string | null
  attacker_clock_minutes: number | null
  rollover_after: string | null
  rollover_before: string | null
  unheld_relay_to: number | null
  mit: 'late' | 'possible' | 'overdue' | null
  // IB: the target's packets are held for their protocol, which stops the
  // timer; and the days left on it while it runs.
  paused?: boolean
  days_left?: number | null
  hops: AttackHop[]
}

export interface AttackFilters {
  days?: number
  league_id?: number
  planet?: number
  attack_id?: string
  mit?: 'late' | 'possible' | 'overdue' | 'any'
  limit?: number
}

// Admin only, fetched per attack on request: hidden game state.
export type AttackUnit = 'troopers' | 'jets' | 'tanks' | 'bombers'

export interface AttackForces {
  attack_id: string
  sent: Record<string, number>     // AttackUnit for BRE and IB; FE: unit_1..unit_3
  carriers: number | null      // BRE only
  resolved: boolean
  success: boolean | null
  regions_captured: number | null
  loss_percent: number | null
  lost: Record<string, number> | null
  returned: Record<string, number> | null
  defenders_destroyed: number | null
  outcome: string | null       // IB's verdict, e.g. "protected"
  objective: string | null     // FE: Capture Land, People or Resources
  gained: string | null        // FE: e.g. "15 acres"
}

export const attacksApi = {
  list: (params: AttackFilters = {}) =>
    api.get<AttackJourney[]>('/attacks/', { params }),
  forces: (attackId: string) =>
    api.get<AttackForces>(`/attacks/${attackId}/forces`),
}

// InterBBS traffic other than attacks
export interface TrafficEvent {
  key: string
  kind: string
  role: 'send' | 'result' | 'notice' | null
  from_planet: number
  to_planet: number
  from_letter: string | null
  to_letter: string | null
  from_name: string | null
  to_name: string | null
  stamp: string | null
  at_hub: string | null
  delivered: string | null
  stage: string
  revealable: boolean
  hops: AttackHop[]
}

// A send and its result, a Gooie from funding to its end, or one event.
export interface TrafficJourney {
  key: string
  league_id: number
  league_name: string | null
  kind: string
  from_planet: number
  to_planet: number
  from_letter: string | null
  to_letter: string | null
  from_name: string | null
  to_name: string | null
  recipients: string | null
  // A message's recipients by name, in order; null where the hub had not heard.
  recipient_names: (string | null)[] | null
  expects_result: boolean
  sent_at_hub: string | null
  sent_delivered: string | null
  result_kind: string | null
  result_at_hub: string | null
  result_delivered: string | null
  stage: string
  events: TrafficEvent[]
}

// Admin only, fetched per event on request: hidden game state.
export interface TrafficDetails {
  key: string
  kind: string
  details: Record<string, any>
}

export interface TrafficFilters {
  days?: number
  league_id?: number
  planet?: number
  limit?: number
}

export const trafficApi = {
  list: (params: TrafficFilters = {}) =>
    api.get<TrafficJourney[]>('/traffic/', { params }),
  details: (key: string) =>
    api.get<TrafficDetails>(`/traffic/${key}/details`),
}

// Alerts API functions
export const alertsApi = {
  list: () =>
    api.get('/alerts'),

  get: (id: number) =>
    api.get(`/alerts/${id}`),

  resolve: (id: number, notes?: string) =>
    api.post(`/alerts/${id}/resolve`, { notes }),

  unresolve: (id: number) =>
    api.post(`/alerts/${id}/unresolve`)
}

// Users API functions (admin only)
export const usersApi = {
  list: () =>
    api.get('/users'),

  get: (id: number) =>
    api.get(`/users/${id}`),

  create: (data: { username: string; password: string; is_admin?: boolean }) =>
    api.post('/users', data),

  update: (id: number, data: { username?: string; password?: string; is_admin?: boolean; is_active?: boolean }) =>
    api.put(`/users/${id}`, data),

  delete: (id: number) =>
    api.delete(`/users/${id}`),

  issueRelinkLink: (id: number) =>
    api.post(`/users/${id}/relink-link`),

  getRelinkLink: (id: number) =>
    api.get(`/users/${id}/relink-link`),

  unlink: (id: number) =>
    api.post(`/users/${id}/unlink`)
}

// System API functions — what build is running
export const systemApi = {
  version: () =>
    api.get('/system/version')
}
