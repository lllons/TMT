// The answer, in the record: the markdown body on a heavy green rail (the
// same rows the reply showed live on a lime one, laid out once at the same
// width). No blank row around it: the rail sets it off, and the composer sits
// right under it.

import { renderMarkdown } from '../../markdown.js';
import { RAIL, railed } from '../live.js';
import { Rows, type BlockProps } from './Rows.js';

export interface AnswerProps extends BlockProps {
  text: string;
}

export function answerRows({ theme, width, text }: AnswerProps): string[] {
  const body = renderMarkdown(text, theme, Math.max(1, width - 2));
  const rail = theme.success(RAIL.heavy);
  return body.map((row) => railed(rail, row));
}

export function Answer(props: AnswerProps) {
  return <Rows rows={answerRows(props)} width={props.width} />;
}
