import type { DailyAccount, DailyClaim } from '../api/client'

const RESULTS: Record<string, [string, string]> = {
  claimed: ['Claimed', 'status-succeeded'],
  already_claimed: ['Already claimed', 'status-succeeded'],
  needs_sign_in: ['Needs sign-in', 'status-needs_auth'],
  failed: ['Failed', 'status-failed'],
}

/** The label and style of a finished claim. */
export function dailyResult(claim: DailyClaim): [string, string] {
  return RESULTS[claim.result ?? ''] ?? ['Claiming', 'status-running']
}

export function needsDailySignIn(account: DailyAccount): boolean {
  return account.sign_in === 'never' || account.sign_in === 'needed'
}

/** Whether the last claim only asked for a sign-in that has been done since. */
export function isDailyClaimOutdated(account: DailyAccount): boolean {
  return account.last_claim?.result === 'needs_sign_in' && !needsDailySignIn(account)
}
