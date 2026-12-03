import type { Conversation, Message } from './types';

const DAY = 86400000;
const startOfDay = (d: Date) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime();

export function listTime(sec: number): string {
  const d = new Date(sec * 1000);
  const today = startOfDay(new Date());
  if (d.getTime() >= today) return d.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
  if (d.getTime() >= today - DAY) return 'вчера';
  if (d.getTime() >= today - 6 * DAY) return d.toLocaleDateString('ru-RU', { weekday: 'short' });
  return d.toLocaleDateString('ru-RU', { day: '2-digit', month: '2-digit', year: '2-digit' });
}

export const clock = (sec: number) => new Date(sec * 1000).toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });

export function dayLabel(sec: number): string {
  const d = new Date(sec * 1000);
  const today = startOfDay(new Date());
  if (d.getTime() >= today) return 'Сегодня';
  if (d.getTime() >= today - DAY) return 'Вчера';
  return d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: d.getFullYear() === new Date().getFullYear() ? undefined : 'numeric' });
}

export const dayKey = (sec: number) => startOfDay(new Date(sec * 1000));

export function initials(name: string): string {
  const parts = name.replace(/[^\p{L}\p{N}\s]/gu, ' ').trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return '#';
  return (parts[0][0] + (parts[1]?.[0] ?? '')).toUpperCase();
}

// A stable hue per person, for avatars and author names in groups.
export function hue(seed: string | number): number {
  let h = 0;
  for (const ch of String(seed)) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return h % 360;
}

export function attachmentWord(m: Message): string {
  const a = m.attachments?.[0];
  if (!a) return '';
  if (a.file_type === 'audio') return a.transcribed_text ? `Голосовое: ${a.transcribed_text}` : 'Голосовое сообщение';
  return { image: 'Фото', video: 'Видео', file: 'Файл', location: 'Геопозиция', contact: 'Контакт' }[a.file_type] ?? 'Вложение';
}

export function preview(c: Conversation, meId?: number): { who: string; text: string; note: boolean } {
  const m = c.last_non_activity_message;
  if (!m) return { who: '', text: '', note: false };
  const text = (m.content || attachmentWord(m) || '').replace(/\s+/g, ' ').trim();
  let who = '';
  if (m.private) who = 'Заметка';
  else if (m.message_type === 1) {
    if (m.sender?.type === 'agent_bot' || m.sender_type === 'AgentBot') who = 'Бот';
    else who = !m.sender || m.sender.id === meId ? 'Вы' : m.sender.name;
  }
  else if (c.group_type === 'group' && m.sender?.name) who = m.sender.name.split(' ')[0];
  return { who, text, note: m.private };
}

export function phoneOf(c: { phone_number?: string | null; identifier?: string | null }): string {
  if (c.phone_number) return c.phone_number.replace(/^\+?(\d)(\d{3})(\d{3})(\d{2})(\d{2})$/, '+$1 $2 $3 $4 $5');
  return '';
}
