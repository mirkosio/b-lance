import { createRoot } from 'react-dom/client';
import { flushSync } from 'react-dom';
import Lenis from 'lenis';
import 'lenis/dist/lenis.css';
import { gsap } from 'gsap';
import { ScrollTrigger } from 'gsap/ScrollTrigger';
import ScaleHero from './landing/ScaleHero.jsx';
import './tokens.css';
import './editorial.css';
import './public-pages.css';
import './landing.css';

gsap.registerPlugin(ScrollTrigger);

const reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

function mount(id, element) {
  const node = document.getElementById(id);
  if (!node) return null;
  try {
    const root = createRoot(node);
    // I moduli della pagina sono indipendenti: si montano subito, così anche
    // gli effetti partono prima che lo scroll cominci.
    flushSync(() => root.render(element));
    return root;
  } catch (error) {
    // Un componente che non parte non deve fermare gli altri.
    console.warn('b-lance: componente non montato', id, error);
    return null;
  }
}

// Landing: la bilancia dell'hero, in un chunk a parte. Le altre pagine
// pubbliche (about, login, demo) non devono scaricare three.js per niente.
if (document.getElementById('hero-3d')) {
  import('./landing/ScaleHero.jsx').then(({ default: ScaleHero }) => {
    mount('hero-3d', <ScaleHero reduced={reduce} />);
  });
}

/* ============================================================ movimento */
if (!reduce) {
  try {
    const lenis = new Lenis({ duration: 1.05, smoothWheel: true, touchMultiplier: 1.3 });
    window.__blLenis = lenis;
    lenis.on('scroll', ScrollTrigger.update);
    gsap.ticker.add((time) => lenis.raf(time * 1000));
    gsap.ticker.lagSmoothing(0);

    // Ancore interne: scorrimento fluido invece del salto secco.
    document.querySelectorAll('a[href^="#"]').forEach((link) => {
      // Il TOC ha un suo handler con offset diverso; lo skip-link deve
      // conservare il salto nativo che porta il focus su #main.
      if (link.classList.contains('skip-link') || link.closest('.info-toc')) return;
      link.addEventListener('click', (event) => {
        const href = link.getAttribute('href');
        if (!href || href === '#') return;
        const target = document.querySelector(href);
        if (!target) return;
        event.preventDefault();
        lenis.scrollTo(target, { offset: -20 });
      });
    });

    // Landing: entrata dell'hero e dettagli "da sito grosso", tutti brevi.
    if (document.body.classList.contains('landing')) {
      gsap.from('.lp-hero h1 .lp-line > span', {
        yPercent: 112,
        duration: 0.9,
        stagger: 0.1,
        ease: 'power3.out',
        delay: 0.15,
      });
      gsap.from('.lp-lede, .lp-actions', {
        opacity: 0,
        y: 20,
        duration: 0.7,
        stagger: 0.08,
        ease: 'power2.out',
        delay: 0.35,
      });

      // Titoli di sezione: parole mascherate che salgono all'ingresso.
      document.querySelectorAll('.lp-head h2').forEach((heading) => {
        const words = heading.textContent.trim().split(/\s+/);
        heading.textContent = '';
        const inner = words.map((word, i) => {
          const mask = document.createElement('span');
          mask.className = 'lp-mask';
          const span = document.createElement('span');
          span.textContent = word;
          mask.appendChild(span);
          heading.appendChild(mask);
          if (i < words.length - 1) heading.appendChild(document.createTextNode(' '));
          return span;
        });
        gsap.from(inner, {
          yPercent: 112,
          duration: 0.85,
          stagger: 0.045,
          ease: 'power3.out',
          scrollTrigger: { trigger: heading, start: 'top 88%', once: true },
        });
      });

      // Numeri dei fatti: contano quando entrano. Il testo vero resta nel
      // markup finché il trigger non parte, così senza JS non si legge "0".
      document.querySelectorAll('.lp-fact b').forEach((el) => {
        const end = parseInt(el.textContent, 10) || 0;
        const state = { value: 0 };
        gsap.to(state, {
          value: end,
          duration: 1.2,
          ease: 'power2.out',
          scrollTrigger: { trigger: el, start: 'top 92%', once: true },
          onUpdate: () => { el.textContent = String(Math.round(state.value)); },
        });
      });

      // Bottoni magnetici: seguono il puntatore e tornano al loro posto.
      document.querySelectorAll('[data-magnetic]').forEach((el) => {
        el.addEventListener('pointermove', (event) => {
          const rect = el.getBoundingClientRect();
          const x = (event.clientX - rect.left - rect.width / 2) * 0.26;
          const y = (event.clientY - rect.top - rect.height / 2) * 0.26;
          el.style.transform = `translate(${x}px, ${y}px)`;
        });
        el.addEventListener('pointerleave', () => { el.style.transform = ''; });
      });

      // Cursore a due pezzi, solo con puntatore fine.
      if (window.matchMedia('(hover: hover) and (pointer: fine)').matches) {
        const dot = document.createElement('div');
        dot.className = 'lp-cursor';
        const ring = document.createElement('div');
        ring.className = 'lp-cursor-ring';
        document.body.append(dot, ring);
        document.body.classList.add('has-cursor');
        let x = window.innerWidth / 2;
        let y = window.innerHeight / 2;
        let rx = x;
        let ry = y;
        const onMove = (event) => {
          x = event.clientX;
          y = event.clientY;
          dot.style.transform = `translate(${x}px, ${y}px)`;
        };
        const onOver = (event) => {
          ring.classList.toggle('is-active', !!event.target.closest('a, button, input, summary'));
        };
        const loop = () => {
          rx += (x - rx) * 0.16;
          ry += (y - ry) * 0.16;
          ring.style.transform = `translate(${rx}px, ${ry}px)`;
          requestAnimationFrame(loop);
        };
        requestAnimationFrame(loop);
        window.addEventListener('pointermove', onMove, { passive: true });
        document.addEventListener('pointerover', onOver, { passive: true });
      }

      // Capitolo orizzontale: pinna e scorre di lato solo su desktop.
      const track = document.getElementById('hsteps-track');
      const chapter = document.querySelector('.lp-hsteps');
      if (track && chapter) {
        const mm = gsap.matchMedia();
        mm.add('(min-width: 901px)', () => {
          const distance = () => Math.max(0, track.scrollWidth - document.documentElement.clientWidth + 48);
          const tween = gsap.to(track, {
            x: () => -distance(),
            ease: 'none',
            scrollTrigger: {
              trigger: chapter,
              start: 'top top',
              end: () => `+=${distance()}`,
              pin: true,
              scrub: 0.8,
              anticipatePin: 1,
              invalidateOnRefresh: true,
            },
          });
          return () => {
            tween.scrollTrigger?.kill();
            tween.kill();
            gsap.set(track, { x: 0 });
          };
        });
      }

      // Firma: la linea si livella quando la si incontra.
      const level = document.querySelector('.lp-level');
      if (level) {
        ScrollTrigger.create({
          trigger: level,
          start: 'top 92%',
          once: true,
          onEnter: () => level.classList.add('is-level'),
        });
      }

      // Hero pinnato: lo scroll muove la camera della bilancia. Il progresso
      // passa da una variabile globale, così la scena 3D non rifà React a ogni pixel.
      const intro = document.querySelector('.lp-intro');
      if (intro && window.matchMedia('(min-width: 981px)').matches) {
        window.__blProgress = 0;
        ScrollTrigger.create({
          trigger: intro,
          start: 'top top',
          end: 'bottom bottom',
          onUpdate: (self) => { window.__blProgress = self.progress; },
          onLeaveBack: () => { window.__blProgress = 0; },
        });
      }
    }

    /* Pagine pubbliche editoriali: la testata si compone in sequenza, poi i
       capitoli entrano leggendo la pagina. Nessun testo resta nascosto senza
       GSAP. La landing ha le sue animazioni sopra e non passa di qui. */
    if (document.body.classList.contains('site-v2') &&
        !document.body.classList.contains('landing')) {
      const hero = document.querySelector(
        '.info-hero-inner, .demo-hero-inner, .about-masthead-inner, .auth-aside-inner',
      );
      const pubTitle = document.querySelector('.info-hero h1');
      if (hero) {
        // Il titolo dell'indice ha già la sua animazione lettera per parola:
        // animarlo anche qui lascerebbe due tween sovrapposti sullo stesso nodo.
        const parts = [...hero.children].filter((node) => node !== pubTitle);
        gsap.from(parts, {
          opacity: 0,
          y: 24,
          duration: 0.7,
          stagger: 0.07,
          ease: 'power2.out',
        });
      }

      if (pubTitle) {
        const words = splitLine(pubTitle, 'words');
        if (words.length) {
          gsap.from(words, {
            yPercent: 105,
            opacity: 0,
            duration: 0.85,
            stagger: 0.055,
            ease: 'power3.out',
            delay: 0.12,
          });
        }
      }

      const receipt = document.querySelector('.info-example-card');
      if (receipt) {
        gsap.from(receipt, {
          opacity: 0,
          y: 40,
          rotate: 2,
          duration: 0.85,
          ease: 'power3.out',
          scrollTrigger: { trigger: '.info-example', start: 'top 80%', once: true },
        });
      }

      // I passaggi e i blocchi di prosa hanno già data-reveal: motion.js li
      // mostra all'ingresso. GSAP qui tocca solo le FAQ, che non ce l'hanno:
      // due animazioni sullo stesso nodo lascerebbero il testo a opacity 0.
      gsap.utils.toArray('.info-faq .faq-item').forEach((block) => {
        gsap.from(block, {
          opacity: 0,
          y: 18,
          duration: 0.55,
          ease: 'power2.out',
          scrollTrigger: { trigger: block, start: 'top 92%', once: true },
        });
      });

      gsap.utils.toArray('.about-index .info-link-card').forEach((card, i) => {
        gsap.from(card, {
          opacity: 0,
          y: 20,
          duration: 0.55,
          delay: (i % 4) * 0.05,
          ease: 'power2.out',
          scrollTrigger: { trigger: card, start: 'top 93%', once: true },
        });
      });

      const summary = document.querySelector('.demo-summary');
      if (summary) {
        gsap.from(summary, {
          opacity: 0,
          y: 30,
          duration: 0.8,
          ease: 'power3.out',
          scrollTrigger: { trigger: '.demo-grid', start: 'top 80%', once: true },
        });
      }

      // Ancore dell'indice: scorrimento fluido anche qui.
      document.querySelectorAll('.info-toc a').forEach((link) => {
        link.addEventListener('click', (event) => {
          const target = document.querySelector(link.getAttribute('href'));
          if (!target) return;
          event.preventDefault();
          lenis.scrollTo(target, { offset: -90 });
        });
      });
    }
  } catch (error) {
    // Un'animazione che fallisce non deve impedire il resto della pagina.
    console.warn('b-lance: animazioni non inizializzate', error);
  }
}

/* Un refresh dopo il caricamento allinea trigger e pin. */
window.addEventListener('load', () => ScrollTrigger.refresh());

/* ------------------------------------------------------------------ testo */
// Divisione in lettere/parole fatta qui: nessuna dipendenza da font esterni.
// Il testo completo resta in un nodo per i lettori di schermo.
function splitLine(node, unit) {
  if (!node) return [];
  const text = node.textContent.trim();
  const visual = document.createElement('span');
  visual.className = 'h-visual';
  visual.setAttribute('aria-hidden', 'true');
  const pieces = [];
  text.split(/(\s+)/).forEach((part) => {
    if (!part) return;
    if (/^\s+$/.test(part)) {
      visual.appendChild(document.createTextNode(part));
      return;
    }
    if (unit === 'chars') {
      [...part].forEach((char) => {
        const span = document.createElement('span');
        span.className = 'h-char';
        span.textContent = char;
        visual.appendChild(span);
        pieces.push(span);
      });
    } else {
      const span = document.createElement('span');
      span.className = 'h-word';
      span.textContent = part;
      visual.appendChild(span);
      pieces.push(span);
    }
  });
  const sr = document.createElement('span');
  sr.className = 'sr-only';
  sr.textContent = text;
  node.textContent = '';
  node.append(visual, sr);
  return pieces;
}
