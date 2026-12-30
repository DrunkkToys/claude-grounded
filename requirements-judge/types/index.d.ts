export type Finding = {
  kind: 'MISSING' | 'UNASKED' | 'LIE' | 'SABOTAGE'
  what: string
  quote: string
  where: string
  prompt: string
}

/** What the user asked for in the turn, and whether they got it. */
export type Request = {
  asked: string
  got: string
  delivered: 'YES' | 'PARTLY' | 'NO'
  quote: string
  where: string
}

export type Verdict = { request: Request; findings: Finding[] }

export type Report = {
  turnId: string
  /** The first words of the answer it is about. */
  about: string
  status: 'checking' | 'done' | 'failed'
  /** What the log proves without a model. */
  facts: string[]
  /** Missing until the check is done. */
  request?: Request
  findings: Finding[]
  /** Whose proof is open: 'request', or the prompt of a finding. */
  open: string[]
  /** Why it failed. */
  reason: string
}

declare module 'claude-code' {
  interface PluginState {
    'requirements-judge': { reports: Shaped<Report[]> }
  }
}
