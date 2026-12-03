(() => {
  try {
    const preference = localStorage.getItem('agentchaos-intro-theme');
    if (preference === 'light' || preference === 'dark') document.documentElement.dataset.theme = preference;
  } catch { /* System colors remain available without browser storage. */ }
})();
