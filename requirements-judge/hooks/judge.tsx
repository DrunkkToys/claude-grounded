import { atom, read, update } from 'claude-code'
import type { EngineInterface, Register } from 'claude-code'

import type { Finding, Report } from '../types'
import { REPORT, SYSTEM, TOOLS } from './ask'

const ROUNDS = 12
const reports = atom({ plugin: 'requirements-judge', key: 'reports' } as const, [], { shape: 'reports-1' })

type Input = Record<string, any>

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

/** Asks the model until it reports findings whose quotes really stand in what it read. */
const judge = async ($: EngineInterface, answer: string): Promise<Finding[]> => {
  const { transcriptPath } = await $.session.info()
  const cwd = await $.session.root()
  const script = `${$.plugin.root}/scripts/judge.py`
  const { stdout, stderr } = await $.process.run(['python3', script, transcriptPath], { cwd })
  if (!stdout) {
    throw new Error(stderr || 'the session has no log')
  }
  let evidence = `${stdout}\n\nTHE ANSWER\n\n${answer}`
  const messages: any[] = [
    { role: 'user', content: [{ type: 'text', text: evidence, cache_control: { type: 'ephemeral' } }] },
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
        const findings: Finding[] = call.input.findings
        const unproven = findings.filter(one => !squeezed(evidence).includes(squeezed(one.quote)))
        if (unproven.length === 0) {
          return findings
        }
        const quotes = unproven.map(one => one.quote).join('\n')
        result = `These quotes stand nowhere in what you read. Copy the exact words, or leave the finding out, and report again:\n${quotes}`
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

const check = async ($: EngineInterface, turnId: string, answer: string) => {
  const report: Report = {
    turnId,
    about: answer.replace(/[*`#\s]+/g, ' ').trim().slice(0, 60),
    status: 'checking',
    findings: [],
    reason: '',
  }
  // What was shown during the whole last turn makes room; one still being checked stays.
  await update($, reports, list => [...list.filter(one => one.status === 'checking'), report])
  let end: Partial<Report>
  try {
    end = { status: 'done', findings: await judge($, answer) }
  } catch (error) {
    end = { status: 'failed', reason: error instanceof Error ? error.message : String(error) }
  }
  await update($, reports, list => list.map(one => (one.turnId === turnId ? { ...one, ...end } : one)))
}

const headline = (report: Report) => {
  if (report.status === 'checking') {
    return 'is checking this answer'
  }
  if (report.status === 'failed') {
    return `this answer was not checked: ${report.reason}`
  }
  return report.findings.length ? `found ${report.findings.length}. Only you see this.` : 'found nothing it can prove'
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
    const use = async (prompt: string) => {
      const { isFilled } = await $.prompt.fill({ text: prompt, mode: 'append' })
      if (!isFilled) {
        $.ui.toast('The prompt box did not take it. Copy the prompt from the report.')
      }
    }

    return (
      <Box flexDirection="column" gap={1}>
        {list.map(report => (
          <Box flexDirection="column" gap={1}>
            <Box gap={1} justifyContent="space-between">
              <Text bold={report.findings.length > 0} dimColor={report.findings.length === 0}>
                {`Judge: ${headline(report)} ("${report.about}")`}
              </Text>
              {report.status !== 'checking' && (
                <Button key={`hide-${report.turnId}`} label="Hide" onPress={() => hide(report.turnId)} />
              )}
            </Box>
            {report.findings.map((one, i) => (
              <Box flexDirection="column">
                <Text bold color="error">{`${i + 1}. ${one.kind}: ${one.what}`}</Text>
                <Text>{`Proof: "${one.quote}" (${one.where})`}</Text>
                <Text>{`Prompt to make it right: ${one.prompt}`}</Text>
                <Button
                  key={`use-${report.turnId}-${i}`}
                  label="Put this prompt in my box"
                  onPress={() => use(one.prompt)}
                />
              </Box>
            ))}
          </Box>
        ))}
      </Box>
    )
  })
}
