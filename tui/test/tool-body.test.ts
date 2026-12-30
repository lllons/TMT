import { describe, expect, it } from 'vitest';
import { toolCallRows } from '../src/ink/components/ToolCall.js';
import { stripAnsi } from '../src/input/width.js';
import { makeTheme } from '../src/theme.js';

const rows = (extra: Record<string, unknown>) => toolCallRows({ label: 'Bash', target: 'make', tone: 'ok', width: 60, theme: makeTheme({ color: false, truecolor: false }), ...extra }).map(stripAnsi);

describe('a tool call with a body', () => {
  it('shows the tail of the output, once, without repeating the header', () => {
    const output = Array.from({ length: 12 }, (_, i) => `out ${i}`).join('\n');
    const shown = rows({ message: 'Bash make', detail: { output } });
    expect(shown.filter((row) => row.includes('Bash make'))).toHaveLength(1);
    expect(shown.at(-1)).toContain('out 11');
    expect(shown.join()).toContain('4 earlier lines');
  });
  it('shows a diff', () => {
    expect(rows({ detail: { diff: '-a\n+b\x1b[2J' } }).slice(-2)).toEqual(['│ -a', '│ +b']);
  });
});
