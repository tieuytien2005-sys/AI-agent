/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      fontFamily: {
        display: ['"Fraunces"', 'Georgia', 'serif'],
        serif: ['"Fraunces"', 'Georgia', 'serif'],
        sans: ['"IBM Plex Sans"', 'system-ui', '-apple-system', 'sans-serif'],
        mono: ['"IBM Plex Mono"', 'ui-monospace', 'SFMono-Regular', 'Menlo', 'monospace'],
      },
      colors: {
        paper: 'rgb(var(--paper) / <alpha-value>)',
        card: 'rgb(var(--card) / <alpha-value>)',
        sunk: 'rgb(var(--sunk) / <alpha-value>)',
        rule: 'rgb(var(--rule) / <alpha-value>)',
        ink: {
          DEFAULT: 'rgb(var(--ink) / <alpha-value>)',
          2: 'rgb(var(--ink-2) / <alpha-value>)',
          3: 'rgb(var(--ink-3) / <alpha-value>)',
        },
        'ink-2': 'rgb(var(--ink-2) / <alpha-value>)',
        'ink-3': 'rgb(var(--ink-3) / <alpha-value>)',
        brand: {
          DEFAULT: 'rgb(var(--brand) / <alpha-value>)',
          hi: 'rgb(var(--brand-hi) / <alpha-value>)',
          soft: 'rgb(var(--brand-soft) / <alpha-value>)',
        },
        'brand-hi': 'rgb(var(--brand-hi) / <alpha-value>)',
        'brand-soft': 'rgb(var(--brand-soft) / <alpha-value>)',
        high: {
          DEFAULT: 'rgb(var(--high) / <alpha-value>)',
          soft: 'rgb(var(--high-soft) / <alpha-value>)',
        },
        'high-soft': 'rgb(var(--high-soft) / <alpha-value>)',
        med: {
          DEFAULT: 'rgb(var(--med) / <alpha-value>)',
          soft: 'rgb(var(--med-soft) / <alpha-value>)',
        },
        'med-soft': 'rgb(var(--med-soft) / <alpha-value>)',
        low: {
          DEFAULT: 'rgb(var(--low) / <alpha-value>)',
          soft: 'rgb(var(--low-soft) / <alpha-value>)',
        },
        'low-soft': 'rgb(var(--low-soft) / <alpha-value>)',
        cobalt: 'rgb(var(--cobalt) / <alpha-value>)',
      },
      borderRadius: {
        none: '0px',
        sm: '2px',
        DEFAULT: '3px',
        md: '3px',
        lg: '3px',
      },
      boxShadow: {
        stamp: '2px 2px 0 rgb(var(--ink))',
        slip: '0 1px 0 rgb(var(--rule)), 3px 3px 0 rgba(23, 32, 28, 0.08)',
      },
    },
  },
  plugins: [],
}
