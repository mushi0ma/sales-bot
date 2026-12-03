// Chatwoot's TabBar (components-next/tabbar/TabBar.vue, MIT): the segmented control of its lists and filters. The
// sliding indicator is the active tab's own background here; colours, sizes and dividers are Chatwoot's.
export type Tab<K extends string> = { key: K; label: string; count?: number; icon?: string };

export function TabBar<K extends string>({ tabs, active, onPick, disabled, full, label }: {
  tabs: Tab<K>[]; active: K; onPick: (k: K) => void; disabled?: boolean; full?: boolean; label?: string;
}) {
  const at = tabs.findIndex((t) => t.key === active);
  return (
    <div role="radiogroup" aria-label={label}
      class={`relative flex items-center h-8 rounded-lg bg-n-alpha-1 dark:bg-n-solid-1 ${full ? 'w-full' : 'w-fit'} transition-all duration-200 ease-out`}>
      {tabs.map((t, i) => (
        <>
          <button type="button" role="radio" aria-checked={i === at} disabled={disabled} onClick={() => i !== at && onPick(t.key)}
            class={`relative z-10 inline-flex items-center justify-center min-w-0 gap-1.5 h-8 px-3 py-1.5 text-sm border-0 rounded-lg transition-all duration-200 ease-out hover:text-n-brand disabled:opacity-50 disabled:cursor-not-allowed ${full ? 'flex-1' : ''} ${i === at ? 'text-n-blue-11 bg-n-solid-active shadow-sm outline outline-1 outline-n-container' : 'text-n-slate-10'}`}>
            {t.icon && <span class={`${t.icon} size-4 shrink-0`} aria-hidden="true" />}
            <span class="truncate">{t.label}{t.count != null ? ` (${t.count})` : ''}</span>
          </button>
          {i < tabs.length - 1 && <div class={`w-px h-3.5 rounded my-auto shrink-0 ${i !== at && i + 1 !== at ? 'bg-n-strong' : 'bg-transparent'}`} />}
        </>
      ))}
    </div>
  );
}
