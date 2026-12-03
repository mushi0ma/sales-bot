// The panel's state and every action on it. One module-level store; components re-render on any change, which is
// cheap at the size of an operator's inbox.
import { useEffect, useState } from 'preact/hooks';
import { api, AuthError, isDemo, signOut } from './api';
import { connectCable, type CableState } from './cable';
import { onDemoEvent } from './demo';
import { buttonsFrom, HANDBACK_MACRO, isCommandNote, WATCH_LABEL, type Buttons } from './rules';
import type { Contact, Conversation, Inbox, Message, Profile } from './types';

export type Kind = 'all' | 'individual' | 'group';
export type Extra = 'none' | 'unread' | 'bot' | 'nobot';

export interface State {
  phase: 'login' | 'loading' | 'ready' | 'error';
  error: string;
  me: Profile | null;
  inboxes: Inbox[];
  convs: Record<number, Conversation>;
  msgs: Record<number, Message[]>;
  older: Record<number, 'more' | 'loading' | 'done'>;
  contacts: Record<number, Contact>;
  selected: number | null;
  kind: Kind;
  inbox: number | 'all';
  extra: Extra;
  q: string;
  buttons: Buttons;
  waiting: Record<number, string | undefined>; // conversation -> the command group-watcher has not answered yet
  busy: Record<number, string | undefined>; // conversation -> an action in flight (take over, hand back, label)
  toast: string;
  cable: CableState;
  profileOpen: boolean;
}

let state: State = {
  phase: 'loading',
  error: '',
  me: null,
  inboxes: [],
  convs: {},
  msgs: {},
  older: {},
  contacts: {},
  selected: null,
  kind: 'all',
  inbox: 'all',
  extra: 'none',
  q: '',
  buttons: buttonsFrom([]),
  waiting: {},
  busy: {},
  toast: '',
  cable: 'connecting',
  profileOpen: window.innerWidth > 1180, // on a narrow screen the contact panel covers the chat: open on demand
};
const listeners = new Set<() => void>();

export function set(patch: Partial<State> | ((s: State) => Partial<State>)) {
  state = { ...state, ...(typeof patch === 'function' ? patch(state) : patch) };
  listeners.forEach((l) => l());
}
export const get = () => state;

export function useApp(): State {
  const [, setTick] = useState(0);
  useEffect(() => {
    const force = () => setTick((n) => n + 1);
    listeners.add(force);
    return () => void listeners.delete(force);
  }, []);
  return state;
}

let toastTimer = 0;
export function toast(text: string) {
  clearTimeout(toastTimer);
  set({ toast: text });
  toastTimer = window.setTimeout(() => set({ toast: '' }), 5000);
}

function fail(e: unknown) {
  if (e instanceof AuthError) return set({ phase: 'login', error: 'Сессия закончилась, войдите снова.' });
  toast(e instanceof Error ? e.message : String(e));
}

// ---- loading ------------------------------------------------------------------------------------------------------

let stopCable: (() => void) | null = null;

export async function boot() {
  set({ phase: 'loading', error: '' });
  try {
    const me = await api.profile();
    const [inboxes, convs, macros] = await Promise.all([api.inboxes(), api.conversations(), api.macros().catch(() => [])]);
    set({
      me,
      inboxes,
      convs: Object.fromEntries(convs.map((c) => [c.id, c])),
      buttons: buttonsFrom(macros),
      phase: 'ready',
    });
    stopCable?.();
    stopCable = isDemo
      ? onDemoEvent(onEvent)
      : connectCable(me.pubsub_token, me.account_id, me.id, onEvent, (cable, reconnected) => {
          set({ cable });
          if (reconnected) void catchUp();
        });
    if (isDemo) set({ cable: 'live' });
    const linked = Number(location.hash.match(/^#c(\d+)$/)?.[1]);
    if (linked && state.convs[linked]) void select(linked);
  } catch (e) {
    if (e instanceof AuthError) set({ phase: 'login', error: '' });
    else set({ phase: 'error', error: e instanceof Error ? e.message : String(e) });
  }
}

export function logout() {
  stopCable?.();
  signOut();
  set({ phase: 'login', me: null, convs: {}, msgs: {}, selected: null });
}

// Events missed while the socket was down: the list again, and the open chat's latest messages.
async function catchUp() {
  try {
    const convs = await api.conversations();
    set({ convs: Object.fromEntries(convs.map((c) => [c.id, c])) });
    const id = state.selected;
    if (id) {
      const fresh = await api.messages(id);
      set((s) => ({ msgs: { ...s.msgs, [id]: mergeMessages(s.msgs[id] || [], fresh) } }));
    }
  } catch (e) {
    fail(e);
  }
}

export async function select(id: number | null) {
  set({ selected: id });
  // A link to the open chat: /panel/#c<conversation id>.
  history.replaceState(null, '', id == null ? location.pathname + location.search : `#c${id}`);
  if (id == null) return;
  const c = state.convs[id];
  if (c?.unread_count) {
    set((s) => ({ convs: { ...s.convs, [id]: { ...s.convs[id], unread_count: 0 } } }));
    api.markRead(id).catch(() => {});
  }
  try {
    if (!state.msgs[id]) {
      const list = await api.messages(id);
      set((s) => ({ msgs: { ...s.msgs, [id]: list }, older: { ...s.older, [id]: list.length < 20 ? 'done' : 'more' } }));
    }
    if (c) void refreshContact(c.meta.sender.id);
  } catch (e) {
    fail(e);
  }
}

export async function loadOlder(id: number) {
  const list = state.msgs[id];
  if (!list?.length || state.older[id] !== 'more') return;
  set((s) => ({ older: { ...s.older, [id]: 'loading' } }));
  try {
    const more = await api.messages(id, list[0].id);
    set((s) => ({
      msgs: { ...s.msgs, [id]: mergeMessages(more, s.msgs[id] || []) },
      older: { ...s.older, [id]: more.length ? 'more' : 'done' },
    }));
  } catch (e) {
    set((s) => ({ older: { ...s.older, [id]: 'more' } }));
    fail(e);
  }
}

async function refreshContact(contactId: number) {
  try {
    const c = await api.contact(contactId);
    set((s) => ({ contacts: { ...s.contacts, [c.id]: c } }));
  } catch {
    /* the list's copy of the contact stays */
  }
}

function mergeMessages(a: Message[], b: Message[]): Message[] {
  const byId = new Map<number, Message>();
  for (const m of [...a, ...b]) if (m.id > 0) byId.set(m.id, m);
  const pending = [...a, ...b].filter((m) => m.id < 0 && ![...byId.values()].some((x) => x.echo_id === m.echo_id));
  return [...byId.values(), ...pending].sort((x, y) => x.created_at - y.created_at || x.id - y.id);
}

// ---- live events --------------------------------------------------------------------------------------------------

function upsertConversation(data: Conversation) {
  set((s) => {
    const old = s.convs[data.id];
    const lastFromPush = data.last_non_activity_message ??
      ((data as unknown as { messages?: Message[] }).messages || []).filter((m) => m.message_type !== 2).at(-1);
    const merged: Conversation = {
      ...(old || {}),
      ...data,
      meta: { ...(old?.meta || {}), ...(data.meta || {}) } as Conversation['meta'],
      last_non_activity_message: lastFromPush ?? old?.last_non_activity_message ?? null,
      unread_count: s.selected === data.id ? 0 : data.unread_count ?? old?.unread_count ?? 0,
    };
    return { convs: { ...s.convs, [data.id]: merged } };
  });
}

async function onMessage(m: Message, created: boolean) {
  const id = m.conversation_id;
  const known = state.convs[id];
  if (!known) {
    try {
      upsertConversation(await api.conversation(id));
    } catch {
      return;
    }
  }
  set((s) => {
    const list = s.msgs[id];
    const next = list
      ? mergeMessages(list.filter((x) => !(m.echo_id && x.echo_id === m.echo_id && x.id < 0)), [m])
      : undefined;
    const c = s.convs[id];
    const push = (m as unknown as { conversation?: { unread_count?: number; last_activity_at?: number; assignee_id?: number | null } }).conversation;
    const conv: Conversation = {
      ...c,
      last_non_activity_message: m.message_type !== 2 && created ? m : c.last_non_activity_message,
      last_activity_at: push?.last_activity_at ?? Math.max(c.last_activity_at, m.created_at),
      unread_count: s.selected === id ? 0 : push?.unread_count ?? c.unread_count,
    };
    return { msgs: next ? { ...s.msgs, [id]: next } : s.msgs, convs: { ...s.convs, [id]: conv } };
  });
  if (created && state.selected === id && m.message_type === 0) api.markRead(id).catch(() => {});
  // group-watcher's answer to a button: the note after the command. The contact's attributes changed with it.
  if (created && m.private && state.waiting[id] && !isCommandNote(m.content)) {
    set((s) => ({ waiting: { ...s.waiting, [id]: undefined } }));
    const c = state.convs[id];
    if (c) void refreshContact(c.meta.sender.id);
  }
}

function onEvent(event: string, data: any) {
  switch (event) {
    case 'message.created':
      return void onMessage(data as Message, true);
    case 'message.updated':
      return void onMessage(data as Message, false);
    case 'conversation.created':
    case 'conversation.updated':
    case 'conversation.status_changed':
    case 'conversation.contact_changed':
    case 'assignee.changed':
    case 'team.changed':
      return upsertConversation(data as Conversation);
    case 'contact.updated': {
      const c = data as Contact;
      set((s) => ({
        contacts: s.contacts[c.id] ? { ...s.contacts, [c.id]: { ...s.contacts[c.id], ...c } } : s.contacts,
        convs: Object.fromEntries(Object.entries(s.convs).map(([k, v]) =>
          [k, v.meta.sender.id === c.id ? { ...v, meta: { ...v.meta, sender: { ...v.meta.sender, ...c } } } : v])),
      }));
    }
  }
}

// ---- actions ------------------------------------------------------------------------------------------------------

let echo = 0;

export async function send(id: number, content: string, isPrivate: boolean) {
  const text = content.trim();
  if (!text) return;
  const echoId = `panel-${Date.now()}-${++echo}`;
  const temp: Message = {
    id: -Date.now(), content: text, conversation_id: id, message_type: 1, private: isPrivate, status: 'progress',
    created_at: Math.floor(Date.now() / 1000), echo_id: echoId, sender: state.me ? { id: state.me.id, name: state.me.name, type: 'user' } : null,
  };
  set((s) => ({ msgs: { ...s.msgs, [id]: [...(s.msgs[id] || []), temp] } }));
  try {
    const saved = await api.send(id, text, isPrivate, echoId);
    void onMessage({ ...saved, echo_id: echoId }, true);
  } catch (e) {
    set((s) => ({ msgs: { ...s.msgs, [id]: (s.msgs[id] || []).map((m) => (m.echo_id === echoId ? { ...m, status: 'failed' } : m)) } }));
    fail(e);
  }
}

// A button: the command note group-watcher carries out. The panel waits for its answer note.
export async function command(id: number, cmd: string) {
  set((s) => ({ waiting: { ...s.waiting, [id]: cmd } }));
  await send(id, cmd, true);
  window.setTimeout(() => {
    if (state.waiting[id] === cmd) {
      set((s) => ({ waiting: { ...s.waiting, [id]: undefined } }));
      toast('Бот не ответил на кнопку за 25 секунд: проверьте group-watcher.');
    }
  }, 25000);
}

async function busy(id: number, what: string, fn: () => Promise<unknown>) {
  set((s) => ({ busy: { ...s.busy, [id]: what } }));
  try {
    await fn();
  } catch (e) {
    fail(e);
  } finally {
    set((s) => ({ busy: { ...s.busy, [id]: undefined } }));
  }
}

export const takeOver = (id: number) =>
  busy(id, 'take', async () => {
    await api.assign(id, state.me!.id);
    upsertConversation(await api.conversation(id));
  });

// The same macro the Chatwoot UI has: unassign, pending, and a note for the history.
export const handBack = (id: number) =>
  busy(id, 'back', async () => {
    const macro = state.buttons.handbackMacroId;
    if (macro == null) throw new Error(`Нет макроса «${HANDBACK_MACRO}»: запустите bootstrap.py operator.`);
    await api.runMacro(macro, id);
    upsertConversation(await api.conversation(id));
  });

export const setWatch = (id: number, on: boolean) =>
  busy(id, 'watch', async () => {
    const c = state.convs[id];
    const labels = on ? [...new Set([...(c.labels || []), WATCH_LABEL])] : (c.labels || []).filter((l) => l !== WATCH_LABEL);
    const saved = await api.setLabels(id, labels);
    upsertConversation({ ...state.convs[id], labels: saved });
  });
