import { describe, expect, it } from 'vitest';
import { QUIT, START, prompt, start } from './run.js';

describe('Ctrl-Z', () => {
  it('previews the undo, and confirms it only when pressed again with nothing between', async () => {
    const run = start([
      START,
      { on: { type: 'submit', text: '/undo' }, send: [prompt('one')] },
      { on: { type: 'submit', text: '/undo confirm' }, send: [prompt('two')] },
      { on: { type: 'submit', text: '/undo' }, send: [prompt('three')] },
      QUIT,
    ]);
    await run.showing('Describe your first task');
    run.term.type('\x1a');
    await run.showing('one');
    run.term.type('\x1a');
    await run.showing('two');
    run.term.type('\x1a');
    await run.showing('three');
    expect(run.sent('submit').map((message) => message.text)).toEqual(['/undo', '/undo confirm', '/undo']);
    run.term.type('\x03');
    expect(await run.finished()).toBe(0);
  });
});
