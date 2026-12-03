// Chatwoot's Label (components-next/label/Label.vue, MIT): the tag it puts on conversations and contacts.
export type LabelColor = 'slate' | 'amber' | 'teal' | 'ruby' | 'blue' | 'iris';

const COLOR_CLASSES: Record<LabelColor, string> = {
  slate: 'bg-n-label-color outline-n-label-border text-n-slate-12',
  amber: 'bg-n-amber-2 outline-n-amber-4 text-n-amber-11',
  teal: 'bg-n-teal-2 outline-n-teal-4 text-n-teal-11',
  ruby: 'bg-n-ruby-2 outline-n-ruby-4 text-n-ruby-11',
  blue: 'bg-n-blue-2 outline-n-blue-4 text-n-blue-11',
  iris: 'bg-n-iris-2 outline-n-iris-4 text-n-iris-11',
};

export function Label({ label, color = 'slate', compact, icon, title }: { label: string; color?: LabelColor; compact?: boolean; icon?: string; title?: string }) {
  return (
    <span title={title}
      class={`-outline-offset-1 outline outline-1 inline-flex items-center flex-shrink-0 min-w-0 ${COLOR_CLASSES[color]} ${compact ? 'px-1.5 h-6 gap-1 rounded-md' : 'px-2.5 h-8 gap-1.5 rounded-lg'}`}>
      {icon && <span class={`${icon} ${compact ? 'size-3' : 'size-3.5'} shrink-0`} aria-hidden="true" />}
      <span class={`whitespace-nowrap truncate ${compact ? 'text-label-small' : 'text-label !font-420'}`}>{label}</span>
    </span>
  );
}

export function UnreadBadge({ count }: { count: number }) {
  if (count <= 0) return null;
  return (
    <span class="bg-n-teal-9 rounded-full h-5 min-w-5 px-1.5 w-fit font-medium text-xs leading-3 text-white inline-grid place-items-center flex-shrink-0">
      {count > 99 ? '99+' : count}
    </span>
  );
}
