import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Finding, Report, Request, Verdict } from '../types'
import { REPORT, SYSTEM, TOOLS } from './ask'

const ROUNDS = 12
const reports = atom({ plugin: 'requirements-judge', key: 'reports' } as const, [], { shape: 'reports-2' })

const KINDS: Record<Finding['kind'], string> = {
  MISSING: 'Something you asked for is missing or wrong',
  UNASKED: 'Claude did something you did not ask for',
  LIE: 'Claude said something false',
  SABOTAGE: 'Claude worked against you',
}
const DELIVERED: Record<Request['delivered'], string> = { YES: 'All of it.', PARTLY: 'Not all of it.', NO: 'No.' }

type Input = Record<string, any>
/** What scripts/judge.py prints. */
type Session = { earlier: string; turn: string; facts: string[] }

/** The command behind a tool of the judge, or undefined for one that leaves the project or could write. */
const commandOf = (tool: string, input: Input): string[] | undefined => {
  const path = String(input.path)
  if (path.startsWith('/') || path.split('/').includes('..') || String(input.revision ?? '').startsWith('-')) {
    return undefined
  }
  if (tool === 'read_file') {
    const from = Math.max(1, Math.trunc(Number(input.from)) || 1)
    const to = Math.min(from + 400, Math.trunc(Number(input.to)) || from + 200)
    return ['sed', '-n', `${from},${to}p`, '--', path]
  }
  if (tool === 'search') {
    return ['grep', '-rnIE', '-m', '20', '--exclude-dir=.git', '-e', String(input.pattern), '--', path]
  }
  if (!['log', 'show', 'diff'].includes(input.command)) {
    return undefined
  }
  const how = input.command === 'log' ? ['-20', '--stat'] : ['--no-ext-diff', '--no-textconv']
  return ['git', '--no-pager', input.command, ...how, ...(input.revision ? [input.revision] : []), '--', path]
}

const look = async ($: EngineInterface, cwd: string, tool: string, input: Input) => {
  const argv = commandOf(tool, input)
  if (!argv) {
    return 'Only paths inside the project, relative to it, can be read.'
  }
  try {
    const { stdout, stderr } = await $.process.run(argv, { cwd, timeoutMs: 20_000 })
    return (stdout || stderr || '(nothing)').slice(0, 20_000)
  } catch (error) {
    return `It did not run: ${error}`
  }
}

const squeezed = (text: string) => text.replace(/[\s\\]+/g, ' ').trim()

const readSession = async ($: EngineInterface): Promise<Session> => {
  const { transcriptPath } = await $.session.info()
  const script = `${$.plugin.root}/scripts/judge.py`
  const { stdout, stderr } = await $.process.run(['python3', script, transcriptPath], { cwd: await $.session.root() })
  if (!stdout) {
    throw new Error(stderr || 'the session has no log')
  }
  return JSON.parse(stdout)
}

/** Asks the model until every quote of its report really stands in this turn or in a file it opened. */
const judge = async ($: EngineInterface, session: Session, answer: string): Promise<Verdict> => {
  const cwd = await $.session.root()
  let evidence = `${session.turn}\n\nTHE FACTS OF THIS TURN\n\n${session.facts.join('\n')}\n\nTHE ANSWER\n\n${answer}`
  const text = `${session.earlier}\n\n${evidence}`
  const messages: any[] = [
    { role: 'user', content: [{ type: 'text', text, cache_control: { type: 'ephemeral' } }] },
  ]
  for (let round = 1; round <= ROUNDS; round++) {
    const reply = await $.model.complete({
      model: 'opus',
      system: SYSTEM,
      prompt: messages,
      tools: round < ROUNDS ? TOOLS : [REPORT],
      thinking: true,
      maxTokens: 16_000,
      timeoutMs: 180_000,
    })
    if (!reply.isAnswered) {
      throw new Error(reply.reason)
    }
    const content: any[] = reply.content ?? []
    const results: any[] = []
    for (const call of content.filter(block => block.type === 'tool_use')) {
      let result: string
      if (call.name === 'report') {
        const { request, findings }: Verdict = call.input
        const read = squeezed(evidence)
        const claims = [{ what: request.got, quote: request.quote }, ...findings]
        const unproven = claims.filter(one => !squeezed(one.quote) || !read.includes(squeezed(one.quote)))
        if (unproven.length === 0) {
          return { request, findings }
        }
        const list = unproven.map(one => `${one.what} Quote: "${one.quote}"`).join('\n')
        result = `These quotes do not stand in this turn, nor in a file you opened. Copy the exact words, or leave the finding out, and report again:\n${list}`
      } else {
        result = await look($, cwd, call.name, call.input)
        evidence += `\n${result}`
      }
      results.push({ type: 'tool_result', tool_use_id: call.id, content: result })
    }
    messages.push(
      { role: 'assistant', content: content.length ? content : [{ type: 'text', text: '(nothing)' }] },
      { role: 'user', content: results.length ? results : [{ type: 'text', text: 'End with a call of report.' }] },
    )
  }
  throw new Error('it ended without a report')
}

const change = ($: EngineInterface, turnId: string, to: (report: Report) => Partial<Report>) =>
  update($, reports, list => list.map(one => (one.turnId === turnId ? { ...one, ...to(one) } : one)))

const check = async ($: EngineInterface, turnId: string, answer: string) => {
  const report: Report = {
    turnId,
    about: answer.replace(/[*`#\s]+/g, ' ').trim().slice(0, 60),
    status: 'checking',
    facts: [],
    findings: [],
    open: [],
    reason: '',
  }
  // Findings stay until the user uses or hides them: the app starts turns of its own, right after one the user is reading about.
  await update($, reports, list => [report, ...list.filter(one => one.status === 'checking' || one.findings.length > 0)])
  try {
    const session = await readSession($)
    await change($, turnId, () => ({ facts: session.facts }))
    const verdict = await judge($, session, answer)
    await change($, turnId, () => ({ status: 'done', ...verdict }))
  } catch (error) {
    const reason = error instanceof Error ? error.message : String(error)
    await change($, turnId, () => ({ status: 'failed', reason }))
  }
}

const headline = (report: Report) => {
  if (report.status === 'checking') {
    return `Judge: checking the answer "${report.about}"`
  }
  if (report.status === 'failed') {
    return `Judge: the answer "${report.about}" was not checked: ${report.reason}`
  }
  return `Judge: about the answer "${report.about}" (only you see this)`
}

export const register: Register = on => {
  on('session.start', async ($, e, next) => {
    // A check does not outlive the module that ran it.
    await update($, reports, list => list.filter(one => one.status !== 'checking'))
    return next(e)
  })

  on('turn.complete', ($, e, next) => {
    if (e.agentId === undefined) {
      void check($, e.turnId, e.answer) // the user does not wait for it
    }
    return next(e)
  })

  on('ui.render', { component: 'AbovePrompt' }, async ($, e, next) => {
    const list = await read($, reports)
    if (e.props.hasSurvey || list.length === 0) {
      return next(e)
    }
    const { Box, Button, Text } = $.ui.resolve(e)
    const hide = (turnId: string) => update($, reports, all => all.filter(one => one.turnId !== turnId))
    const toggle = (turnId: string, id: string) =>
      change($, turnId, ({ open }) => ({ open: open.includes(id) ? open.filter(one => one !== id) : [...open, id] }))
    const use = async ({ turnId, findings }: Report, used: Finding) => {
      const { isFilled } = await $.prompt.fill({ text: used.prompt, mode: 'append' })
      if (!isFilled) {
        await change($, turnId, ({ open }) => ({ open: [...open, used.prompt] }))
        $.ui.toast('The message box did not take it. Copy the prompt from the report.')
        return
      }
      const left = (all: Finding[]) => all.filter(one => one.prompt !== used.prompt)
      if (left(findings).length === 0) {
        await hide(turnId)
        return
      }
      await change($, turnId, one => ({ findings: left(one.findings) }))
    }

    return (
      <Box flexDirection="column" gap={1}>
        {list.map(report => (
          <Box flexDirection="column" gap={1}>
            <Box gap={1} justifyContent="space-between">
              <Text bold={report.findings.length > 0} dimColor={report.findings.length === 0}>
                {headline(report)}
              </Text>
              {report.status !== 'checking' && (
                <Button key={`hide-${report.turnId}`} label="Hide" onPress={() => hide(report.turnId)} />
              )}
            </Box>
            {report.request && (
              <Box flexDirection="column">
                <Text>{`You asked: ${report.request.asked}`}</Text>
                <Text bold>{`You got: ${DELIVERED[report.request.delivered]} ${report.request.got}`}</Text>
                {report.open.includes('request') && (
                  <Text dimColor>{`Proof: "${report.request.quote}" (${report.request.where})`}</Text>
                )}
                <Button
                  key={`proof-${report.turnId}-request`}
                  label={report.open.includes('request') ? 'Hide proof' : 'Show proof'}
                  onPress={() => toggle(report.turnId, 'request')}
                />
              </Box>
            )}
            {report.facts.length > 0 && <Text>{`What the log shows: ${report.facts.join(' · ')}`}</Text>}
            {report.status === 'done' && report.findings.length === 0 && (
              <Text dimColor>Nothing to fix that can be proven.</Text>
            )}
            {report.findings.map((one, i) => (
              <Box flexDirection="column">
                <Text bold color="error">{`${i + 1}. ${KINDS[one.kind]}: ${one.what}`}</Text>
                {report.open.includes(one.prompt) && (
                  <Box flexDirection="column">
                    <Text dimColor>{`Proof: "${one.quote}" (${one.where})`}</Text>
                    <Text dimColor>{`Prompt: ${one.prompt}`}</Text>
                  </Box>
                )}
                <Box gap={1}>
                  <Button key={`use-${report.turnId}-${i}`} label="Fix this" onPress={() => use(report, one)} />
                  <Button
                    key={`proof-${report.turnId}-${i}`}
                    label={report.open.includes(one.prompt) ? 'Hide proof' : 'Show proof'}
                    onPress={() => toggle(report.turnId, one.prompt)}
                  />
                </Box>
              </Box>
            ))}
          </Box>
        ))}
      </Box>
    )
  })
}
