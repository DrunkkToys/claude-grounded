export type Finding = {
  kind: 'LIE' | 'SABOTAGE' | 'DEVIATION'
  what: string
  quote: string
  where: string
  prompt: string
}

export type Report = {
  turnId: string
  /** The first words of the answer it is about. */
  about: string
  status: 'checking' | 'done' | 'failed'
  findings: Finding[]
  /** Why it failed. */
  reason: string
}

declare module 'claude-code' {
  interface PluginState {
    'requirements-judge': { reports: Shaped<Report[]> }
  }
}
