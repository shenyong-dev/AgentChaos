/* Static interactions. All demo state remains in this page. */
(() => {
  'use strict';
  const root = document.documentElement;
  const themeButton = document.querySelector('.theme-button');
  const themeLabels = { system: '自动', light: '浅色', dark: '深色' };
  const nextTheme = { system: 'light', light: 'dark', dark: 'system' };
  let theme = ['light', 'dark'].includes(root.dataset.theme) ? root.dataset.theme : 'system';

  function setTheme(value, save = true) {
    theme = value;
    if (value === 'system') delete root.dataset.theme;
    else root.dataset.theme = value;
    themeButton.querySelector('.theme-label').textContent = themeLabels[value];
    themeButton.setAttribute('aria-label', '切换外观，当前' + (value === 'system' ? '跟随系统' : themeLabels[value]));
    if (!save) return;
    try {
      if (value === 'system') localStorage.removeItem('agentchaos-intro-theme');
      else localStorage.setItem('agentchaos-intro-theme', value);
    } catch { /* The selected theme still applies to the current page. */ }
  }

  themeButton.addEventListener('click', () => setTheme(nextTheme[theme]));
  setTheme(theme, false);
  themeButton.hidden = false;

  const menu = document.querySelector('.menu-button');
  const nav = document.querySelector('.main-nav');
  const wide = window.matchMedia('(min-width: 761px)');

  function closeMenu(returnFocus = false) {
    if (menu.getAttribute('aria-expanded') !== 'true') return;
    nav.classList.remove('is-open');
    menu.setAttribute('aria-expanded', 'false');
    if (returnFocus) menu.focus();
  }

  menu.addEventListener('click', () => {
    if (menu.getAttribute('aria-expanded') === 'true') closeMenu();
    else {
      nav.classList.add('is-open');
      menu.setAttribute('aria-expanded', 'true');
    }
  });
  nav.addEventListener('click', (event) => { if (event.target.closest('a')) closeMenu(); });
  document.addEventListener('keydown', (event) => { if (event.key === 'Escape') closeMenu(true); });
  document.addEventListener('pointerdown', (event) => {
    if (!event.target.closest('.site-header')) closeMenu();
  });
  wide.addEventListener('change', () => closeMenu());
  menu.hidden = false;
  root.classList.add('ui-ready');

  const trace = document.querySelector('#trace-demo');
  const traceAction = document.querySelector('#trace-action');
  const traceDetail = document.querySelector('#trace-detail');
  const traceEvidence = document.querySelector('#trace-evidence-state');
  const traceResult = document.querySelector('#trace-result-text');
  const traceAnnouncement = document.querySelector('#trace-announcement');
  traceAction.hidden = false;
  traceAction.addEventListener('click', (event) => {
    const found = trace.dataset.state === 'unknown';
    trace.toggleAttribute('data-pointer-action', event.detail > 0);
    trace.dataset.state = found ? 'found' : 'unknown';
    traceDetail.textContent = found ? '匹配原请求记录' : '沿原请求查询';
    traceEvidence.textContent = found ? '已查到' : '待核对';
    traceResult.textContent = found ? '已写入 1 笔' : '暂时未知';
    traceAction.firstChild.textContent = found ? '重置示意 ' : '查证原请求 ';
    traceAnnouncement.textContent = found ? '示意查证完成，找到一笔预约记录。' : '示意已重置，业务结果暂时未知。';
  });

  const tabList = document.querySelector('.product-tabs');
  const tabs = [...tabList.querySelectorAll('.product-tab')];
  const panels = tabs.map((tab) => document.getElementById(tab.hash.slice(1)));

  if (panels.every(Boolean)) {
    const indicator = tabList.querySelector('.tab-indicator');
    const showcase = tabList.parentElement;
    const header = document.querySelector('.site-header');
    const compact = window.matchMedia('(max-width: 880px)');
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)');
    const timing = { duration: 190, easing: getComputedStyle(root).getPropertyValue('--ease-out').trim() };
    let selected = -1;
    let animations = [];

    function stopMotion() {
      animations.forEach((animation) => animation.cancel());
      animations = [];
    }

    function placeIndicator() {
      const tab = tabs[selected];
      const position = `translate3d(${tab.offsetLeft}px, ${tab.offsetTop}px, 0)`;
      indicator.style.inlineSize = `${tab.offsetWidth}px`;
      indicator.style.blockSize = `${tab.offsetHeight}px`;
      indicator.style.transform = position;
      return position;
    }

    function selectPanel(next, { focus = false, pointer = false } = {}) {
      if (next !== selected) {
        const animate = pointer && !reduced.matches && typeof indicator.animate === 'function' && selected >= 0;
        const start = animate ? getComputedStyle(indicator).transform : null;
        const direction = Math.sign(next - selected);
        stopMotion();
        selected = next;
        tabs.forEach((tab, index) => {
          const active = index === selected;
          tab.tabIndex = active ? 0 : -1;
          tab.setAttribute('aria-selected', String(active));
          panels[index].hidden = !active;
        });
        const end = placeIndicator();
        if (animate) {
          animations = [indicator.animate([{ transform: start }, { transform: end }], timing)];
          for (const content of panels[selected].querySelectorAll('.panel-copy, .product-figure')) {
            animations.push(content.animate([
              { opacity: .25, transform: `translate3d(${direction * 13}px, 5px, 0)` },
              { opacity: 1, transform: 'none' },
            ], timing));
          }
        }
      }
      if (focus) tabs[selected].focus();
    }

    function syncOrientation() {
      tabList.setAttribute('aria-orientation', compact.matches ? 'horizontal' : 'vertical');
    }

    function syncTabLayout() {
      const railHeight = compact.matches ? tabList.offsetHeight : 0;
      showcase.style.setProperty('--panel-scroll-margin', `${header.offsetHeight + railHeight + 14}px`);
      placeIndicator();
    }

    tabList.setAttribute('role', 'tablist');
    syncOrientation();
    tabs.forEach((tab, index) => {
      const panel = panels[index];
      tab.setAttribute('role', 'tab');
      tab.setAttribute('aria-controls', panel.id);
      panel.setAttribute('role', 'tabpanel');
      panel.setAttribute('aria-labelledby', tab.id);
      tab.addEventListener('click', (event) => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        selectPanel(index, { pointer: event.detail > 0 });
      });
      tab.addEventListener('keydown', (event) => {
        if (compact.matches && ['ArrowUp', 'ArrowDown'].includes(event.key)) return;
        let target;
        switch (event.key) {
          case 'ArrowUp':
          case 'ArrowLeft': target = (index - 1 + tabs.length) % tabs.length; break;
          case 'ArrowDown':
          case 'ArrowRight': target = (index + 1) % tabs.length; break;
          case 'Home': target = 0; break;
          case 'End': target = tabs.length - 1; break;
          case ' ': target = index; break;
          default: return;
        }
        event.preventDefault();
        selectPanel(target, { focus: true });
      });
    });

    function selectHash(useFirst = false) {
      const target = tabs.findIndex((tab) => tab.hash === location.hash);
      if (target >= 0) {
        const wasHidden = panels[target].hidden;
        selectPanel(target);
        if (wasHidden) panels[target].scrollIntoView({ block: 'start' });
      } else if (useFirst) selectPanel(0);
    }

    selectHash(true);
    indicator.hidden = false;
    tabList.setAttribute('data-indicator', '');
    syncTabLayout();
    if ('ResizeObserver' in window) {
      const layoutObserver = new ResizeObserver(syncTabLayout);
      layoutObserver.observe(tabList);
      layoutObserver.observe(header);
    } else window.addEventListener('resize', syncTabLayout, { passive: true });
    compact.addEventListener('change', syncOrientation);
    reduced.addEventListener('change', () => { if (reduced.matches) stopMotion(); });
    window.addEventListener('hashchange', () => selectHash());
  }

  const dialog = document.querySelector('.image-dialog');
  const dialogImage = dialog.querySelector('img');
  const dialogTitle = dialog.querySelector('#image-dialog-title');
  let opener = null;
  document.querySelectorAll('.product-shot').forEach((link) => {
    link.addEventListener('click', (event) => {
      if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || !dialog.showModal) return;
      event.preventDefault();
      opener = link;
      dialogImage.src = link.href;
      dialogImage.alt = link.querySelector('img').alt;
      dialogTitle.textContent = link.dataset.caption;
      dialog.showModal();
    });
  });
  dialog.querySelector('.dialog-close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('click', (event) => {
    if (event.target !== dialog) return;
    const box = dialog.getBoundingClientRect();
    if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) dialog.close();
  });
  dialog.addEventListener('close', () => opener?.focus({ preventScroll: true }));
})();
