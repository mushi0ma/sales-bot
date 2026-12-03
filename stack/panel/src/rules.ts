// What the panel knows about the bot's rules. The buttons come from the macros `bootstrap.py operator` keeps in
// Chatwoot (one source for both UIs): each writes a command note that group-watcher carries out and answers
// (watcher.py button_command / call_command). The state shown comes from the attributes those commands write.
import type { Contact, Conversation, Macro } from './types';

export const WATCH_LABEL = 'salesbot-watch'; // group-watcher reads only groups with this label
export const TESTER_ATTR = 'salesbot_tester'; // the seller answers only contacts with it (test env)
export const CALL_POLICY_ATTR = 'salesbot_call_policy';
export const PROFILE_ATTR = 'salesbot_profile';
export const PORTRAIT_ATTR = 'salesbot_portrait';
export const HANDBACK_MACRO = '🤖 Вернуть боту';

export interface Choice {
  key: string; // the command argument
  label: string;
}

export interface Buttons {
  roles: Choice[];
  campaigns: Choice[];
  policies: Choice[]; // agent | operator | reject | default
  handbackMacroId: number | null;
}

const DEFAULT_ROLES: Choice[] = [
  { key: 'chairman', label: 'председатель ОСИ' },
  { key: 'council', label: 'член совета' },
  { key: 'uk', label: 'УК' },
  { key: 'owner', label: 'собственник' },
  { key: 'resident', label: 'жилец' },
];
export const POLICIES: Choice[] = [
  { key: 'agent', label: 'Голосовой агент' },
  { key: 'operator', label: 'Только оператор' },
  { key: 'reject', label: 'Отклонять' },
  { key: 'default', label: 'Как у номера' },
];
// The value group-watcher writes for each policy (watcher.py CALL_POLICIES).
export const POLICY_VALUE: Record<string, string | null> = { agent: 'Агент', operator: 'Оператор', reject: 'Отклонять', default: null };

function noteCommand(m: Macro): string | null {
  const a = m.actions?.find((x) => x.action_name === 'add_private_note');
  const p = a?.action_params?.[0];
  return typeof p === 'string' && p.startsWith('/') ? p.trim() : null;
}

export function buttonsFrom(macros: Macro[]): Buttons {
  const pick = (prefix: string, cmd: string) =>
    macros.flatMap((m) => {
      const c = noteCommand(m);
      if (!m.name.startsWith(prefix) || !c?.startsWith(cmd + ' ')) return [];
      return [{ key: c.slice(cmd.length + 1), label: m.name.slice(prefix.length).replace(/^[^:]*:\s*/, '') }];
    });
  const roles = pick('👤 ', '/role');
  return {
    roles: roles.length ? roles : DEFAULT_ROLES,
    campaigns: pick('📞 ', '/call'),
    policies: POLICIES,
    handbackMacroId: macros.find((m) => m.name === HANDBACK_MACRO)?.id ?? null,
  };
}

export function roleOf(c?: Contact | null): string | null {
  const line = String(c?.custom_attributes?.[PROFILE_ATTR] ?? '');
  const m = line.match(/Роль:\s*([^;·\n]+)/i);
  return m ? m[1].trim() : null;
}

export const isTester = (c?: Contact | null) => !!c?.custom_attributes?.[TESTER_ATTR];

export function policyOf(c?: Contact | null): string {
  const v = String(c?.custom_attributes?.[CALL_POLICY_ATTR] ?? '').toLowerCase();
  if (v.startsWith('агент') || v.startsWith('agent')) return 'agent';
  if (v.startsWith('оператор') || v.startsWith('operator')) return 'operator';
  if (v.startsWith('отклон') || v.startsWith('reject')) return 'reject';
  return 'default';
}

// Who acts in a chat today. Groups: group-watcher reads the labelled ones. Private chats: the seller answers a
// tester while the conversation is the bot's (pending, nobody assigned); after a handoff or a take-over it is the
// operator's. Anyone else gets no answer from the bot.
export type BotState = 'leads' | 'reads' | 'operator' | 'off';

export function botState(c: Conversation): BotState {
  if (c.group_type === 'group') return c.labels?.includes(WATCH_LABEL) ? 'reads' : 'off';
  if (!isTester(c.meta.sender)) return 'off';
  if (c.meta.assignee || c.status === 'open' || c.status === 'snoozed') return 'operator';
  return 'leads';
}

export const BOT_STATE_TEXT: Record<BotState, string> = {
  leads: 'Бот ведёт',
  reads: 'Бот читает',
  operator: 'Ведёт оператор',
  off: 'Бот не допущен',
};

// A note the panel or a macro wrote for group-watcher: shown as a compact line, not as a note.
export const isCommandNote = (text: string | null | undefined) => /^\/(role|tester|calls?|salesbot)\b/.test((text || '').trim());

export function describeCommand(text: string, b: Buttons): string {
  const [cmd, arg = ''] = text.trim().split(/\s+/, 2);
  const label = (list: Choice[]) => list.find((x) => x.key === arg)?.label ?? arg;
  switch (cmd) {
    case '/role':
      return `роль: ${label(b.roles)}`;
    case '/tester':
      return arg === 'off' ? 'бот больше не отвечает этому человеку' : 'бот отвечает этому человеку';
    case '/calls':
      return `входящие звонки: ${label(b.policies).toLowerCase()}`;
    case '/call':
      return `звонок: ${label(b.campaigns)}`;
    default:
      return text.trim();
  }
}
