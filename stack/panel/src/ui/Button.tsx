// Chatwoot's Button (vendor/chatwoot components-next/button/Button.vue, MIT) for Preact: the same STYLE_CONFIG, so
// a button here looks and behaves like one in Chatwoot.
import type { ComponentChildren, JSX } from 'preact';
import { Spinner } from './Spinner';

type Variant = 'solid' | 'outline' | 'faded' | 'link' | 'ghost';
type Color = 'blue' | 'ruby' | 'amber' | 'slate' | 'teal';
type Size = 'xs' | 'sm' | 'md' | 'lg';

const STYLE_CONFIG = {
  colors: {
    blue: {
      solid: 'bg-n-brand text-white hover:enabled:brightness-110 focus-visible:brightness-110 outline-transparent',
      faded: 'bg-n-brand/10 text-n-blue-11 hover:enabled:bg-n-brand/20 focus-visible:bg-n-brand/20 outline-transparent',
      outline: 'text-n-blue-11 outline-n-brand',
      ghost: 'text-n-blue-11 hover:enabled:bg-n-alpha-2 focus-visible:bg-n-alpha-2 outline-transparent',
      link: 'text-n-blue-11 hover:enabled:underline focus-visible:underline outline-transparent',
    },
    ruby: {
      solid: 'bg-n-ruby-9 text-white hover:enabled:bg-n-ruby-10 focus-visible:bg-n-ruby-10 outline-transparent',
      faded: 'bg-n-ruby-9/10 text-n-ruby-11 hover:enabled:bg-n-ruby-9/20 focus-visible:bg-n-ruby-9/20 outline-transparent',
      outline: 'text-n-ruby-11 hover:enabled:bg-n-ruby-9/10 focus-visible:bg-n-ruby-9/10 outline-n-ruby-8',
      ghost: 'text-n-ruby-11 hover:enabled:bg-n-alpha-2 focus-visible:bg-n-alpha-2 outline-transparent',
      link: 'text-n-ruby-9 dark:text-n-ruby-11 hover:enabled:underline focus-visible:underline outline-transparent',
    },
    amber: {
      solid: 'bg-n-amber-9 text-n-amber-12 dark:text-n-amber-3 hover:enabled:bg-n-amber-10 focus-visible:bg-n-amber-10 outline-transparent',
      faded: 'bg-n-amber-9/10 text-n-slate-12 hover:enabled:bg-n-amber-9/20 focus-visible:bg-n-amber-9/20 outline-transparent',
      outline: 'text-n-amber-11 hover:enabled:bg-n-amber-9/10 focus-visible:bg-n-amber-9/10 outline-n-amber-9',
      link: 'text-n-amber-9 hover:enabled:underline focus-visible:underline outline-transparent',
      ghost: 'text-n-amber-9 hover:enabled:bg-n-alpha-2 focus-visible:bg-n-alpha-2 outline-transparent',
    },
    slate: {
      solid: 'bg-n-button-color dark:hover:enabled:bg-n-solid-2 dark:focus-visible:bg-n-solid-2 hover:enabled:bg-n-alpha-2 focus-visible:bg-n-alpha-2 text-n-slate-12 outline-n-container',
      faded: 'bg-n-slate-9/10 text-n-slate-12 hover:enabled:bg-n-slate-9/20 focus-visible:bg-n-slate-9/20 outline-transparent',
      outline: 'text-n-slate-11 outline-n-strong hover:enabled:bg-n-slate-9/10 focus-visible:bg-n-slate-9/10',
      link: 'text-n-slate-11 hover:enabled:text-n-slate-12 focus-visible:text-n-slate-12 hover:enabled:underline focus-visible:underline outline-transparent',
      ghost: 'text-n-slate-12 hover:enabled:bg-n-alpha-2 focus-visible:bg-n-alpha-2 outline-transparent',
    },
    teal: {
      solid: 'bg-n-teal-9 text-white hover:enabled:bg-n-teal-10 focus-visible:bg-n-teal-10 outline-transparent',
      faded: 'bg-n-teal-9/10 text-n-teal-11 hover:enabled:bg-n-teal-9/20 focus-visible:bg-n-teal-9/20 outline-transparent',
      outline: 'text-n-teal-11 hover:enabled:bg-n-teal-9/10 focus-visible:bg-n-teal-9/10 outline-n-teal-9',
      link: 'text-n-teal-9 hover:enabled:underline focus-visible:underline outline-transparent',
      ghost: 'text-n-teal-9 hover:enabled:bg-n-alpha-2 focus-visible:bg-n-alpha-2 outline-transparent',
    },
  },
  sizes: {
    regular: { xs: 'h-6 px-2', sm: 'h-8 px-3', md: 'h-10 px-4', lg: 'h-12 px-5' },
    iconOnly: { xs: 'h-6 w-6 p-0', sm: 'h-8 w-8 p-0', md: 'h-10 w-10 p-0', lg: 'h-12 w-12 p-0' },
    link: { xs: 'p-0', sm: 'p-0', md: 'p-0', lg: 'p-0' },
  },
  fontSize: { xs: 'text-xs', sm: 'text-sm', md: 'text-sm font-medium', lg: 'text-base' },
  clickAnimation: {
    xs: 'active:enabled:scale-[0.97]',
    sm: 'active:enabled:scale-[0.97]',
    md: 'active:enabled:scale-[0.98]',
    lg: 'active:enabled:scale-[0.98]',
  },
  justify: { start: 'justify-start', center: 'justify-center', end: 'justify-end' },
  base: 'inline-flex items-center min-w-0 gap-2 transition-all duration-100 ease-out border-0 rounded-lg outline-1 outline disabled:opacity-50',
};

type Props = Omit<JSX.ButtonHTMLAttributes<HTMLButtonElement>, 'size' | 'label' | 'icon'> & {
  label?: string;
  variant?: Variant;
  color?: Color;
  size?: Size;
  justify?: 'start' | 'center' | 'end';
  icon?: string;
  trailingIcon?: boolean;
  isLoading?: boolean;
  noAnimation?: boolean;
  disabled?: boolean;
  children?: ComponentChildren;
};

export function Button({
  label, variant = 'solid', color = 'blue', size = 'md', justify = 'center', icon, trailingIcon, isLoading, noAnimation,
  children, class: extra, ...rest
}: Props) {
  const iconOnly = !label && !children;
  const isLink = variant === 'link';
  const variantClasses = isLink ? `${STYLE_CONFIG.colors[color].link} p-0 font-medium underline-offset-2` : STYLE_CONFIG.colors[color][variant];
  const sizeClasses = isLink ? STYLE_CONFIG.sizes.link[size] : STYLE_CONFIG.sizes[iconOnly ? 'iconOnly' : 'regular'][size];
  const cls = [
    STYLE_CONFIG.base, variantClasses, sizeClasses, STYLE_CONFIG.fontSize[size], noAnimation ? '' : STYLE_CONFIG.clickAnimation[size],
    STYLE_CONFIG.justify[justify], trailingIcon && !iconOnly ? 'flex-row-reverse' : '', extra ?? '',
  ].filter(Boolean).join(' ');
  return (
    <button type="button" class={cls} {...rest}>
      {icon && !isLoading && <span class={`${icon} flex-shrink-0`} aria-hidden="true" />}
      {isLoading && <Spinner class="!w-5 !h-5 flex-shrink-0" />}
      {label ? <span class="min-w-0 truncate">{label}</span> : children}
    </button>
  );
}
