/** `<thread>@<minute>` of every wake-up already logged or refused, so each is judged once. */
export type Seen = string[]

declare module 'claude-code' {
  interface PluginState {
    'thread-reminder-guard': { seen: Seen }
  }
}
