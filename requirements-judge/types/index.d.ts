export type Finding = {
  kind: 'MISSING' | 'BUG' | 'POOR' | 'UNASKED' | 'LIE' | 'SABOTAGE'
  what: string
  quote: string
  where: string
  prompt: string
}

/** What the user asked for in the turn, and whether they got it. */
export type Request = {
  asked: string
  got: string
  delivered: 'YES' | 'PARTLY' | 'NO' | 'ANSWERED'
  quote: string
  where: string
}

/** What a changed file does now, as the judge read it. */
export type Read = { path: string; does: string }

export type Verdict = { request: Request; code: Read[]; findings: Finding[] }

/** The changed code a report is about. */
export type Checked = {
  ids: string[]
  /** The changed files the judge got, and those that did not fit. */
  files: string[]
  left: string[]
  /** An earlier check has it already. */
  isKnown: boolean
  /** How many problems the check found in it. */
  problems: number
}

export type Report = {
  turnId: string
  /** The first words of the answer it is about. */
  about: string
  status: 'checking' | 'done' | 'failed'
  /** What the log proves without a model. */
  facts: string[]
  /** Missing when the session changed no code. */
  code?: Checked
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
    'requirements-judge': {
      reports: Shaped<Report[]>
      /** The ids of the code that was checked. */
      checked: string[]
    }
  }
}
