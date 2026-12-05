let csrfToken = document.querySelector('meta[name="csrf-token"]')?.content || '';
let noticeTimer;
export const $ = (id) => document.getElementById(id);
export function node(tag, text, className) {
  const element = document.createElement(tag);
  if (text !== undefined && text !== null) element.textContent = String(text);
  if (className) element.className = className;
  return element;
}
export function tell(message, error = false) {
  clearTimeout(noticeTimer);
  $('notice').textContent = message;
  $('notice').classList.toggle('error', error);
  $('notice').hidden = false;
  noticeTimer = setTimeout(() => { $('notice').hidden = true; }, 7000);
}
export async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const method = options.method || 'GET';
  if (!['GET', 'HEAD'].includes(method)) headers.set('X-CSRF-Token', csrfToken);
  let body = options.body;
  if (body !== undefined && !(body instanceof FormData)) {
    headers.set('Content-Type', 'application/json');
    body = JSON.stringify(body);
  }
  const response = await fetch(path, { ...options, method, body, headers, credentials: 'same-origin', cache: 'no-store' });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(data.error?.message || 'Không thể hoàn tất thao tác.');
    error.code = data.error?.code;
    error.status = response.status;
    throw error;
  }
  return data;
}
export function uploadForm(path, form, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open('POST', path);
    xhr.setRequestHeader('X-CSRF-Token', csrfToken);
    xhr.responseType = 'json';
    xhr.upload.addEventListener('progress', (event) => { if (event.lengthComputable) onProgress(event.loaded / event.total); });
    xhr.addEventListener('load', () => {
      if (xhr.status >= 200 && xhr.status < 300) resolve(xhr.response);
      else {
        const error = new Error(xhr.response?.error?.message || 'Không thể tải ảnh lên.');
        error.status = xhr.status;
        error.fileErrors = xhr.response?.error?.errors || [];
        reject(error);
      }
    });
    xhr.addEventListener('error', () => reject(new Error('Mất kết nối khi tải ảnh lên. Kiểm tra danh sách trước khi thử lại.')));
    xhr.addEventListener('abort', () => reject(new Error('Đã dừng tải ảnh.')));
    xhr.send(form);
  });
}
export async function session() {
  const data = await api('/api/auth/me');
  csrfToken = data.csrf_token;
  return data.user;
}
export function run(fn) {
  return Promise.resolve().then(fn).catch((error) => tell(error.message || 'Có lỗi xảy ra.', true));
}
export function bind(id, fn, event = 'click') {
  $(id)?.addEventListener(event, (e) => run(() => fn(e)));
}
export async function busy(button, fn) {
  if (button.disabled) return;
  button.disabled = true;
  try { return await fn(); } finally { button.disabled = false; }
}
export function confirmAction(title, message, label = 'Xác nhận') {
  const dialog = $('confirm-dialog');
  $('confirm-title').textContent = title;
  $('confirm-message').textContent = message;
  $('confirm-accept').textContent = label;
  dialog.returnValue = 'cancel';
  dialog.showModal();
  return new Promise((resolve) => dialog.addEventListener('close', () => resolve(dialog.returnValue === 'accept'), { once: true }));
}
export function localDate(value, pacific = false) {
  if (!value) return '—';
  return new Intl.DateTimeFormat('vi-VN', {
    dateStyle: 'short', timeStyle: 'medium', ...(pacific ? { timeZone: 'America/Los_Angeles' } : {}),
  }).format(new Date(value));
}
export function renderKeyBadge(keys) {
  const badge = $('key-badge');
  if (!badge) return;
  const active = keys.filter((key) => key.state === 'ready').length;
  badge.textContent = `${active} key hoạt động`;
  badge.classList.toggle('empty', active === 0);
  if ($('key-hint')) $('key-hint').hidden = active > 0;
  badge.title = active === 0 ? 'Kéo thả file .txt chứa API key vào đây' : 'Kéo thả file .txt để thêm API key';
}
export async function refreshKeys() {
  const result = await api('/api/admin/apikey');
  renderKeyBadge(result.keys);
}
export function renderQuota(quota) {
  renderKeyBadge(quota.keys || []);
  $('header-rpm').textContent = quota.app_rpm;
  $('header-usage').textContent = `${quota.used_today + quota.external_used_adjustment}/${quota.app_rpd}`;
  $('header-queue').textContent = quota.queue_size;
  $('reset-local').textContent = localDate(quota.next_reset_at);
  $('reset-pacific').textContent = localDate(quota.next_reset_at, true);
  $('mock-badge').hidden = !quota.mock;
  $('queue-notice').textContent = quota.circuit_open ? 'Circuit breaker đang mở' : quota.queue_paused ? 'Hàng đợi đang tạm dừng' : !quota.worker_running ? 'Worker chưa chạy' : '';
}
export function pollVisible(callback, immediate = true) {
  let timer;
  let active = false;
  let stopped = false;
  async function tick() {
    clearTimeout(timer);
    if (stopped || document.hidden || active) return;
    active = true;
    try { await callback(); } catch (error) { tell(error.message, true); }
    finally {
      active = false;
      if (!stopped && !document.hidden) timer = setTimeout(tick, 2500);
    }
  }
  document.addEventListener('visibilitychange', () => {
    clearTimeout(timer);
    if (!document.hidden) tick();
  });
  window.addEventListener('pagehide', () => { stopped = true; clearTimeout(timer); }, { once: true });
  if (immediate) tick();
  else if (!document.hidden) timer = setTimeout(tick, 2500);
}
export async function copy(text) {
  try { await navigator.clipboard.writeText(text); tell('Đã sao chép văn bản.'); }
  catch { tell('Trình duyệt chưa cho phép clipboard. Chọn nội dung và dùng Ctrl+C.', true); }
}
export function fillSelect(element, items, value, label) {
  element.replaceChildren(...items.map((item) => {
    const option = node('option', label(item));
    option.value = value(item);
    return option;
  }));
}
export function safeImage(url) {
  return typeof url === 'string' && /^\/api\/products\/[^/]+\/images\/[^/]+\/(thumb|full)$/.test(url) ? url : '';
}
export function renderTable(element, columns, rows) {
  const head = node('thead');
  const tr = node('tr');
  columns.forEach((column) => tr.append(node('th', column.label || column)));
  head.append(tr);
  const body = node('tbody');
  rows.forEach((row) => {
    const line = node('tr');
    columns.forEach((column) => {
      const key = column.key || column;
      const value = row[key];
      line.append(node('td', Array.isArray(value) ? value.join(', ') : typeof value === 'object' && value ? JSON.stringify(value) : value ?? '—'));
    });
    body.append(line);
  });
  element.replaceChildren(head, body);
}
