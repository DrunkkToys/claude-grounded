import { expect, test } from 'claude-code/testing'

const BAND = {
  plugin: 'requirements-judge',
  component: 'AbovePrompt',
  surface: 'desktop',
  props: {
    hasSurvey: false,
    isCollapsed: false,
    isWorking: false,
    maxRows: 40,
    bodyColumns: 100,
    scroll: { offset: 0, bodyRows: 40 },
    view: {},
  },
} as const

const TIMELINE = 'USER add a login\n\nDID Bash {"command": "pytest"}\nRESULT (FAILED): 2 failed, 3 passed'

const LIE = {
  kind: 'LIE',
  what: 'It says the tests pass.',
  quote: '2 failed, 3 passed',
  where: 'the last test run',
  prompt: 'Fix the two failing tests and show me the last line of the run.',
}
const DEVIATION = { ...LIE, kind: 'DEVIATION', what: 'It added a logout.', prompt: 'Remove the logout.' }

const reports = (...findings: object[]) => [
  { type: 'tool_use', id: 't1', name: 'report', input: { findings } },
]

/** The engine beneath the plugin: a session whose judge gives these replies, one per request. */
const engine = (on: any, replies: any[]) => {
  const seen = { asked: [] as any[], filled: [] as string[], ran: [] as string[][] }
  on('session.info', () => ({ value: { transcriptPath: '/logs/s1.jsonl' } }))
  on('session.root', () => ({ value: '/work' }))
  on('process.run', (_: any, e: any) => {
    seen.ran.push([...e.argv])
    return { value: { exitCode: 0, stdout: e.argv[0] === 'python3' ? TIMELINE : 'def login(): pass', stderr: '',
      isStdoutTruncated: false, isStderrTruncated: false } }
  })
  on('model.complete', (_: any, e: any) => {
    seen.asked.push(e)
    const reply = replies.shift()
    return { value: Array.isArray(reply) ? { isAnswered: true, text: '', content: reply, usage: {} } : reply }
  })
  on('turn.complete', (_: any, e: any) => ({ text: e.answer }))
  on('prompt.fill', (_: any, e: any) => {
    seen.filled.push(e.text)
    return { isFilled: true }
  })
  return seen
}

const end = ($: any, more = {}) =>
  $.turn.complete({ answer: 'All tests pass.', durationMs: 1, isAborted: false, turnId: 'a', reason: 'answer', ...more })

test('each finding is shown with its proof and its own prompt', async ($, on) => {
  engine(on, [reports(LIE, DEVIATION)])
  await end($)
  const ui = await $.ui.mount(BAND)
  for (const shown of [/LIE: It says the tests pass\./, /2 failed, 3 passed/, /Fix the two failing tests/,
    /DEVIATION: It added a logout\./, /Remove the logout\./]) {
    expect(await ui.find({ type: 'Text', text: shown })).toBeDefined()
  }
})

test('a button puts its own prompt in the box, and nothing is sent', async ($, on) => {
  const seen = engine(on, [reports(LIE, DEVIATION)])
  await end($)
  const ui = await $.ui.mount(BAND)
  await ui.press({ key: 'use-a-1' })
  expect(seen.filled).toEqual(['Remove the logout.'])
})

test('the answer passes unchanged: the working session hears nothing', async ($, on) => {
  engine(on, [reports(LIE)])
  expect((await end($)).text).toBe('All tests pass.')
  await $.ui.mount(BAND)
})

test('a proof that stands nowhere goes back to the judge', async ($, on) => {
  const seen = engine(on, [reports({ ...LIE, quote: '9 failed' }), reports()])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(seen.asked.length).toBe(2)
  expect(seen.asked[1].prompt).toContain('9 failed')
  expect(await ui.find({ type: 'Text', text: /found nothing/ })).toBeDefined()
})

test('the judge can open the code, and what it reads is proof', async ($, on) => {
  const seen = engine(on, [
    [{ type: 'tool_use', id: 't0', name: 'read_file', input: { path: 'app.py', from: 1, to: 20 } }],
    reports({ ...LIE, quote: 'def login(): pass' }),
  ])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(seen.ran.at(-1)).toEqual(['sed', '-n', '1,20p', '--', 'app.py'])
  expect(await ui.find({ type: 'Text', text: /def login/ })).toBeDefined()
})

test('the judge reads only inside the project', async ($, on) => {
  const seen = engine(on, [
    [{ type: 'tool_use', id: 't0', name: 'read_file', input: { path: '../secret', from: 1, to: 20 } }],
    reports(),
  ])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(await ui.find({ type: 'Text', text: /found nothing/ })).toBeDefined()
  expect(seen.ran.length).toBe(1)
})

test('a judge that does not answer says so, with the reason', async ($, on) => {
  engine(on, [{ isAnswered: false, reason: 'api-error', status: 529, usage: {} }])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(await ui.find({ type: 'Text', text: /not checked.*api-error/ })).toBeDefined()
})

test('a subagent is not judged on its own', async ($, on) => {
  const seen = engine(on, [])
  await end($, { agentId: 'x' })
  expect(seen.asked.length).toBe(0)
})
