// The Ink screen's live frame in the signal rail look, as a pure function of
// its state and the window: the status row, the plan, the reply, the composer
// and the footer; what each layout tier keeps; and that however much there is
// to show it is never taller or wider than the window, its last row the
// footer.

import { describe, expect, it } from 'vitest';
import { LineEditor } from '../src/input/editor.js';
import { displayWidth, stripAnsi } from '../src/input/width.js';
import { composeFrame, type FrameState } from '../src/ink/layout.js';
import { agentRows, footerRow, noteRows, planRows, replyRows, sideRows, statusRow, STRIP_ROWS, type Activity, type Live } from '../src/ink/live.js';
import { SIDE_COLUMNS, tierFor, transcriptWidth } from '../src/ink/tier.js';
import type { PlanStep } from '../src/protocol.js';
import { fgCode, GRADIENT_CYCLE_MS, gradientAt, gradientPhase, LIME, makeTheme, ORANGE, YELLOW } from '../src/theme.js';

const NOW = 10_000;
const PLAIN = makeTheme({ color: false, truecolor: true });
const COLOR = makeTheme({ color: true, truecolor: true });
const CAPTION = { clock: '14:39:37', provider: 'OpenRouter', model: 'Nemotron 3 Ultra 550B' };
const COUNTED = { tokens_in: 14500, tokens_out: 48, tokens_out_exact: false, lines_added: 3, lines_removed: 1 };
const THINKING: Activity = { state: 'working', label: 'Thinking', percent: null, since: NOW - 6000, tokens: 48 };
const STEPS: PlanStep[] = [
  { id: 'S1', title: 'Read cli.py', status: 'completed' },
  { id: 'S2', title: 'Add the flag', status: 'in_progress' },
  { id: 'S3', title: 'Run the tests', status: 'pending' },
  { id: 'S4', title: 'Fix the lint', status: 'blocked' },
];
const LIVE: Live = {
  calls: [{ label: 'Bash', target: 'npm test' }], plan: STEPS,
  agents: [{ id: '1', number: 1, kind: 'worker', status: 'running', task: 'port the parser', activity: 'Reading parser.py' }],
  notes: [{ state: 'running', text: 'Reviewing the diff' }],
};

const state = (over: Partial<FrameState> = {}): FrameState => ({
  editor: new LineEditor(), reply: '', status: '', caption: '', meter: null, progress: null, panel: null,
  pending: [], busy: false, ask: null, color: false, truecolor: true, now: NOW, ...over,
});
const plain = (over: Partial<FrameState>, columns = 80, rows = 24): string[] => composeFrame(state(over), columns, rows).plain;
/** A field with `text` typed into it (the constructor's argument is the placeholder). */
const typed = (text: string): LineEditor => {
  const editor = new LineEditor();
  editor.insert(text);
  return editor;
};
const BUSY = { busy: true, progress: THINKING, live: LIVE, reply: 'one\ntwo\nthree\nfour\nfive\nsix', meter: COUNTED };

describe('the status row', () => {
  it('is a rail cell, what is happening and the readout, the hint last', () => {
    expect(stripAnsi(statusRow(THINKING, NOW, 100, PLAIN))).toBe('┃ Thinking… (6s · ↓ 48 tokens · esc to interrupt)');
    expect(stripAnsi(statusRow({ ...THINKING, label: 'Running npm test', tokens: 1240, since: NOW - 83_000 }, NOW, 100, PLAIN)))
      .toBe('┃ Running npm test… (1m 23s · ↓ 1.2k tokens · esc to interrupt)');
    expect(stripAnsi(statusRow({ ...THINKING, tokens: 0 }, NOW, 100, PLAIN))).toBe('┃ Thinking… (6s · esc to interrupt)');
  });

  it('does not say the model is working, or offer to interrupt, while it waits for the user', () => {
    expect(stripAnsi(statusRow({ ...THINKING, label: 'Waiting for your approval', waiting: true }, NOW, 100, PLAIN))).toBe('┃ Waiting for your approval… (6s · ↓ 48 tokens)');
  });

  it('gives up the hint, then the tokens, then the clock, as the window narrows, and then cuts the words', () => {
    const at = (width: number) => stripAnsi(statusRow({ ...THINKING, label: 'Reading parser.py' }, NOW, width, PLAIN));
    expect(at(60)).toBe('┃ Reading parser.py… (6s · ↓ 48 tokens · esc to interrupt)');
    expect(at(50)).toBe('┃ Reading parser.py… (6s · ↓ 48 tokens)');
    expect(at(30)).toBe('┃ Reading parser.py… (6s)');
    expect(at(22)).toBe('┃ Reading parser.py…');
    expect(at(12)).toBe('┃ Reading p…');
    for (const width of [5, 12, 22, 30, 50, 60, 100]) expect(displayWidth(at(width))).toBeLessThanOrEqual(width);
  });

  it('draws its rail cell on the shared colour cycle: red at the start, green half a cycle on, red again after a cycle', () => {
    const cell = (now: number) => statusRow(THINKING, now, 100, COLOR).split('┃')[0]!;
    expect(cell(0)).toBe(fgCode(gradientAt(0), true));
    expect(cell(0)).toBe('\x1b[38;2;220;38;38m');
    expect(cell(GRADIENT_CYCLE_MS / 2)).toBe(fgCode(gradientAt(0.5), true));
    expect(cell(GRADIENT_CYCLE_MS / 2)).not.toBe(cell(0));
    expect(cell(GRADIENT_CYCLE_MS)).toBe(cell(0));
    expect(cell(300)).toBe(fgCode(gradientAt(gradientPhase(300)), true));
  });

  it('has the words in the terminal\'s own colour and the suffix dim, and the same words at every moment of the cycle', () => {
    const row = statusRow({ ...THINKING, since: 101_800 - 6000 }, 101_800, 100, COLOR);
    expect(row).toContain('┃\x1b[39m Thinking…');
    expect(row.endsWith('Thinking…\x1b[2m (6s · ↓ 48 tokens · esc to interrupt)\x1b[22m')).toBe(true);
    expect(stripAnsi(statusRow({ ...THINKING, since: 101_800 - 6000 }, 101_900, 100, COLOR))).toBe(stripAnsi(row));
  });

  it('keeps the rail orange and still while the user is being asked', () => {
    const waiting = { ...THINKING, label: 'Waiting for your approval', waiting: true };
    const rail = `${fgCode(ORANGE, true)}┃\x1b[39m`;
    expect(statusRow(waiting, 0, 100, COLOR).startsWith(rail)).toBe(true);
    expect(statusRow(waiting, 1234, 100, COLOR).startsWith(rail)).toBe(true);
  });
});

describe('the plan', () => {
  it('is a checklist on a thin rail: ○ waiting, ◐ in progress, ◉ done, ! blocked', () => {
    expect(planRows(STEPS, 6, 80, PLAIN)).toEqual(['│ ◉ Read cli.py', '│ ◐ Add the flag', '│ ○ Run the tests', '│ ! Fix the lint']);
  });

  it('paints the step in progress lime and bold, a done step dim and struck through, a blocked one yellow', () => {
    const [done, active, waiting, blocked] = planRows(STEPS, 6, 80, COLOR);
    const rail = '\x1b[2m│\x1b[22m';
    expect(done).toBe(`${rail} \x1b[2m◉ \x1b[9mRead cli.py\x1b[29m\x1b[22m`);
    expect(active).toBe(`${rail} ${fgCode(LIME, true)}◐\x1b[39m \x1b[1mAdd the flag\x1b[22m`);
    expect(waiting).toBe(`${rail} ○ Run the tests`);
    expect(blocked.startsWith(`${rail} ${fgCode(YELLOW, true)}!\x1b[39m`)).toBe(true);
  });

  it('shows a window of the steps and how many more, when there are more than the room', () => {
    const steps: PlanStep[] = Array.from({ length: 9 }, (_, index) => ({ id: `S${index}`, title: `step ${index}`, status: index < 4 ? 'completed' : index === 4 ? 'in_progress' : 'pending' }));
    // Six rows: five steps from the one before the first not done, and the rest counted.
    expect(planRows(steps, 6, 80, PLAIN)).toEqual(['│ ◉ step 3', '│ ◐ step 4', '│ ○ step 5', '│ ○ step 6', '│ ○ step 7', '│ … +4 more']);
    expect(planRows(steps, 2, 80, PLAIN)).toEqual(['│ ◐ step 4', '│ … +8 more']);
    expect(planRows(steps, 1, 80, PLAIN)).toEqual(['│ ◐ step 4']);
    expect(planRows(steps, 0, 80, PLAIN)).toEqual([]);
    expect(planRows([], 6, 80, PLAIN)).toEqual([]);
    // Everything done: the last steps.
    expect(planRows(steps.map((step) => ({ ...step, status: 'completed' })), 3, 80, PLAIN)).toEqual(['│ ◉ step 7', '│ ◉ step 8', '│ … +7 more'].slice(0, 3));
  });

  it('cuts a long title to the row', () => {
    const rows = planRows([{ id: 'S1', title: 'x'.repeat(100), status: 'pending' }], 6, 30, PLAIN);
    expect(displayWidth(rows[0]!)).toBeLessThanOrEqual(30);
    expect(rows[0]!.endsWith('…')).toBe(true);
  });
});

describe('agents, notes and the reply', () => {
  it('shows an agent that works as ⎇ number kind status and what it is doing', () => {
    expect(agentRows(LIVE.agents, 3, 80, PLAIN)).toEqual(['⎇ 1 worker  running  Reading parser.py']);
    const many = Array.from({ length: 5 }, (_, index) => ({ id: String(index), number: index + 1, kind: 'worker', status: 'running', task: `task ${index}` }));
    expect(agentRows(many, 3, 80, PLAIN)).toEqual(['⎇ 1 worker  running  task 0', '⎇ 2 worker  running  task 1', '  … +3 more']);
  });

  it('shows a review or a verification that runs as a glyph and its headline, the glyph lime while it runs', () => {
    expect(noteRows(LIVE.notes, 2, 80, PLAIN)).toEqual(['· Reviewing the diff']);
    expect(noteRows([{ state: 'passed', text: 'ok' }, { state: 'warning', text: 'hm' }, { state: 'failed', text: 'no' }], 2, 80, PLAIN)).toEqual(['✓ ok', '! hm']);
    expect(noteRows(LIVE.notes, 2, 80, COLOR)).toEqual([`${fgCode(LIME, true)}·\x1b[39m Reviewing the diff`]);
  });

  it('is the markdown on a heavy lime rail, the last rows of it, the blank rows inside it on the rail too', () => {
    expect(replyRows('I wrote **notes.txt**.\n\n- one\n- two', 10, 80, PLAIN)).toEqual(['┃ I wrote notes.txt.', '┃', '┃ - one', '┃ - two']);
    expect(replyRows('a\nb\nc\nd', 2, 80, PLAIN)).toEqual(['┃ c', '┃ d']);
    expect(replyRows('word '.repeat(40), 10, 30, PLAIN).every((row) => displayWidth(row) <= 30)).toBe(true);
    expect(replyRows('a', 10, 80, COLOR)).toEqual([`${fgCode(LIME, true)}┃\x1b[39m a`]);
  });
});

describe('the footer', () => {
  const footer = (over: Partial<Parameters<typeof footerRow>[0]> = {}, width = 100) => stripAnsi(footerRow({
    status: '', asking: false, askFooter: '', busy: false, queued: 0, caption: CAPTION, meter: null, ...over,
  }, width, { color: false, truecolor: true }, PLAIN));

  it('says Enter sends between turns, on the rail\'s left edge, with the clock, provider and model ending on the last column', () => {
    expect(footer()).toBe('  Enter to send' + ' '.repeat(100 - 15 - 45) + '14:39:37 · OpenRouter · Nemotron 3 Ultra 550B');
    expect(footer()).toHaveLength(100);
  });

  it('carries the counts after the hint when they fit, the caption giving up the provider and the model first', () => {
    const wide = footer({ meter: COUNTED }, 120);
    expect(wide).toBe('  Enter to send  +3 lines, -1 line, ~14k context, ~48 out' + ' '.repeat(120 - 57 - 45) + '14:39:37 · OpenRouter · Nemotron 3 Ultra 550B');
    // Between the full sentence and nothing, the short form of the counts; the caption is not given up for them.
    const narrow = footer({ meter: COUNTED }, 95);
    expect(narrow.startsWith('  Enter to send  +3 -1  ~14k ctx  ~48 out')).toBe(true);
    expect(narrow.endsWith('14:39:37 · OpenRouter · Nemotron 3 Ultra 550B')).toBe(true);
    expect(displayWidth(narrow)).toBe(95);
    expect(footer({ meter: COUNTED }, 71)).toBe('  Enter to send  +3 -1' + ' '.repeat(71 - 15 - 7 - 45) + '14:39:37 · OpenRouter · Nemotron 3 Ultra 550B');
    expect(footer({ meter: COUNTED }, 70)).toBe('  Enter to send' + ' '.repeat(70 - 15 - 45) + '14:39:37 · OpenRouter · Nemotron 3 Ultra 550B');
    expect(footer({}, 50)).toBe('  Enter to send' + ' '.repeat(50 - 15 - 32) + '14:39:37 · Nemotron 3 Ultra 550B');
    expect(footer({}, 40)).toBe('  Enter to send' + ' '.repeat(40 - 15 - 8) + '14:39:37');
    expect(footer({}, 20)).toBe('  Enter to send');
  });

  it('says how to stop a turn and that Enter queues, and how many lines wait', () => {
    expect(footer({ busy: true })).toBe('  esc/ctrl-c to interrupt · enter queues the next task');
    expect(footer({ busy: true, queued: 2 })).toBe('  esc/ctrl-c to interrupt · enter queues the next task · 2 queued');
    expect(footer({ busy: true, queued: 2 }, 50)).toBe('  esc to interrupt · enter queues · 2 queued');
    expect(footer({ busy: true, queued: 2 }, 35)).toBe('  esc to interrupt · 2 queued');
    expect(footer({ busy: true, queued: 2 }, 20)).toBe('  esc to interrupt …');
    expect(footer({ busy: true, meter: COUNTED }, 120)).toContain('  +3 lines, -1 line, ~14k context, ~48 out');
  });

  it('is the question\'s own line while one is open, and a status row replaces all of it', () => {
    expect(footer({ asking: true, askFooter: 'esc refuses · ctrl-c interrupts' })).toBe('  esc refuses · ctrl-c interrupts');
    expect(footer({ asking: true })).toBe('  esc to cancel');
    expect(footer({ status: 'status: thinking', busy: true })).toBe('  status: thinking');
  });
});

describe('the frame', () => {
  it('is, top to bottom: the reply, the call, the status, the plan, the notes, the agents, the box, the footer, with no blank row between', () => {
    const rows = plain(BUSY, 80, 40);
    const at = (text: string) => rows.findIndex((row) => row.includes(text));
    expect(at('┃ one')).toBe(0);
    expect(rows[5]).toBe('┃ six');
    expect(rows[6]).toBe('│ Bash npm test');
    expect(rows[7]).toMatch(/^┃ Thinking… \(6s · ↓ 48 tokens · esc to interrupt\)$/);
    expect(rows.slice(8, 12)).toEqual(['│ ◉ Read cli.py', '│ ◐ Add the flag', '│ ○ Run the tests', '│ ! Fix the lint']);
    expect(rows[12]).toBe('· Reviewing the diff');
    expect(rows[13]).toBe('⎇ 1 worker  running  Reading parser.py');
    expect(rows[14].trimEnd()).toBe('▌');
    expect(rows[15]).toMatch(/^ {2}esc\/ctrl-c to interrupt · enter queues the next task {2}\+3 -1/);
    expect(rows).toHaveLength(16);
  });

  it('has no rule above or below the field, one bar in front of it, the placeholder dim', () => {
    const editor = Object.assign(new LineEditor('Describe your first task'), { placeholderVisible: true });
    const frame = composeFrame(state({ editor, color: true, caption: CAPTION }), 80, 24);
    expect(frame.plain.slice(0, 2)).toEqual(['▌ Describe your first task', expect.stringMatching(/^ {2}Enter to send/)]);
    expect(frame.plain.some((row) => /^ ?[─━]+$/.test(row))).toBe(false);
    expect(frame.rows[0]!.startsWith(`${fgCode(LIME, true)}▌\x1b[39m `)).toBe(true);
    expect(frame.rows[0]).toContain('\x1b[2m');
    expect(frame.field).toMatchObject({ first: 0, count: 1, prefix: 2 });
  });

  it('keeps the bar on every row of a field that wraps', () => {
    const frame = composeFrame(state({ editor: typed('word '.repeat(30)) }), 40, 24);
    const rows = frame.plain.slice(frame.field.first, frame.field.first + frame.field.count);
    expect(rows.length).toBeGreaterThan(2);
    for (const row of rows) expect(row.startsWith('▌ ')).toBe(true);
    // The whole window less the bar and its gap; the field keeps its own last column for the caret.
    expect(frame.field.inner).toBe(40 - 2);
    expect(Math.max(...rows.map(displayWidth))).toBeLessThanOrEqual(40);
  });

  it('colours the bar by state: lime between turns, the colour cycle while one runs, orange while a question is open', () => {
    const bar = (over: Partial<FrameState>, now = NOW) => composeFrame(state({ color: true, now, ...over }), 80, 24).rows.find((row) => row.includes('▌'))!.split('▌')[0]!;
    expect(bar({})).toBe(fgCode(LIME, true));
    expect(bar({ busy: true }, 0)).toBe(fgCode(gradientAt(0), true));
    expect(bar({ busy: true }, GRADIENT_CYCLE_MS / 2)).toBe(fgCode(gradientAt(0.5), true));
    expect(bar({ busy: true }, 0)).not.toBe(bar({ busy: true }, GRADIENT_CYCLE_MS / 2));
    // A question open in the middle of a turn wins over the turn.
    expect(bar({ busy: true, ask: 'Press y or n' })).toBe(fgCode(ORANGE, true));
    expect(bar({ ask: 'Press y or n' })).toBe(fgCode(ORANGE, true));
  });

  it('draws no blank row between its regions, nor above or below them', () => {
    expect(plain({ progress: THINKING, busy: true }, 80, 24)[0]).toMatch(/^┃ Thinking/);
    expect(plain({ progress: THINKING, busy: true }, 80, 12)[0]).toMatch(/^┃ Thinking/);
    for (const [columns, rows] of [[40, 12], [80, 24], [200, 14], [50, 60]] as const) {
      const frame = plain({ ...BUSY, caption: CAPTION }, columns, rows);
      expect(frame.filter((row) => row.trim() === ''), `${columns}x${rows}`).toEqual([]);
    }
  });

  it('keeps the field, the footer and the status row when the window is short', () => {
    for (const rows of [5, 6, 8, 12]) {
      const frame = plain({ ...BUSY, reply: 'a\nb\nc\nd\ne\nf' }, 80, rows);
      expect(frame.length, `${rows} rows`).toBeLessThanOrEqual(rows);
      expect(frame.filter((row) => row.startsWith('▌')), `${rows} rows`).toHaveLength(1);
      expect(frame.at(-1), `${rows} rows`).toMatch(/^ {2}esc/);
    }
    // 80x12 is a short-wide window now: the status row and the reply, no plan (it was the compact layout's).
    const at12 = plain({ ...BUSY, reply: 'a\nb\nc\nd\ne\nf', live: { ...LIVE, plan: STEPS } }, 80, 12);
    expect(at12.some((row) => /^┃ Thinking/.test(row))).toBe(true);
    expect(at12.some((row) => /[◉◐○]/.test(row))).toBe(false);
    expect(at12.filter((row) => /^┃ [a-f]$/.test(row))).toHaveLength(6);
    // The footer is the last row of the frame.
    expect(at12.at(-1)).toMatch(/^ {2}esc/);
  });

  it.each([[2, 1], [3, 2], [4, 3], [6, 5], [8, 5]] as const)('gives a long field every row but the footer\'s, and the footer when it fits (%i rows, %i field rows)', (rows, fieldRows) => {
    const frame = composeFrame(state({ ...BUSY, editor: typed('word '.repeat(60)) }), 40, rows);
    expect(frame.rows.length).toBeLessThanOrEqual(rows);
    expect(frame.field.count).toBe(fieldRows);
    expect(frame.field.maxRows).toBeGreaterThanOrEqual(1);
    expect(frame.plain.filter((row) => row.startsWith('▌ ') || row === '▌')).toHaveLength(frame.field.count);
    // The footer is the row under the field, the frame's last.
    expect(frame.plain.at(-1)).toMatch(/^ {2}esc/);
  });

  it.each([[80, 24], [40, 12], [200, 50], [30, 8], [120, 6], [120, 40], [300, 60], [50, 60], [200, 14], [59, 39], [160, 40]] as const)('is never taller than the window, nor wider than it, with everything to show (%i x %i)', (columns, rows) => {
    const many: Live = {
      calls: [{ label: 'Bash', target: 'x'.repeat(300) }, { label: 'Read File', target: 'y' }, { label: 'Third', target: 'z' }],
      plan: Array.from({ length: 30 }, (_, index) => ({ id: `S${index}`, title: `a plan step with a long title number ${index}`, status: index < 9 ? 'completed' : 'pending' })),
      agents: Array.from({ length: 8 }, (_, index) => ({ id: String(index), number: index, kind: 'worker', status: 'running', task: 't'.repeat(200) })),
      notes: [{ state: 'running', text: 'r'.repeat(300) }, { state: 'running', text: 'v' }, { state: 'running', text: 'w' }],
    };
    const editor = new LineEditor('word '.repeat(60));
    for (const color of [false, true]) {
      const frame = composeFrame(state({
        busy: true, progress: { ...THINKING, label: 'x'.repeat(300) }, live: many, reply: Array.from({ length: 80 }, (_, index) => `reply row ${index}`).join('\n'),
        meter: COUNTED, pending: ['one', 'two'], editor, color,
      }), columns, rows);
      expect(frame.rows.length, `${columns}x${rows}`).toBeLessThanOrEqual(rows);
      for (const row of frame.plain) expect(displayWidth(row)).toBeLessThanOrEqual(columns);
      for (const row of frame.rows) expect(displayWidth(stripAnsi(row))).toBeLessThanOrEqual(columns);
      expect(frame.rows.map(stripAnsi)).toEqual(frame.plain);
      // The box and the footer are kept first: the field is there, and the footer is the last row when there is room for both.
      expect(frame.field.count).toBeGreaterThan(0);
      if (rows > frame.field.count) expect(frame.plain.at(-1)!.replace(/ *╎.*$/, '')).toMatch(/^ {2}esc/);
    }
  });

  it('is cut to its room by the plan before the reply, the reply keeping three rows', () => {
    const big: Live = {
      calls: [...LIVE.calls, { label: 'Read File', target: 'cli.py' }], agents: [], notes: [{ state: 'running', text: 'r' }, { state: 'running', text: 'v' }],
      plan: Array.from({ length: 30 }, (_, index) => ({ id: `S${index}`, title: `step ${index}`, status: 'pending' })),
    };
    // The smallest compact window: 16 rows. The box, the footer and the status row 3, the two calls 2, leaves 11: three for the reply, six for the plan, two for the notes.
    const frame = plain({ busy: true, progress: THINKING, live: big, reply: 'a\nb\nc\nd\ne' }, 80, 16);
    expect(frame.filter((row) => /^┃ [a-e]$/.test(row))).toEqual(['┃ c', '┃ d', '┃ e']);
    expect(frame.filter((row) => row.includes('○'))).toHaveLength(5);
    expect(frame.filter((row) => row.includes('… +25 more'))).toHaveLength(1);
    expect(frame).toHaveLength(16);
  });

  it('puts a question\'s hint in the empty box and its own footer under it, over the turn\'s', () => {
    const rows = plain({ busy: true, progress: THINKING, ask: 'Press y, a or n then Enter', askFooter: 'esc refuses · ctrl-c interrupts' }, 80, 24);
    expect(rows).toContain('▌ Press y, a or n then Enter');
    expect(rows.at(-1)).toBe('  esc refuses · ctrl-c interrupts');
  });

  it('leaves the box empty while a turn runs, and counts the queue in the footer instead', () => {
    const rows = plain({ busy: true, pending: ['a', 'b'] }, 80, 24);
    expect(rows.find((row) => row.startsWith('▌'))!.trimEnd()).toBe('▌');
    expect(rows.at(-1)).toBe('  esc/ctrl-c to interrupt · enter queues the next task · 2 queued');
  });

  it('still sits the right-hand column beside the left, when a caller gives one', () => {
    const panel = { width: 20, rows: ['PLAN 0/2', '─'.repeat(20), 'S1 ● Read'] };
    const frame = composeFrame(state({ panel, busy: true, progress: THINKING }), 100, 24);
    expect(frame.plain[0]!.endsWith('  PLAN 0/2')).toBe(true);
    for (const row of frame.plain) expect(displayWidth(row)).toBeLessThanOrEqual(100);
    // In a standard window it takes the side column's place.
    const standard = composeFrame(state({ panel, busy: true, progress: THINKING, live: LIVE }), 120, 40);
    expect(standard.plain.some((row) => row.includes('╎'))).toBe(false);
    expect(standard.plain[0]!.endsWith('  PLAN 0/2')).toBe(true);
  });
});

describe('the layout tiers', () => {
  const MANY: PlanStep[] = Array.from({ length: 9 }, (_, index) => ({ id: `S${index}`, title: `step ${index}`, status: index < 3 ? 'completed' : index === 3 ? 'in_progress' : 'pending' }));
  const EVERYTHING = { ...BUSY, caption: CAPTION, live: { ...LIVE, plan: MANY, notes: [...LIVE.notes, { state: 'running' as const, text: 'Verifying the change' }] } };
  const has = (rows: string[], test: RegExp): number => rows.filter((row) => test.test(row)).length;

  it('keeps one status row, one note and the box in a micro window: no call row, no plan, no agents (40x12)', () => {
    const rows = plain(EVERYTHING, 40, 12);
    expect(tierFor(40, 12)).toBe('micro');
    expect(has(rows, /^┃ Thinking/)).toBe(1);
    expect(has(rows, /^│ Bash/)).toBe(0);
    expect(has(rows, /[◉◐○]/)).toBe(0);
    expect(has(rows, /⎇/)).toBe(0);
    expect(has(rows, /^· /)).toBe(1);
    expect(rows.at(-2)!.startsWith('▌')).toBe(true);
    expect(rows.at(-1)).toMatch(/^ {2}esc/);
  });

  it('keeps one status row and the agents in a short wide window, and no plan (200x14)', () => {
    const rows = plain(EVERYTHING, 200, 14);
    expect(tierFor(200, 14)).toBe('short-wide');
    expect(has(rows, /^┃ Thinking/)).toBe(1);
    expect(has(rows, /^│ Bash/)).toBe(0);
    expect(has(rows, /[◉◐○]/)).toBe(0);
    expect(has(rows, /^⎇ 1 worker/)).toBe(1);
    expect(rows.at(-1)).toMatch(/^ {2}esc.*\+3 lines/);
  });

  it('keeps the whole compact layout at 80x24: the call, the status row, six rows of plan, the notes, the agents', () => {
    const rows = plain(EVERYTHING, 80, 24);
    expect(tierFor(80, 24)).toBe('compact');
    expect(has(rows, /^│ Bash npm test$/)).toBe(1);
    expect(has(rows, /^│ [◉◐○!] |^│ … \+\d+ more$/)).toBe(6);
    expect(has(rows, /^⎇ /)).toBe(1);
    expect(rows.some((row) => row.includes('╎'))).toBe(false);
  });

  it.each([[120, 40, 30], [300, 60, 34], [100, 30, 30], [160, 40, 34]] as const)('draws a side column at %ix%i: %i columns flush right, its dim rail on every row, the plan whole, the agents, the session', (columns, rows, side) => {
    const frame = composeFrame(state({ ...EVERYTHING, color: true }), columns, rows);
    const width = columns - side;
    expect(SIDE_COLUMNS[tierFor(columns, rows)]).toBe(side);
    expect(transcriptWidth(columns, rows)).toBe(width);
    for (const row of frame.plain) {
      expect(row[width], row).toBe('╎');
      expect(displayWidth(row)).toBeLessThanOrEqual(columns);
    }
    for (const row of frame.rows) expect(row).toContain('\x1b[2m╎\x1b[22m');
    const right = frame.plain.map((row) => row.slice(width + 2));
    // Each block under a one-word heading, all of the plan (not six rows), the counts and no caption while a turn runs.
    expect(right.filter((row) => ['plan', 'agents', 'session'].includes(row))).toEqual(['plan', 'agents', 'session']);
    expect(right.filter((row) => /^[◉◐○] step \d$/.test(row))).toHaveLength(9);
    expect(right.some((row) => row.startsWith('⎇ 1 worker'))).toBe(true);
    expect(right.at(-1)).toBe('+3 -1  ~14k ctx  ~48 out');
    expect(right.some((row) => row.includes('14:39:37'))).toBe(false);
    for (const row of right) expect(displayWidth(row)).toBeLessThanOrEqual(side - 2);
    // The left column keeps the reply, the call and the status row; the footer has only its hint.
    const left = frame.plain.map((row) => row.slice(0, width).trimEnd());
    expect(left.some((row) => /[◉◐○]/.test(row))).toBe(false);
    expect(left.at(-1)).toBe('  esc/ctrl-c to interrupt · enter queues the next task');
    expect(left.some((row) => row === '│ Bash npm test')).toBe(true);
    expect(frame.field.first).toBe(frame.plain.length - 2);
  });

  it('puts the caption in the side column between turns, its parts a row each when they do not fit together', () => {
    const rows = composeFrame(state({ caption: CAPTION, meter: COUNTED }), 120, 40).plain.map((row) => row.slice(92));
    expect(rows).toEqual(['session', '+3 -1  ~14k ctx  ~48 out', '14:39:37 · OpenRouter', 'Nemotron 3 Ultra 550B']);
    expect(sideRows({ calls: [], plan: [], agents: [], notes: [] }, null, '', 10, 30, { color: false, truecolor: true }, PLAIN)).toEqual([]);
  });

  it('uses the whole window at 300x60: no cap on the transcript, the side column on the right edge', () => {
    const frame = composeFrame(state(EVERYTHING), 300, 60);
    expect(tierFor(300, 60)).toBe('wide');
    expect(frame.plain.every((row) => row.indexOf('╎') === 266)).toBe(true);
    expect(frame.field.inner).toBe(266 - 2);
  });

  it('stacks the plan, the agents and the counts in a strip of five rows at most above the box at 50x60', () => {
    const rows = plain(EVERYTHING, 50, 60);
    expect(tierFor(50, 60)).toBe('tall-narrow');
    expect(rows.some((row) => row.includes('╎'))).toBe(false);
    const head = rows.findIndex((row) => row.startsWith('│ plan · agents'));
    const field = rows.findIndex((row) => row.startsWith('▌'));
    expect(head).toBeGreaterThan(0);
    // The heading, then the items, then the box: directly above it, five rows at most.
    expect(field - head).toBeLessThanOrEqual(STRIP_ROWS);
    expect(rows[head]).toBe('│ plan · agents  +3 -1  ~14k ctx  ~48 out');
    expect(rows.slice(head + 1, field).some((row) => /… \+\d+ more/.test(row))).toBe(true);
    expect(rows.slice(head + 1, field).some((row) => row.startsWith('⎇ 1 worker'))).toBe(true);
    // The counts are the strip's, not the footer's.
    expect(rows.at(-1)).toBe('  esc to interrupt · enter queues');
    // Between turns it is the counts alone, and the caption stays in the footer.
    const idle = plain({ caption: CAPTION, meter: COUNTED }, 50, 60);
    expect(idle).toEqual(['│ session  +3 -1  ~14k ctx  ~48 out', '▌  ', '  Enter to send   14:39:37 · Nemotron 3 Ultra 550B']);
  });
});
