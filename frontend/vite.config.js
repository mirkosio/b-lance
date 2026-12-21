import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  // I chunk generati vivono accanto a blance.js in /static/build:
  // senza base, i preload finirebbero nella radice del sito.
  base: '/static/build/',
  plugins: [react()],
  define: {
    'process.env.NODE_ENV': '"production"',
    'process.env': '{}',
  },
  build: {
    outDir: '../app/static/build',
    emptyOutDir: true,
    // Un solo foglio di stile: base.html ne carica uno solo.
    cssCodeSplit: false,
    rollupOptions: {
      input: './src/main.jsx',
      output: {
        entryFileNames: 'blance.js',
        // I vendor cambiano di rado: con un hash restano in cache del browser
        // anche quando il codice dell'app cambia.
        chunkFileNames: 'blance-[name]-[hash].js',
        assetFileNames: 'blance.[ext]',
        manualChunks(id) {
          if (id.includes('node_modules/react') || id.includes('node_modules/scheduler')) {
            return 'react';
          }
          if (id.includes('node_modules/gsap') || id.includes('node_modules/@gsap')) {
            return 'gsap';
          }
          if (id.includes('node_modules/lenis')) {
            return 'lenis';
          }
          if (id.includes('node_modules/three') || id.includes('@react-three')) {
            return 'three';
          }
        },
      },
    },
  },
});
