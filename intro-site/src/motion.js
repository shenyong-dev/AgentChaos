/* Local optical effects. Copy, hit targets and layout stay in the document. */
(() => {
  'use strict';

  const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
  const finePointer = window.matchMedia('(hover: hover) and (pointer: fine)');
  const trace = document.querySelector('#trace-demo');
  const traceAction = document.querySelector('#trace-action');

  for (const surface of document.querySelectorAll('[data-glass]')) {
    const glare = surface.querySelector('.glass-glare');
    let frame = 0;
    let point;

    function restore() {
      window.cancelAnimationFrame(frame);
      frame = 0;
      surface.removeAttribute('data-lit');
    }

    surface.addEventListener('pointermove', (event) => {
      if (reduced.matches || !finePointer.matches || event.pointerType !== 'mouse') return;
      point = { x: event.clientX, y: event.clientY };
      if (frame) return;
      frame = window.requestAnimationFrame(() => {
        frame = 0;
        const box = surface.getBoundingClientRect();
        const x = (point.x - box.left - box.width / 2) * .95;
        const y = (point.y - box.top - box.height / 2) * .8;
        glare.style.transform = 'translate3d(' + x.toFixed(1) + 'px,' + y.toFixed(1) + 'px,0)';
        surface.setAttribute('data-lit', '');
      });
    }, { passive: true });
    surface.addEventListener('pointerleave', restore);
    surface.addEventListener('pointercancel', restore);
    document.addEventListener('visibilitychange', () => { if (document.hidden) restore(); });
    reduced.addEventListener('change', restore);
    finePointer.addEventListener('change', restore);
  }

  if (!reduced.matches && 'IntersectionObserver' in window) {
    const edge = 64;
    const activeAnchor = () => document.getElementById(location.hash.slice(1))?.closest('section');
    const initialAnchor = activeAnchor();
    const waiting = new Set([...document.querySelectorAll('[data-reveal]')].filter((block) => (
      block.getBoundingClientRect().top > window.innerHeight - edge
        && !(initialAnchor && (initialAnchor.contains(block) || block.contains(initialAnchor)))
    )));
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) reveal(entry.target, !reduced.matches);
      }
    }, { rootMargin: `0px 0px -${edge}px 0px` });

    function reveal(block, animate = false) {
      if (!waiting.delete(block)) return;
      observer.unobserve(block);
      if (animate) block.dataset.revealState = 'shown';
      else block.removeAttribute('data-reveal-state');
    }

    for (const block of waiting) {
      block.dataset.revealState = 'waiting';
      observer.observe(block);
    }
    document.addEventListener('focusin', (event) => reveal(event.target.closest('[data-reveal]')));
    window.addEventListener('hashchange', () => {
      const anchor = activeAnchor();
      if (!anchor) return;
      for (const block of waiting) {
        if (anchor.contains(block) || block.contains(anchor)) reveal(block);
      }
    });
    reduced.addEventListener('change', () => {
      if (reduced.matches) for (const block of waiting) reveal(block);
    });
  }

  const canvas = document.querySelector('.particle-field');
  const toggle = document.querySelector('.particle-toggle');
  const context = canvas.getContext('2d');
  if (!context) return;

  const hero = canvas.closest('.hero-band');
  const twoPi = Math.PI * 2;
  const particles = Array.from({ length: 106 }, (_, index) => ({
    phase: (index * 2.399963) % twoPi,
    lane: index % 3,
    speed: (index % 4 === 0 ? -.14 : .18) + (index % 11) * .007,
    drift: ((index * 29) % 41) / 41,
    size: .55 + (index % 13 === 0 ? .9 : ((index * 11) % 7) / 9),
    color: index % 16 === 0 ? '#f3cd92' : index % 3 === 0 ? '#b2c1ff' : '#dceaff',
  }));

  let width = 0;
  let height = 0;
  let frame = 0;
  let lastFrame = 0;
  let pulseAt = -Infinity;
  let visible = true;
  let paused = false;
  let cursor = null;

  function paint(time) {
    context.clearRect(0, 0, width, height);
    const compact = width <= 760;
    const centerX = width * (compact ? .54 : .722);
    const centerY = height * (compact ? .52 : .465);
    const radiusX = Math.min(width * (compact ? .46 : .29), 440);
    const radiusY = height * (compact ? .24 : .37);
    const count = compact ? 53 : particles.length;
    const pulse = time - pulseAt;
    const flashGain = pulse >= 0 && pulse <= 185 ? Math.sin(Math.PI * pulse / 185) : 0;

    for (let index = 0; index < count; index++) {
      const mote = particles[index];
      const angle = mote.phase + time * .001 * mote.speed;
      const spread = .62 + mote.lane * .18 + mote.drift * .23;
      let x = centerX + Math.cos(angle) * radiusX * spread;
      let y = centerY + (Math.sin(angle) - Math.cos(angle) * .14) * radiusY * spread;
      let attraction = 0;
      if (cursor) {
        const dx = cursor.x - x;
        const dy = cursor.y - y;
        attraction = Math.max(0, 1 - Math.hypot(dx, dy) / 158);
        x += dx * attraction * .24;
        y += dy * attraction * .24;
      }
      const glow = (1 + Math.sin(mote.phase * 3 + time * .0017)) / 2;
      const nearCopy = !compact && x < width * .43;
      const alpha = (.18 + glow * .37 + attraction * .43 + flashGain * .22) * (nearCopy ? .42 : 1);
      context.globalAlpha = Math.min(.92, alpha);
      context.fillStyle = mote.color;
      context.beginPath();
      context.arc(x, y, mote.size + attraction * .64, 0, twoPi);
      context.fill();

      if (index % 9 === 0) {
        context.globalAlpha = Math.min(.42, alpha * .61);
        context.strokeStyle = mote.color;
        context.beginPath();
        context.moveTo(x, y);
        context.lineTo(x - Math.sin(angle) * (12 + attraction * 10), y + Math.cos(angle) * 7);
        context.stroke();
      }
    }
    context.globalAlpha = 1;
  }

  function tick(time) {
    if (time - lastFrame >= 1000 / 34) {
      lastFrame = time;
      paint(time);
    }
    frame = window.requestAnimationFrame(tick);
  }

  function sync() {
    toggle.hidden = reduced.matches;
    const run = visible && !document.hidden && !reduced.matches && !paused;
    if (run && !frame) frame = window.requestAnimationFrame(tick);
    if (!run) {
      if (frame) window.cancelAnimationFrame(frame);
      frame = 0;
      cursor = null;
      if (reduced.matches && visible) paint(0);
    }
  }

  function resize() {
    const box = canvas.getBoundingClientRect();
    width = box.width;
    height = box.height;
    if (!width || !height) return;
    const ratio = Math.min(window.devicePixelRatio || 1, 1.5, 1800 / width);
    canvas.width = Math.round(width * ratio);
    canvas.height = Math.round(height * ratio);
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.lineWidth = .65;
    paint(reduced.matches || paused ? 0 : performance.now());
    sync();
  }

  hero.addEventListener('pointermove', (event) => {
    if (reduced.matches || paused || !finePointer.matches || event.pointerType !== 'mouse') return;
    const box = hero.getBoundingClientRect();
    cursor = { x: event.clientX - box.left, y: event.clientY - box.top };
  }, { passive: true });
  hero.addEventListener('pointerleave', () => { cursor = null; });
  traceAction.addEventListener('click', (event) => {
    if (event.detail > 0 && trace.dataset.state === 'found' && !reduced.matches && !paused) pulseAt = performance.now();
  });
  toggle.addEventListener('click', () => {
    paused = !paused;
    toggle.setAttribute('aria-pressed', String(paused));
    sync();
  });
  if ('IntersectionObserver' in window) {
    new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      sync();
    }, { threshold: 0 }).observe(hero);
  }
  if ('ResizeObserver' in window) new ResizeObserver(resize).observe(hero);
  else window.addEventListener('resize', resize, { passive: true });
  document.addEventListener('visibilitychange', sync);
  reduced.addEventListener('change', sync);
  finePointer.addEventListener('change', () => { cursor = null; });
  resize();
})();

