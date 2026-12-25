/** One job this session started that must be watched until it finishes (LC-1975). */
export type Job = {
  /** pr:o/r#N (the key its subscription uses), dispatch:<wf>, run:o/r:<wf|id> or bash:<cmd>. */
  key: string
  /** What the session did, for the block message. */
  what: string
  startedAt: number
  /** A check-in (send_later, ScheduleWakeup, Monitor, ...) made after the start holds it. */
  checkIn?: boolean
  /** How many turn ends this job has blocked. */
  blocks?: number
}

declare module 'claude-code' {
  interface PluginState {
    'unwatched-job-guard': { jobs: Job[]; subscribed: string[] }
  }
}
