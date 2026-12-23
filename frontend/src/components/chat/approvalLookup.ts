import { getAuthToken } from '../../services/api';
import type { ApprovalRequiredEnvelope } from '../../types';
import { parseApproval } from './exactNumbers';

/**
 * Asks the server for the open approval of a chat; null means that there is none.
 * Unlike chatService.getPendingApproval it throws when the server gives no answer,
 * and it reads the text itself so that long numbers stay exact.
 */
export async function lookUpApproval(conversationId: string): Promise<ApprovalRequiredEnvelope | null> {
  const token = getAuthToken();
  const url = new URL(`/chat/${conversationId}/approval`, import.meta.env.VITE_API_BASE_URL || window.location.origin);
  const response = await fetch(url.toString(), { headers: token ? { Authorization: `Bearer ${token}` } : {} });
  if (response.status === 401) window.dispatchEvent(new CustomEvent('auth:unauthorized'));
  if (!response.ok) throw new Error('Could not check for an open approval.');
  return parseApproval(await response.text());
}
