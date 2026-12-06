import type { Config } from 'tailwindcss';

const config: Config = {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      colors: {
        'bg-0': 'var(--bg-0)', 'bg-1': 'var(--bg-1)', 'bg-2': 'var(--bg-2)', 'bg-3': 'var(--bg-3)',
        border: 'var(--border)', 'border-strong': 'var(--border-strong)',
        'text-primary': 'var(--text-primary)', 'text-secondary': 'var(--text-secondary)', 'text-muted': 'var(--text-muted)',
        'accent-ink': 'var(--accent-ink)', 'accent-copper': 'var(--accent-copper)', 'accent-gold': 'var(--accent-gold)',
        'accent-berry': 'var(--accent-berry)', 'accent-green': 'var(--accent-green)',
        'grade-low': 'var(--grade-low)', 'grade-mid': 'var(--grade-mid)', 'grade-high': 'var(--grade-high)',
      },
      fontFamily: { sans: ['Inter', 'system-ui', 'sans-serif'], mono: ['JetBrains Mono', 'ui-monospace', 'monospace'] },
    },
  },
  plugins: [],
};

export default config;
