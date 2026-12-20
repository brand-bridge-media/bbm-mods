declare module 'claude-code' {
  interface PluginState {
    // Tracker issues ("bbm-work#12", lower-case repo) whose comments this session has read.
    'issue-read-before-write': { reads: string[] }
  }
}
