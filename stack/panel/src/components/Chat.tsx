// The thread: WhatsApp Web's header, bubbles and composer, with Chatwoot's buttons, labels and message colours
// (a note is Chatwoot's amber, the bot's own messages its iris).
import { useEffect, useLayoutEffect, useRef, useState } from 'preact/hooks';
import { BOT_STATE_TEXT, botState, describeCommand, isCommandNote, isTester, type Buttons } from '../rules';
import { command, handBack, loadOlder, select, send, set, setWatch, takeOver, useApp } from '../store';
import type { Conversation, Message } from '../types';
import { Avatar } from '../ui/Avatar';
import { Button } from '../ui/Button';
import { Label } from '../ui/Label';
import { TabBar } from '../ui/TabBar';
import { clock, dayKey, dayLabel, hue, phoneOf } from '../util';
import { isTelegram, STATE_LOOK } from './look';

export function Chat() {
  const s = useApp();
  const c = s.selected != null ? s.convs[s.selected] : null;
  if (!c) {
    return (
      <section class="chat flex flex-col items-center justify-center gap-3 bg-n-background text-center px-10">
        <span class="i-lucide-messages-square size-12 text-n-slate-9" aria-hidden="true" />
        <h2 class="text-heading-2 text-n-slate-12">Выберите чат слева</h2>
        <p class="text-body-main text-n-slate-11 max-w-md">У каждого чата видно, кто в нём работает: бот или оператор. Управление ботом в шапке чата и в карточке контакта справа.</p>
      </section>
    );
  }
  return <OpenChat key={c.id} c={c} />;
}

function OpenChat({ c }: { c: Conversation }) {
  const s = useApp();
  const inbox = s.inboxes.find((i) => i.id === c.inbox_id);
  const contact = s.contacts[c.meta.sender.id] ?? c.meta.sender;
  const st = botState({ ...c, meta: { ...c.meta, sender: contact } });
  const group = c.group_type === 'group';
  const busy = !!s.busy[c.id];
  const waiting = !!s.waiting[c.id];
  const [callMenu, setCallMenu] = useState(false);
  const canCall = !group && !isTelegram(inbox) && !!contact.phone_number && s.buttons.campaigns.length > 0;

  const act = (icon: string, text: string, onClick: () => void, main: boolean, disabled: boolean) => (
    <Button size="sm" variant={main ? 'solid' : 'faded'} color={main ? 'blue' : 'slate'} icon={icon} title={text} aria-label={text}
      disabled={disabled} onClick={onClick}><span class="wide-only truncate">{text}</span></Button>
  );
  let action;
  if (group) action = st === 'reads' ? act('i-lucide-lock', 'Закрыть боту', () => setWatch(c.id, false), false, busy)
    : act('i-lucide-eye', 'Бот читает группу', () => setWatch(c.id, true), true, busy);
  else if (st === 'leads') action = act('i-lucide-hand', 'Взять себе', () => takeOver(c.id), true, busy);
  else if (st === 'operator') action = act('i-lucide-bot', 'Вернуть боту', () => handBack(c.id), true, busy);
  else action = act('i-lucide-bot', 'Допустить бота', () => command(c.id, '/tester on'), false, waiting);

  return (
    <section class="chat flex flex-col min-w-0 min-h-0 bg-chat">
      <header class="flex items-center gap-2 h-16 px-3 shrink-0 bg-n-solid-1 border-b border-n-weak">
        <Button class="only-narrow" size="sm" variant="ghost" color="slate" icon="i-lucide-arrow-left" aria-label="К списку чатов" onClick={() => select(null)} />
        <button type="button" class="flex items-center gap-3 min-w-0 flex-1 text-left" onClick={() => set({ profileOpen: !s.profileOpen })}>
          <Avatar name={contact.name} src={contact.thumbnail} size={40} roundedFull iconName={group && !contact.thumbnail ? 'i-lucide-users-round' : undefined} />
          <span class="flex flex-col min-w-0">
            <span class="text-heading-2 text-n-slate-12 truncate">{contact.name}</span>
            <span class="text-xs text-n-slate-11 truncate">
              {group ? 'группа' : phoneOf(contact) || (isTelegram(inbox) ? 'Telegram' : '')}{inbox && ` · ${inbox.name}`}
            </span>
          </span>
        </button>
        <span class="wide-only">
          {waiting ? <Label compact color="amber" icon="i-lucide-hourglass" label="жду ответа бота…" />
            : <Label compact color={STATE_LOOK[st].color} icon={STATE_LOOK[st].icon} label={BOT_STATE_TEXT[st]} />}
        </span>
        {action}
        {canCall && (
          <span class="relative">
            <Button size="sm" variant="ghost" color="slate" icon="i-lucide-phone" aria-haspopup="menu" aria-expanded={callMenu}
              title="Позвонить голосовым агентом" aria-label="Позвонить голосовым агентом" disabled={waiting} onClick={() => setCallMenu(!callMenu)} />
            {callMenu && (
              <div role="menu" class="bg-n-alpha-3 backdrop-blur-[100px] border-0 outline outline-1 outline-n-container absolute right-0 top-10 rounded-xl z-50 flex flex-col min-w-[240px] shadow-lg p-2 gap-1">
                <p class="px-2 py-1 text-xs font-medium text-n-slate-11">Голосовой агент позвонит{isTester(contact) ? '' : ' (только тестировщикам)'}</p>
                {s.buttons.campaigns.map((x) => (
                  <button type="button" role="menuitem" onClick={() => { setCallMenu(false); command(c.id, `/call ${x.key}`); }}
                    class="inline-flex items-center w-full h-8 gap-2 px-2 rounded-lg text-sm text-n-slate-12 hover:bg-n-alpha-1 dark:hover:bg-n-alpha-2">
                    <span class="i-lucide-phone-outgoing size-4 shrink-0 text-n-slate-11" aria-hidden="true" />{x.label}
                  </button>
                ))}
              </div>
            )}
          </span>
        )}
        <Button size="sm" variant={s.profileOpen ? 'faded' : 'ghost'} color="slate" icon="i-lucide-panel-right" aria-label="Карточка контакта"
          aria-pressed={s.profileOpen} title="Карточка контакта" onClick={() => set({ profileOpen: !s.profileOpen })} />
      </header>
      <Messages c={c} />
      <Composer c={c} />
    </section>
  );
}

function Messages({ c }: { c: Conversation }) {
  const s = useApp();
  const list = s.msgs[c.id];
  const box = useRef<HTMLDivElement>(null);
  const stick = useRef(true);
  const prevHeight = useRef(0);
  const firstId = list?.[0]?.id;

  // New messages keep the view at the bottom when it was there; older ones loaded above keep the reader's place.
  useLayoutEffect(() => {
    const el = box.current;
    if (!el) return;
    if (prevHeight.current && el.scrollTop < 40 && !stick.current) el.scrollTop = el.scrollHeight - prevHeight.current;
    else if (stick.current) el.scrollTop = el.scrollHeight;
    prevHeight.current = el.scrollHeight;
  }, [list?.length, firstId]);

  const onScroll = () => {
    const el = box.current!;
    stick.current = el.scrollHeight - el.scrollTop - el.clientHeight < 80;
    prevHeight.current = el.scrollHeight;
    if (el.scrollTop < 60) void loadOlder(c.id);
  };

  const pill = 'mx-auto my-2 w-fit max-w-[85%] rounded-lg px-3 py-1.5 text-xs text-center shadow-bubble';
  if (!list) return <div class="flex-1 grid place-items-center text-n-slate-11">Загружаю переписку…</div>;
  const out: preact.JSX.Element[] = [];
  let lastDay = 0;
  let lastAuthor = '';
  for (const m of list) {
    const d = dayKey(m.created_at);
    if (d !== lastDay) {
      out.push(<div class={`${pill} bg-n-solid-1 text-n-slate-11 sticky top-2 z-10`}>{dayLabel(m.created_at)}</div>);
      lastDay = d;
      lastAuthor = '';
    }
    const author = `${m.message_type}:${m.private}:${m.sender?.id ?? ''}`;
    out.push(<Bubble m={m} pill={pill} group={c.group_type === 'group'} first={author !== lastAuthor} buttons={s.buttons} meId={s.me?.id} />);
    lastAuthor = author;
  }
  return (
    <div class="flex-1 min-h-0 overflow-y-auto px-[5%] py-3" ref={box} onScroll={onScroll}>
      {s.older[c.id] === 'loading' && <p class="text-center text-xs text-n-slate-11 py-2">Загружаю раньше…</p>}
      {s.older[c.id] === 'done' && list.length > 0 && <p class="text-center text-xs text-n-slate-11 py-2">Начало переписки</p>}
      {out}
    </div>
  );
}

const isBot = (m: Message) => m.sender?.type === 'agent_bot' || m.sender_type === 'AgentBot';

function Ticks({ m }: { m: Message }) {
  const t = (icon: string, title: string, color = '') => <span class={`${icon} size-4 ${color}`} title={title} role="img" aria-label={title} />;
  if (m.status === 'progress') return t('i-lucide-clock-3', 'Отправляется');
  if (m.status === 'failed') return t('i-lucide-circle-alert', 'Не отправлено', 'text-n-ruby-9');
  if (m.status === 'read') return t('i-lucide-check-check', 'Прочитано', 'text-n-blue-9');
  if (m.status === 'delivered') return t('i-lucide-check-check', 'Доставлено');
  return t('i-lucide-check', 'Отправлено');
}

function Bubble({ m, pill, group, first, buttons, meId }: { m: Message; pill: string; group: boolean; first: boolean; buttons: Buttons; meId?: number }) {
  if (m.message_type === 2) return <div class={`${pill} bg-n-solid-1 text-n-slate-11`}>{m.content}</div>;
  if (m.private && isCommandNote(m.content)) {
    return (
      <div class={`${pill} bg-n-amber-2 text-n-amber-11 outline outline-1 -outline-offset-1 outline-n-amber-4 flex items-center gap-1.5`}>
        <span class="i-lucide-mouse-pointer-click size-3.5 shrink-0" aria-hidden="true" />
        <span>Кнопка: {describeCommand(m.content!, buttons)}{m.sender?.name ? ` · ${m.sender.name}` : ''} · {clock(m.created_at)}</span>
      </div>
    );
  }
  const mine = m.message_type !== 0;
  const bot = isBot(m) && !m.private;
  const color = m.private ? 'bg-n-solid-amber text-n-amber-12' : bot ? 'bg-n-solid-iris' : mine ? 'bg-bubble-out' : 'bg-bubble-in';
  const tag = (icon: string, text: string, cls: string) => (
    <span class={`flex items-center gap-1 text-xs font-medium mb-0.5 ${cls}`}><span class={`${icon} size-3.5`} aria-hidden="true" />{text}</span>
  );
  return (
    <div class={`flex ${mine ? 'justify-end' : 'justify-start'} ${first ? 'mt-2' : 'mt-0.5'}`}>
      <div class={`max-w-[75%] md:max-w-[65%] min-w-[90px] rounded-lg px-2.5 pt-1.5 pb-1.5 shadow-bubble text-[14.2px] leading-[19px] text-n-slate-12 ${color} ${first ? (mine ? 'tail-out' : 'tail-in') : ''}`}>
        {m.private && first && tag('i-lucide-sticky-note', `Заметка${m.sender?.name ? ` · ${m.sender.name}` : ''}`, 'text-n-amber-11')}
        {bot && first && tag('i-lucide-bot', 'Бот', 'text-n-iris-11')}
        {/* Written by another account (group-watcher's offers, a colleague): say who. Your own messages carry no name. */}
        {!m.private && mine && !bot && first && m.sender?.name && m.sender.id !== meId && tag('i-lucide-user-round', m.sender.name, 'text-n-teal-11')}
        {!mine && group && first && m.sender?.name && (
          <span class="block text-xs font-medium mb-0.5 dark:brightness-150" style={{ color: `hsl(${hue(m.sender.name)} 55% 38%)` }}>{m.sender.name}</span>
        )}
        {(m.attachments || []).map((a) => {
          if (a.file_type === 'image') {
            return <a href={a.data_url} target="_blank" rel="noreferrer"><img class="block rounded-md max-h-80 max-w-full mb-1" src={a.thumb_url || a.data_url} alt="Фото" loading="lazy" /></a>;
          }
          if (a.file_type === 'video') return <video class="block rounded-md max-h-80 max-w-full mb-1" src={a.data_url} controls preload="metadata" />;
          if (a.file_type === 'audio') {
            return (
              <span class="flex flex-col gap-1 mb-1">
                {a.data_url ? <audio class="max-w-full h-10" src={a.data_url} controls preload="none" />
                  : <span class="flex items-center gap-1 text-n-slate-11"><span class="i-lucide-mic size-4" aria-hidden="true" />Голосовое</span>}
                {a.transcribed_text && <span class="text-sm italic text-n-slate-11">«{a.transcribed_text}»</span>}
              </span>
            );
          }
          return (
            <a class="flex items-center gap-2 mb-1 rounded-md bg-n-alpha-1 px-2 py-2 text-sm text-n-slate-12" href={a.data_url} target="_blank" rel="noreferrer">
              <span class="i-lucide-file-text size-5 text-n-slate-11" aria-hidden="true" />Файл{a.extension ? ` .${a.extension}` : ''}
            </a>
          );
        })}
        {m.content && <span class="whitespace-pre-wrap break-words [overflow-wrap:anywhere]">{m.content}</span>}
        <span class="float-right inline-flex items-center gap-1 ml-3 mt-1.5 -mb-0.5 text-[11px] leading-none text-n-slate-11">
          {clock(m.created_at)}
          {mine && !m.private && <Ticks m={m} />}
        </span>
      </div>
    </div>
  );
}

function Composer({ c }: { c: Conversation }) {
  const [text, setText] = useState('');
  const [note, setNote] = useState(false);
  const area = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    const el = area.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  }, [text]);

  const submit = () => {
    if (!text.trim()) return;
    void send(c.id, text, note);
    setText('');
    area.current?.focus();
  };
  const blocked = c.can_reply === false && !note;
  const group = c.group_type === 'group';
  return (
    <footer class="flex flex-col gap-2 px-4 py-2.5 shrink-0 bg-n-solid-1 border-t border-n-weak">
      <TabBar label="Куда писать" active={note ? 'note' : 'reply'} onPick={(k) => setNote(k === 'note')}
        tabs={[{ key: 'reply', label: 'Ответ', icon: 'i-lucide-reply' }, { key: 'note', label: 'Заметка', icon: 'i-lucide-sticky-note' }]} />
      <div class="flex items-end gap-2">
        <textarea
          ref={area}
          rows={1}
          value={text}
          disabled={blocked}
          aria-label={note ? 'Заметка' : 'Сообщение'}
          placeholder={blocked ? 'Этому контакту сейчас написать нельзя' : note ? 'Заметка видна только операторам' : group ? 'Сообщение в группу' : 'Сообщение'}
          onInput={(e) => setText((e.target as HTMLTextAreaElement).value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
              e.preventDefault();
              submit();
            }
          }}
          class={`flex-1 resize-none rounded-lg px-3 py-2.5 text-sm leading-5 text-n-slate-12 placeholder:text-n-slate-10 outline outline-1 -outline-offset-1 focus:outline-n-brand disabled:opacity-50 ${note ? 'bg-n-solid-amber outline-n-amber-6' : 'bg-n-alpha-black2 outline-transparent'}`}
        />
        <Button size="md" color="teal" icon="i-lucide-send-horizontal" aria-label={note ? 'Сохранить заметку' : 'Отправить'}
          title={note ? 'Сохранить заметку' : 'Отправить'} disabled={!text.trim() || blocked} onClick={submit} />
      </div>
    </footer>
  );
}
