// The session screen driven through a headless terminal: where the box sits,
// what reaches the scrollback, what a resize leaves behind, and the raw bytes.

import { afterEach, describe, expect, it } from 'vitest';
import { INPUT_MAX_ROWS, layoutField } from '../src/input/field.js';
import { PROMPT_PREFIX as INK_PROMPT_PREFIX } from '../src/ink/layout.js';
import { transcriptWidth } from '../src/ink/tier.js';
import { LIVE_BODY_LINES, MAX_CONTENT_WIDTH, PROMPT_PREFIX as LIVE_PROMPT_PREFIX } from '../src/live/frame.js';
import type { SessionScreen } from '../src/live/session.js';
import { FakeTerminal, forbiddenIn, isField, isRule, leftColumn, rowsWhere, showsPainted } from './harness.js';
import { createSessionScreen, INK } from './screens.js';

const SIZES: [number, number][] = [[80, 24], [40, 12], [160, 50]];
const STATUS = 'status: thinking';

let screens: SessionScreen[] = [];
afterEach(() => {
  for (const screen of screens) screen.stop();
  screens = [];
});

function open(term: FakeTerminal, options: { mouseCaret?: boolean } = {}): SessionScreen {
  const screen = createSessionScreen({ stdin: term.stdin, stdout: term.stdout, color: false, ...options });
  screens.push(screen);
  return screen;
}

/** The rules the box has: the Python UI's two, none for the Ink composer. */
const RULES = INK ? 0 : 2;
/** The columns before the field: the Python UI's ` > `, or the Ink composer's bar and a space. */
const PROMPT_PREFIX = INK ? INK_PROMPT_PREFIX : LIVE_PROMPT_PREFIX;
/**
 * The rows under the frame: the Python UI's cursor row, none on the Ink
 * screen, whose footer (here the status row) is the window's last row.
 */
const UNDER = INK ? 0 : 1;
/** The status row as drawn: the Python UI's one-column indent, the Ink screen's two-column gutter. */
const STATUS_ROW = (INK ? '  ' : ' ') + STATUS;
/** The columns the field may use: the Python box's, capped and with a spare column, or the Ink transcript's whole width. */
const fieldWidth = (columns: number, rows: number): number => (INK ? transcriptWidth(columns, rows) : Math.min(MAX_CONTENT_WIDTH, columns - 1));
/** No row wider than the window: the Python UI keeps a spare column, the Ink screen uses every one. */
const expectFits = (row: string, columns: number): void => {
  if (INK) expect(row.length).toBeLessThanOrEqual(columns);
  else expect(row.length).toBeLessThan(columns);
};
/** The row under the frame: the Python UI's blank cursor row; on the Ink screen the frame's own last row. */
const expectFootRow = (term: FakeTerminal, rows: number): void => {
  if (INK) expect(leftColumn(term.viewport()[rows - 1]!)).toBe(STATUS_ROW);
  else expect(term.viewport()[rows - 1]).toBe('');
};

/**
 * Where the box is in the window: the row above it (the rule on the Python
 * look, the row over the field on the Ink one), the field, the row under it
 * (the rule, or the footer), and the status row.
 */
function box(term: FakeTerminal): { top: number; field: number; bottom: number; status: number } {
  // The Ink screen's side column (standard and wide windows) is on the right of its rail; the box is on the left.
  const view = term.viewport().map(leftColumn);
  const rules = rowsWhere(view, isRule);
  const fields = rowsWhere(view, isField);
  const status = view.indexOf(STATUS_ROW);
  if (INK) return { top: fields[0]! - 1, field: fields[0]!, bottom: fields.at(-1)! + 1, status };
  return { top: rules[0]!, field: fields[0]!, bottom: rules[1]!, status };
}

/** No frame left anywhere but the live one: one box, one status row, in the whole buffer. */
function expectNoStaleRows(term: FakeTerminal): void {
  const all = term.all();
  expect(rowsWhere(all, isRule)).toHaveLength(RULES);
  // One field: a single row on the Python look, where only the first row of a wrapped line has the marker;
  // one unbroken run of rows on the Ink one, where every row keeps the bar.
  const field = rowsWhere(all, isField);
  expect(field.length).toBeGreaterThan(0);
  expect(field.at(-1)! - field[0]! + 1).toBe(field.length);
  if (!INK) expect(field).toHaveLength(1);
  expect(rowsWhere(all, (row) => row.includes(STATUS))).toHaveLength(1);
}

describe.each(SIZES)('live frame at %ix%i', (columns, rows) => {
  it('puts the box on the last rows from the first frame', async () => {
    const term = new FakeTerminal(columns, rows);
    const screen = open(term);
    screen.setStatus(STATUS);
    await term.settle();
    // Field, bottom rule (the Python look's), status, then the row the cursor waits on (the Python look's).
    expect(box(term)).toEqual(INK ? { top: rows - 3, field: rows - 2, bottom: rows - 1, status: rows - 1 }
      : { top: rows - 5, field: rows - 4, bottom: rows - 3, status: rows - 2 });
    expectFootRow(term, rows);
  });

  it('keeps the box still while lines stream past, and keeps every line in the scrollback', async () => {
    const term = new FakeTerminal(columns, rows);
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.setBusy(true);
    await term.settle();
    const where = box(term);
    const count = rows * 2;
    for (let index = 0; index < count; index += 1) {
      screen.setReply(`partial ${index}`);
      await term.settle(1);
      expect(box(term)).toEqual(where);
      screen.commit(`line ${index}`);
      screen.setReply('');
      await term.settle(1);
      expect(box(term)).toEqual(where);
    }
    await term.settle();
    const all = term.all();
    const lines = all.filter((row) => /^line \d+$/.test(row));
    expect(lines).toEqual(Array.from({ length: count }, (_, index) => `line ${index}`));
    // The oldest lines are above the window, in the terminal's own scrollback.
    expect(term.scrollback()).toContain('line 0');
    expect(term.viewport()).toContain(`line ${count - 1}`);
    expect(all.some((row) => row.startsWith('partial'))).toBe(false);
    expectNoStaleRows(term);
    expect(forbiddenIn(term.raw)).toEqual([]);
  }, 30_000);

  it('strips every escape but colour from committed text, so output cannot erase the scrollback', async () => {
    const term = new FakeTerminal(columns, rows);
    const screen = open(term);
    screen.commit('tool said \x1b[3J\x1b[2J\x1b[1;5r\x1b[?1049h\x1bc\x9b3J and \x1b[31mred\x1b[0m\tok');
    await term.settle();
    expect(forbiddenIn(term.raw)).toEqual([]);
    expect(await showsPainted(term, 'tool said 3J and \x1b[31mred\x1b[0m    ok')).toBe(true);
    // The eight-bit CSI goes and leaves its parameters as text; the tab is
    // expanded to the next stop of eight, so the row count is the terminal's.
    expect(term.all()).toContain('tool said 3J and red    ok');
  });

  it('cuts a reply taller than the window to fit above the box', async () => {
    const term = new FakeTerminal(columns, rows);
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.setReply(Array.from({ length: 80 }, (_, index) => `reply row ${index}`).join('\n'));
    await term.settle();
    const view = term.viewport();
    expectFootRow(term, rows);
    expect(box(term).status).toBe(rows - 1 - UNDER);
    // The window less the cursor's row (the Python look's), the box and the
    // status row, and on the Python look the reply box's own two rules; and
    // never more than the ten rows the Python relay shows.
    const shown = view.filter((row) => row.includes('reply row'));
    expect(shown).toHaveLength(Math.min(LIVE_BODY_LINES, rows - UNDER - (INK ? 1 : 3) - 1 - (INK ? 0 : 2)));
    expect(shown.at(-1)).toContain('reply row 79');
    expect(term.scrollback().some((row) => row.includes('reply row'))).toBe(false);
    expect(forbiddenIn(term.raw)).toEqual([]);
  });

  it('keeps a long typed line inside the box, wrapped, with the box on the last rows', async () => {
    const term = new FakeTerminal(columns, rows);
    const screen = open(term);
    screen.setStatus(STATUS);
    const text = 'word '.repeat(60).trim();
    term.type(text);
    await term.settle();
    const view = term.viewport();
    const { top, bottom, status } = box(term);
    expect(status).toBe(rows - 1 - UNDER);
    const inner = fieldWidth(columns, rows) - PROMPT_PREFIX;
    expect(bottom - top - 1).toBe(Math.min(INPUT_MAX_ROWS, layoutField(text, inner).length));
    // On the Python look only the first row carries the marker and the rest line up under the text;
    // on the Ink one every row keeps the bar.
    const rows_ = view.slice(top + 1, bottom);
    expect(rows_[0]!.startsWith(INK ? '▌ word' : ' > word')).toBe(true);
    for (const row of rows_.slice(1)) expect(row.startsWith(INK ? '▌ word' : '   word')).toBe(true);
    for (const row of view) expectFits(row, columns);
  });
});

describe('resize', () => {
  it('parks the cursor under the frame because xterm.js moves a cursor left inside it', async () => {
    // Why the caret is drawn rather than placed. With the terminal's cursor
    // in the input row, xterm.js moves it down one row for every row that
    // re-wraps BELOW it on a narrower window, so its distance to the frame's
    // top stops being knowable and a cursor-relative erase leaves stale rows.
    const term = new FakeTerminal(40, 10, { answers: false });
    const rule = ' ' + '-'.repeat(38);
    const write = (data: string) => new Promise<void>((resolve) => term.term.write(data, resolve));
    await write(['above', rule, ' > ' + 'x'.repeat(30), rule, 'status'].join('\r\n') + '\r\n');
    await write('\x1b[3A\r\x1b[5C');
    expect(term.cursorRow()).toBe(2);
    term.term.resize(20, 10);
    await write('');
    // Only the rule above it re-wrapped above it: kept with its row, the
    // cursor would be on row 3. It is lower, by the rows wrapped under it.
    expect(term.cursorRow()).toBeGreaterThan(3);
  });

  for (const [fromColumns, fromRows] of SIZES) {
    for (const [toColumns, toRows] of SIZES) {
      if (fromColumns === toColumns && fromRows === toRows) continue;
      it(`leaves no stale rows going from ${fromColumns}x${fromRows} to ${toColumns}x${toRows}`, async () => {
        const term = new FakeTerminal(fromColumns, fromRows);
        const screen = open(term);
        screen.setStatus(STATUS);
        screen.setCaption('12:00  anthropic  claude-sonnet');
        screen.setBusy(true);
        for (let index = 0; index < fromRows + 5; index += 1) screen.commit(`line ${index} ${'x'.repeat(index % 50)}`);
        screen.setReply('a reply still arriving');
        await term.settle();
        term.type('half a question that wraps onto a second row of the field, and more');
        await term.settle();
        term.resize(toColumns, toRows);
        await term.settle();
        const view = term.viewport();
        expectNoStaleRows(term);
        expect(box(term).status).toBe(toRows - 1 - UNDER);
        expectFootRow(term, toRows);
        // Every row of the frame is cut to the window (with a column to spare on the Python look); a row of the record is the terminal's to wrap.
        for (const row of view.filter((text) => !/^(line \d+ |x+$)/.test(text))) expectFits(row, toColumns);
        // Output after the resize lands above the box, at the new width.
        screen.commit('after the resize');
        await term.settle();
        expect(term.viewport()).toContain('after the resize');
        expect(box(term).status).toBe(toRows - 1 - UNDER);
        expectNoStaleRows(term);
        expect(forbiddenIn(term.raw)).toEqual([]);
      });
    }
  }

  it('leaves no stale rows when a young session is resized', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.commit('header');
    await term.settle();
    for (const [columns, rows] of [[40, 12], [160, 50], [80, 24], [30, 10]] as const) {
      term.resize(columns, rows);
      await term.settle();
      expectNoStaleRows(term);
      expect(box(term).status).toBe(rows - 1 - UNDER);
      expect(term.all()).toContain('header');
    }
  });

  it('re-wraps wide characters in the field without stale rows', async () => {
    const term = new FakeTerminal(40, 12);
    const screen = open(term);
    screen.setStatus(STATUS);
    for (let index = 0; index < 20; index += 1) screen.commit(`line ${index}`);
    term.type('漢字かなカナ'.repeat(8));
    await term.settle();
    for (const [columns, rows] of [[80, 24], [40, 12], [25, 12]] as const) {
      term.resize(columns, rows);
      await term.settle();
      expectNoStaleRows(term);
      expect(box(term).status).toBe(rows - 1 - UNDER);
      for (const row of term.viewport()) expectFits(row, columns);
    }
  });

  it('survives a burst of resizes, as dragging a window edge sends', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    screen.setStatus(STATUS);
    for (let index = 0; index < 30; index += 1) screen.commit(`line ${index}`);
    await term.settle();
    for (const columns of [78, 70, 61, 55, 47, 40, 52, 66, 90]) term.resize(columns, 24);
    await term.settle();
    expectNoStaleRows(term);
    expect(box(term).status).toBe(23 - UNDER);
  });

  it('falls back to the foot of the window when the terminal never answers', async () => {
    const term = new FakeTerminal(80, 24, { answers: false });
    const screen = open(term);
    screen.setStatus(STATUS);
    for (let index = 0; index < 30; index += 1) screen.commit(`line ${index}`);
    await term.settle();
    term.resize(60, 20);
    await new Promise((resolve) => setTimeout(resolve, 300));
    await term.settle();
    expectNoStaleRows(term);
    expect(box(term).status).toBe(19 - UNDER);
  });
});

// A young session as the screenshots had it: a header and two short turns,
// far less than a window of it.
const TALK = [
  '', 'TMT 0.1.99  2026-10-26', 'workspace  C:\\work\\demo', 'tip  /notes  shows what TMT knows about this project',
  '', '', '> quick one: summarise the repo', '', 'Quick answer for: quick one', '',
  '', '> quick two: list the open TODOs', '', 'Quick answer for: quick two',
];
const CAPTION = '09:30:00  OpenRouter  Nemotron 3 Ultra 550B';
const streamed = (from: number, to: number): string =>
  Array.from({ length: to - from + 1 }, (_, index) => `streamed line ${from + index}: the quick brown fox jumps over the lazy dog and keeps going`).join('\n');

/** Every written row of `rows`, once each and in order, somewhere in the terminal. */
function expectRecord(term: FakeTerminal, rows: string[]): void {
  const all = term.all();
  let at = -1;
  for (const row of rows.filter((text) => text !== '')) {
    expect(all.filter((line) => line === row), row).toHaveLength(1);
    expect(all.indexOf(row), row).toBeGreaterThan(at);
    at = all.indexOf(row);
  }
}

describe.each([['xterm.js', false], ['conpty', true]] as const)('a young session resized (%s)', (_name, conpty) => {
  it('keeps the newest conversation on screen above the box after a shrink (defect 3)', async () => {
    // Every terminal keeps the bottom of a window made shorter and pushes its
    // top into the scrollback. Blank rows between the conversation and the
    // box put the conversation on top, so the shrink took all of it and left
    // a blank window over the box.
    const term = new FakeTerminal(120, 36, { conpty });
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.setCaption(CAPTION);
    screen.commit(TALK.join('\n'));
    await term.settle();
    term.resize(70, 20);
    await term.settle();
    const view = term.viewport();
    expect(view).toContain('Quick answer for: quick two');
    expect(view).toContain('> quick two: list the open TODOs');
    expect(box(term).status).toBe(19 - UNDER);
    expectFootRow(term, 20);
    expectNoStaleRows(term);
    expectRecord(term, TALK);
    expect(forbiddenIn(term.raw)).toEqual([]);
  });

  it('keeps it there through a shrink and a grow back', async () => {
    const term = new FakeTerminal(120, 36, { conpty });
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.setCaption(CAPTION);
    screen.commit(TALK.join('\n'));
    await term.settle();
    for (const [columns, rows] of [[70, 20], [140, 40], [120, 36]] as const) {
      term.resize(columns, rows);
      await term.settle();
      expect(term.viewport()).toContain('Quick answer for: quick two');
      expect(box(term).status).toBe(rows - 1 - UNDER);
      expectNoStaleRows(term);
      expectRecord(term, TALK);
    }
    // Output afterwards follows the conversation, wherever the resizes left it.
    screen.commit('next');
    await term.settle();
    const all = term.all();
    expect(all[all.indexOf('Quick answer for: quick two') + 1]).toBe('next');
  });

  it('keeps the conversation on the box while the window fills, with no blank rows in the record', async () => {
    const term = new FakeTerminal(80, 24, { conpty });
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.setCaption(CAPTION);
    for (let index = 0; index < 40; index += 1) {
      screen.commit(`line ${index}`);
      await term.settle(1);
      // The reply arriving and going again moves the conversation, not the box.
      screen.setReply(index % 3 === 0 ? 'a reply\nof two rows' : '');
      await term.settle(1);
      const view = term.viewport();
      const { top, status } = box(term);
      expect(status).toBe(23 - UNDER);
      if (index < 12) {
        // Until it fills the window, the conversation sits on the box, the
        // blank rows above it; a shrink then takes blank rows first.
        const last = view.indexOf(`line ${index}`);
        expect(view.slice(last + 1, top - 1).every((row) => row.includes('a reply') || row.includes('of two') || /^[┌└]/.test(row))).toBe(true);
        expect(view.slice(0, view.indexOf('line 0')).every((row) => row === '')).toBe(true);
      }
    }
    expect(term.scrollback()).not.toContain('');
    expectRecord(term, Array.from({ length: 40 }, (_, index) => `line ${index}`));
  }, 30_000);
});

describe('a live reply resized (defect 2)', () => {
  async function streaming(conpty: boolean) {
    const term = new FakeTerminal(120, 36, { conpty });
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.setCaption(CAPTION);
    screen.setBusy(true);
    screen.commit(TALK.slice(0, 5).join('\n') + '\n> stream a long reply\n  · Streaming a long reply.');
    screen.setReply(streamed(1, 14));
    await term.settle();
    return { term, screen };
  }

  it('leaves no reply rows in the record after a shrink and a grow while it streams', async () => {
    const { term, screen } = await streaming(false);
    term.resize(70, 20);
    await term.settle();
    // Taller than the window once re-wrapped: its top went into the scrollback.
    screen.setReply(streamed(1, 18));
    await term.settle();
    term.resize(140, 40);
    await term.settle();
    expect(term.viewport().filter((row) => row.includes('streamed line'))).toHaveLength(10);
    expect(term.scrollback().some((row) => row.includes('streamed line'))).toBe(false);
    screen.setReply('');
    screen.commit('\nStreaming finished.');
    await term.settle();
    const all = term.all();
    expect(all.some((row) => row.includes('streamed line'))).toBe(false);
    // The answer follows the record directly: no stranded or blank rows between.
    expect(all.indexOf('Streaming finished.')).toBe(all.indexOf('  · Streaming a long reply.') + 2);
    expectNoStaleRows(term);
    expect(forbiddenIn(term.raw)).toEqual([]);
  });

  it('keeps the window clean where the terminal never gives the pushed rows back', async () => {
    // Windows Terminal: what a shrink pushed above the window stays in the
    // scrollback, out of reach of any cursor move. The window itself is clean.
    const { term, screen } = await streaming(true);
    term.resize(70, 20);
    await term.settle();
    term.resize(140, 40);
    await term.settle();
    const view = term.viewport();
    expect(view.filter((row) => row.includes('streamed line'))).toHaveLength(10);
    expect(new Set(view.filter((row) => row.includes('streamed line'))).size).toBe(10);
    expect(box(term).status).toBe(39 - UNDER);
    screen.setReply('');
    screen.commit('\nStreaming finished.');
    await term.settle();
    expect(term.viewport().some((row) => row.includes('streamed line'))).toBe(false);
    expect(box(term).status).toBe(39 - UNDER);
    expect(rowsWhere(term.all(), isRule)).toHaveLength(RULES);
    expect(forbiddenIn(term.raw)).toEqual([]);
  });

  it.each([['xterm.js', false], ['conpty', true]] as const)('survives a shrink below the height of the frame (%s)', async (_name, conpty) => {
    const term = new FakeTerminal(80, 24, { conpty });
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.setCaption(CAPTION);
    screen.setBusy(true);
    screen.commit('header\n> a task');
    screen.setReply(Array.from({ length: 12 }, (_, index) => `reply ${index}`).join('\n'));
    await term.settle();
    const replies = (rows: string[]) => rows.flatMap((row) => row.match(/reply \d+/) ?? []);
    expect(replies(term.viewport())).toHaveLength(10);
    term.resize(80, 10);
    await term.settle();
    let view = term.viewport();
    expect(box(term).status).toBe(9 - UNDER);
    expectFootRow(term, 10);
    // Ten rows less the cursor's (the Python look's), the box, its status row and, on the Python look, the reply box's rules.
    expect(replies(view)).toEqual(INK ? ['reply 4', 'reply 5', 'reply 6', 'reply 7', 'reply 8', 'reply 9', 'reply 10', 'reply 11'] : ['reply 9', 'reply 10', 'reply 11']);
    expect(rowsWhere(term.all(), isRule)).toHaveLength(RULES);
    expect(rowsWhere(term.all(), isField)).toHaveLength(1);
    term.resize(80, 24);
    await term.settle();
    view = term.viewport();
    expect(box(term).status).toBe(23 - UNDER);
    expect(replies(view)).toEqual(Array.from({ length: 10 }, (_, index) => `reply ${index + 2}`));
    // Given back by a terminal that pulls rows out of the scrollback, and then
    // erased with the frame; kept by one that does not, out of reach.
    if (!conpty) expect(replies(term.all())).toHaveLength(10);
    expectNoStaleRows(term);
    screen.setReply('');
    screen.commit('the answer');
    await term.settle();
    if (!conpty) expect(term.all().slice(term.all().indexOf('> a task') + 1)[0]).toBe('the answer');
    expect(forbiddenIn(term.raw)).toEqual([]);
  });
});

describe('typing during a turn', () => {
  it.skipIf(INK)('queues a line, says so in the box instead of listing it, and sends it when the turn ends', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const sent: string[] = [];
    screen.onSubmit((line) => sent.push(line));
    screen.setBusy(true);
    await term.settle();
    expect(term.viewport().some((row) => row.includes('Type to queue the next task'))).toBe(true);
    term.type('run the tests');
    term.type('\r');
    await term.settle();
    expect(sent).toEqual([]);
    expect(screen.queued()).toEqual(['run the tests']);
    // The Python box's wording, less the key that is not wired here: the
    // line itself is not drawn, and nothing is listed above the box.
    const view = term.viewport();
    expect(view[box(term).field]).toBe(' > 1 queued task - they run when this one finishes');
    expect(view.some((row) => row.includes('run the tests') || row.includes('queued  '))).toBe(false);
    term.type('and the linter');
    term.type('\r');
    await term.settle();
    expect(term.viewport()[box(term).field]).toBe(' > 2 queued tasks - they run when this one finishes');
    screen.setBusy(false);
    expect(sent).toEqual(['run the tests', 'and the linter']);
    expect(screen.queued()).toEqual([]);
    await term.settle();
    expect(term.all().some((row) => row.includes('queued'))).toBe(false);
  });

  it('sends one queued line per turn when each one starts a turn', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const sent: string[] = [];
    screen.onSubmit((line) => {
      sent.push(line);
      screen.setBusy(true);
    });
    screen.setBusy(true);
    for (const line of ['first', 'second', 'third']) {
      term.type(line);
      term.type('\r');
    }
    expect(screen.queued()).toEqual(['first', 'second', 'third']);
    screen.setBusy(false);
    expect(sent).toEqual(['first']);
    screen.setBusy(false);
    expect(sent).toEqual(['first', 'second']);
  });

  it('submits straight away between turns, and folds a pasted block until then', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const sent: string[] = [];
    screen.onSubmit((line) => sent.push(line));
    term.type('look at ');
    term.type('\x1b[200~Traceback:\r  File "x.py"\r    boom\r\x1b[201~');
    await term.settle();
    expect(term.viewport().some((row) => row.includes(`${INK ? '▌' : '>'} look at [Pasted text #1 +3 lines]`))).toBe(true);
    term.type('\r');
    expect(sent).toEqual(['look at Traceback:\n  File "x.py"\n    boom']);
  });

  it('never submits a pasted block that arrived without bracketed paste', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const sent: string[] = [];
    screen.onSubmit((line) => sent.push(line));
    term.type('one\rtwo\rthree\r');
    await term.settle();
    expect(sent).toEqual([]);
    term.type('\r');
    expect(sent).toEqual(['one\ntwo\nthree']);
  });

  it('gives Ctrl-C to the caller during a turn and keeps what was typed', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const keys: string[] = [];
    screen.onInterrupt((key) => keys.push(key));
    screen.setBusy(true);
    term.type('draft');
    term.type('\x03');
    await term.settle();
    expect(keys).toEqual(['ctrl-c']);
    expect(term.viewport().some((row) => row.startsWith(INK ? '▌ draft' : ' > draft'))).toBe(true);
    screen.setBusy(false);
    term.type('\x03');
    expect(keys).toEqual(['ctrl-c']);
    term.type('\x03');
    expect(keys).toEqual(['ctrl-c', 'ctrl-c']);
  });
});

describe('asking a question', () => {
  it('answers with the next line, an empty one too, and keeps it from onSubmit even while busy', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const sent: string[] = [];
    screen.onSubmit((line) => sent.push(line));
    screen.setBusy(true);
    const first = screen.ask({ hint: 'Type y to run it' });
    await term.settle();
    expect(term.viewport().some((row) => isField(row) && row.includes('Type y to run it'))).toBe(true);
    term.type('y');
    term.type('\r');
    expect(await first).toBe('y');
    const second = screen.ask({ hint: 'again' });
    term.type('\r');
    expect(await second).toBe('');
    expect(sent).toEqual([]);
    expect(screen.queued()).toEqual([]);
  });

  it.skipIf(INK)('draws the hint only in the empty box, and the typing hint comes back after', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    screen.setBusy(true);
    const answer = screen.ask({ hint: 'Pick one' });
    await term.settle();
    expect(term.viewport().some((row) => row.includes('Pick one'))).toBe(true);
    expect(term.viewport().some((row) => row.includes('Type to queue the next task'))).toBe(false);
    term.type('2');
    await term.settle();
    expect(term.viewport().some((row) => row.includes('Pick one'))).toBe(false);
    term.type('\r');
    expect(await answer).toBe('2');
    await term.settle();
    expect(term.viewport().some((row) => row.includes('Type to queue the next task'))).toBe(true);
  });

  it('resolves null on Esc, Ctrl-C and Ctrl-D, and Ctrl-C still reaches onInterrupt', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const keys: string[] = [];
    screen.onInterrupt((key) => keys.push(key));
    screen.setBusy(true);
    const esc = screen.ask();
    term.type('\x1b');
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(await esc).toBeNull();
    expect(keys).toEqual([]);
    const ctrlC = screen.ask();
    term.type('typed');
    term.type('\x03');
    expect(await ctrlC).toBeNull();
    expect(keys).toEqual(['ctrl-c']);
    const ctrlD = screen.ask();
    term.type('\x04');
    expect(await ctrlD).toBeNull();
    expect(keys).toEqual(['ctrl-c', 'ctrl-d']);
  });

  it('gives the draft back after the answer and leaves the queue untouched meanwhile', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const sent: string[] = [];
    screen.onSubmit((line) => sent.push(line));
    screen.setBusy(true);
    term.type('later');
    term.type('\r');
    term.type('half a draft');
    const answer = screen.ask({ hint: 'Pick one' });
    await term.settle();
    expect(term.viewport().some((row) => row.includes('half a draft'))).toBe(false);
    // The question has the box, so the queue is not told; it is still there.
    expect(screen.queued()).toEqual(['later']);
    // The turn ending while the question is open must not send the queue.
    screen.setBusy(false);
    expect(sent).toEqual([]);
    term.type('n');
    term.type('\r');
    expect(await answer).toBe('n');
    expect(sent).toEqual(['later']);
    await term.settle();
    expect(term.viewport().some((row) => row.startsWith(INK ? '▌ half a draft' : ' > half a draft'))).toBe(true);
    term.type('\r');
    expect(sent).toEqual(['later', 'half a draft']);
  });

  it('resolves null when stopped or replaced, and at once after a stop', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const first = screen.ask({ hint: 'one' });
    const second = screen.ask({ hint: 'two' });
    expect(await first).toBeNull();
    screen.stop();
    expect(await second).toBeNull();
    expect(await screen.ask()).toBeNull();
    expect(forbiddenIn(term.raw)).toEqual([]);
  });
});

describe('asking for one key', () => {
  it('resolves with the offered key the moment it is typed: no Enter, nothing in the box, nothing to onSubmit', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const sent: string[] = [];
    screen.onSubmit((line) => sent.push(line));
    screen.setBusy(true);
    const answer = screen.ask({ hint: '1-2, Esc to skip', keys: ['1', '2'] });
    await term.settle();
    expect(term.viewport().some((row) => isField(row) && row.includes('1-2, Esc to skip'))).toBe(true);
    term.type('2');
    expect(await answer).toBe('2');
    await term.settle();
    expect(term.viewport().some((row) => row.includes('1-2, Esc to skip'))).toBe(false);
    expect(term.viewport().find(isField)).not.toContain('2');
    expect(sent).toEqual([]);
    expect(screen.queued()).toEqual([]);
  });

  it('ignores other characters, a paste and Enter, with the hint still in the empty box, until Esc skips it', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const sent: string[] = [];
    screen.onSubmit((line) => sent.push(line));
    let settled = false;
    const answer = screen.ask({ hint: 'Pick', keys: ['1', '2'] }).then((value) => { settled = true; return value; });
    term.type('x');
    term.type('9');
    term.type('\x1b[200~12\x1b[201~');
    term.type('\r');
    term.type('\x7f');
    await term.settle();
    expect(settled).toBe(false);
    expect(term.viewport().find(isField)).toBe(INK ? '▌ Pick' : ' > Pick');
    term.type('\x1b');
    await new Promise((resolve) => setTimeout(resolve, 60));
    expect(await answer).toBeNull();
    expect(sent).toEqual([]);
  });

  it('answers with the first offered key of a run typed in one read, and takes Ctrl-C and Ctrl-D as before', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const keys: string[] = [];
    screen.onInterrupt((key) => keys.push(key));
    const run = screen.ask({ keys: ['1', '2', '3'] });
    term.type('x32');
    expect(await run).toBe('3');
    const ctrlC = screen.ask({ keys: ['y', 'n'] });
    term.type('\x03');
    expect(await ctrlC).toBeNull();
    const ctrlD = screen.ask({ keys: ['y', 'n'] });
    term.type('\x04');
    expect(await ctrlD).toBeNull();
    expect(keys).toEqual(['ctrl-c', 'ctrl-d']);
    // Keys match as typed: Y is not y.
    let settled = false;
    const exact = screen.ask({ keys: ['y'] }).then((value) => { settled = true; return value; });
    term.type('Y');
    await term.settle();
    expect(settled).toBe(false);
    term.type('y');
    expect(await exact).toBe('y');
  });

  it('gives the draft back, leaves the queue alone, and an empty list of keys is a line question', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    const sent: string[] = [];
    screen.onSubmit((line) => sent.push(line));
    screen.setBusy(true);
    term.type('later');
    term.type('\r');
    term.type('a draft');
    const answer = screen.ask({ hint: 'Pick', keys: ['1', '2'] });
    await term.settle();
    expect(screen.queued()).toEqual(['later']);
    expect(term.viewport().some((row) => row.includes('a draft'))).toBe(false);
    screen.setBusy(false);
    expect(sent).toEqual([]);
    term.type('1');
    expect(await answer).toBe('1');
    expect(sent).toEqual(['later']);
    await term.settle();
    expect(term.viewport().some((row) => row.startsWith(INK ? '▌ a draft' : ' > a draft'))).toBe(true);
    term.type('\r');
    expect(sent).toEqual(['later', 'a draft']);
    const line = screen.ask({ hint: 'Type', keys: [] });
    term.type('go on');
    term.type('\r');
    expect(await line).toBe('go on');
  });
});

describe('terminal modes', () => {
  it('turns on bracketed paste and raw mode, and restores both, the cursor and the screen on stop', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.commit('kept');
    await term.settle();
    expect(term.raw).toContain('\x1b[?2004h');
    expect(term.rawMode).toBe(true);
    expect(term.raw).not.toContain('\x1b[?1000h');
    screen.stop();
    await term.settle();
    expect(term.raw.endsWith('\x1b[?2004l\x1b[?25h')).toBe(true);
    expect(term.rawMode).toBe(false);
    expect(term.all()).toContain('kept');
    expect(term.all().some((row) => isRule(row) || isField(row) || row.includes(STATUS))).toBe(false);
  });

  it('restores the terminal modes when the process exits without a stop', async () => {
    const term = new FakeTerminal(80, 24);
    const before = process.listeners('exit');
    open(term, { mouseCaret: true });
    await term.settle();
    const ours = process.listeners('exit').filter((listener) => !before.includes(listener));
    expect(ours).toHaveLength(1);
    // Called directly: emitting 'exit' would run the test runner's own handlers too.
    (ours[0] as () => void)();
    expect(term.raw).toContain('\x1b[?1006l\x1b[?1000l\x1b[?2004l\x1b[?25h');
    expect(term.rawMode).toBe(false);
  });

  it('suspends for another screen and comes back', async () => {
    const term = new FakeTerminal(80, 24);
    const screen = open(term);
    screen.setStatus(STATUS);
    screen.commit('before');
    screen.suspend();
    await term.settle();
    expect(term.rawMode).toBe(false);
    expect(term.all()).toContain('before');
    expect(term.all().some(isField)).toBe(false);
    screen.resume();
    await term.settle();
    expect(term.rawMode).toBe(true);
    expect(box(term).status).toBe(23 - UNDER);
  });
});
