// Chatwoot's Avatar (components-next/avatar/Avatar.vue, MIT): the same colours picked by name length, the same
// initials and corner radius by size. `roundedFull` gives the round avatar of a chat list.
import { useEffect, useState } from 'preact/hooks';

const AVATAR_COLORS = {
  dark: [['#4B143D', '#FF8DCC'], ['#3F220D', '#FFA366'], ['#2A2A2A', '#ADB1B8'], ['#023B37', '#0BD8B6'], ['#27264D', '#A19EFF'], ['#1D2E62', '#9EB1FF']],
  light: [['#FBDCEF', '#C2298A'], ['#FFE0BB', '#99543A'], ['#E8E8E8', '#60646C'], ['#CCF3EA', '#008573'], ['#EBEBFE', '#4747C2'], ['#E1E9FF', '#3A5BC7']],
};

const removeEmoji = (s: string) => s.replace(/[\p{Extended_Pictographic}‍️]/gu, '').trim();

function initials(name: string): string {
  const words = removeEmoji(name).split(/\s+/).filter(Boolean);
  if (!words.length) return '';
  return words.length === 1 ? words[0].charAt(0).toUpperCase() : words.slice(0, 2).map((w) => w.charAt(0)).join('').toUpperCase();
}

function radius(size: number, full?: boolean): string {
  if (full) return 'rounded-full';
  if (size <= 16) return 'rounded';
  if (size <= 24) return 'rounded-md';
  if (size <= 32) return 'rounded-lg';
  if (size <= 48) return 'rounded-xl';
  return 'rounded-2xl';
}

export function Avatar({ name, src, size = 32, roundedFull, iconName }: { name: string; src?: string; size?: number; roundedFull?: boolean; iconName?: string }) {
  const [valid, setValid] = useState(true);
  useEffect(() => setValid(true), [src]);
  const i = name.length % AVATAR_COLORS.light.length;
  const showImage = !!src && valid;
  const style: Record<string, string> = { width: `${size}px`, height: `${size}px`, '--dark-bg': AVATAR_COLORS.dark[i][0], '--dark-text': AVATAR_COLORS.dark[i][1] };
  if (!showImage) {
    style.backgroundColor = AVATAR_COLORS.light[i][0];
    style.color = AVATAR_COLORS.light[i][1];
  }
  return (
    <span class="relative inline-flex z-0 flex-shrink-0 align-middle" style={{ width: `${size}px`, height: `${size}px` }}>
      <span role="img" aria-label={name}
        class={`relative inline-flex items-center justify-center object-cover overflow-hidden font-medium outline outline-1 -outline-offset-1 outline-[rgb(0_0_0_/_0.03)] dark:outline-[rgb(255_255_255_/_0.04)] ${radius(size, roundedFull)} ${showImage ? '' : 'dark:!bg-[var(--dark-bg)] dark:!text-[var(--dark-text)]'}`}
        style={style}>
        {showImage ? <img src={src} alt="" class="w-full h-full object-cover" loading="lazy" onError={() => setValid(false)} />
          : iconName ? <span class={iconName} style={{ fontSize: `${size / 1.6}px` }} />
            : <span class="select-none" style={{ fontSize: `${Math.min(size / 2.5, 24)}px` }}>{initials(name)}</span>}
      </span>
    </span>
  );
}
