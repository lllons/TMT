// A tool call as the record keeps it: a blank row, `│ Name target` on a thin
// rail that is green when it worked and red when it did not, and under it, on
// the same rail, the result: the backend's sentence, then what was measured
// (lines added and removed, lines read, the exit status), all dim. Long
// results show three lines and a dim `… +N lines`.

import { oneLine } from '../../format.js';
import { fit, plain } from '../../input/width.js';
import { wrapLine } from '../../wrap.js';
import type { Theme } from '../../theme.js';
import { callHeader, RAIL, railed } from '../live.js';
import { Rows, type BlockProps } from './Rows.js';

export interface ToolCallProps extends BlockProps {
  label: string;
  target: string;
  /** `error`: the call raised, was interrupted, or a command exited non-zero. */
  tone: 'ok' | 'error';
  /** The kind of the event that was its result: it decides how the facts read. */
  kind?: string;
  /** The result event's sentence. */
  message?: string;
  /** The result event's measured facts. */
  detail?: Record<string, unknown>;
  /** Why it did not finish. */
  error?: string;
}

/** Result lines shown before the rest is folded into `… +N lines`. */
const SHOWN = 3;

const number = (value: unknown): number | null => (typeof value === 'number' && Number.isFinite(value) ? value : null);

/** `3 lines`, `1 line`. */
const counted = (count: number, noun: string): string => `${count} ${noun}${count === 1 ? '' : 's'}`;

/** Rows of a command's output (its tail) and of an edit's diff (its head). */
const OUTPUT_SHOWN = 8;
const DIFF_SHOWN = 12;

/** The command's output and the edit's lines, under the facts. */
export function bodyRows(theme: Theme, detail: Record<string, unknown> | undefined, width: number): string[] {
  const rows: string[] = [];
  const output = typeof detail?.['output'] === 'string' ? detail['output'].trimEnd().split('\n') : [];
  if (output.length > 0) {
    if (output.length > OUTPUT_SHOWN) rows.push(theme.dim(`… ${output.length - OUTPUT_SHOWN} earlier lines`));
    rows.push(...output.slice(-OUTPUT_SHOWN).map((line) => theme.dim(cut(line, width))));
  }
  const diff = typeof detail?.['diff'] === 'string' && detail['diff'] !== '' ? detail['diff'].split('\n') : [];
  rows.push(...diff.slice(0, DIFF_SHOWN).map((line) => {
    const paint = line.startsWith('+') ? theme.success : line.startsWith('-') ? theme.error : theme.dim;
    return paint(cut(line, width));
  }));
  if (diff.length > DIFF_SHOWN) rows.push(theme.dim(`… +${diff.length - DIFF_SHOWN} lines`));
  return rows;
}

// No escape from a program's output or a file may reach the terminal.
const cut = (line: string, width: number): string => fit(plain(line), width);

/** What was measured, as dim rows: the edit or read sentence, then a row of the plain facts. */
export function factRows(theme: Theme, kind: string | undefined, detail: Record<string, unknown> | undefined): string[] {
  if (!detail) return [];
  const [added, removed, lines] = [number(detail['added']), number(detail['removed']), number(detail['lines'])];
  const rows: string[] = [];
  if (added !== null || removed !== null) {
    const [more, less] = [added ?? 0, removed ?? 0];
    if (kind === 'file_create' && less === 0 && more > 0) rows.push(theme.dim(`Wrote ${counted(more, 'line')}`));
    else if (kind === 'file_delete' && more === 0 && less > 0) rows.push(theme.dim(`Removed ${counted(less, 'line')}`));
    else if (more > 0 && less > 0) rows.push(theme.dim(`Added ${counted(more, 'line')}, removed ${counted(less, 'line')}`));
    else if (more > 0) rows.push(theme.dim(`Added ${counted(more, 'line')}`));
    else if (less > 0) rows.push(theme.dim(`Removed ${counted(less, 'line')}`));
  }
  const plain: string[] = [];
  if (lines !== null) {
    if (kind === 'file_read') rows.push(theme.dim(`Read ${counted(lines, 'line')}`));
    else plain.push(`${lines} ${lines === 1 ? 'line' : 'lines'}`);
  }
  for (const [key, noun] of [['files', 'file'], ['bytes', 'byte'], ['calls', 'call']] as const) {
    const value = number(detail[key]);
    if (value !== null) plain.push(`${value} ${value === 1 ? noun : noun + 's'}`);
  }
  const parts = plain.map((fact) => theme.dim(fact));
  const status = detail['status'];
  if (status !== undefined && status !== null) parts.push(Number(status) === 0 ? theme.dim(`exit ${String(status)}`) : theme.error(`exit ${String(status)}`));
  if (parts.length > 0) rows.push(parts.join(theme.dim(' · ')));
  return rows;
}

/** Whether a command's exit status says it failed. */
export const failed = (detail: Record<string, unknown> | undefined): boolean => {
  const status = detail?.['status'];
  return status !== undefined && status !== null && Number(status) !== 0;
};

export function toolCallRows(props: ToolCallProps): string[] {
  const { theme, width } = props;
  const rail = (props.tone === 'error' ? theme.error : theme.success)(RAIL.thin);

  const inner = Math.max(1, width - 2);
  const lines: string[] = [];
  // A result that only repeats the header ("Read File a.py") is not a second row.
  const header = `${props.label} ${props.target}`.trim();
  const said = props.message !== undefined && oneLine(props.message) === oneLine(header) ? undefined : props.message;
  const text = props.error !== undefined ? props.error : said;
  if (text) {
    const wrapped = oneLine(text) === '' ? [] : text.split('\n').flatMap((line) => wrapLine(line.trimEnd(), inner));
    const shown = wrapped.length > SHOWN + 1 ? wrapped.slice(0, SHOWN) : wrapped;
    const style = props.error !== undefined ? theme.error : theme.dim;
    lines.push(...shown.map(style));
    if (shown.length < wrapped.length) lines.push(theme.dim(`… +${wrapped.length - shown.length} lines`));
  }
  if (props.error === undefined) lines.push(...factRows(theme, props.kind, props.detail), ...bodyRows(theme, props.detail, inner));
  return ['', callHeader(rail, props.label, props.target, width, theme), ...lines.map((line) => railed(rail, line))];
}

export function ToolCall(props: ToolCallProps) {
  return <Rows rows={toolCallRows(props)} width={props.width} />;
}
