import { $, api, busy } from './common.js';
$('login-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  $('login-error').textContent = '';
  const form = new FormData(event.currentTarget);
  await busy(event.currentTarget.querySelector('button'), async () => {
    try {
      await api('/api/auth/login', { method: 'POST', body: { username: form.get('username'), password: form.get('password') } });
      $('login-form').reset();
      location.assign('/');
    } catch (error) { $('login-error').textContent = error.message; }
  });
});
