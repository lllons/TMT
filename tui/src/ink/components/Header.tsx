// The session header: no banner, three dim rows on a thin rail. `TMT 0.1.1`,
// the workspace, and the tip of the day; only the first in a window with
// rows to spare for nothing else (a micro or short-wide one). No blank row
// above it or under it: the record starts on the window's top row, and the
// task under it brings its own.

import { wrapLine } from '../../wrap.js';
import { RAIL, railed } from '../live.js';
import type { Tier } from '../tier.js';
import { Rows, type BlockProps } from './Rows.js';

export interface HeaderProps extends BlockProps {
  version?: string;
  workspace?: string;
  tip?: { gesture?: string; detail?: string };
  /** The window's layout tier: micro and short-wide have the one row. */
  tier?: Tier;
}

export function headerRows({ theme, width, version, workspace, tip, tier }: HeaderProps): string[] {
  const rail = theme.dim(RAIL.thin);
  const rows = [railed(rail, theme.bold(theme.success('TMT')) + (version ? ' ' + theme.dim(version) : ''))];
  if (tier === 'micro' || tier === 'short-wide') return rows;
  const dim = (text: string): string[] => wrapLine(text, Math.max(1, width - 2)).map((row) => railed(rail, theme.dim(row)));
  // A path too long for the row loses its front, not a folder name cut in half across two rows.
  const room = Math.max(2, width - 13);
  if (workspace) rows.push(...dim(`workspace  ${workspace.length > room ? '…' + workspace.slice(1 - room) : workspace}`));
  if (tip?.gesture) rows.push(...dim(`tip  ${tip.gesture}${tip.detail ? '  ' + tip.detail : ''}`));
  return rows;
}

export function Header(props: HeaderProps) {
  return <Rows rows={headerRows(props)} width={props.width} />;
}
