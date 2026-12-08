/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        aria: {
          bg: '#1F1E1D',
          surface: '#262624',
          'surface-variant': '#302E2C',
          raised: '#383633',
          border: '#3B3835',
          'border-strong': '#4A4642',
          accent: '#D97757',
          'accent-light': '#E89B7E',
          'accent-dark': '#C15F3C',
          text: '#F0EEE9',
          muted: '#9C968A',
          green: '#34d399',
          yellow: '#fbbf24',
          red: '#f87171',
          blue: '#60a5fa',
        }
      },
      boxShadow: {
        card: '0 1px 2px rgba(0, 0, 0, 0.35), 0 8px 24px rgba(0, 0, 0, 0.28)',
        pop: '0 16px 48px rgba(0, 0, 0, 0.45)',
        'accent-glow': '0 4px 18px rgba(217, 119, 87, 0.35)',
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
        serif: ['Copernicus', 'ui-serif', 'Georgia', 'serif'],
        mono: ['JetBrains Mono', 'monospace'],
      }
    }
  },
  plugins: [],
}
