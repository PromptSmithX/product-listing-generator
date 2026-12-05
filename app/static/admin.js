import { $, api, bind, busy, confirmAction, fillSelect, localDate, node, pollVisible, renderQuota, renderTable, run, session, tell } from './common.js';

const state = { tab: 'overview', usersPage: 1, exportsPage: 1, auditPage: 1, profiles: [], prompts: [], profile: null, passwordUser: null, testJob: null, imageJob: null };
const endpoint = (path) => `/api/admin/${path}`;
const adminApi = (path, options) => api(endpoint(path), options);
function mutation(path, body = {}, method = 'POST') { return adminApi(path, { method, body }); }
function paginate(kind, data) {
  const page = state[`${kind}Page`];
  $(`${kind}-page`).textContent = `Trang ${page} · ${data.total} mục`;
  $(`${kind}-prev`).disabled = page <= 1;
  $(`${kind}-next`).disabled = page * data.page_size >= data.total;
}
async function overview() {
  const data = await adminApi('overview');
  const q = data.quota;
  renderQuota(q);
  $('admin-used').textContent = `${q.used_today} / ${q.app_rpd}`;
  $('admin-usage-note').textContent = `Ngoài tool: ${q.external_used_adjustment} · ${q.rpm_used}/${q.app_rpm} RPM`;
  $('admin-remaining').textContent = q.remaining_today;
  $('admin-queued').textContent = `${q.queue_size} / ${q.running}`;
  $('admin-queue-state').textContent = q.circuit_open ? 'Circuit breaker đang mở' : q.queue_paused ? 'Queue tạm dừng' : 'Queue sẵn sàng';
  $('admin-reset').textContent = localDate(q.next_reset_at);
  $('admin-reset-pacific').textContent = `${localDate(q.next_reset_at, true)} Pacific`;
  $('queue-counts').replaceChildren(...Object.entries(data.queue_counts).map(([key, count]) => node('span', `${key}: ${count}`, 'chip')));
  renderTable($('jobs-by-user'), [{ key: 'username', label: 'Tài khoản' }, { key: 'state', label: 'Trạng thái' }, { key: 'count', label: 'Số tác vụ' }], data.jobs_by_user);
  renderTable($('recent-errors'), [{ key: 'id', label: 'Tác vụ' }, { key: 'error_code', label: 'Mã lỗi' }, { key: 'error_message', label: 'Thông báo lỗi' }, { key: 'updated_at', label: 'Thời gian UTC' }], data.recent_errors);
}
async function users() {
  const data = await adminApi(`users?page=${state.usersPage}`);
  $('user-rows').replaceChildren(...data.items.map((user) => {
    const row = node('tr');
    const roleCell = node('td'); const role = node('select');
    fillSelect(role, [{ value: 'staff', label: 'Nhân viên' }, { value: 'admin', label: 'Quản trị viên' }], (r) => r.value, (r) => r.label); role.value = user.role; role.setAttribute('aria-label', `Vai trò ${user.username}`);
    role.addEventListener('change', () => run(async () => {
      try { await mutation(`users/${encodeURIComponent(user.id)}`, { role: role.value }, 'PATCH'); await users(); }
      catch (error) { role.value = user.role; throw error; }
    })); roleCell.append(role);
    const actions = node('td'); const lock = node('button', user.active ? 'Khóa' : 'Mở khóa');
    lock.addEventListener('click', () => run(async () => { if (await confirmAction(user.active ? 'Khóa tài khoản?' : 'Mở khóa tài khoản?', user.username)) { await mutation(`users/${encodeURIComponent(user.id)}`, { active: !user.active }, 'PATCH'); await users(); } }));
    const reset = node('button', 'Đổi mật khẩu', 'quiet'); reset.addEventListener('click', () => { state.passwordUser = user; $('password-user').textContent = user.username; $('password-form').reset(); $('password-dialog').showModal(); });
    actions.append(lock, reset); row.append(node('td', user.username), roleCell, node('td', user.active ? 'Hoạt động' : 'Đã khóa'), actions); return row;
  }));
  paginate('users', data);
}
async function presets() {
  const [profiles, prompts] = await Promise.all([adminApi('presets'), adminApi('prompts')]);
  const selectedProfile = $('admin-profile').value;
  state.profiles = profiles.items; state.prompts = prompts.items;
  fillSelect($('admin-profile'), state.profiles, (p) => `${p.id}@${p.version}`, (p) => `${p.name} · v${p.version}${p.active ? ' · đang dùng' : ''}`);
  if (state.profiles.some((p) => `${p.id}@${p.version}` === selectedProfile)) $('admin-profile').value = selectedProfile;
  selectProfile();
}
function selectProfile() {
  state.profile = state.profiles.find((p) => `${p.id}@${p.version}` === $('admin-profile').value);
  if (!state.profile) return;
  const profile = state.profile;
  $('profile-id').value = profile.id; $('profile-name').value = profile.name; $('profile-language').value = profile.language;
  $('profile-constraints').value = JSON.stringify(profile.constraints, null, 2);
  const prompts = state.prompts.filter((p) => p.preset_id === profile.id);
  for (const id of ['prompt-version', 'profile-prompt']) fillSelect($(id), prompts, (p) => p.id, (p) => `v${p.version} · ${localDate(p.created_at)}`);
  $('prompt-version').value = profile.prompt_version_id; $('profile-prompt').value = profile.prompt_version_id;
  selectPrompt();
}
function selectPrompt() {
  const prompt = state.prompts.find((p) => p.id === $('prompt-version').value);
  $('original-prompt').textContent = prompt?.text || '';
  $('prompt-text').value = prompt?.text || '';
  $('prompt-errors').replaceChildren(); $('composed-prompt').textContent = 'Chọn “Xem prompt đã compose” để kiểm tra.';
}
async function previewPrompt() {
  if (!state.profile) throw new Error('Chọn profile để xem trước.');
  const result = await mutation('prompts/preview', { text: $('prompt-text').value, profile_id: state.profile.id, profile_version: state.profile.version });
  $('composed-prompt').textContent = result.composed_prompt;
  $('prompt-errors').replaceChildren(...result.errors.map((message) => node('p', message, 'error')));
  if (!result.errors.length) $('prompt-errors').append(node('p', 'Không phát hiện xung đột theo kiểm tra hiện tại.', 'success'));
  return result;
}
async function settings() {
  const data = await adminApi('settings');
  $('provider-limits').textContent = `Provider: ${data.provider_rpm} RPM / ${data.provider_rpd} RPD · ${data.model} · TPM: ${data.gemini_tpm_limit ?? 'chưa cấu hình'}`;
  $('setting-rpm').value = data.app_rpm; $('setting-rpm').max = data.provider_rpm;
  $('setting-rpd').value = data.app_rpd; $('setting-rpd').max = data.provider_rpd;
  $('setting-user-cap').value = data.per_user_daily_cap ?? ''; $('setting-tpm').value = data.gemini_tpm_limit ?? ''; $('setting-retention').value = data.retention_days ?? '';
  $('setting-auto-resume').checked = data.auto_resume_after_reset;
  $('adjustment-history').textContent = JSON.stringify(data.external_used_adjustment, null, 2);
  const quota = await api('/api/quota'); $('adjustment-date').value = quota.quota_date;
  $('adjustment-value').value = data.external_used_adjustment[quota.quota_date] || 0;
}
async function apikey() {
  const result = await adminApi('apikey');
  $('apikey-status').textContent = `Đã cấu hình ${result.count} key · quota áp dụng riêng cho từng key`;
  const labels = { ready: 'Sẵn sàng', blocked: 'Đang chờ', disabled: 'Đã vô hiệu hóa' };
  const list = $('apikey-list'); list.replaceChildren();
  result.keys.forEach(key => {
    const row = node('div');
    row.append(node('p', `••••${key.last4 || 'MOCK'} · ${labels[key.state] || key.state} · hôm nay: ${key.used_today}${key.blocked_until ? ` · chờ đến ${new Date(key.blocked_until).toLocaleString('vi-VN')}` : ''}`));
    const reset = node('button', 'Đặt lại trạng thái'); reset.type = 'button';
    reset.addEventListener('click', () => run(async () => { await mutation(`apikeys/${encodeURIComponent(key.id)}/reset`, {}); await apikey(); }));
    const remove = node('button', 'Xóa key'); remove.type = 'button';
    remove.addEventListener('click', () => run(async () => {
      if (!(await confirmAction('Xóa key?', `Xóa key kết thúc bằng ${key.last4 || 'MOCK'} khỏi máy chủ?`))) return;
      await mutation(`apikeys/${encodeURIComponent(key.id)}`, undefined, 'DELETE'); await apikey();
    }));
    row.append(reset, remove); list.append(row);
  });
}
async function exportsHistory() {
  const data = await adminApi(`exports?page=${state.exportsPage}`);
  renderTable($('admin-export-table'), [{ key: 'created_at', label: 'Thời gian UTC' }, { key: 'user_id', label: 'Tài khoản' }, { key: 'format', label: 'Định dạng' }, { key: 'row_count', label: 'Sản phẩm' }], data.items);
  const head = $('admin-export-table').querySelector('thead tr'); head.append(node('th', 'Tải file'));
  $('admin-export-table').querySelectorAll('tbody tr').forEach((row, index) => { const cell = node('td'); const link = node('a', 'Tải xuống'); link.href = `/api/exports/${encodeURIComponent(data.items[index].id)}/download`; cell.append(link); row.append(cell); });
  paginate('exports', data);
}
async function audit() {
  const query = new URLSearchParams({ page: state.auditPage });
  if ($('audit-action').value.trim()) query.set('action', $('audit-action').value.trim());
  const data = await adminApi(`audit?${query}`);
  renderTable($('audit-table'), [{ key: 'created_at', label: 'Thời gian UTC' }, { key: 'actor_id', label: 'Người thực hiện' }, { key: 'action', label: 'Hành động' }, { key: 'entity_id', label: 'Đối tượng' }, { key: 'details', label: 'Chi tiết' }], data.items);
  paginate('audit', data);
}
const loaders = { overview, users, presets, settings, apikey, exports: exportsHistory, audit };
async function switchTab(tab) {
  state.tab = tab;
  document.querySelectorAll('[data-tab]').forEach((button) => { const active = button.dataset.tab === tab; button.setAttribute('aria-selected', String(active)); button.tabIndex = active ? 0 : -1; });
  document.querySelectorAll('.admin-panel').forEach((panel) => { panel.hidden = panel.id !== `panel-${tab}`; });
  await loaders[tab]();
}
function form(id, handler) {
  $(id).addEventListener('submit', (event) => { event.preventDefault(); run(() => busy(event.target.querySelector('button[type="submit"]'), () => handler(event))); });
}
async function poll() {
  if (state.tab === 'overview') await overview();
  else renderQuota(await api('/api/quota'));
  // Fetch jobs locally only; a test is enqueued solely by the explicit buttons.
  await api('/api/jobs?page_size=25');
  for (const [key, label] of [['testJob', 'test-api-result'], ['imageJob', 'image-test-result']]) {
    if (!state[key]) continue;
    const job = await api(`/api/jobs/${encodeURIComponent(state[key])}`);
    $(label).textContent = `Tác vụ ${job.state}${job.error_code ? ` · ${job.error_code}` : ''}`;
    if (!['queued', 'running', 'retry_wait', 'waiting_quota'].includes(job.state)) state[key] = null;
  }
}
async function initialize() {
  await session();
  const tabs = Array.from(document.querySelectorAll('[data-tab]'));
  tabs.forEach((button, index) => {
    button.addEventListener('click', () => run(() => switchTab(button.dataset.tab)));
    button.addEventListener('keydown', (event) => { if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return; event.preventDefault(); const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (index + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length; tabs[next].focus(); run(() => switchTab(tabs[next].dataset.tab)); });
  });
  bind('pause-queue', async () => { await mutation('queue/pause'); await overview(); });
  bind('resume-queue', async () => { await mutation('queue/resume', { reset_circuit: false }); await overview(); });
  bind('reset-circuit', async () => { if (await confirmAction('Reset circuit breaker?', 'Chỉ reset bộ ngắt lỗi. Quota, backoff và trạng thái tạm dừng vẫn áp dụng.')) { await mutation('queue/reset-circuit'); await overview(); } });
  form('create-user-form', async (event) => {
    const data = new FormData(event.target);
    try { await mutation('users', Object.fromEntries(data)); event.target.reset(); await users(); tell('Đã tạo tài khoản.'); }
    finally { event.target.elements.password.value = ''; }
  });
  bind('close-password', () => { $('password-form').reset(); $('password-dialog').close(); });
  $('password-dialog').addEventListener('close', () => $('password-form').reset());
  form('password-form', async () => {
    try { await mutation(`users/${encodeURIComponent(state.passwordUser.id)}/reset-password`, { password: $('reset-password').value }); $('password-dialog').close(); tell('Đã đặt lại mật khẩu và thu hồi phiên đăng nhập.'); }
    finally { $('password-form').reset(); }
  });
  for (const kind of ['users', 'exports', 'audit']) for (const direction of ['prev', 'next']) bind(`${kind}-${direction}`, async () => { state[`${kind}Page`] += direction === 'prev' ? -1 : 1; await loaders[kind](); });
  bind('audit-refresh', async () => { state.auditPage = 1; await audit(); });
  bind('admin-profile', selectProfile, 'change'); bind('prompt-version', selectPrompt, 'change');
  bind('preview-prompt', previewPrompt);
  bind('save-prompt', async () => busy($('save-prompt'), async () => {
    const creatingProfile = $('profile-id').value !== state.profile?.id;
    if (!creatingProfile) { const preview = await previewPrompt(); if (preview.errors.length) throw new Error('Sửa xung đột trước khi lưu.'); }
    const saved = await mutation('prompts', { preset_id: $('profile-id').value, text: $('prompt-text').value });
    if (creatingProfile) {
      state.prompts.unshift(saved);
      const matching = state.prompts.filter((p) => p.preset_id === saved.preset_id);
      for (const id of ['prompt-version', 'profile-prompt']) fillSelect($(id), matching, (p) => p.id, (p) => `v${p.version} · ${localDate(p.created_at)}`);
    } else await presets();
    $('prompt-version').value = saved.id; $('profile-prompt').value = saved.id; selectPrompt(); tell('Đã lưu prompt. Lưu profile mới để kích hoạt phiên bản này.');
  }));
  bind('rollback-prompt', async () => {
    if (!$('prompt-version').value || !(await confirmAction('Rollback prompt?', 'Tạo phiên bản mới sao chép nội dung cũ. Profile hiện tại không đổi.'))) return;
    const saved = await mutation(`prompts/${encodeURIComponent($('prompt-version').value)}/rollback`);
    await presets(); $('prompt-version').value = saved.id; $('profile-prompt').value = saved.id; selectPrompt(); tell('Đã tạo phiên bản rollback. Lưu profile mới để kích hoạt.');
  });
  bind('prompt-file', async (event) => {
    const file = event.target.files[0];
    try { if (!file) return; if (!/\.(txt|md)$/i.test(file.name) || file.size > 400000) throw new Error('Chỉ nhận file .txt/.md tối đa 400 KB.'); $('prompt-text').value = new TextDecoder('utf-8', { fatal: true }).decode(await file.arrayBuffer()).replace(/^\uFEFF/, ''); await previewPrompt(); tell('Đã nhập nội dung để xem trước; chưa lưu phiên bản.'); }
    finally { event.target.value = ''; }
  }, 'change');
  bind('new-profile', () => {
    $('profile-id').value = ''; $('profile-name').value = ''; $('profile-language').value = 'en-US'; $('profile-id').focus();
    $('prompt-text').value = ''; $('original-prompt').textContent = 'Tạo prompt mới trước, sau đó lưu profile tương ứng.';
  });
  form('profile-form', async () => {
    const constraints = JSON.parse($('profile-constraints').value);
    const selectedPrompt = state.prompts.find((p) => p.id === $('profile-prompt').value);
    if (!selectedPrompt) throw new Error('Cần lưu và chọn prompt cho profile.');
    Object.assign(constraints, { id: $('profile-id').value, name: $('profile-name').value, language: $('profile-language').value, system_prompt_version: selectedPrompt.version });
    const saved = await mutation('presets', { id: constraints.id, name: constraints.name, language: constraints.language, constraints, prompt_version_id: selectedPrompt.id });
    await presets(); $('admin-profile').value = `${saved.id}@${saved.version}`; selectProfile(); tell('Đã kích hoạt phiên bản profile mới.');
  });
  bind('test-one-image', async () => busy($('test-one-image'), async () => {
    const file = $('test-image').files[0]; if (!file || !state.profile) throw new Error('Chọn profile và một ảnh để kiểm thử.');
    if (!(await confirmAction('Test bằng một ảnh?', 'Dùng preset đang hoạt động, tạo 1 sản phẩm nháp và tối đa 1 request lần đầu. Retry có thể dùng thêm quota.', 'Test · 1 request'))) return;
    const data = new FormData(); data.append('files', file, file.name); data.set('profile_id', state.profile.id); data.set('language', state.profile.language);
    const product = (await api('/api/products', { method: 'POST', body: data })).items[0];
    const jobs = await api('/api/jobs', { method: 'POST', body: { product_ids: [product.id], mode: 'generate_all', idempotency_key: crypto.randomUUID(), confirm_quota: true } });
    state.imageJob = jobs.items[0].id; $('image-test-result').textContent = 'Đã đưa vào queue. Xem sản phẩm nháp trong workspace.';
  }));
  form('settings-form', async () => {
    const nullableNumber = (id) => $(id).value === '' ? null : Number($(id).value);
    await mutation('settings', { app_rpm: Number($('setting-rpm').value), app_rpd: Number($('setting-rpd').value), gemini_tpm_limit: nullableNumber('setting-tpm'), per_user_daily_cap: nullableNumber('setting-user-cap'), retention_days: nullableNumber('setting-retention'), auto_resume_after_reset: $('setting-auto-resume').checked }, 'PATCH');
    await settings(); tell('Đã lưu cài đặt.');
  });
  form('adjustment-form', async () => {
    await mutation('settings', { external_used_adjustment: { [$('adjustment-date').value]: Number($('adjustment-value').value) }, adjustment_reason: $('adjustment-reason').value }, 'PATCH');
    await settings(); tell('Đã ghi nhận điều chỉnh quota.');
  });
  form('apikey-form', async () => {
    try {
      const result = await mutation('apikeys/ingest', { text: $('new-apikey').value });
      await apikey(); tell(`Đã thêm ${result.added} key · trùng: ${result.duplicates} · không hợp lệ: ${result.invalid} · tổng: ${result.total}`);
    } finally { $('new-apikey').value = ''; }
  });
  bind('test-api', async () => busy($('test-api'), async () => {
    if (!(await confirmAction('Test API?', 'Kiểm thử qua limiter; key lỗi có thể được thay bằng key khác. Mỗi lượt gọi đều tính quota.', 'Test API'))) return;
    const result = await mutation('test-api', { idempotency_key: crypto.randomUUID(), confirm_quota: true });
    state.testJob = result.job.id; $('test-api-result').textContent = `Đã xếp hàng · ${result.job.state}`;
  }));
  await overview();
  pollVisible(poll, false);
}
run(initialize);
