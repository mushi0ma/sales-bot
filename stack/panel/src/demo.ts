// /panel/?demo: the panel on made-up sample data, with no server. The buttons answer the way group-watcher does,
// so the whole flow can be shown and checked without touching real chats. Every name and number here is invented.
import type { Contact, Conversation, Inbox, Macro, Message, Profile } from './types';

type Listener = (event: string, data: any) => void;
let listener: Listener | null = null;
export function onDemoEvent(fn: Listener): () => void {
  listener = fn;
  return () => (listener = null);
}
const emit = (event: string, data: unknown) => setTimeout(() => listener?.(event, structuredClone(data)), 0);

const now = Math.floor(Date.now() / 1000);
const min = 60;
const hour = 3600;
let seq = 1000;

const me: Profile = { id: 1, name: 'Оператор', account_id: 1, pubsub_token: 'demo' };
const inboxes: Inbox[] = [
  { id: 2, name: 'Бот', channel_type: 'Channel::Whatsapp', phone_number: '+77000000001' },
  { id: 4, name: 'Telegram (userbot)', channel_type: 'Channel::Api' },
];

const person = (id: number, name: string, phone: string | null, attrs: Record<string, unknown> = {}): Contact => ({
  id, name, phone_number: phone, group_type: 'individual', custom_attributes: attrs,
});
const group = (id: number, name: string): Contact => ({ id, name, group_type: 'group', custom_attributes: {} });

const contacts: Record<number, Contact> = {
  11: group(11, 'ЖК Тестовый · дом 12'),
  12: person(12, 'Айгуль Серикова', '+77010000012', {
    salesbot_tester: true, salesbot_profile: 'Роль: председатель ОСИ; дом: ЖК Тестовый, 12; квартир: 96',
    salesbot_portrait: 'Готова к онлайн-голосованию, спрашивает про eGov и сроки. Решение принимает сама, совет поддерживает.',
  }),
  13: person(13, 'Ержан Тулегенов', '+77010000013'),
  14: person(14, 'Марина Ким', null, { salesbot_tester: true, salesbot_profile: 'Роль: член совета' }),
  15: group(15, 'Совет дома · Абая 150'),
  16: person(16, 'Данияр', '+77010000016', { salesbot_tester: true, salesbot_call_policy: 'Отклонять' }),
  17: group(17, 'Соседи 5 микрорайона'),
  18: person(18, 'Сауле Бекова', '+77010000018', { salesbot_profile: 'Роль: собственник' }),
  21: person(21, 'Гульнара', '+77010000021'),
  22: person(22, 'Асхат', '+77010000022'),
  23: person(23, 'Ольга Петровна', '+77010000023'),
};

const bot = { id: 2, name: 'Продавец e-KNOT (тест)', type: 'agent_bot' };
const op = { id: 1, name: 'Оператор', type: 'user' };
const from = (cid: number) => ({ id: cid, name: contacts[cid].name, type: 'contact' });

function msg(conv: number, at: number, type: number, content: string | null, extra: Partial<Message> = {}): Message {
  return { id: ++seq, conversation_id: conv, created_at: at, message_type: type, content, private: false, status: 'read', ...extra };
}

const msgs: Record<number, Message[]> = {
  1: [
    msg(1, now - 26 * hour, 2, 'Группа отмечена: бот читает её'),
    msg(1, now - 25 * hour, 0, 'Добрый вечер! Опять в подъезде не убрано, кому писать?', { sender: from(23) }),
    msg(1, now - 24 * hour, 0, 'В УК, но они не отвечают уже неделю', { sender: from(22) }),
    msg(1, now - 23 * hour, 1, 'Подсказка: жильцы недовольны УК, в доме 12 нет онлайн-голосования. Повод предложить председателю e-KNOT.', { private: true, sender: op }),
    msg(1, now - 40 * min, 0, 'Кто знает, когда собрание по крыше? Нужно же 2/3 голосов', { sender: from(21) }),
    msg(1, now - 38 * min, 0, 'Председатель говорила, что будет онлайн, через какое-то приложение', { sender: from(22) }),
    msg(1, now - 12 * min, 0, 'А как голосовать, если я не умею в телефоне?', { sender: from(23) }),
  ],
  2: [
    msg(2, now - 3 * hour, 0, 'Здравствуйте, мне дали ваш номер в акимате. Как у вас проходит онлайн-голосование?', { sender: from(12) }),
    msg(2, now - 3 * hour + 40, 1, 'Здравствуйте, Айгуль! Голосование в e-KNOT идёт через eGov: жилец подтверждает голос ЭЦП или SMS, протокол собирается сам. Сколько квартир в вашем доме?', { sender: bot }),
    msg(2, now - 2 * hour, 0, null, {
      sender: from(12),
      attachments: [{ id: 1, file_type: 'audio', data_url: '', transcribed_text: 'Девяносто шесть квартир. Нам надо крышу решить до зимы, успеем?' }],
    }),
    msg(2, now - 2 * hour + 50, 1, 'Успеете: голосование можно открыть на 10 дней, итоги и протокол будут сразу после закрытия. Хотите, покажу на демо, как это выглядит для жильцов?', { sender: bot }),
    msg(2, now - 90 * min, 1, '/role chairman', { private: true, sender: op }),
    msg(2, now - 90 * min + 3, 1, 'Роль: председатель ОСИ. Слова человека её не поменяют.', { private: true, sender: { id: 3, name: 'group-watcher', type: 'user' } }),
    msg(2, now - 20 * min, 0, 'Да, давайте демо. Можно завтра после обеда?', { sender: from(12) }),
    msg(2, now - 19 * min, 1, 'Конечно. Завтра в 15:00 подойдёт? Пришлю ссылку сюда.', { sender: bot, status: 'delivered' }),
  ],
  3: [
    msg(3, now - 50 * min, 0, 'Сколько стоит подключение для дома на 80 квартир?', { sender: from(13), status: 'sent' }),
  ],
  4: [
    msg(4, now - 5 * hour, 0, 'Мы с советом хотим сравнить вас с другим сервисом', { sender: from(14) }),
    msg(4, now - 5 * hour + 30, 1, 'Хорошо, что сравниваете. Подключаю менеджера: он ответит по условиям.', { sender: bot }),
    msg(4, now - 5 * hour + 31, 2, 'Диалог передан оператору'),
    msg(4, now - 4 * hour, 1, 'Марина, добрый день! Пришлю таблицу сравнения сегодня.', { sender: op }),
  ],
  5: [msg(5, now - 2 * 86400, 0, 'Собрание переносится на субботу', { sender: from(22) })],
  6: [msg(6, now - 3 * 86400, 0, 'Не звоните мне, пишите только сюда', { sender: from(16) })],
  7: [msg(7, now - 7 * hour, 0, 'Кто-нибудь пользуется приложением для оплаты взносов ОСИ?', { sender: from(21) })],
  8: [msg(8, now - 30 * hour, 1, 'Перезвонить после 18:00, просила не писать утром.', { private: true, sender: op })],
};

const conv = (id: number, inbox: number, contact: number, extra: Partial<Conversation> = {}): Conversation => ({
  id, inbox_id: inbox, status: 'pending', group_type: contacts[contact].group_type || 'individual', unread_count: 0,
  last_activity_at: msgs[id].at(-1)!.created_at, labels: [], meta: { sender: contacts[contact], assignee: null },
  last_non_activity_message: [...msgs[id]].reverse().find((m) => m.message_type !== 2) ?? null, can_reply: true, ...extra,
});

const convs: Record<number, Conversation> = {
  1: conv(1, 2, 11, { labels: ['salesbot-watch'], unread_count: 3 }),
  2: conv(2, 2, 12, { labels: ['lead'] }),
  3: conv(3, 2, 13, { unread_count: 1, status: 'open' }),
  4: conv(4, 4, 14, { status: 'open', meta: { sender: contacts[14], assignee: { id: 1, name: 'Оператор' } } }),
  5: conv(5, 4, 15),
  6: conv(6, 2, 16),
  7: conv(7, 2, 17, { labels: ['salesbot-watch'] }),
  8: conv(8, 2, 18, { status: 'open' }),
};

const macros: Macro[] = [
  { id: 1, name: '🤖 Вернуть боту', actions: [{ action_name: 'remove_assigned_agent' }] },
  { id: 2, name: '🧪 Допустить к тестам', actions: [{ action_name: 'add_private_note', action_params: ['/tester on'] }] },
  ...[['chairman', 'председатель ОСИ'], ['council', 'член совета'], ['uk', 'УК'], ['owner', 'собственник'], ['resident', 'жилец']].map(
    ([k, l], i) => ({ id: 10 + i, name: `👤 Роль: ${l}`, actions: [{ action_name: 'add_private_note', action_params: [`/role ${k}`] }] })),
  ...[['votes', 'сбор голосов'], ['fees', 'взносы'], ['lead', 'знакомство']].map(
    ([k, l], i) => ({ id: 20 + i, name: `📞 Позвонить: ${l}`, actions: [{ action_name: 'add_private_note', action_params: [`/call ${k}`] }] })),
];

const clone = <T>(x: T): T => structuredClone(x);
const wait = <T>(x: T, ms = 120) => new Promise<T>((r) => setTimeout(() => r(clone(x)), ms));

function push(id: number, m: Message) {
  msgs[id].push(m);
  const c = convs[id];
  c.last_activity_at = m.created_at;
  if (m.message_type !== 2) c.last_non_activity_message = m;
  emit('message.created', m);
}

// What group-watcher answers to each command (watcher.py), and the attribute it writes.
function answer(id: number, text: string) {
  const c = convs[id].meta.sender;
  const attrs = (contacts[c.id].custom_attributes ||= {});
  const [cmd, arg] = text.split(/\s+/);
  let reply = '';
  if (cmd === '/role') {
    const label = macros.find((m) => m.actions[0].action_params?.[0] === text)?.name.replace('👤 Роль: ', '') ?? arg;
    attrs.salesbot_profile = `Роль: ${label}`;
    reply = `Роль: ${label}. Слова человека её не поменяют.`;
  } else if (cmd === '/tester') {
    attrs.salesbot_tester = arg !== 'off';
    reply = arg === 'off' ? 'Снят с тестов: бот ему больше не отвечает.' : 'Допущен к тестам: бот отвечает этому человеку.';
  } else if (cmd === '/calls') {
    const v = ({ agent: 'Агент', operator: 'Оператор', reject: 'Отклонять' } as Record<string, string>)[arg];
    if (v) attrs.salesbot_call_policy = v;
    else delete attrs.salesbot_call_policy;
    reply = { agent: 'Звонки этого человека: отвечает голосовой агент.', operator: 'Звонки этого человека звонят у оператора.',
      reject: 'Звонки этого человека отклоняются.' }[arg] ?? 'Звонки этого человека: как у номера.';
  } else if (cmd === '/call') {
    reply = attrs.salesbot_tester
      ? `📞 Звоню: повод «${arg}». Итог и стенограмма придут сюда заметкой после звонка.`
      : '📞 Не звоню: звоним только тестировщикам.';
  } else return;
  contacts[c.id].custom_attributes = { ...attrs };
  setTimeout(() => {
    push(id, msg(id, Math.floor(Date.now() / 1000), 1, reply, { private: true, sender: { id: 3, name: 'group-watcher', type: 'user' } }));
    emit('contact.updated', contacts[c.id]);
  }, 700);
}

export const demoApi = {
  profile: () => wait(me),
  inboxes: () => wait(inboxes),
  conversations: (_maxPages?: number) => wait(Object.values(convs)),
  conversation: (id: number) => wait(convs[id]),
  messages: (id: number, before?: number) => wait(before ? [] : msgs[id] || []),
  async send(id: number, content: string, isPrivate: boolean, echoId: string): Promise<Message> {
    const m = msg(id, Math.floor(Date.now() / 1000), 1, content, { private: isPrivate, sender: op, status: 'sent', echo_id: echoId });
    push(id, m);
    if (isPrivate && content.startsWith('/')) answer(id, content);
    return wait(m, 200);
  },
  markRead: async (id: number) => void (convs[id].unread_count = 0),
  contact: (id: number) => wait(contacts[id]),
  macros: () => wait(macros),
  async runMacro(_macroId: number, id: number) {
    Object.assign(convs[id], { status: 'pending', meta: { ...convs[id].meta, assignee: null } });
    push(id, msg(id, Math.floor(Date.now() / 1000), 1, 'Диалог возвращён боту: он ответит на следующее сообщение жильца и помнит переписку с оператором.', { private: true, sender: op }));
    emit('conversation.updated', convs[id]);
  },
  async assign(id: number, userId: number | null) {
    Object.assign(convs[id], { status: 'open', meta: { ...convs[id].meta, assignee: userId ? { id: userId, name: me.name } : null } });
    emit('conversation.updated', convs[id]);
  },
  async setLabels(id: number, labels: string[]) {
    convs[id].labels = labels;
    return clone(labels);
  },
};
