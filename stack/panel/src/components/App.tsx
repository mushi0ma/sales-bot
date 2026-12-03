import { useEffect, useState } from 'preact/hooks';
import { isDemo, signIn } from '../api';
import { boot, logout, set, useApp } from '../store';
import { Button } from '../ui/Button';
import { Spinner } from '../ui/Spinner';
import { Chat } from './Chat';
import { ChatList } from './ChatList';
import { channelIcon } from './look';
import { Profile } from './Profile';

type Theme = 'light' | 'dark';
function useTheme(): [Theme, () => void] {
  const sys = () => (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  const [theme, setTheme] = useState<Theme>(() => (localStorage.getItem('panel.theme') as Theme) || sys());
  useEffect(() => void document.documentElement.classList.toggle('dark', theme === 'dark'), [theme]);
  return [theme, () => {
    const next = theme === 'dark' ? 'light' : 'dark';
    localStorage.setItem('panel.theme', next);
    setTheme(next);
  }];
}

export function App() {
  const s = useApp();
  const [theme, flip] = useTheme();
  useEffect(() => void boot(), []);

  if (s.phase === 'login') return <Login />;
  if (s.phase === 'loading') {
    return <div class="h-full grid place-items-center text-n-slate-11"><span class="flex items-center gap-2"><Spinner size={18} />Загружаю чаты…</span></div>;
  }
  if (s.phase === 'error') {
    return (
      <div class="h-full flex flex-col items-center justify-center gap-4 px-6 text-center">
        <p class="text-body-main text-n-slate-12">Не удалось загрузить панель: {s.error}</p>
        <Button label="Ещё раз" onClick={() => boot()} />
      </div>
    );
  }

  const unread = (id: number | 'all') =>
    Object.values(s.convs).filter((c) => (id === 'all' || c.inbox_id === id) && c.unread_count > 0).length;
  return (
    <div class={`app${s.selected != null ? ' chat-open' : ''}${s.profileOpen && s.selected != null ? ' profile-open' : ''}`}>
      <nav class="flex flex-col items-center gap-1.5 py-3 bg-n-background border-r border-n-weak" aria-label="Номера">
        <RailBtn on={s.inbox === 'all'} label="Все номера" n={unread('all')} icon="i-lucide-messages-square" onClick={() => set({ inbox: 'all' })} />
        {s.inboxes.map((i) => (
          <RailBtn on={s.inbox === i.id} label={i.name} n={unread(i.id)} icon={channelIcon(i)} onClick={() => set({ inbox: i.id })} />
        ))}
        <span class="flex-1" />
        <RailBtn label={theme === 'dark' ? 'Светлая тема' : 'Тёмная тема'} icon={theme === 'dark' ? 'i-lucide-sun' : 'i-lucide-moon'} onClick={flip} />
        {!isDemo && <RailBtn label={`Выйти (${s.me?.name ?? ''})`} icon="i-lucide-log-out" onClick={logout} />}
      </nav>
      <ChatList />
      <Chat />
      <Profile />
      {s.toast && (
        <div role="status" class="fixed bottom-6 left-1/2 -translate-x-1/2 z-50 max-w-[90vw] rounded-xl bg-n-slate-12 text-n-slate-1 px-4 py-3 text-sm shadow-lg">
          {s.toast}
        </div>
      )}
    </div>
  );
}

function RailBtn({ on, label, n, icon, onClick }: { on?: boolean; label: string; n?: number; icon: string; onClick: () => void }) {
  return (
    <span class="relative">
      <Button size="md" variant={on ? 'faded' : 'ghost'} color="slate" icon={`${icon} size-5`} title={label} aria-label={label}
        aria-pressed={on} onClick={onClick} />
      {!!n && (
        <span class="absolute -top-1 -right-1 bg-n-teal-9 rounded-full h-4 min-w-4 px-1 text-xxs font-medium leading-4 text-white text-center pointer-events-none">{n}</span>
      )}
    </span>
  );
}

const INPUT = 'block w-full h-10 px-3 text-sm outline outline-1 border-none -outline-offset-1 rounded-lg bg-n-alpha-black2 text-n-slate-12 placeholder:text-n-slate-10 outline-n-weak hover:outline-n-slate-6 focus:outline-n-brand';

function Login() {
  const s = useApp();
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [err, setErr] = useState(s.error);
  const [busy, setBusy] = useState(false);
  const submit = async (e: Event) => {
    e.preventDefault();
    setBusy(true);
    setErr('');
    try {
      await signIn(email, password);
      await boot();
    } catch (x) {
      setErr(x instanceof Error ? x.message : String(x));
    } finally {
      setBusy(false);
    }
  };
  return (
    <div class="h-full grid place-items-center bg-n-background px-4">
      <form onSubmit={submit} class="w-full max-w-sm flex flex-col gap-4 rounded-xl bg-n-solid-1 outline outline-1 outline-n-container shadow-sm p-6">
        <div>
          <h1 class="text-heading-1 text-n-slate-12">Панель оператора</h1>
          <p class="text-body-main text-n-slate-11">Вход той же почтой и паролем, что в Chatwoot.</p>
        </div>
        <label class="flex flex-col gap-1 text-label text-n-slate-12">Почта
          <input class={INPUT} type="email" autoComplete="username" required value={email} onInput={(e) => setEmail((e.target as HTMLInputElement).value)} />
        </label>
        <label class="flex flex-col gap-1 text-label text-n-slate-12">Пароль
          <input class={INPUT} type="password" autoComplete="current-password" required value={password} onInput={(e) => setPassword((e.target as HTMLInputElement).value)} />
        </label>
        {err && <p class="text-sm text-n-ruby-11" role="alert">{err}</p>}
        <Button type="submit" label={busy ? 'Вхожу…' : 'Войти'} isLoading={busy} disabled={busy} />
      </form>
    </div>
  );
}
