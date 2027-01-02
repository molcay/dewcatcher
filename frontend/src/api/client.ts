import { loginScreenSize } from '../lib/loginScreen'

export interface Health {
  status: string
  version: string
  database: string
  scheduler_running: boolean
}

export type AuthMethod = 'none' | 'session' | 'api_token'

export interface AuthStatus {
  auth_enabled: boolean
  authenticated: boolean
  /** Nobody has created the account yet. */
  setup_needed: boolean
  password_in_env: boolean
  username: string | null
  auth_method: AuthMethod | null
  session_expires_at: string | null
  csrf_header: string
}

export interface Store {
  id: string
  display_name: string
  enabled: boolean
  needs_auth: boolean
  last_run_at: string | null
  created_at: string
  updated_at: string
}

export type RunTrigger = 'manual' | 'scheduled' | 'post_login'
export type RunStatus = 'queued' | 'running' | 'succeeded' | 'needs_auth' | 'failed' | 'cancelled'

export interface RunStore {
  store_id: string
  status: RunStatus
}

export interface Run {
  id: string
  stores: RunStore[]
  trigger: RunTrigger
  status: RunStatus
  container_id: string | null
  exit_code: number | null
  error: string | null
  started_at: string | null
  finished_at: string | null
  created_at: string
}

export interface Schedule {
  /** Empty when stores only run by hand. */
  cron: string
  timezone: string
  next_run_at: string | null
}

export interface ClaimedItem {
  id: number
  store_id: string
  run_id: string | null
  title: string
  claimed_at: string
  notified_at: string | null
  raw_line: string | null
}

export type DropWorkerPlatform = 'twitch' | 'kick'
export type DropWorkerStatus = 'stopped' | 'starting' | 'running' | 'stopping' | 'failed'
export type DropWorkerDesiredState = 'running' | 'stopped'

export interface DropWorker {
  id: string
  name: string
  platform: DropWorkerPlatform
  container_id: string | null
  status: DropWorkerStatus
  desired_state: DropWorkerDesiredState
  last_error: string | null
  created_at: string
  updated_at: string
  docker_status: string
  running: boolean
  exit_code: number | null
  uptime_seconds: number | null
  memory_usage_bytes: number | null
  memory_limit_bytes: number | null
  web_page: { host_ip: string; port: number } | null
  /** The running container still uses older settings. */
  restart_needed: boolean
}

export interface MinerAccount {
  id: string
  platform: DropWorkerPlatform
  name: string
  enabled: boolean
  needs_login: boolean
  state: string
  channel: string | null
  current: { game: string; reward: string; minutes: number; required_minutes: number } | null
}

export interface MinerGame {
  id: string
  name: string
  campaigns: { platform: DropWorkerPlatform; name: string; ends_at: string | null }[]
  needs_link: { account_name: string; url: string | null }[]
}

export interface MinerDrop {
  name: string
  game: string
  platform: DropWorkerPlatform
  account_name: string
  claimed_at: string
  has_code: boolean
  code: string | null
}

export interface Miner {
  status: 'off' | 'running' | 'unavailable' | 'failed'
  error: string | null
  accounts: MinerAccount[]
  games: MinerGame[]
  drops: MinerDrop[]
  drop_total: number
}

export interface DailyClaim {
  id: string
  /** claimed, already_claimed, needs_sign_in or failed. Empty while it is going on. */
  result: string | null
  message: string
  started_at: string
  ended_at: string | null
  /** The day a scheduled claim was for. */
  scheduled_for: string | null
  has_screenshot: boolean
}

export interface DailyAccount {
  id: string
  label: string
  enabled: boolean
  /** never, saved, unclear or needed. */
  sign_in: string
  last_claim: DailyClaim | null
}

export interface DailySiteFields {
  name: string
  address: string
  button_kind: 'text' | 'css'
  button: string
  claimed_texts: string
  already_claimed_texts: string
  signed_out_texts: string
  extra_button: string
}

export interface DailySite extends DailySiteFields {
  id: string
  accounts: DailyAccount[]
}

export interface DailySignIn {
  id: string
  account_id: string
  expires_at: string
  status: 'starting' | 'open' | 'checking' | 'finished'
  outcome: 'saved' | 'needed' | 'unclear' | null
}

export interface DailyClaims {
  status: 'no_image' | 'off' | 'running' | 'unavailable' | 'failed'
  error: string | null
  sites: DailySite[]
  busy: { kind: 'sign_in' | 'claim'; account_id: string } | null
  sign_in: DailySignIn | null
  vpn: boolean
  /** Accounts that are next in a run that is going on. */
  waiting: string[]
  run_active: boolean
}

export interface TwitchCode {
  account_id: string
  user_code: string
  verification_url: string
  expires_at: string
}

export type AuthSessionStatus = 'starting' | 'active' | 'closing' | 'closed' | 'expired' | 'failed'

export interface AuthSession {
  id: string
  store_id: string
  container_id: string | null
  status: AuthSessionStatus
  created_at: string
  expires_at: string
  closed_at: string | null
  websockify_path: string
  vnc_password: string | null
}

export interface AuthSessionCloseResult extends AuthSession {
  verification_run_id: string | null
}

export interface NotificationChannel {
  name: 'ntfy' | 'discord' | 'webhook'
  configured: boolean
  description: string
}

export interface NotificationStatus {
  enabled: boolean
  active: boolean
  channels: NotificationChannel[]
  events: string[]
}

export interface NotificationDelivery {
  id: number
  event: string
  channel: 'ntfy' | 'discord' | 'webhook'
  store_id: string | null
  run_id: string | null
  title: string
  message: string
  status: 'sent' | 'failed'
  error: string | null
  created_at: string
}

export interface NotificationTestResult {
  total: number
  sent: number
  failed: number
  results: NotificationDelivery[]
}

export interface SettingValue {
  label: string
  value: boolean | string | null
  is_set: boolean
  secret: boolean
  saved: boolean
  unreadable: boolean
  default_is_set: boolean
  /** Only for a list of KEY=value lines: the names in it. */
  names?: string[] | null
}

/** Omitted keys stay unchanged; null restores the default from the file. */
export type SettingsUpdate = Record<string, boolean | string | null | undefined>

export type NotificationSettingKey =
  | 'notifications_enabled'
  | 'public_url'
  | 'ntfy_url'
  | 'ntfy_topic'
  | 'ntfy_token'
  | 'discord_webhook_url'
  | 'webhook_url'
  | 'webhook_token'

export interface NotificationSettings {
  editable: boolean
  fields: Record<NotificationSettingKey, SettingValue>
}

export interface SettingsSection {
  id: string
  title: string
  fields: Record<string, SettingValue>
}

export interface SectionedSettings {
  editable: boolean
  sections: SettingsSection[]
  /** A config file that was imported and can be deleted. */
  imported_file: string | null
}

export interface Paginated<T> {
  items: T[]
  total: number
  limit: number
  offset: number
}

export interface StoreUpdate {
  enabled?: boolean
}

export class ApiError extends Error {
  readonly status: number
  readonly detail: string

  constructor(status: number, detail: string) {
    super(detail)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
  }
}

type QueryValue = string | number | boolean | null | undefined

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS'])
const CSRF_HEADER_VALUE = '1'
let csrfHeaderName = 'X-Dewcatcher-CSRF'

function withQuery(path: string, params?: Record<string, QueryValue>): string {
  if (!params) return path
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value !== null && value !== undefined && value !== '') {
      search.set(key, String(value))
    }
  }
  const query = search.toString()
  return query ? `${path}?${query}` : path
}

function errorDetail(payload: unknown, status: number): string {
  if (payload && typeof payload === 'object' && 'detail' in payload) {
    const detail = (payload as { detail: unknown }).detail
    if (typeof detail === 'string') return detail
    if (Array.isArray(detail)) {
      const messages = detail
        .map((item) => {
          if (item && typeof item === 'object' && 'msg' in item) {
            return String((item as { msg: unknown }).msg)
          }
          return JSON.stringify(item)
        })
        .filter(Boolean)
      if (messages.length) return messages.join('; ')
    }
  }
  return `Request failed (${status})`
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const method = (init?.method ?? 'GET').toUpperCase()
  const headers = new Headers(init?.headers)
  headers.set('Accept', 'application/json')
  if (init?.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  if (!SAFE_METHODS.has(method) && !headers.has(csrfHeaderName)) {
    headers.set(csrfHeaderName, CSRF_HEADER_VALUE)
  }

  let response: Response
  try {
    response = await fetch(path, { credentials: 'same-origin', ...init, headers })
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err)
    throw new ApiError(0, `Network error: ${message}`)
  }

  const text = await response.text()
  let payload: unknown = null
  if (text) {
    try {
      payload = JSON.parse(text)
    } catch {
      payload = text
    }
  }
  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/api/auth/')) {
      window.dispatchEvent(new Event('dewcatcher:unauthorized'))
    }
    throw new ApiError(response.status, errorDetail(payload, response.status))
  }
  return payload as T
}

export function getHealth(): Promise<Health> {
  return request<Health>('/api/health')
}

export async function getAuthStatus(): Promise<AuthStatus> {
  const status = await request<AuthStatus>('/api/auth/status')
  if (status.csrf_header) csrfHeaderName = status.csrf_header
  return status
}

export function login(username: string, password: string): Promise<AuthStatus> {
  return request<AuthStatus>('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  })
}

/** Creates the account on the first visit, and signs in to it. */
export function setUpAccount(username: string, password: string): Promise<AuthStatus> {
  return request<AuthStatus>('/api/auth/setup', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  })
}

export function changePassword(current: string, replacement: string): Promise<AuthStatus> {
  return request<AuthStatus>('/api/auth/password', {
    method: 'POST',
    body: JSON.stringify({ current_password: current, new_password: replacement }),
  })
}

export function logout(): Promise<AuthStatus> {
  return request<AuthStatus>('/api/auth/logout', { method: 'POST' })
}

export async function listStores(): Promise<Store[]> {
  const data = await request<Paginated<Store>>(withQuery('/api/stores', { limit: 200 }))
  return data.items
}

export function getStore(storeId: string): Promise<Store> {
  return request<Store>(`/api/stores/${encodeURIComponent(storeId)}`)
}

export function updateStore(storeId: string, payload: StoreUpdate): Promise<Store> {
  return request<Store>(`/api/stores/${encodeURIComponent(storeId)}`, {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export function startStoreLogin(storeId: string): Promise<AuthSession> {
  return request<AuthSession>(`/api/stores/${encodeURIComponent(storeId)}/login`, {
    method: 'POST',
    body: JSON.stringify(loginScreenSize()),
  })
}

export function listAuthSessions(params?: {
  store_id?: string
  status?: AuthSessionStatus
  limit?: number
  offset?: number
}): Promise<Paginated<AuthSession>> {
  return request<Paginated<AuthSession>>(withQuery('/api/auth-sessions', params))
}

export function getAuthSession(sessionId: string): Promise<AuthSession> {
  return request<AuthSession>(`/api/auth-sessions/${encodeURIComponent(sessionId)}`)
}

export function closeAuthSession(sessionId: string): Promise<AuthSessionCloseResult> {
  return request<AuthSessionCloseResult>(`/api/auth-sessions/${encodeURIComponent(sessionId)}`, {
    method: 'DELETE',
  })
}

export function listRuns(params?: {
  store_id?: string
  status?: RunStatus
  limit?: number
  offset?: number
}): Promise<Paginated<Run>> {
  return request<Paginated<Run>>(withQuery('/api/runs', params))
}

export function getRun(runId: string): Promise<Run> {
  return request<Run>(`/api/runs/${encodeURIComponent(runId)}`)
}

/** Run the given stores, or every enabled one. */
export function startRun(storeIds?: string[]): Promise<Run> {
  return request<Run>('/api/runs', {
    method: 'POST',
    body: JSON.stringify(storeIds ? { store_ids: storeIds } : {}),
  })
}

export function cancelRun(runId: string): Promise<Run> {
  return request<Run>(`/api/runs/${encodeURIComponent(runId)}/cancel`, { method: 'POST' })
}

export function getSchedule(): Promise<Schedule> {
  return request<Schedule>('/api/schedule')
}

export function updateSchedule(payload: { cron?: string; timezone?: string }): Promise<Schedule> {
  return request<Schedule>('/api/schedule', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export function runLogsUrl(runId: string): string {
  return `/api/runs/${encodeURIComponent(runId)}/logs`
}

export function listClaimedItems(params?: {
  store_id?: string
  run_id?: string
  notified?: boolean
  limit?: number
  offset?: number
}): Promise<Paginated<ClaimedItem>> {
  return request<Paginated<ClaimedItem>>(withQuery('/api/claimed-items', params))
}

export function listDropWorkers(params?: {
  platform?: DropWorkerPlatform
  status?: DropWorkerStatus
  limit?: number
  offset?: number
}): Promise<Paginated<DropWorker>> {
  return request<Paginated<DropWorker>>(withQuery('/api/drop-workers', params))
}

export function getDropWorker(workerId: string): Promise<DropWorker> {
  return request<DropWorker>(`/api/drop-workers/${encodeURIComponent(workerId)}`)
}

export function startDropWorker(workerId: string): Promise<DropWorker> {
  return request<DropWorker>(`/api/drop-workers/${encodeURIComponent(workerId)}/start`, {
    method: 'POST',
  })
}

export function stopDropWorker(workerId: string): Promise<DropWorker> {
  return request<DropWorker>(`/api/drop-workers/${encodeURIComponent(workerId)}/stop`, {
    method: 'POST',
  })
}

export function restartDropWorker(workerId: string): Promise<DropWorker> {
  return request<DropWorker>(`/api/drop-workers/${encodeURIComponent(workerId)}/restart`, {
    method: 'POST',
  })
}

const MINER = '/api/miner'

function send<T = void>(method: string, path: string, body?: unknown): Promise<T> {
  return request<T>(path, {
    method,
    body: body === undefined ? undefined : JSON.stringify(body),
  })
}

const DAILY = '/api/daily-claims'

const part = encodeURIComponent

export function getDailyClaims(): Promise<DailyClaims> {
  return request<DailyClaims>(DAILY)
}

export function startDailyClaimer(): Promise<void> {
  return send('POST', `${DAILY}/start`)
}

export function stopDailyClaimer(): Promise<void> {
  return send('POST', `${DAILY}/stop`)
}

/** Without an id, this adds a new site. */
export function saveDailySite(fields: DailySiteFields, siteId?: string): Promise<void> {
  return siteId
    ? send('PUT', `${DAILY}/sites/${part(siteId)}`, fields)
    : send('POST', `${DAILY}/sites`, fields)
}

export function deleteDailySite(siteId: string): Promise<void> {
  return send('DELETE', `${DAILY}/sites/${part(siteId)}`)
}

export function addDailyAccount(siteId: string, label: string): Promise<void> {
  return send('POST', `${DAILY}/sites/${part(siteId)}/accounts`, { label })
}

export function updateDailyAccount(accountId: string, label: string, enabled: boolean): Promise<void> {
  return send('PUT', `${DAILY}/accounts/${part(accountId)}`, { label, enabled })
}

export function deleteDailyAccount(accountId: string): Promise<void> {
  return send('DELETE', `${DAILY}/accounts/${part(accountId)}`)
}

/** Without an account id, this claims for every account. */
export function claimDaily(accountId?: string): Promise<void> {
  return send('POST', accountId ? `${DAILY}/accounts/${part(accountId)}/claim` : `${DAILY}/run`)
}

export function getDailyHistory(
  accountId: string,
  skip: number,
): Promise<{ claims: DailyClaim[]; more: boolean }> {
  return request(withQuery(`${DAILY}/accounts/${part(accountId)}/claims`, { skip }))
}

export function dailyScreenshotUrl(claimId: string): string {
  return `${DAILY}/claims/${part(claimId)}/screenshot`
}

export function startDailySignIn(
  accountId: string,
  size: { width: number; height: number },
): Promise<DailySignIn> {
  return send('POST', `${DAILY}/accounts/${part(accountId)}/sign-in`, size)
}

export function finishDailySignIn(signInId: string): Promise<void> {
  return send('POST', `${DAILY}/sign-ins/${part(signInId)}/done`)
}

export function getMiner(): Promise<Miner> {
  return request<Miner>(MINER)
}

export function startMiner(): Promise<void> {
  return send('POST', `${MINER}/start`)
}

export function stopMiner(): Promise<void> {
  return send('POST', `${MINER}/stop`)
}

/** Without an account id, this adds a new account. */
export function startTwitchCode(accountId: string | null): Promise<TwitchCode> {
  return send('POST', `${MINER}/twitch/code`, { account_id: accountId })
}

export function getTwitchCodeStatus(accountId: string): Promise<{ status: string }> {
  return request(`${MINER}/twitch/code/${encodeURIComponent(accountId)}`)
}

export function importTwitchCookies(cookiesJar: string, accountId: string | null): Promise<void> {
  return send('POST', `${MINER}/twitch/import`, {
    cookies_jar: cookiesJar,
    account_id: accountId,
  })
}

export function saveKickCookies(
  cookiesTxt: string,
  accountId: string | null,
): Promise<{ verified: boolean }> {
  return send('POST', `${MINER}/kick/cookies`, { cookies_txt: cookiesTxt, account_id: accountId })
}

export function setMinerAccountEnabled(accountId: string, enabled: boolean): Promise<void> {
  return send('PATCH', `${MINER}/accounts/${encodeURIComponent(accountId)}`, { enabled })
}

export function removeMinerAccount(accountId: string): Promise<void> {
  return send('DELETE', `${MINER}/accounts/${encodeURIComponent(accountId)}`)
}

export function searchMinerGames(query: string): Promise<string[]> {
  return request<string[]>(withQuery(`${MINER}/games/search`, { q: query }))
}

export function addMinerGame(name: string): Promise<void> {
  return send('POST', `${MINER}/games`, { name })
}

/** Replaces the list. The first game has the highest priority. */
export function setMinerGames(ids: string[]): Promise<void> {
  return send('PUT', `${MINER}/games`, { ids })
}

export function getNotificationStatus(): Promise<NotificationStatus> {
  return request<NotificationStatus>('/api/notifications/status')
}

export function listNotificationDeliveries(params?: {
  event?: string
  channel?: string
  status?: 'sent' | 'failed'
  limit?: number
  offset?: number
}): Promise<Paginated<NotificationDelivery>> {
  return request<Paginated<NotificationDelivery>>(withQuery('/api/notifications/deliveries', params))
}

export function sendTestNotification(): Promise<NotificationTestResult> {
  return request<NotificationTestResult>('/api/notifications/test', {
    method: 'POST',
  })
}

export function getNotificationSettings(): Promise<NotificationSettings> {
  return request<NotificationSettings>('/api/settings/notifications')
}

export function updateNotificationSettings(
  payload: SettingsUpdate,
): Promise<NotificationSettings> {
  return request<NotificationSettings>('/api/settings/notifications', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export function getDropWorkerSettings(): Promise<SectionedSettings> {
  return request<SectionedSettings>('/api/settings/drop-workers')
}

export function updateDropWorkerSettings(payload: SettingsUpdate): Promise<SectionedSettings> {
  return request<SectionedSettings>('/api/settings/drop-workers', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}

export function getFgcSettings(): Promise<SectionedSettings> {
  return request<SectionedSettings>('/api/settings/fgc')
}

export function updateFgcSettings(payload: SettingsUpdate): Promise<SectionedSettings> {
  return request<SectionedSettings>('/api/settings/fgc', {
    method: 'PATCH',
    body: JSON.stringify(payload),
  })
}
