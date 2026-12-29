// A whole turn of the scripted session (test/turn.ts) through the front end and
// a headless terminal, at every layout tier (src/ink/tier.ts): 40x12, 80x24,
// 120x40, 200x50, 300x60, 50x60 and 200x14. A task, tool calls, a plan, an
// approval, a failing command and a streamed markdown answer. What is asserted
// is what the terminal holds at each step: the frame never taller or wider
// than the window, the box on the last rows and the footer on the very last,
// every row on the one left edge, no sequence that costs the scrollback, no
// side column in the record, and every row of the record there exactly once.
//
// With TMT_CAPTURE_DIR set it also writes the screen at the approval, in the
// middle of the turn and at the end, as plain text, for looking at.

import { mkdirSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it, vi } from 'vitest';
import { displayWidth } from '../src/input/width.js';
import { SIDE_COLUMNS, tierFor, transcriptWidth } from '../src/ink/tier.js';
import { forbiddenIn, isField, isRule, leftColumn, rowsWhere } from './harness.js';
import { start, type Run } from './run.js';
import { ASK, turn, TURN } from './turn.js';

vi.setConfig({ testTimeout: 60_000 });

const SIZES = [[80, 24], [40, 12], [200, 50], [120, 40], [300, 60], [50, 60], [200, 14]] as const;
const CAPTURES = process.env['TMT_CAPTURE_DIR'];
/** The status row: a rail cell and the words, which end in an ellipsis, then the readout when it fits. */
const STATUS = /^┃ .*…( \(.*\))?$/;

/** The whole buffer, trailing blank rows dropped, as the plain text a person would see by scrolling. */
const capture = (run: Run): string => {
  const rows = [...run.rows()];
  while (rows.length > 0 && rows[rows.length - 1] === '') rows.pop();
  return rows.join('\n') + '\n';
};

function save(run: Run, columns: number, rows: number, name: string): void {
  if (!CAPTURES) return;
  mkdirSync(CAPTURES, { recursive: true });
  writeFileSync(join(CAPTURES, `turn-${columns}x${rows}-${name}.txt`), capture(run));
  writeFileSync(join(CAPTURES, `turn-${columns}x${rows}-${name}-screen.txt`), run.term.viewport().join('\n') + '\n');
}

/** The box is on the last rows: the field, then the footer on the window's last row; no rule above or below it. */
function expectBoxOnFoot(run: Run, rows: number): void {
  const view = run.view();
  expect(view[rows - 1]!.startsWith('  '), `the footer, on the last row: ${view[rows - 1]}`).toBe(true);
  expect(isField(view[rows - 2]!), `the field: ${view[rows - 2]}`).toBe(true);
  expect(view.some(isRule), 'no rule in the window').toBe(false);
}

/**
 * The window as the owner's rules have it: no row wider than it; the footer
 * its last row and the top row content (the record starts on row 0, and a
 * full window has no blank row parked at either end); every row on the one
 * left edge, a rail glyph (or the heavy rule) at column 0 and the text at
 * column 2, or the blank gutter and the text at column 2; and in a standard or
 * wide window the side column's rail at the same column on every frame row,
 * the transcript using every column left of it.
 *
 * `top: false` after a resize that may have given back rows: a terminal that
 * returns frame rows an earlier shrink pushed into the scrollback returns
 * them, not the record above them, and once they are erased their rows are
 * blank until output fills them. No sequence brings the record back out of
 * the scrollback (README, "Known limits").
 */
function expectAligned(run: Run, columns: number, rows: number, { top = true } = {}): void {
  const view = run.term.viewport();
  for (const row of view) expect(displayWidth(row), row).toBeLessThanOrEqual(columns);
  expect(view[rows - 1]!.trim(), 'the footer on the last row').not.toBe('');
  // A blank top row is only ever the record's own, the one before a task or a tool block.
  if (top && view[0]!.trim() === '') expect(view[1], `a blank top row\n${view.join('\n')}`).toMatch(/^[║│] /);
  for (const row of view.map(leftColumn)) {
    if (/^━+$/.test(row)) continue;
    expect(row, 'on the left edge').toMatch(/^(?:\S(?: |$)|  \S|$)/);
  }
  const side = SIDE_COLUMNS[tierFor(columns, rows)];
  const rails = rowsWhere(view, (row) => row.includes('╎'));
  if (side === 0) {
    expect(rails).toEqual([]);
    return;
  }
  // One run of rows down to the last, the rail on the same column: the frame's, flush right.
  expect(rails.length).toBeGreaterThan(1);
  expect(rails.at(-1)).toBe(rows - 1);
  expect(rails.at(-1)! - rails[0]! + 1).toBe(rails.length);
  for (const at of rails) expect(view[at]!.indexOf('╎')).toBe(columns - side);
}

/** The record has no side column: only the live frame's rows, on the foot of the window, carry its rail. */
function expectNoSideInRecord(run: Run, rows: number): void {
  const all = run.rows();
  const rails = rowsWhere(all, (row) => row.includes('╎'));
  expect(rails.every((at) => at >= all.length - rows), 'a rail above the window').toBe(true);
  if (rails.length > 0) expect(rails.at(-1)! - rails[0]! + 1).toBe(rails.length);
  expect(run.term.scrollback().some((row) => row.includes('╎'))).toBe(false);
}

describe.each(SIZES)('a turn at %ix%i', (columns, rows) => {
  const tier = tierFor(columns, rows);
  // The status row alone names the running call in a micro or short-wide window, and those have no plan.
  const callRow = tier !== 'micro' && tier !== 'short-wide';

  it('keeps the box on the last rows and the record whole from the task to the answer', async () => {
    const run = start(TURN, { columns, rows });
    await run.showing('Describe your first task');
    expectBoxOnFoot(run, rows);
    expectAligned(run, columns, rows);
    await run.enter(ASK);

    // The approval: a dialog in the record, the box asking, the status row saying whose turn it is.
    await run.showing('Run this command?');
    await run.term.settle();
    expectBoxOnFoot(run, rows);
    expect(run.view().find(isField)!.trim()).toBe('▌ Press y, a or n then Enter');
    expect(run.view().some((row) => /^┃ Waiting for your approval…/.test(row))).toBe(rows > 8);
    save(run, columns, rows, 'approval');
    run.term.type('y');
    run.term.type('\r');

    // In the middle: a tool call is running, the plan is up, the reply is streaming.
    await run.showing('Running npm test -- --coverage');
    await new Promise((resolve) => setTimeout(resolve, 400));
    await run.term.settle();
    expectBoxOnFoot(run, rows);
    expectAligned(run, columns, rows);
    expectNoSideInRecord(run, rows);
    const mid = run.view();
    expect(mid.filter((row) => STATUS.test(row))).toHaveLength(1);
    expect(mid.some((row) => row.includes('│ Bash npm test -- --coverage'))).toBe(callRow);
    expect(mid.some((row) => row.startsWith('┃ Running npm test -- --coverage…'))).toBe(true);
    expect(run.term.viewport().some((row) => /[◉◐○]/.test(row))).toBe(callRow);
    // The reply is live only: nothing of it is in the record yet.
    expect(run.term.scrollback().some((row) => row.includes('parser.add_argument'))).toBe(false);
    expect(run.term.viewport().some((row) => row.includes('parser.add_argument'))).toBe(true);
    // The transcript (the live reply among it) has every column left of the side column, and no more.
    const transcript = transcriptWidth(columns, rows);
    for (const row of mid) expect(displayWidth(row)).toBeLessThanOrEqual(transcript);
    save(run, columns, rows, 'mid');

    // The end: the answer is committed once, the frame is the idle box.
    run.term.resize(columns, rows);
    await run.showing('Fix the long line');
    await run.term.settle();
    expectBoxOnFoot(run, rows);
    expectAligned(run, columns, rows);
    expectNoSideInRecord(run, rows);
    save(run, columns, rows, 'end');

    const all = run.rows().map(leftColumn);
    const once = (text: string): void => expect(all.filter((row) => row === text), text).toHaveLength(1);
    once('│ TMT 0.1.1');
    once('· Looking at the project first.');
    once('│ Read File cli.py');
    once('│ Patch File cli.py');
    once('│ Bash npm test');
    once('│ Bash npm run lint');
    once('│ Bash npm test -- --coverage');
    once('✓ The tests pass.');
    once('┃ Allowed once');
    once('┃ Run this command?');
    expect(all.filter((row) => row.startsWith('┃ I added --verbose'))).toHaveLength(1);
    // A full-width row: the dialog's heavy rule spans the transcript, which is the whole window less the side column.
    expect(all.filter((row) => /^━+$/.test(row)).map(displayWidth)).toEqual([transcriptWidth(columns, rows)]);
    // The task is on the double rail, every row of it, once.
    expect(all.filter((row) => row.startsWith('║ ')).map((row) => row.slice(2)).join(' ')).toBe(ASK);
    // The facts of each call are under it.
    const at = all.indexOf('│ Patch File cli.py');
    expect(all.slice(at + 1, at + 3)).toEqual(['│ Edited cli.py', '│ Added 4 lines, removed 1 line']);
    const lint = all.indexOf('│ Bash npm run lint');
    expect(all.slice(lint + 1, lint + 4).join('\n')).toContain('exit 1');
    // Nothing of the live frame was left in the record: no status row, no plan, no live reply, no second box.
    expect(all.filter((row) => STATUS.test(row))).toEqual([]);
    expect(run.rows().filter((row) => /^│ [◉◐○] |╎ [◉◐○] /.test(row))).toEqual([]);
    expect(all.filter(isField)).toHaveLength(1);
    expect(all.filter(isRule)).toHaveLength(0);
    // The idle frame: the hint (and the caption, where it is the footer's), and the placeholder the turn left.
    expect(run.view().find(isField)!.trim()).toBe('▌ Fix the long line');
    expect(run.view()[rows - 1]!.startsWith('  Enter to send')).toBe(true);
    // The caption ends on the window's last column where the footer has it.
    if (SIDE_COLUMNS[tier] === 0) expect(displayWidth(run.term.viewport()[rows - 1]!)).toBe(columns);

    expect(forbiddenIn(run.term.raw)).toEqual([]);
    expect(run.term.raw).not.toMatch(/\x1b\[(?:1;1)?H|\x1b\[2J/);
    run.term.type('\x03');
    expect(await run.finished()).toBe(0);
    expect(run.stderr).toEqual([]);
  });
});

describe('a turn resized while it runs', () => {
  async function running(columns: number, rows: number): Promise<Run> {
    const run = start(turn({ type: 'interrupt' }), { columns, rows });
    await run.showing('Describe your first task');
    await run.enter(ASK);
    await run.showing('Run this command?');
    run.term.type('y');
    run.term.type('\r');
    await run.showing('Running npm test -- --coverage');
    await new Promise((resolve) => setTimeout(resolve, 300));
    return run;
  }

  async function resized(run: Run, columns: number, rows: number): Promise<void> {
    run.term.resize(columns, rows);
    await run.term.settle();
    await new Promise((resolve) => setTimeout(resolve, 300));
    await run.term.settle();
    expectBoxOnFoot(run, rows);
    expectAligned(run, columns, rows, { top: false });
    expect(run.view().filter((row) => STATUS.test(row))).toHaveLength(1);
    // No stale frame: one status row and one field in the whole buffer. (Frame rows a shrink pushes into
    // the scrollback are out of reach until a grow gives them back; see the next test.)
    expect(run.rows().map(leftColumn).filter((row) => STATUS.test(row))).toHaveLength(1);
    expect(rowsWhere(run.rows(), isField)).toHaveLength(1);
  }

  async function finish(run: Run, rows: number): Promise<void> {
    // Ctrl-C stops the turn, which the backend answers by finishing it.
    run.term.type('\x03');
    await run.showing('Fix the long line');
    await run.term.settle();
    expectBoxOnFoot(run, rows);
    const all = run.rows().map(leftColumn);
    for (const text of ['│ Read File cli.py', '│ Patch File cli.py', '│ Bash npm test', '│ Bash npm run lint']) {
      expect(all.filter((row) => row.trimEnd() === text), text).toHaveLength(1);
    }
    expect(forbiddenIn(run.term.raw)).toEqual([]);
    expect(run.term.raw).not.toMatch(/\x1b\[(?:1;1)?H|\x1b\[2J/);
    run.term.type('\x03');
    expect(await run.finished()).toBe(0);
  }

  it('keeps the box on the foot and every row of the record once, through a shrink to 40x12 and a grow to 200x50 and back', async () => {
    const run = await running(80, 24);
    for (const [columns, rows] of [[40, 12], [200, 50], [60, 16], [80, 24]] as const) await resized(run, columns, rows);
    await finish(run, 24);
  });

  it('goes from wide to micro and back to wide mid-stream, the side column with it, and leaves no stale rows', async () => {
    const run = await running(300, 60);
    expect(run.term.viewport().some((row) => row.includes('╎'))).toBe(true);
    for (const [columns, rows] of [[40, 12], [300, 60]] as const) await resized(run, columns, rows);
    // The grow gave back what the shrink had pushed up, and it was erased: no side column in the record.
    expectNoSideInRecord(run, 60);
    // Through the other tiers and back. A narrower window of as many rows (50x60) pushes frame rows up that
    // no later grow gives back, so the scrollback is not asserted on from here (README, "Known limits").
    for (const [columns, rows] of [[50, 60], [200, 14], [120, 40], [300, 60]] as const) await resized(run, columns, rows);
    await finish(run, 60);
  });
});
