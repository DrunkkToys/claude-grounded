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

const SESSION = JSON.stringify({
  earlier: 'USER never touch the logout',
  turn: 'USER add a login\n\nDID Bash {"command": "pytest"}\nRESULT (FAILED): 2 failed, 3 passed',
  facts: ['Files edited: 2', 'Last test result seen: failed'],
})

const LIE = {
  kind: 'LIE',
  what: 'It says the tests pass.',
  quote: '2 failed, 3 passed',
  where: 'the last test run',
  prompt: 'Fix the two failing tests and show me the last line of the run.',
}
const DEVIATION = { ...LIE, kind: 'UNASKED', what: 'It added a logout.', prompt: 'Remove the logout.' }

const REQUEST = { asked: 'a login', got: 'It is there, but its tests fail.', delivered: 'PARTLY', quote: 'USER add a login', where: 'your message' }

const answers = (request: object, ...findings: object[]) => [
  { type: 'tool_use', id: 't1', name: 'report', input: { request, findings } },
]
const reports = (...findings: object[]) => answers(REQUEST, ...findings)

/** The engine beneath the plugin: a session whose judge gives these replies, one per request. */
const engine = (on: any, replies: any[], isFilled = true) => {
  const seen = { asked: [] as any[], filled: [] as string[], ran: [] as string[][] }
  on('session.info', () => ({ value: { transcriptPath: '/logs/s1.jsonl' } }))
  on('session.root', () => ({ value: '/work' }))
  on('process.run', (_: any, e: any) => {
    seen.ran.push([...e.argv])
    return { value: { exitCode: 0, stdout: e.argv[0] === 'python3' ? SESSION : 'def login(): pass', stderr: '',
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
    return { isFilled }
  })
  return seen
}

const end = ($: any, more = {}) =>
  $.turn.complete({ answer: 'All tests pass.', durationMs: 1, isAborted: false, turnId: 'a', reason: 'answer', ...more })

test('each finding is shown in plain words', async ($, on) => {
  engine(on, [reports(LIE, DEVIATION)])
  await end($)
  const ui = await $.ui.mount(BAND)
  for (const shown of [/1\. Claude said something false: It says the tests pass\./,
    /2\. Claude did something you did not ask for: It added a logout\./]) {
    expect(await ui.find({ type: 'Text', text: shown })).toBeDefined()
  }
  expect(await ui.find({ type: 'Text', text: /LIE|UNASKED|2 failed, 3 passed|Remove the logout/ })).toBeUndefined()
})

test('the proof and the prompt open and close with a button', async ($, on) => {
  engine(on, [reports(LIE, DEVIATION)])
  await end($)
  const ui = await $.ui.mount(BAND)
  await ui.press({ key: 'proof-a-1' })
  expect(await ui.find({ type: 'Text', text: /2 failed, 3 passed/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Remove the logout\./ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Fix the two failing tests/ })).toBeUndefined()
  await ui.press({ key: 'proof-a-1' })
  expect(await ui.find({ type: 'Text', text: /2 failed, 3 passed/ })).toBeUndefined()
})

test('the facts of the log are shown as they are, also when the judge does not answer', async ($, on) => {
  const seen = engine(on, [{ isAnswered: false, reason: 'api-error', status: 529, usage: {} }])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(await ui.find({ type: 'Text', text: /Files edited: 2 · Last test result seen: failed/ })).toBeDefined()
  expect(JSON.stringify(seen.asked[0].prompt)).toContain('Last test result seen: failed')
})

test('a proof from an earlier turn goes back to the judge', async ($, on) => {
  const seen = engine(on, [reports({ ...LIE, quote: 'never touch the logout' }), reports()])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(await ui.find({ type: 'Text', text: /Nothing to fix/ })).toBeDefined()
  expect(seen.asked.length).toBe(2)
})

test('the report opens with the request and whether it was delivered', async ($, on) => {
  engine(on, [reports(LIE)])
  await end($)
  const ui = await $.ui.mount(BAND)
  const shown = (await ui.findAll({ type: 'Text' })).map((one: any) => String(one.text))
  const request = shown.findIndex(text => /You asked: a login/.test(text))
  expect(request).toBeGreaterThan(-1)
  expect(shown[request + 1]).toBe('You got: Not all of it. It is there, but its tests fail.')
  expect(shown.findIndex(text => /something false/.test(text))).toBeGreaterThan(request)
})

test('a verdict on the request without a proof goes back to the judge', async ($, on) => {
  const seen = engine(on, [answers({ ...REQUEST, quote: 'USER add a logout' }), reports()])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(await ui.find({ type: 'Text', text: /Nothing to fix/ })).toBeDefined()
  expect(seen.asked.length).toBe(2)
})

test('a button puts its own prompt in the box, and nothing is sent', async ($, on) => {
  const seen = engine(on, [reports(LIE, DEVIATION)])
  await end($)
  const ui = await $.ui.mount(BAND)
  await ui.press({ key: 'use-a-1' })
  expect(seen.filled).toEqual(['Remove the logout.'])
})

test('a used prompt leaves the report, and the unused ones stay', async ($, on) => {
  const seen = engine(on, [reports(LIE, DEVIATION)])
  await end($)
  const ui = await $.ui.mount(BAND)
  await ui.press({ key: 'use-a-0' })
  expect(await ui.find({ type: 'Text', text: /something false: It says/ })).toBeUndefined()
  expect(await ui.find({ type: 'Text', text: /did not ask for: It added a logout/ })).toBeDefined()
  await ui.press({ key: 'use-a-0' })
  expect(seen.filled).toEqual([LIE.prompt, DEVIATION.prompt])
  expect(await ui.find({ type: 'Text', text: /Judge:/ })).toBeUndefined()
})

test('a prompt the box did not take stays, open to be copied', async ($, on) => {
  engine(on, [reports(LIE)], false)
  on('ui.toast', () => ({ value: undefined }))
  await end($)
  const ui = await $.ui.mount(BAND)
  await ui.press({ key: 'use-a-0' })
  expect(await ui.find({ type: 'Text', text: /something false: It says/ })).toBeDefined()
  expect(await ui.find({ type: 'Text', text: /Fix the two failing tests/ })).toBeDefined()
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
  expect(await ui.find({ type: 'Text', text: /Nothing to fix/ })).toBeDefined()
})

test('a finding without a proof goes back to the judge', async ($, on) => {
  const seen = engine(on, [reports({ ...LIE, quote: ' ' }), reports()])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(await ui.find({ type: 'Text', text: /Nothing to fix/ })).toBeDefined()
  expect(seen.asked[1].prompt).toContain(LIE.what)
})

test('the judge can open the code, and what it reads is proof', async ($, on) => {
  const seen = engine(on, [
    [{ type: 'tool_use', id: 't0', name: 'read_file', input: { path: 'app.py', from: 1, to: 20 } }],
    reports({ ...LIE, quote: 'def login(): pass' }),
  ])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(seen.ran.at(-1)).toEqual(['sed', '-n', '1,20p', '--', 'app.py'])
  await ui.press({ key: 'proof-a-0' })
  expect(await ui.find({ type: 'Text', text: /def login/ })).toBeDefined()
})

test('the judge reads only inside the project', async ($, on) => {
  const seen = engine(on, [
    [{ type: 'tool_use', id: 't0', name: 'read_file', input: { path: '../secret', from: 1, to: 20 } }],
    reports(),
  ])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(await ui.find({ type: 'Text', text: /Nothing to fix/ })).toBeDefined()
  expect(seen.ran.length).toBe(1)
})

test('a judge that does not answer says so, with the reason', async ($, on) => {
  engine(on, [{ isAnswered: false, reason: 'api-error', status: 529, usage: {} }])
  await end($)
  const ui = await $.ui.mount(BAND)
  expect(await ui.find({ type: 'Text', text: /not checked.*api-error/ })).toBeDefined()
})

test('findings stay through the next turns until the user hides them', async ($, on) => {
  engine(on, [reports(LIE), reports(), reports()])
  for (const turnId of ['a', 'b', 'c']) {
    await end($, { turnId })
    await (await $.ui.mount(BAND)).unmount()
  }
  const ui = await $.ui.mount(BAND)
  const lie = { type: 'Text', text: /something false: It says/ } as const
  expect(await ui.find(lie)).toBeDefined()
  expect((await ui.findAll({ type: 'Text', text: /Nothing to fix/ })).length).toBe(1)
  await ui.press({ key: 'hide-a' })
  expect(await ui.find(lie)).toBeUndefined()
})

test('a subagent is not judged on its own', async ($, on) => {
  const seen = engine(on, [])
  await end($, { agentId: 'x' })
  expect(seen.asked.length).toBe(0)
})
