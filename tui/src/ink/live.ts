// The rows of the live frame that say what the model is doing, in the signal
// rail look: the status row with its colour-cycling rail cell, the tool call
// that is running, the plan as a checklist, the background agents, the review
// and verify one-liners, the reply as it streams, and the footer under the box.
// Pure: the clock and the window are handed in, strings come back styled by
// the theme (and plain, with the same layout, when it has no colour).

import { displayWidth, fit } from '../input/width.js';
import { elapsedText, oneLine, tokenCount } from '../format.js';
import { meterLine, visibleWidth, type Look, type Progress } from '../live/rows.js';
import { renderMarkdown } from '../markdown.js';
import type { AgentCard, Caption, Meter, PlanStep } from '../protocol.js';
import { gradientAt, gradientPhase, type Theme } from '../theme.js';

/** The status row's state: the live progress, minus the bar the Python UI drew. */
export interface Activity extends Progress {
  /** Waiting on the user (an approval, a question): no interrupt hint, the model is not working. */
  waiting?: boolean;
}

/** A tool call that has started and not yet ended. */
export interface Call {
  label: string;
  target: string;
}

/** A review or a verification: how it stands, and the one line it says. */
export interface Note {
  state: 'running' | 'passed' | 'warning' | 'failed';
  text: string;
}

/** What the app keeps for the live frame besides the reply and the box. */
export interface Live {
  calls: Call[];
  plan: PlanStep[];
  agents: AgentCard[];
  notes: Note[];
}

export const NO_LIVE: Live = { calls: [], plan: [], agents: [], notes: [] };

/** The most rows of the plan, its "+N more" line included. */
export const PLAN_ROWS = 6;
export const AGENT_ROWS = 3;
export const CALL_ROWS = 2;
export const NOTE_ROWS = 2;
/** Visible rows of the reply in progress. */
export const REPLY_ROWS = 10;
/** The rail glyphs: heavy for the answer, what the model says and asks, thin for tool rows and the plan, double for the user's own task. */
export const RAIL = { heavy: '┃', thin: '│', double: '║' } as const;

const pad = (count: number): string => ' '.repeat(Math.max(0, count));
/** The blank rail cell and its space, in front of a row that has no rail of its own. */
const BLANK_RAIL = '  ';

/** A row of a block: the painted rail cell and a space, then the text. A blank row keeps the rail and drops the space. */
export const railed = (cell: string, text: string): string => (text === '' ? cell : `${cell} ${text}`);

/** `│ Name target`: the rail cell, the name in bold, the target as it is, cut to the row. */
export function callHeader(cell: string, label: string, target: string, width: number, theme: Theme): string {
  const name = fit(oneLine(label) || 'Tool', Math.max(1, width - 2));
  const room = width - 2 - displayWidth(name) - 1;
  const rest = oneLine(target);
  return railed(cell, theme.bold(name) + (rest && room > 0 ? ' ' + fit(rest, room) : ''));
}

/**
 * `┃ Running npm test… (6s · ↓ 48 tokens · esc to interrupt)`: a heavy rail
 * cell on the shared colour cycle (orange and still while the user is being
 * asked), the words in the terminal's own colour, the brackets dim. The suffix
 * gives up its parts as the window narrows; the words are cut last.
 */
export function statusRow(activity: Activity, now: number, width: number, theme: Theme): string {
  const words = `${oneLine(activity.label) || 'Thinking'}…`;
  const elapsed = elapsedText(now - activity.since);
  const tokens = activity.tokens > 0 ? `↓ ${tokenCount(activity.tokens)} tokens` : '';
  const hint = activity.waiting ? '' : 'esc to interrupt';
  const tiers = [[elapsed, tokens, hint], [elapsed, tokens], [elapsed], []].map((parts) => parts.filter(Boolean));
  const room = Math.max(1, width - 2);
  const suffixes = tiers.map((parts) => (parts.length > 0 ? ` (${parts.join(' · ')})` : ''));
  const suffix = suffixes.find((text) => displayWidth(words) + displayWidth(text) <= room) ?? '';
  const cell = activity.waiting ? theme.needsYou(RAIL.heavy) : theme.fg(gradientAt(gradientPhase(now)), RAIL.heavy);
  return railed(cell, fit(words, room - displayWidth(suffix))) + theme.dim(suffix);
}

/** The tool calls that are running, as the record will show them once they end, the rail lime and steady. */
export function callRows(calls: Call[], width: number, theme: Theme): string[] {
  const cell = theme.working(RAIL.thin);
  return calls.slice(-CALL_ROWS).map((call) => callHeader(cell, call.label, call.target, width, theme));
}

const STEP_MARK: Record<string, string> = { pending: '○', in_progress: '◐', completed: '◉', blocked: '!' };

/**
 * The plan as a checklist under the status row, on a dim thin rail: `○` waiting,
 * `◐` in progress in lime, `◉` done, dim and struck through, `!` blocked. More
 * steps than `limit` rows (or `most`, six under the status row): a window
 * that starts on the step before the first one not done, and a dim
 * `… +N more` for the rest. The side column draws it on its own rail.
 */
export function planRows(steps: PlanStep[], limit: number, width: number, theme: Theme, most = PLAN_ROWS, rail = theme.dim(RAIL.thin)): string[] {
  const cap = Math.min(most, limit);
  if (cap <= 0 || steps.length === 0) return [];
  const keep = steps.length > cap ? Math.max(1, cap - 1) : steps.length;
  const active = steps.findIndex((step) => step.status !== 'completed');
  // With room for one step it is the one in progress; with more, the one before it as well.
  const from = Math.max(0, Math.min((active < 0 ? steps.length : active) - (keep > 1 ? 1 : 0), steps.length - keep));
  const rows = steps.slice(from, from + keep).map((step) => {
    const title = fit(oneLine(step.title ?? step.id ?? ''), Math.max(1, width - 4));
    const mark = STEP_MARK[step.status ?? ''] ?? '○';
    switch (step.status) {
      case 'in_progress': return railed(rail, theme.working(mark) + ' ' + theme.bold(title));
      case 'completed': return railed(rail, theme.dim(mark + ' ' + theme.strike(title)));
      case 'blocked': return railed(rail, theme.warning(mark) + ' ' + theme.dim(title));
      default: return railed(rail, mark + ' ' + title);
    }
  });
  if (keep < steps.length && cap > 1) rows.push(railed(rail, theme.dim(`… +${steps.length - keep} more`)));
  return rows;
}

/** The background agents that are working: `⎇ 1 worker  running  Reading parser.py`. */
export function agentRows(agents: AgentCard[], limit: number, width: number, theme: Theme): string[] {
  const cap = Math.min(AGENT_ROWS, limit);
  if (cap <= 0 || agents.length === 0) return [];
  const shown = agents.length > cap ? agents.slice(0, Math.max(1, cap - 1)) : agents;
  const rows = shown.map((agent) => {
    const name = `${agent.number ?? agent.id ?? '?'} ${agent.kind ?? 'agent'}`;
    const what = oneLine(agent.activity || agent.task || '');
    const fixed = 2 + displayWidth(name) + 2 + displayWidth(agent.status ?? '') + 2;
    return theme.working('⎇') + ' ' + name + '  ' + theme.dim(agent.status ?? '') + (what ? '  ' + theme.dim(fit(what, Math.max(1, width - fixed))) : '');
  });
  if (shown.length < agents.length) rows.push(theme.dim(`  … +${agents.length - shown.length} more`));
  return rows;
}

const NOTE_MARK = { running: '·', passed: '✓', warning: '!', failed: '✗' } as const;

/** A review or a verification on its way or just done: a glyph and its headline. */
export function noteRows(notes: Note[], limit: number, width: number, theme: Theme): string[] {
  return notes.slice(0, Math.max(0, Math.min(NOTE_ROWS, limit))).map((note) => {
    const mark = NOTE_MARK[note.state];
    const paint = note.state === 'passed' ? theme.success : note.state === 'failed' ? theme.error : note.state === 'warning' ? theme.warning : theme.working;
    return paint(mark) + ' ' + fit(oneLine(note.text), Math.max(1, width - 2));
  });
}

/** The reply from the last blank line outside a fence that keeps `lines` lines: only that is rendered per chunk. */
function replyTail(reply: string, lines: number): string {
  const all = reply.split('\n');
  let fenced = false;
  let start = 0;
  for (let at = 0; at < all.length - lines; at += 1) {
    if (/^\s*(```|~~~)/.test(all[at]!)) fenced = !fenced;
    else if (!fenced && all[at]!.trim() === '') start = at + 1;
  }
  return all.slice(start).join('\n');
}

/**
 * The reply as it arrives: its markdown on a heavy lime rail, the last
 * `visible` rows of it. The rail turns green when the answer is committed.
 */
export function replyRows(reply: string, visible: number, width: number, theme: Theme): string[] {
  const cell = theme.working(RAIL.heavy);
  return renderMarkdown(replyTail(reply, visible * 2), theme, Math.max(1, width - 2)).slice(-Math.max(1, visible)).map((row) => railed(cell, row));
}

export interface FooterState {
  /** A plain row from `setStatus`: it replaces the hints. */
  status: string;
  /** A question is open: what the footer says is its `footer`. */
  asking: boolean;
  askFooter: string;
  busy: boolean;
  queued: number;
  caption: Caption | string;
  meter: Meter | null;
}

const CAPTION_TIERS = (caption: Caption): string[] => {
  const { clock = '', provider = '', model = '' } = caption;
  return [[clock, provider, model], [clock, model], [clock]].map((parts) => parts.filter(Boolean).join(' · '));
};

/**
 * The one dim row under the box, its text on the same left edge as every
 * rail's (the gutter is blank). Between turns `Enter to send`, the counts and,
 * ending on the last column, the clock, provider and model; while a turn runs
 * how to stop it and that Enter queues, with the number queued and the counts;
 * while a question is open its own line.
 */
export function footerRow(state: FooterState, width: number, look: Look, theme: Theme): string {
  const room = width - BLANK_RAIL.length;
  if (state.status) return BLANK_RAIL + theme.dim(fit(state.status, room));
  if (state.asking) return BLANK_RAIL + theme.dim(fit(state.askFooter || 'esc to cancel', room));

  // The right end: the counts while a turn runs, the caption (and the counts before it) between.
  const queued = state.queued > 0 ? ` · ${state.queued} queued` : '';
  const hints = state.busy
    ? [`esc/ctrl-c to interrupt · enter queues the next task${queued}`, `esc to interrupt · enter queues${queued}`, `esc to interrupt${queued}`]
    : ['Enter to send'];
  const left = hints.find((hint) => displayWidth(hint) <= room) ?? fit(hints[hints.length - 1]!, room);
  const spare = room - displayWidth(left) - 2;
  let counts = meterLine(state.meter, spare, look);
  let caption = '';
  if (!state.busy) {
    const text = typeof state.caption === 'string' ? state.caption : CAPTION_TIERS(state.caption).find((tier) => displayWidth(tier) <= Math.max(0, spare)) ?? '';
    caption = text && displayWidth(text) <= spare ? text : '';
    counts = caption ? meterLine(state.meter, spare - displayWidth(caption) - 2, look) : counts;
  }
  // Counts follow the hint; the caption is flush with the right edge.
  const head = BLANK_RAIL + theme.dim(left) + (counts ? '  ' + counts : '');
  if (!caption) return head;
  const gap = width - visibleWidth(head) - displayWidth(caption);
  return gap >= 2 ? head + pad(gap) + theme.dim(caption) : head;
}

/** The side column's rail: dim, on every row of the frame beside it. */
export const SIDE_RAIL = '╎';
/** The most rows of a tall narrow window's strip: its heading and four items. */
export const STRIP_ROWS = 5;

/**
 * The side column of a standard or wide window, `width` columns on a dim `╎`
 * rail, its last row level with the footer: the plan (every step that fits,
 * not six), the agents at work, and the session's counts and caption (the
 * caller gives none while a turn runs), each under a dim one-word heading.
 * Short of rows, the session keeps its own first, then the agents; the plan
 * has what is left.
 */
export function sideRows(live: Live, meter: Meter | null, caption: Caption | string, limit: number, width: number, look: Look, theme: Theme): string[] {
  const rail = theme.dim(SIDE_RAIL);
  const inner = Math.max(1, width - 2);
  const heading = (word: string): string => railed(rail, theme.dim(word));
  const counts = meterLine(meter, inner + 2, look);
  // The caption's parts run on while they fit, and the next starts a row of its own.
  const said: string[] = [];
  for (const part of typeof caption === 'string' ? [caption] : [caption.clock, caption.provider, caption.model]) {
    if (!part) continue;
    const last = said.at(-1);
    if (last !== undefined && displayWidth(`${last} · ${part}`) <= inner) said[said.length - 1] = `${last} · ${part}`;
    else said.push(fit(part, inner));
  }
  const session = counts || said.length > 0
    ? [heading('session'), ...(counts ? [railed(rail, counts)] : []), ...said.map((row) => railed(rail, theme.dim(row)))]
    : [];
  let left = limit - session.length;
  // An agent is two rows here, its name and state over what it is doing: the column is too narrow for both on one.
  const listed = live.agents.slice(0, Math.min(AGENT_ROWS, Math.floor((left - 1) / 2)));
  const agents = listed.length > 0 ? [heading('agents'), ...listed.flatMap((agent) => {
    const what = oneLine(agent.activity || agent.task || '');
    const name = agentRows([{ ...agent, activity: '', task: '' }], 1, inner, theme);
    return [...name, ...(what ? ['  ' + theme.dim(fit(what, inner - 2))] : [])].map((row) => railed(rail, row));
  })] : [];
  left -= agents.length;
  const plan = live.plan.length > 0 && left > 1 ? [heading('plan'), ...planRows(live.plan, left - 1, width, theme, Infinity, rail)] : [];
  return limit > 0 ? [...plan, ...agents, ...session].slice(-limit) : [];
}

/**
 * A tall narrow window's plan, agents and counts as one strip above the
 * composer, on a dim thin rail: a heading that names what it holds, the counts
 * after it, then four items at most, the rest counted (`… +N more`).
 */
export function stripRows(live: Live, meter: Meter | null, limit: number, width: number, look: Look, theme: Theme): string[] {
  const cap = Math.min(STRIP_ROWS, limit);
  const words = [live.plan.length > 0 ? 'plan' : '', live.agents.length > 0 ? 'agents' : ''].filter(Boolean).join(' · ') || 'session';
  const counts = meterLine(meter, width - 2 - displayWidth(words), look);
  if (cap <= 0 || (live.plan.length + live.agents.length === 0 && !counts)) return [];
  const plan = planRows(live.plan, cap - 1 - Math.min(1, live.agents.length), width, theme);
  const agents = agentRows(live.agents, cap - 1 - plan.length, width, theme);
  return [railed(theme.dim(RAIL.thin), theme.dim(words) + (counts ? '  ' + counts : '')), ...plan, ...agents];
}
