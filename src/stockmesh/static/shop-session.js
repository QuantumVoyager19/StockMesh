(() => {
  let pending;

  function current() {
    pending ??= fetch('/auth/session', { cache: 'no-store' }).then(response => {
      if (response.status === 401) return null;
      if (!response.ok) throw new Error('Could not verify your StockMesh session');
      return response.json();
    }).then(session => {
      document.querySelectorAll('[data-shop-sign-in]').forEach(link => { link.hidden = Boolean(session); });
      document.querySelectorAll('[data-shop-logout]').forEach(button => { button.hidden = !session; });
      return session;
    });
    return pending;
  }

  async function request(path, options = {}) {
    const target = new URL(path, location.origin);
    if (target.origin !== location.origin) throw new Error('Invalid StockMesh request');
    const session = await current();
    if (!session) {
      location.replace('/login');
      throw new Error('Sign in to continue');
    }
    const headers = new Headers(options.headers);
    if (!['GET', 'HEAD', 'OPTIONS'].includes((options.method || 'GET').toUpperCase())) {
      headers.set('X-CSRF-Token', session.csrf_token);
    }
    const response = await fetch(target, { ...options, headers, cache: 'no-store', credentials: 'same-origin' });
    if (response.status === 401) location.replace('/login');
    return response;
  }

  document.addEventListener('click', async event => {
    const button = event.target.closest('[data-shop-logout]');
    if (!button) return;
    button.disabled = true;
    try {
      const response = await request('/auth/logout', { method: 'POST' });
      if (!response.ok) throw new Error('Sign-out failed');
      location.replace('/login');
    } catch {
      button.disabled = false;
      window.alert('Could not sign out. Please try again.');
    }
  });
  window.addEventListener('pageshow', event => { if (event.persisted) location.reload(); });
  window.StockMeshSession = { current, request };
})();
