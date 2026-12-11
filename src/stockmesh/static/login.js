const form = document.getElementById('login-form');
const status = document.getElementById('login-status');
const button = form.querySelector('button');

form.addEventListener('submit', async event => {
  event.preventDefault();
  button.disabled = true;
  status.hidden = true;
  try {
    const response = await fetch('/auth/login', {
      method: 'POST', cache: 'no-store',
      headers: { 'Content-Type': 'application/json', 'X-StockMesh-Login': '1' },
      body: JSON.stringify({ username: form.elements.username.value, password: form.elements.password.value })
    });
    if (response.ok) {
      location.replace('/dashboard');
      return;
    }
    const problem = await response.json().catch(() => ({}));
    status.textContent = problem.detail || 'Sign-in failed. Try again.';
  } catch {
    status.textContent = 'Could not contact StockMesh. Try again.';
  }
  form.elements.password.value = '';
  form.elements.password.focus();
  status.hidden = false;
  button.disabled = false;
});
