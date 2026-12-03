// Chatwoot's Tailwind setup (vendor/chatwoot/tailwind.config.js, MIT), cut to what the panel uses: the same colour
// names, fonts, weights and icon sets (Lucide and Remix through @egoist/tailwindcss-icons, as `i-lucide-*` classes).
import { getIconCollections, iconsPlugin } from '@egoist/tailwindcss-icons';
import defaultTheme from 'tailwindcss/defaultTheme';
import { n } from './src/chatwoot/colors.js';

const defaultSansFonts = ['-apple-system', 'system-ui', 'BlinkMacSystemFont', '"Segoe UI"', 'Roboto', '"Helvetica Neue"', 'Tahoma', 'Arial', 'sans-serif'];

/** @type {import('tailwindcss').Config} */
export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{ts,tsx}'],
  theme: {
    extend: {
      fontFamily: { sans: defaultSansFonts, inter: ['Inter', ...defaultSansFonts] },
      fontWeight: { 420: '420', 440: '440', 460: '460', 520: '520', 620: '620' },
    },
    fontSize: { ...defaultTheme.fontSize, xxxs: '0.5rem', xxs: '0.625rem' },
    colors: { transparent: 'transparent', white: '#fff', current: 'currentColor', n },
  },
  plugins: [iconsPlugin({ collections: getIconCollections(['lucide', 'ri']) })],
};
