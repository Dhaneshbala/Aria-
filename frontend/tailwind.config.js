/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  darkMode: 'class',
  theme: {
    extend: {
      colors: {
        aria: {
          bg: '#0f1013',
          surface: '#15171c',
          'surface-variant': '#1d2027',
          raised: '#21252d',
          border: '#24272e',
          'border-strong': '#2f343d',
          accent: '#7c5cff',
          'accent-light': '#a496ff',
          'accent-dark': '#6946f3',
          text: '#e8eaee',
          muted: '#8f96a3',
          green: '#34d399',
          yellow: '#fbbf24',
          red: '#f87171',
          blue: '#60a5fa',
        }
      },
      boxShadow: {
        card: '0 1px 2px rgba(0, 0, 0, 0.35), 0 8px 24px rgba(0, 0, 0, 0.28)',
        pop: '0 16px 48px rgba(0, 0, 0, 0.45)',
        'accent-glow': '0 4px 18px rgba(124, 92, 255, 0.35)',
      },
      fontFamily: {
        sans: ['Inter', 'system-ui', 'sans-serif'],
        mono: ['JetBrains Mono', 'monospace'],
      }
    }
  },
  plugins: [],
}
