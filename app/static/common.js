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
  let response;
  try {
    response = await fetch(path, { ...options, method, body, headers, credentials: 'same-origin', cache: 'no-store' });
  } catch {
    throw new Error('Mất kết nối với ứng dụng. Hãy mở lại cửa sổ rồi thử lại.');
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const messages = {
      empty_export: 'Chưa có nội dung để xuất. Hãy bấm Tạo nội dung trước.',
      export_save_failed: 'Không lưu được file Excel. Kiểm tra quyền ghi thư mục ứng dụng rồi thử lại.',
      export_folder_failed: 'Không mở được thư mục. Hãy mở thư mục exports cạnh ứng dụng.',
      key_write_failed: 'Không lưu được API key. Kiểm tra quyền ghi thư mục ứng dụng.',
      version_conflict: 'Sản phẩm vừa thay đổi. Hãy thử lại.',
      images_required: 'Ảnh sản phẩm không còn trong ứng dụng. Hãy tải ảnh lên lại.',
      csrf_failed: 'Phiên làm việc đã thay đổi. Hãy mở lại ứng dụng.',
    };
    const error = new Error(messages[data.error?.code] || 'Không thể hoàn tất thao tác. Hãy thử lại.');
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
        const error = new Error('Không thể tải ảnh lên. Hãy kiểm tra ảnh rồi thử lại.');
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
export function renderKeyBadge(keys) {
  const badge = $('key-badge');
  if (!badge) return;
  badge.textContent = `Đang có ${keys.length} key`;
  badge.classList.toggle('empty', keys.length === 0);
  if ($('key-hint')) $('key-hint').hidden = keys.length > 0;
}
export async function refreshKeys() {
  const result = await api('/api/keys');
  renderKeyBadge(result.keys);
  return result;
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
export function safeImage(url) {
  return typeof url === 'string' && /^\/api\/products\/[^/]+\/images\/[^/]+\/(thumb|full)$/.test(url) ? url : '';
}
