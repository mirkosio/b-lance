// Dinamica delle pagine informative: solo DOM, niente bundle React.
// Senza JS la pagina resta identica e leggibile: tutto parte da .js-info.
(function () {
  var reduce = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (reduce) return;
  document.documentElement.classList.add('js-info');

  // Titoli a maschera: ogni parola sale da sotto, una dopo l'altra.
  var headings = document.querySelectorAll('.page-head h1, .prose-block h2');
  headings.forEach(function (heading) {
    var words = heading.textContent.trim().split(/\s+/);
    heading.textContent = '';
    words.forEach(function (word, i) {
      var mask = document.createElement('span');
      mask.className = 'i-mask';
      var inner = document.createElement('span');
      inner.textContent = word;
      mask.appendChild(inner);
      heading.appendChild(mask);
      if (i < words.length - 1) heading.appendChild(document.createTextNode(' '));
    });
  });

  if ('IntersectionObserver' in window) {
    var io = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        entry.target.querySelectorAll('.i-mask > span').forEach(function (span, i) {
          span.style.transitionDelay = i * 45 + 'ms';
          span.classList.add('is-in');
        });
        io.unobserve(entry.target);
      });
    }, { threshold: 0.15 });
    headings.forEach(function (heading) { io.observe(heading); });
  } else {
    headings.forEach(function (heading) {
      heading.querySelectorAll('.i-mask > span').forEach(function (span) { span.classList.add('is-in'); });
    });
  }

  // Comparse sfalsate: le righe dello stesso blocco arrivano in sequenza.
  document.querySelectorAll('[data-reveal]').forEach(function (el) {
    var siblings = el.parentElement
      ? Array.prototype.filter.call(el.parentElement.children, function (child) {
          return child.hasAttribute('data-reveal');
        })
      : [];
    var index = Math.max(0, siblings.indexOf(el));
    el.style.setProperty('--reveal-delay', Math.min(index, 6) * 60 + 'ms');
  });

  // Scheda dell'esempio: si inclina appena verso il puntatore.
  var card = document.querySelector('.example-card');
  if (card) {
    card.addEventListener('pointermove', function (event) {
      var rect = card.getBoundingClientRect();
      var x = (event.clientX - rect.left) / rect.width - 0.5;
      var y = (event.clientY - rect.top) / rect.height - 0.5;
      card.style.transform = 'perspective(900px) rotateX(' + (-y * 4) + 'deg) rotateY(' + (x * 5) + 'deg)';
    });
    card.addEventListener('pointerleave', function () { card.style.transform = ''; });
  }

  // Il segno della pagina accompagna lo scroll, lento.
  var mark = document.querySelector('.page-mark');
  if (mark) {
    window.addEventListener('scroll', function () {
      mark.style.transform = 'translateY(' + Math.min(60, window.scrollY * 0.08) + 'px)';
    }, { passive: true });
  }
})();
