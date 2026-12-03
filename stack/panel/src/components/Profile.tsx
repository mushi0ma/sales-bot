// The contact panel: the buttons the mentor could not find in Chatwoot, in plain sight, each showing its current
// state, made of Chatwoot's Switch, TabBar, Button and Label. A click writes the command group-watcher carries
// out; the state changes when its answer arrives.
import type { ComponentChildren } from 'preact';
import { BOT_STATE_TEXT, botState, isTester, policyOf, PORTRAIT_ATTR, PROFILE_ATTR, roleOf, WATCH_LABEL } from '../rules';
import { command, handBack, set, setWatch, takeOver, useApp } from '../store';
import { Avatar } from '../ui/Avatar';
import { Button } from '../ui/Button';
import { Label } from '../ui/Label';
import { Switch } from '../ui/Switch';
import { TabBar } from '../ui/TabBar';
import { phoneOf } from '../util';
import { isTelegram, STATE_LOOK } from './look';

function Section({ title, hint, aside, children }: { title: string; hint?: string; aside?: ComponentChildren; children?: ComponentChildren }) {
  return (
    <section class="flex flex-col gap-2.5 px-4 py-4 border-t border-n-weak">
      <div class="flex items-center gap-3">
        <h3 class="flex-1 text-heading-3 text-n-slate-12">{title}</h3>
        {aside}
      </div>
      {children}
      {hint && <p class="text-label-small text-n-slate-11">{hint}</p>}
    </section>
  );
}

export function Profile() {
  const s = useApp();
  const c = s.selected != null ? s.convs[s.selected] : null;
  if (!c || !s.profileOpen) return null;
  const contact = s.contacts[c.meta.sender.id] ?? c.meta.sender;
  const inbox = s.inboxes.find((i) => i.id === c.inbox_id);
  const group = c.group_type === 'group';
  const st = botState({ ...c, meta: { ...c.meta, sender: contact } });
  const waiting = !!s.waiting[c.id];
  const lock = waiting || !!s.busy[c.id];
  const role = roleOf(contact);
  const tester = isTester(contact);
  const policy = policyOf(contact);
  const profile = String(contact.custom_attributes?.[PROFILE_ATTR] ?? '');
  const portrait = String(contact.custom_attributes?.[PORTRAIT_ATTR] ?? '');
  const canCall = !group && !isTelegram(inbox) && !!contact.phone_number;

  return (
    <aside class="profile flex flex-col min-h-0 bg-n-solid-1 border-l border-n-weak" aria-label="Карточка контакта">
      <header class="flex items-center gap-2 h-16 px-3 shrink-0 border-b border-n-weak">
        <Button size="sm" variant="ghost" color="slate" icon="i-lucide-x" aria-label="Закрыть" onClick={() => set({ profileOpen: false })} />
        <span class="text-heading-2 text-n-slate-12">{group ? 'Группа' : 'Контакт'}</span>
      </header>
      <div class="flex-1 min-h-0 overflow-y-auto">
        <div class="flex flex-col items-start gap-2 px-4 py-5">
          <Avatar name={contact.name} src={contact.thumbnail} size={64} roundedFull iconName={group && !contact.thumbnail ? 'i-lucide-users-round' : undefined} />
          <h2 class="text-heading-1 text-n-slate-12 break-words">{contact.name}</h2>
          <p class="text-body-main text-n-slate-11">{group ? 'группа' : phoneOf(contact) || contact.identifier || ''}{inbox ? ` · ${inbox.name}` : ''}</p>
          {waiting ? <Label compact color="amber" icon="i-lucide-hourglass" label="жду ответа бота…" />
            : <Label compact color={STATE_LOOK[st].color} icon={STATE_LOOK[st].icon} label={BOT_STATE_TEXT[st]} />}
        </div>

        {group ? (
          <Section title="Бот читает группу" hint="Бот только читает: составляет портреты участников и присылает подсказки заметками. Сам в группу не пишет."
            aside={<Switch label="Бот читает группу" checked={!!c.labels?.includes(WATCH_LABEL)} disabled={lock} onChange={(v) => setWatch(c.id, v)} />} />
        ) : (
          <>
            <Section title="Бот отвечает этому человеку" hint={tester ? 'Человек допущен к тестам: бот отвечает и может позвонить.' : 'В тестовой среде бот пишет только допущенным.'}
              aside={<Switch label="Бот отвечает этому человеку" checked={tester} disabled={lock} onChange={(v) => command(c.id, v ? '/tester on' : '/tester off')} />} />

            {tester && (
              <Section title="Кто ведёт диалог">
                <TabBar full label="Кто ведёт диалог" disabled={lock} active={st === 'operator' ? 'op' : 'bot'}
                  onPick={(k) => (k === 'op' ? takeOver(c.id) : handBack(c.id))}
                  tabs={[{ key: 'bot', label: 'Бот', icon: 'i-lucide-bot' }, { key: 'op', label: 'Я', icon: 'i-lucide-user-round' }]} />
              </Section>
            )}

            <Section title="Кто это" hint="Роль, выбранная здесь, главнее того, что бот понял из переписки.">
              <div class="flex flex-wrap gap-1.5">
                {s.buttons.roles.map((r) => {
                  const on = !!role && role.toLowerCase().startsWith(r.label.toLowerCase());
                  return <Button size="sm" variant="faded" color={on ? 'blue' : 'slate'} icon={on ? 'i-lucide-check' : undefined} label={r.label}
                    aria-pressed={on} disabled={lock} onClick={() => command(c.id, `/role ${r.key}`)} />;
                })}
              </div>
            </Section>

            {!isTelegram(inbox) && (
              <Section title="Входящие звонки" hint={policy === 'default' ? 'Как у номера: на тестовом номере отвечает агент, на остальных звонит у вас.' : undefined}>
                <div role="radiogroup" aria-label="Входящие звонки" class="flex flex-col gap-0.5">
                  {s.buttons.policies.map((p) => (
                    <button type="button" role="radio" aria-checked={policy === p.key} disabled={lock} onClick={() => policy !== p.key && command(c.id, `/calls ${p.key}`)}
                      class={`inline-flex items-center w-full h-8 gap-2 px-2 rounded-lg text-sm text-left transition-colors disabled:opacity-50 ${policy === p.key ? 'bg-n-alpha-2 text-n-slate-12 font-medium' : 'text-n-slate-11 hover:bg-n-alpha-1'}`}>
                      <span class={`size-4 shrink-0 ${policy === p.key ? 'i-lucide-circle-check text-n-blue-11' : 'i-lucide-circle text-n-slate-8'}`} aria-hidden="true" />
                      {p.label}
                    </button>
                  ))}
                </div>
              </Section>
            )}

            {canCall && s.buttons.campaigns.length > 0 && (
              <Section title="Позвонить сейчас" hint={tester ? 'Звонит голосовой агент. Итог и стенограмма придут заметкой в этот чат.' : 'Звоним только допущенным к тестам.'}>
                <div class="flex flex-wrap gap-1.5">
                  {s.buttons.campaigns.map((x) => (
                    <Button size="sm" variant="faded" color="teal" icon="i-lucide-phone-outgoing" label={x.label} disabled={lock || !tester}
                      onClick={() => command(c.id, `/call ${x.key}`)} />
                  ))}
                </div>
              </Section>
            )}

            {(profile || portrait) && (
              <Section title="Что бот знает о человеке">
                {profile && <p class="text-body-para text-n-slate-12 rounded-lg bg-n-alpha-1 px-3 py-2">{profile}</p>}
                {portrait && <p class="text-body-para text-n-slate-11 whitespace-pre-wrap">{portrait}</p>}
              </Section>
            )}
          </>
        )}

        {c.labels?.length > 0 && (
          <Section title="Метки">
            <div class="flex flex-wrap gap-1.5">{c.labels.map((l) => <Label compact label={l} />)}</div>
          </Section>
        )}
      </div>
    </aside>
  );
}
