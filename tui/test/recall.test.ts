import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { QUIT, SESSION, prompt, start } from './run.js';

describe('the box: history and completion', () => {
  it('brings back sent lines with Up, and completes / commands and @ paths with Tab', async () => {
    const workspace = mkdtempSync(join(tmpdir(), 'tmt-tui-recall-'));
    mkdirSync(join(workspace, 'src'));
    writeFileSync(join(workspace, 'src', 'main.py'), '');
    const ready = { type: 'ready', workspace, columns: 100, rows: 30, commands: [{ name: '/help' }, { name: '/history' }] };
    const run = start([
      { on: { type: 'hello' }, send: [ready, SESSION, prompt('go')] },
      { on: { type: 'submit', text: 'one' }, send: [prompt('go')] },
      { on: { type: 'submit', text: 'one' }, send: [prompt('go')] },
      QUIT,
    ]);
    await run.showing('go');
    await run.enter('one');
    await run.showing('go');
    run.term.type('half');
    run.term.type('\x1b[A');
    await run.showing('▌ one');
    run.term.type('\x1b[B');
    await run.showing('▌ half');
    run.term.type('\x15');
    run.term.type('/he');
    run.term.type('\t');
    await run.showing('▌ /help');
    run.term.type('\x15');
    run.term.type('see @s');
    run.term.type('\t');
    await run.showing('▌ see @src/');
    run.term.type('\t');
    await run.showing('▌ see @src/main.py');
    run.term.type('\x15');
    run.term.type('\x1b[A');
    await run.enter('');
    await run.until(() => run.sent('submit').length === 2, 'the recalled line');
    run.term.type('\x03');
    expect(await run.finished()).toBe(0);
  });
});
