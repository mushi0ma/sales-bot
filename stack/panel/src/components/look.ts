// How a chat's bot state and channel look: Chatwoot label colours and the icon sets Chatwoot uses (Lucide, Remix).
import type { BotState } from '../rules';
import type { Inbox } from '../types';
import type { LabelColor } from '../ui/Label';

export const STATE_LOOK: Record<BotState, { color: LabelColor; icon: string }> = {
  leads: { color: 'iris', icon: 'i-lucide-bot' },
  reads: { color: 'blue', icon: 'i-lucide-eye' },
  operator: { color: 'teal', icon: 'i-lucide-user-round' },
  off: { color: 'slate', icon: 'i-lucide-lock' },
};

export const isTelegram = (i?: Inbox) => !!i && i.channel_type === 'Channel::Api';
export const channelIcon = (i?: Inbox) => (isTelegram(i) ? 'i-ri-telegram-fill' : 'i-ri-whatsapp-fill');
