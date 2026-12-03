// Chatwoot as a headless backend: the operator signs in with their Chatwoot account (devise_token_auth headers),
// or the panel reuses the session the Chatwoot dashboard left on this domain. Every call is same-origin.
import type { Contact, Conversation, Inbox, Macro, Message, Profile } from './types';
import { demoApi } from './demo';

type Auth = Record<string, string>;
const KEY = 'panel.auth';
const AUTH_HEADERS = ['access-token', 'client', 'uid'];

export class AuthError extends Error {}

export const isDemo = new URLSearchParams(location.search).has('demo');

function cookieAuth(): Auth | null {
  const raw = document.cookie.split('; ').find((c) => c.startsWith('cw_d_session_info='));
  if (!raw) return null;
  try {
    const h = JSON.parse(decodeURIComponent(raw.slice('cw_d_session_info='.length)));
    return AUTH_HEADERS.every((k) => h[k]) ? Object.fromEntries(AUTH_HEADERS.map((k) => [k, h[k]])) : null;
  } catch {
    return null;
  }
}

let auth: Auth | null = (() => {
  try {
    return JSON.parse(localStorage.getItem(KEY) || 'null') || cookieAuth();
  } catch {
    return cookieAuth();
  }
})();

export const hasSession = () => isDemo || !!auth;

export function signOut() {
  auth = null;
  localStorage.removeItem(KEY);
}

export async function signIn(email: string, password: string): Promise<void> {
  const r = await fetch('/auth/sign_in', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ email, password }),
  });
  const body = await r.json().catch(() => ({}));
  if (body?.mfa_required) throw new Error('У этой учётной записи включена двухфакторная защита: панель её пока не поддерживает.');
  if (!r.ok) throw new Error(r.status === 401 ? 'Неверная почта или пароль.' : `Вход не удался (HTTP ${r.status}).`);
  const got = Object.fromEntries(AUTH_HEADERS.map((k) => [k, r.headers.get(k) || '']));
  if (!AUTH_HEADERS.every((k) => got[k])) throw new Error('Сервер не вернул ключ сессии.');
  auth = got;
  localStorage.setItem(KEY, JSON.stringify(got));
}

async function call<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(path, {
    method,
    headers: { ...(auth || {}), ...(body !== undefined ? { 'Content-Type': 'application/json' } : {}) },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (r.status === 401) {
    signOut();
    throw new AuthError('Сессия закончилась');
  }
  if (!r.ok) throw new Error(`${method} ${path.replace(/\?.*/, '')}: HTTP ${r.status}`);
  const text = await r.text();
  return (text ? JSON.parse(text) : null) as T;
}

let accountId = 0;
const acc = (p: string) => `/api/v1/accounts/${accountId}${p}`;

const real = {
  async profile(): Promise<Profile> {
    const p = await call<Profile>('GET', '/api/v1/profile');
    accountId = p.account_id || p.accounts?.[0]?.id || 0;
    return p;
  },
  async inboxes(): Promise<Inbox[]> {
    return (await call<{ payload: Inbox[] }>('GET', acc('/inboxes'))).payload;
  },
  // Every conversation of every status, newest first, a page of 25 at a time (Chatwoot's page size).
  async conversations(maxPages = 12): Promise<Conversation[]> {
    const out: Conversation[] = [];
    for (let page = 1; page <= maxPages; page++) {
      const r = await call<{ data: { meta: { all_count: number }; payload: Conversation[] } }>(
        'GET', acc(`/conversations?status=all&assignee_type=all&sort_by=last_activity_at_desc&page=${page}`));
      out.push(...r.data.payload);
      if (r.data.payload.length === 0 || out.length >= r.data.meta.all_count) break;
    }
    return out;
  },
  async conversation(id: number): Promise<Conversation> {
    return call<Conversation>('GET', acc(`/conversations/${id}`));
  },
  async messages(convId: number, before?: number): Promise<Message[]> {
    const r = await call<{ payload: Message[] }>('GET', acc(`/conversations/${convId}/messages${before ? `?before=${before}` : ''}`));
    return r.payload;
  },
  async send(convId: number, content: string, isPrivate: boolean, echoId: string): Promise<Message> {
    return call<Message>('POST', acc(`/conversations/${convId}/messages`),
      { content, private: isPrivate, message_type: 'outgoing', echo_id: echoId });
  },
  async markRead(convId: number): Promise<void> {
    await call('POST', acc(`/conversations/${convId}/update_last_seen`));
  },
  async contact(id: number): Promise<Contact> {
    return (await call<{ payload: Contact }>('GET', acc(`/contacts/${id}`))).payload;
  },
  async macros(): Promise<Macro[]> {
    const r = await call<{ payload: Macro[] } | Macro[]>('GET', acc('/macros'));
    return Array.isArray(r) ? r : r.payload;
  },
  async runMacro(macroId: number, convId: number): Promise<void> {
    await call('POST', acc(`/macros/${macroId}/execute`), { conversation_ids: [convId] });
  },
  async assign(convId: number, userId: number | null): Promise<void> {
    await call('POST', acc(`/conversations/${convId}/assignments`), { assignee_id: userId });
  },
  async setLabels(convId: number, labels: string[]): Promise<string[]> {
    return (await call<{ payload: string[] }>('POST', acc(`/conversations/${convId}/labels`), { labels })).payload;
  },
};

export type Api = typeof real;
export const api: Api = isDemo ? demoApi : real;
