// The chat list: WhatsApp Web's rows (round avatar, name and time, last message, unread count) made of Chatwoot's
// parts (TabBar, Button, Label, UnreadBadge). A label under the row says who works in the chat, when anyone does.
import { useMemo } from 'preact/hooks';
import { isDemo } from '../api';
import { BOT_STATE_TEXT, botState } from '../rules';
import { select, set, useApp, type Extra, type Kind } from '../store';
import type { Conversation, Inbox } from '../types';
import { Avatar } from '../ui/Avatar';
import { Button } from '../ui/Button';
import { Label, UnreadBadge } from '../ui/Label';
import { TabBar } from '../ui/TabBar';
import { listTime, preview } from '../util';
import { channelIcon, STATE_LOOK } from './look';

const EXTRAS: [Extra, string][] = [['unread', 'Непрочитанные'], ['bot', 'Бот работает'], ['nobot', 'Без бота']];

function matches(c: Conversation, s: ReturnType<typeof useApp>): boolean {
  if (s.kind !== 'all' && c.group_type !== s.kind) return false;
  if (s.inbox !== 'all' && c.inbox_id !== s.inbox) return false;
  const st = botState(c);
  if (s.extra === 'unread' && !c.unread_count) return false;
  if (s.extra === 'bot' && st === 'off') return false;
  if (s.extra === 'nobot' && st !== 'off') return false;
  const q = s.q.trim().toLowerCase();
  if (q) {
    const hay = `${c.meta.sender.name} ${c.meta.sender.phone_number ?? ''} ${c.last_non_activity_message?.content ?? ''}`.toLowerCase();
    if (!hay.includes(q)) return false;
  }
  return true;
}

const CABLE = {
  live: ['bg-n-teal-9', 'Обновления приходят'],
  connecting: ['bg-n-amber-9', 'Подключение…'],
  offline: ['bg-n-ruby-9', 'Нет связи, переподключаюсь'],
} as const;

export function ChatList() {
  const s = useApp();
  const inboxById = useMemo(() => Object.fromEntries(s.inboxes.map((i) => [i.id, i])), [s.inboxes]);
  const all = Object.values(s.convs);
  const rows = all.filter((c) => matches(c, s)).sort((a, b) => b.last_activity_at - a.last_activity_at);
  const count = (k: Kind) => all.filter((c) => (k === 'all' || c.group_type === k) && (s.inbox === 'all' || c.inbox_id === s.inbox)).length;
  const [dot, dotTitle] = CABLE[s.cable];

  return (
    <section class="list flex flex-col min-w-0 min-h-0 bg-n-solid-1 border-r border-n-weak" aria-label="Чаты">
      <header class="flex items-center gap-2 px-4 pt-4 pb-3">
        <h1 class="text-heading-1 text-n-slate-12 truncate">{s.inbox === 'all' ? 'Чаты' : inboxById[s.inbox]?.name ?? 'Чаты'}</h1>
        <span class={`size-2 rounded-full ${dot}`} title={dotTitle} aria-label={dotTitle} />
        {isDemo && <span class="ml-auto text-label-small text-n-amber-11">пример данных, имена выдуманы</span>}
      </header>
      <div class="px-3 pb-2">
        <label class="relative block">
          <span class="absolute i-lucide-search size-4 top-2.5 left-3 text-n-slate-10" aria-hidden="true" />
          <input type="search" placeholder="Поиск по имени, номеру, тексту" value={s.q}
            onInput={(e) => set({ q: (e.target as HTMLInputElement).value })}
            class="w-full h-9 pl-9 pr-3 text-sm rounded-lg bg-n-alpha-black2 text-n-slate-12 placeholder:text-n-slate-10 outline outline-1 -outline-offset-1 outline-transparent focus:outline-n-brand" />
        </label>
      </div>
      <div class="px-3 pb-2">
        <TabBar full label="Тип чата" active={s.kind} onPick={(k) => set({ kind: k })}
          tabs={[{ key: 'all', label: 'Все', count: count('all') }, { key: 'individual', label: 'Личные', count: count('individual') }, { key: 'group', label: 'Группы', count: count('group') }]} />
      </div>
      <div class="flex flex-wrap gap-1.5 px-3 pb-2">
        {EXTRAS.map(([k, label]) => (
          <Button size="xs" variant="faded" color={s.extra === k ? 'blue' : 'slate'} label={label} aria-pressed={s.extra === k}
            onClick={() => set({ extra: s.extra === k ? 'none' : k })} />
        ))}
      </div>
      <ul class="flex-1 min-h-0 overflow-y-auto">
        {rows.map((c) => (
          <Row c={c} meId={s.me?.id} inbox={inboxById[c.inbox_id]} showInbox={s.inbox === 'all' && s.inboxes.length > 1}
            selected={s.selected === c.id} waiting={!!s.waiting[c.id]} />
        ))}
        {!rows.length && <li class="px-6 py-10 text-center text-n-slate-11">{all.length ? 'Под фильтр ничего не попало.' : 'Чатов пока нет.'}</li>}
      </ul>
    </section>
  );
}

function Row({ c, meId, inbox, showInbox, selected, waiting }: { c: Conversation; meId?: number; inbox?: Inbox; showInbox: boolean; selected: boolean; waiting: boolean }) {
  const p = preview(c, meId);
  const st = botState(c);
  const unread = c.unread_count > 0;
  return (
    <li>
      <button type="button" onClick={() => select(c.id)} aria-current={selected}
        class={`flex w-full gap-3 pl-3 text-left transition-colors ${selected ? 'bg-n-slate-3' : 'hover:bg-n-slate-2'}`}>
        <span class="py-3"><Avatar name={c.meta.sender.name} src={c.meta.sender.thumbnail} size={48} roundedFull
          iconName={c.group_type === 'group' && !c.meta.sender.thumbnail ? 'i-lucide-users-round' : undefined} /></span>
        <span class="flex flex-col flex-1 min-w-0 gap-0.5 py-3 pr-3 border-b border-n-weak">
          <span class="flex items-baseline gap-2">
            <span class="flex-1 min-w-0 text-base font-medium text-n-slate-12 truncate">{c.meta.sender.name}</span>
            <span class={`text-xs shrink-0 ${unread ? 'text-n-teal-11 font-medium' : 'text-n-slate-10'}`}>{listTime(c.last_activity_at)}</span>
          </span>
          <span class="flex items-center gap-2">
            <span class={`flex-1 min-w-0 truncate text-sm ${unread ? 'text-n-slate-12' : 'text-n-slate-11'}`}>
              {p.note && <span class="i-lucide-sticky-note size-3.5 mr-1 align-[-2px] text-n-amber-11" aria-label="Заметка" />}
              {p.who && <span class="font-medium">{p.who}: </span>}
              {p.text || <i>нет сообщений</i>}
            </span>
            <UnreadBadge count={c.unread_count} />
          </span>
          {(waiting || st !== 'off' || showInbox) && (
            <span class="flex items-center gap-2 mt-1 min-w-0">
              {waiting ? <Label compact color="amber" icon="i-lucide-hourglass" label="жду ответа бота…" />
                : st !== 'off' && <Label compact color={STATE_LOOK[st].color} icon={STATE_LOOK[st].icon} label={BOT_STATE_TEXT[st]} />}
              {showInbox && inbox && (
                <span class="inline-flex items-center gap-1 min-w-0 text-xs text-n-slate-10">
                  <span class={`${channelIcon(inbox)} size-3.5 shrink-0`} aria-hidden="true" /><span class="truncate">{inbox.name}</span>
                </span>
              )}
            </span>
          )}
        </span>
      </button>
    </li>
  );
}
