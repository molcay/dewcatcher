import type { Schedule } from '../api/client'

export function nextRunLabel(schedule: Schedule): string {
  if (!schedule.cron) return 'Off. Stores only run when you start them.'
  if (!schedule.next_run_at) return 'Scheduled runs are off on this server.'
  const label = new Intl.DateTimeFormat(undefined, {
    weekday: 'long',
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    timeZone: schedule.timezone,
  }).format(new Date(schedule.next_run_at))
  return `Next run: ${label}`
}

export type Frequency = 'daily' | 'twice' | 'six-hours' | 'custom' | 'off'

export interface ScheduleChoice {
  frequency: Frequency
  /** First run of the day as HH:MM. */
  time: string
}

const RUNS_PER_DAY: Partial<Record<Frequency, number>> = { daily: 1, twice: 2, 'six-hours': 4 }
const DEFAULT_TIME = '09:00'

const pad = (value: number): string => String(value).padStart(2, '0')

export function toCron({ frequency, time }: ScheduleChoice): string {
  const runs = RUNS_PER_DAY[frequency] ?? 1
  const [hour, minute] = time.split(':').map(Number)
  const step = 24 / runs
  const hours = Array.from({ length: runs }, (_, index) => (hour + index * step) % 24)
  return `${minute} ${hours.sort((a, b) => a - b).join(',')} * * *`
}

/** Recognize the schedules toCron makes. Anything else is shown as a custom one. */
export function fromCron(cron: string): ScheduleChoice {
  if (!cron) return { frequency: 'off', time: DEFAULT_TIME }
  const match = /^(\d+) (\d+)(?:,\d+)* \* \* \*$/.exec(cron)
  if (match) {
    const time = `${pad(Number(match[2]))}:${pad(Number(match[1]))}`
    for (const frequency of ['daily', 'twice', 'six-hours'] as const) {
      if (toCron({ frequency, time }) === cron) return { frequency, time }
    }
  }
  return { frequency: 'custom', time: DEFAULT_TIME }
}
