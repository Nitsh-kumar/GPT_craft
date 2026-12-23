import type { ApprovalRequiredEnvelope } from '../../types';
import { splitHidden } from './hiddenCharacters';

export type ApprovalKind = 'command' | 'edit' | 'other';

// Only the app's own two tools get a special view. Any other tool may use the
// same value names for something else, so its values are listed as they are.
export function approvalKind({ tool, parameters }: ApprovalRequiredEnvelope): ApprovalKind {
  if (tool === 'run_terminal_command' && typeof parameters?.command === 'string') return 'command';
  if (tool === 'edit_workspace_file' && typeof parameters?.path === 'string' && parameters.path) return 'edit';
  return 'other';
}

/** A few words that tell one request from the next; the card shows it in full. */
export function shortTarget(approval: ApprovalRequiredEnvelope): string {
  const kind = approvalKind(approval);
  if (kind === 'command') return String(approval.parameters.command).slice(0, 80);
  if (kind === 'edit') return String(approval.parameters.path).split(/[/\\]/).at(-1) || String(approval.parameters.path);
  return approval.tool;
}

/** What a screen reader says when a request arrives. */
export function announceApproval(approval: ApprovalRequiredEnvelope, number: number): string {
  const target = splitHidden(shortTarget(approval)).map((part) => ('mark' in part ? ` ${part.name} ` : part.text)).join('');
  return `${number > 1 ? `Next request, number ${number}` : 'Approval needed'}: ${approval.tool}${target === approval.tool ? '' : `, ${target}`}`;
}
