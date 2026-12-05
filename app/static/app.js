import { $, api, bind, busy, confirmAction, copy, fillSelect, node, pollVisible, renderQuota, renderTable, run, safeImage, session, tell, uploadForm } from './common.js';
import { isAutoProductType, normalizeProductType, planGenerateOverrides } from './overrides.js';

const statusNames = { queued: 'Đang chờ', running: 'Đang tạo', retry_wait: 'Chờ thử lại', waiting_quota: 'Chờ quota', succeeded: 'Đã tạo', failed: 'Lỗi', needs_review: 'Cần kiểm tra', interrupted: 'Gián đoạn', canceled: 'Đã hủy', draft: 'Bản nháp', approved: 'Đã duyệt', rejected: 'Đã từ chối', stale: 'Cần cập nhật' };
const activeStates = ['queued', 'running', 'retry_wait', 'waiting_quota'];
const state = { products: [], profiles: [], selected: new Set(), page: 1, pageSize: 25, total: 0, review: null, editing: false, tags: [], lastIndex: null, quota: null, jobs: [], batch: new Set(), requestSerial: 0 };
const productUrl = (id) => `/api/products/${encodeURIComponent(id)}`;
const jobUrl = (id) => `/api/jobs/${encodeURIComponent(id)}`;
const isActive = (job) => activeStates.includes(job?.state);

function profileFor(product) {
  return product?.current_revision?.profile_snapshot?.constraints || product?.current_revision?.profile_snapshot || state.profiles.find((p) => p.id === product?.profile_id)?.constraints || {};
}
function metadata() {
  const profile = profileFor(state.review);
  return { title: $('review-title').value, description: $('review-description').value, tags: state.tags.join(profile.tag_delimiter || ', ') };
}
function copyAll() {
  const data = metadata();
  return copy(`${data.title}\n\n${data.description}\n\n${data.tags}`);
}
function selectionLabel() {
  $('selection-count').textContent = state.selected.size ? `${state.selected.size} sản phẩm đã chọn` : 'Chưa chọn sản phẩm';
  $('select-all').checked = state.products.length > 0 && state.products.every((p) => state.selected.has(p.id));
  $('select-all').indeterminate = state.products.some((p) => state.selected.has(p.id)) && !$('select-all').checked;
}
function chip(value) { return node('span', statusNames[value] || value, `chip status-${value}`); }
function jobError(job) { return [job?.error_code, job?.error_message].filter(Boolean).join(' · '); }
async function patchProduct(product, changes) {
  return api(productUrl(product.id), { method: 'PATCH', body: { expected_updated_at: product.updated_at, ...changes } });
}
function inlineField(product, field, placeholder) {
  const input = node('input');
  input.className = `inline-input ${field === 'display_name' ? 'filename' : ''}`;
  input.value = product[field];
  input.placeholder = placeholder;
  input.maxLength = field === 'sku' ? 256 : 512;
  if (field === 'product_type') input.setAttribute('list', 'product-type-options');
  input.setAttribute('aria-label', `${placeholder}: ${product.display_name}`);
  input.addEventListener('change', () => run(async () => {
    const value = field === 'product_type' ? normalizeProductType(input.value) : input.value;
    input.value = value;
    if (value === product[field]) return;
    input.disabled = true;
    try {
      const updated = await patchProduct(product, { [field]: value });
      Object.assign(product, updated);
      if (state.review?.id === product.id && !state.editing && !reviewHasFocus()) {
        state.review = product;
        renderReview();
      }
      if (!document.activeElement?.classList.contains('inline-input')) renderProducts();
      tell('Đã lưu thay đổi.');
    } catch (error) { input.value = product[field]; throw error; }
    finally { input.disabled = false; }
  }));
  return input;
}
function renderProducts() {
  const sorted = [...state.products];
  if ($('sort-select').value === 'sku') sorted.sort((a, b) => a.sku.localeCompare(b.sku, 'vi', { numeric: true }));
  if ($('sort-select').value === 'name') sorted.sort((a, b) => a.display_name.localeCompare(b.display_name, 'vi'));
  state.visibleProducts = sorted;
  const rows = sorted.map((product, index) => {
    const row = node('tr');
    row.classList.toggle('selected', state.selected.has(product.id));
    row.classList.toggle('reviewing', state.review?.id === product.id);
    const checkCell = node('td');
    const checkbox = node('input'); checkbox.type = 'checkbox'; checkbox.checked = state.selected.has(product.id); checkbox.setAttribute('aria-label', `Chọn ${product.display_name}`);
    checkbox.addEventListener('click', (event) => {
      const range = event.shiftKey && state.lastIndex !== null ? sorted.slice(Math.min(state.lastIndex, index), Math.max(state.lastIndex, index) + 1) : [product];
      range.forEach((p) => checkbox.checked ? state.selected.add(p.id) : state.selected.delete(p.id));
      state.lastIndex = index;
      renderProducts();
    });
    checkCell.append(checkbox);
    const imageCell = node('td');
    if (product.images[0]) {
      const img = node('img'); img.src = safeImage(product.images[0].thumb_url); img.alt = product.display_name; img.loading = 'lazy'; img.className = 'thumbnail'; imageCell.append(img);
    }
    const nameCell = node('td'); nameCell.append(inlineField(product, 'sku', 'SKU'), inlineField(product, 'display_name', 'Tên file'));
    const typeCell = node('td'); typeCell.append(inlineField(product, 'product_type', 'Loại sản phẩm'));
    const titleCell = node('td'); titleCell.append(node('p', product.current_revision?.title || 'Chưa tạo nội dung', 'table-title'));
    const chips = node('div', null, 'status-chips');
    if (product.latest_job) {
      const jobChip = chip(product.latest_job.state);
      if (jobError(product.latest_job)) jobChip.title = jobError(product.latest_job);
      chips.append(jobChip);
    }
    if (product.current_revision) chips.append(chip(product.current_revision.approval_state));
    if (product.current_revision?.stale) chips.append(chip('stale'));
    titleCell.append(chips);
    const actionCell = node('td');
    const review = node('button', 'Kiểm tra', 'quiet'); review.addEventListener('click', () => run(() => openReview(product.id))); actionCell.append(review);
    if (isActive(product.latest_job)) {
      const cancel = node('button', 'Hủy', 'quiet danger'); cancel.addEventListener('click', () => run(async () => { await api(`${jobUrl(product.latest_job.id)}/cancel`, { method: 'POST', body: {} }); await loadProducts(); })); actionCell.append(cancel);
    } else if (product.current_revision) {
      const copyButton = node('button', 'Copy', 'quiet'); copyButton.addEventListener('click', () => {
        const revision = product.current_revision;
        run(() => copy(`${revision.title}\n\n${revision.description}\n\n${revision.tags.join(profileFor(product).tag_delimiter || ', ')}`));
      }); actionCell.append(copyButton);
    }
    row.append(checkCell, imageCell, nameCell, typeCell, titleCell, actionCell);
    return row;
  });
  $('products-body').replaceChildren(...rows);
  $('empty-products').hidden = rows.length > 0;
  $('product-total').textContent = state.total;
  $('page-label').textContent = `Trang ${state.page} / ${Math.max(1, Math.ceil(state.total / state.pageSize))}`;
  $('previous-page').disabled = state.page <= 1;
  $('next-page').disabled = state.page * state.pageSize >= state.total;
  selectionLabel();
}
function productQuery(page = state.page, pageSize = state.pageSize, filtered = true) {
  const query = new URLSearchParams({ page, page_size: pageSize });
  if (filtered) {
    if ($('search').value.trim()) query.set('q', $('search').value.trim());
    const status = $('status-filter').value;
    if (['approved', 'draft', 'rejected'].includes(status)) query.set('approval_state', status);
    else if (status && status !== 'stale') query.set('job_state', status);
  }
  return query;
}
async function allProducts(filtered = false) {
  const result = [];
  for (let page = 1; ; page += 1) {
    const data = await api(`/api/products?${productQuery(page, 100, filtered)}`);
    result.push(...data.items);
    if (result.length >= data.total || !data.items.length) break;
  }
  return result;
}
async function loadProducts() {
  const serial = ++state.requestSerial;
  let data;
  if ($('sort-select').value !== 'updated' || $('status-filter').value === 'stale') {
    let products = await allProducts(true);
    if ($('status-filter').value === 'stale') products = products.filter((p) => p.current_revision?.stale);
    if ($('sort-select').value === 'sku') products.sort((a, b) => a.sku.localeCompare(b.sku, 'vi', { numeric: true }));
    if ($('sort-select').value === 'name') products.sort((a, b) => a.display_name.localeCompare(b.display_name, 'vi'));
    data = { total: products.length, items: products.slice((state.page - 1) * state.pageSize, state.page * state.pageSize) };
  } else data = await api(`/api/products?${productQuery()}`);
  if (serial !== state.requestSerial) return;
  state.products = data.items;
  state.total = data.total;
  if (!document.activeElement?.classList.contains('inline-input')) renderProducts();
  if (state.review && !state.editing && !reviewHasFocus()) {
    const latest = state.products.find((p) => p.id === state.review.id);
    if (latest) { state.review = latest; renderReview(); }
  }
}
function reviewHasFocus() { return $('review-panel').contains(document.activeElement); }
function updateCounters() {
  const profile = profileFor(state.review);
  const titleLength = Array.from($('review-title').value).length;
  const descriptionLength = Array.from($('review-description').value).length;
  $('title-count').textContent = `${titleLength} / ${profile.title_max_chars || '—'} ký tự`;
  $('title-count').classList.toggle('error', titleLength > profile.title_max_chars);
  $('description-count').textContent = `${descriptionLength} / ${profile.description_max_chars || '—'} ký tự`;
  $('description-count').classList.toggle('error', descriptionLength > profile.description_max_chars);
  $('tags-count').textContent = `${state.tags.length} / ${profile.tag_target_count || '—'} tags · tối đa ${profile.tag_max_chars || '—'} ký tự/tag`;
  $('tags-count').classList.toggle('error', state.tags.length !== profile.tag_target_count);
}
function renderTags() {
  const profile = profileFor(state.review);
  $('tag-chips').replaceChildren(...state.tags.map((tag, index) => {
    const wrapper = node('span', null, 'tag');
    wrapper.classList.toggle('invalid', Array.from(tag).length > profile.tag_max_chars);
    if (state.editing) {
      const input = node('input'); input.value = tag; input.setAttribute('aria-label', `Tag ${index + 1}`); input.addEventListener('input', () => { state.tags[index] = input.value; wrapper.classList.toggle('invalid', Array.from(input.value).length > profile.tag_max_chars); updateCounters(); });
      const remove = node('button', '×'); remove.setAttribute('aria-label', `Xóa tag ${tag}`); remove.addEventListener('click', () => { state.tags.splice(index, 1); renderTags(); }); wrapper.append(input, remove);
    } else wrapper.append(node('span', tag));
    return wrapper;
  }));
  updateCounters();
}
function updateApprove() {
  const revision = state.review?.current_revision;
  $('approve').disabled = !revision || state.editing || revision.stale || Boolean(revision.errors.length) || (revision.warnings.length > 0 && !$('acknowledge-warnings').checked) || revision.approval_state === 'approved';
}
function renderReview() {
  const product = state.review;
  if (!product) return;
  const revision = product.current_revision;
  $('review-panel').classList.add('open');
  $('review-name').textContent = product.sku || product.display_name;
  $('review-empty').hidden = true; $('review-content').hidden = false;
  $('review-product-type').value = product.product_type || 'Auto';
  $('review-images').replaceChildren(...product.images.map((image) => {
    const link = node('a'); link.href = safeImage(image.full_url); link.target = '_blank'; link.rel = 'noopener';
    const img = node('img'); img.src = safeImage(image.full_url); img.alt = image.original_name; img.loading = 'lazy'; link.append(img); return link;
  }));
  $('review-title').value = revision?.title || '';
  $('review-description').value = revision?.description || '';
  state.tags = [...(revision?.tags || [])];
  $('stale-banner').hidden = !revision?.stale;
  $('acknowledge-warnings').checked = false;
  $('acknowledgement-row').hidden = !revision?.warnings.length;
  const messages = [];
  (revision?.errors || []).forEach((message) => messages.push(node('p', message, 'error')));
  (revision?.warnings || []).forEach((message) => messages.push(node('p', message, 'warning')));
  if (jobError(product.latest_job)) messages.push(node('p', jobError(product.latest_job), 'error'));
  $('validation-messages').replaceChildren(...messages);
  const evidence = revision?.visual_evidence;
  const evidenceNodes = [];
  for (const [key, label] of [['product_type', 'Loại sản phẩm'], ['visible_text', 'Chữ nhìn thấy'], ['design_summary', 'Thiết kế']]) {
    evidenceNodes.push(node('dt', label), node('dd', evidence?.[key] || 'Chưa có bằng chứng'));
  }
  $('visual-evidence').replaceChildren(...evidenceNodes);
  $('retry-job').hidden = !['failed', 'interrupted'].includes(product.latest_job?.state);
  $('refresh-title').disabled = !revision?.title || state.editing || isActive(product.latest_job);
  $('reject').disabled = !revision || state.editing;
  setEditing(false);
}
function setEditing(enabled) {
  state.editing = enabled;
  $('review-title').readOnly = !enabled;
  $('review-description').readOnly = !enabled;
  ['save-revision', 'cancel-edit', 'tag-add-row', 'consistency-row'].forEach((id) => { $(id).hidden = !enabled; });
  $('edit-revision').hidden = enabled;
  $('confirm-consistent').checked = false;
  $('refresh-title').disabled = enabled || !state.review?.current_revision?.title || isActive(state.review?.latest_job);
  $('reject').disabled = enabled || !state.review?.current_revision;
  renderTags(); updateApprove();
}
async function openReview(id) {
  if (state.editing && !(await confirmAction('Bỏ thay đổi chưa lưu?', 'Nội dung chưa lưu sẽ bị bỏ khi chuyển sản phẩm.'))) return;
  state.review = await api(productUrl(id));
  renderReview(); renderProducts();
}
async function refreshReview() {
  state.review = await api(productUrl(state.review.id));
  renderReview(); await loadProducts();
}
async function upload(files) {
  if (state.uploading) { tell('Đang tải ảnh. Chờ lô hiện tại hoàn tất.', true); return; }
  const images = Array.from(files).filter((file) => file.type.startsWith('image/') || /\.(png|jpe?g|webp|gif|bmp|tiff?)$/i.test(file.name));
  if (!images.length) { tell('Chọn ít nhất một file ảnh.', true); return; }
  const maxFiles = Math.max(1, Number(document.body.dataset.maxFilesPerUpload) || 100);
  if (images.length > maxFiles) {
    tell(`Chọn tối đa ${maxFiles} ảnh mỗi lô. Chia lựa chọn thành các lô nhỏ hơn.`, true);
    $('image-input').value = ''; $('folder-input').value = '';
    return;
  }
  const facts = JSON.parse($('verified-facts').value);
  state.uploading = true;
  $('upload-errors').replaceChildren(); $('upload-errors').hidden = true;
  $('upload-progress').hidden = false; $('upload-progress').value = 0;
  let completed = 0; let succeeded = 0; let failed = 0;
  function showErrors(errors) {
    for (const error of errors) { $('upload-errors').append(node('p', `${error.filename}: ${error.message} (${error.code})`, 'error')); failed += 1; }
    $('upload-errors').hidden = failed === 0;
  }
  try {
    // Bounded batches use server upload limits. Uploaded products never auto-generate.
    const batchSize = Math.min(maxFiles, Math.max(1, Number(document.body.dataset.uploadRequestFiles) || 20));
    for (let start = 0; start < images.length; start += batchSize) {
      const chunk = images.slice(start, start + batchSize);
      const form = new FormData(); chunk.forEach((file) => form.append('files', file, file.name));
      form.set('profile_id', $('profile-select').value); form.set('language', $('language-select').value); form.set('product_type', normalizeProductType($('product-type').value)); form.set('verified_facts', JSON.stringify(facts));
      $('upload-label').textContent = `Đang tải ${completed + 1}–${completed + chunk.length} / ${images.length} ảnh…`;
      try {
        const result = await uploadForm('/api/products', form, (fraction) => { $('upload-progress').value = (completed + fraction * chunk.length) / images.length * 100; });
        succeeded += result.items.length; showErrors(result.errors || []);
      } catch (error) {
        if (error.status === 422 && error.fileErrors?.length) showErrors(error.fileErrors);
        else throw error;
      }
      completed += chunk.length; $('upload-progress').value = completed / images.length * 100;
    }
    tell(`Đã thêm ${succeeded} sản phẩm${failed ? ` · ${failed} file lỗi` : ''}. Chọn “Tạo” khi sẵn sàng.`, failed > 0);
  } finally {
    state.uploading = false;
    $('upload-label').textContent = `Đã xử lý ${completed} / ${images.length} ảnh · ${succeeded} thành công · ${failed} lỗi`;
    $('image-input').value = ''; $('folder-input').value = '';
    await loadProducts();
  }
}
function toolbarSettings() {
  return {
    profile_id: $('profile-select').value,
    language: $('language-select').value,
    product_type: normalizeProductType($('product-type').value),
  };
}
function confirmGenerate(candidates, quota, toolbar, plan) {
  const dialog = $('generate-dialog');
  const profileName = state.profiles.find((p) => p.id === toolbar.profile_id)?.name || toolbar.profile_id;
  $('generate-summary').textContent = `${candidates.length} sản phẩm, tối đa ${candidates.length} request lần đầu. Quota còn ${quota.remaining_today}. Cache phù hợp không tốn request; retry có thể dùng thêm quota. Phần vượt quota sẽ chờ.`;
  const applyRow = $('generate-apply-row');
  const applyCheckbox = $('generate-apply-settings');
  const fieldLabels = { profile_id: 'Profile', language: 'Ngôn ngữ', product_type: 'Loại sản phẩm' };
  const changeParts = [];
  if (plan.changedFields.includes('profile_id')) changeParts.push(`Profile → ${profileName}`);
  if (plan.changedFields.includes('language')) changeParts.push(`Ngôn ngữ → ${toolbar.language}`);
  if (plan.changedFields.includes('product_type')) changeParts.push(`Loại sản phẩm → ${toolbar.product_type}`);
  const changesText = changeParts.join(' · ');
  const savedTypes = [...new Set(candidates.map((p) => p.product_type || 'Auto'))].slice(0, 3).join(', ');
  const updateSummary = () => {
    if (!plan.items.length) {
      const typeLabel = isAutoProductType(toolbar.product_type) ? `giữ theo từng sản phẩm (${savedTypes})` : toolbar.product_type;
      $('generate-settings-summary').textContent = `Thiết lập sẽ dùng: Profile ${profileName} · Ngôn ngữ ${toolbar.language} · Loại sản phẩm: ${typeLabel}.`;
    } else if (applyCheckbox.checked) {
      $('generate-settings-summary').textContent = `Sẽ cập nhật ${plan.items.length} sản phẩm trước khi tạo: ${changesText}.`;
    } else {
      $('generate-settings-summary').textContent = `Giữ nguyên thiết lập đang lưu của từng sản phẩm (${savedTypes}). Có ${plan.items.length} sản phẩm khác toolbar (${changesText}).`;
    }
  };
  applyRow.hidden = plan.items.length === 0;
  applyCheckbox.checked = plan.defaultChecked;
  const fieldNames = plan.changedFields.map((field) => fieldLabels[field] || field).join(', ');
  $('generate-apply-label').textContent = `Áp dụng thiết lập đang chọn cho ${plan.items.length} sản phẩm trước khi tạo (${fieldNames})`;
  applyCheckbox.onchange = updateSummary;
  updateSummary();
  dialog.returnValue = 'cancel';
  dialog.showModal();
  return new Promise((resolve) => dialog.addEventListener('close', () => {
    applyCheckbox.onchange = null;
    resolve({ confirmed: dialog.returnValue === 'accept', apply: plan.items.length > 0 && applyCheckbox.checked });
  }, { once: true }));
}
async function generate(all) {
  const button = all ? $('generate-all') : $('generate-selected');
  await busy(button, async () => {
    const products = all ? await allProducts() : (await allProducts()).filter((p) => state.selected.has(p.id));
    const candidates = products.filter((p) => !isActive(p.latest_job));
    if (!candidates.length) { tell('Không có sản phẩm sẵn sàng tạo.', true); return; }
    const quota = await api('/api/quota'); state.quota = quota; renderQuota(quota);
    const toolbar = toolbarSettings();
    const plan = planGenerateOverrides(candidates, toolbar);
    const decision = await confirmGenerate(candidates, quota, toolbar, plan);
    if (!decision.confirmed) return;
    if (decision.apply) {
      for (const { product, patch } of plan.items) {
        Object.assign(product, await patchProduct(product, patch));
      }
    }
    for (let start = 0; start < candidates.length; start += 100) {
      const result = await api('/api/jobs', { method: 'POST', body: { product_ids: candidates.slice(start, start + 100).map((p) => p.id), mode: 'generate_all', idempotency_key: crypto.randomUUID(), force: false, confirm_quota: true } });
      result.items.forEach((job) => state.batch.add(job.id));
    }
    tell('Đã đưa tác vụ vào hàng đợi.'); await loadProducts();
    if (state.review && !state.editing && !reviewHasFocus()) {
      state.review = await api(productUrl(state.review.id));
      renderReview();
    }
  });
}
async function approve() {
  if ($('approve').disabled || !state.review) return;
  await busy($('approve'), async () => {
    await api(`${productUrl(state.review.id)}/approve`, { method: 'POST', body: { revision_id: state.review.current_revision.id, acknowledged: $('acknowledge-warnings').checked } });
    await refreshReview(); tell('Đã duyệt nội dung.');
  });
  updateApprove();
}
function exportFilters() { return { product_ids: state.selected.size ? [...state.selected] : null, include_drafts: $('include-drafts').checked }; }
async function previewExport() {
  const data = await api('/api/exports/preview', { method: 'POST', body: exportFilters() });
  $('export-count').textContent = `${data.row_count} sản phẩm đủ điều kiện · xem trước tối đa 5 dòng`;
  renderTable($('export-preview'), data.columns, data.rows);
}
function parseCsv(text) {
  const rows = []; let row = []; let cell = ''; let quoted = false;
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i];
    if (char === '"') { if (quoted && text[i + 1] === '"') { cell += '"'; i += 1; } else quoted = !quoted; }
    else if (char === ',' && !quoted) { row.push(cell); cell = ''; }
    else if ((char === '\n' || char === '\r') && !quoted) { if (char === '\r' && text[i + 1] === '\n') i += 1; row.push(cell); if (row.some(Boolean)) rows.push(row); row = []; cell = ''; }
    else cell += char;
  }
  if (quoted) throw new Error('CSV có dấu ngoặc kép chưa đóng.');
  row.push(cell); if (row.some(Boolean)) rows.push(row);
  return rows;
}
async function poll() {
  const [jobs, quota] = await Promise.all([allJobs(), api('/api/quota')]);
  state.jobs = jobs; state.quota = quota; renderQuota(quota);
  const batch = state.batch.size ? jobs.filter((j) => state.batch.has(j.id)) : jobs;
  const complete = batch.filter((job) => !isActive(job)).length;
  $('batch-progress').max = Math.max(batch.length, 1); $('batch-progress').value = complete;
  $('batch-label').textContent = batch.length ? `${complete}/${batch.length} hoàn tất · ${quota.running} đang tạo` : 'Chưa có tác vụ';
  await loadProducts();
}
async function allJobs() {
  const items = [];
  for (let page = 1; ; page += 1) {
    const data = await api(`/api/jobs?page=${page}&page_size=100`);
    items.push(...data.items);
    if (items.length >= data.total || !data.items.length) return items;
  }
}

async function initialize() {
  await session();
  state.profiles = (await api('/api/profiles')).items;
  fillSelect($('profile-select'), state.profiles, (p) => p.id, (p) => `${p.name} · v${p.version}`);
  bind('profile-select', () => {
    const language = state.profiles.find((p) => p.id === $('profile-select').value)?.language;
    if (language && !Array.from($('language-select').options).some((o) => o.value === language)) { const option = node('option', language); option.value = language; $('language-select').append(option); }
    if (language) $('language-select').value = language;
  }, 'change');
  for (const id of ['image-input', 'folder-input']) bind(id, (event) => upload(event.target.files), 'change');
  bind('drop-zone', () => $('image-input').click());
  bind('drop-zone', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); $('image-input').click(); } }, 'keydown');
  for (const type of ['dragover', 'dragleave', 'drop']) $('drop-zone').addEventListener(type, (e) => { e.preventDefault(); $('drop-zone').classList.toggle('dragging', type === 'dragover'); if (type === 'drop') run(() => upload([...e.dataTransfer.files].filter((file) => !/\.txt$/i.test(file.name)))); });
  bind('generate-selected', () => generate(false)); bind('generate-all', () => generate(true));
  bind('merge-products', async () => {
    if (state.selected.size < 2) { tell('Chọn ít nhất 2 sản phẩm để gộp.', true); return; }
    const products = (await allProducts()).filter((p) => state.selected.has(p.id));
    if (!(await confirmAction('Gộp ảnh cùng sản phẩm?', `${products.length} sản phẩm sẽ được gộp; giữ sản phẩm đầu tiên.`))) return;
    const result = await api('/api/products/merge', { method: 'POST', body: { product_ids: products.map((p) => p.id), expected_updated_at: Object.fromEntries(products.map((p) => [p.id, p.updated_at])) } });
    state.selected.clear(); state.selected.add(result.id); await loadProducts(); await openReview(result.id);
  });
  bind('apply-settings', async () => busy($('apply-settings'), async () => {
    if (!state.selected.size) { tell('Chọn sản phẩm cần cập nhật.', true); return; }
    const facts = JSON.parse($('verified-facts').value);
    const toolbar = toolbarSettings();
    const products = (await allProducts()).filter((p) => state.selected.has(p.id));
    for (const product of products) await patchProduct(product, { ...toolbar, verified_facts: facts });
    await loadProducts(); if (state.review) await refreshReview(); tell('Đã cập nhật thiết lập cho mục đã chọn.');
  }));
  bind('review-product-type', async () => {
    if (!state.review) return;
    const input = $('review-product-type');
    const value = normalizeProductType(input.value);
    input.value = value;
    if (value === state.review.product_type) return;
    input.disabled = true;
    try {
      const updated = await patchProduct(state.review, { product_type: value });
      state.review = updated;
      const row = state.products.find((p) => p.id === updated.id);
      if (row) Object.assign(row, updated);
      renderReview(); renderProducts(); tell('Đã lưu loại sản phẩm.');
    } catch (error) { input.value = state.review.product_type || 'Auto'; throw error; }
    finally { input.disabled = false; }
  }, 'change');
  bind('cancel-pending', async () => {
    if (!(await confirmAction('Hủy tác vụ đang chờ?', state.selected.size ? 'Hủy tác vụ chưa chạy của các sản phẩm đã chọn.' : 'Hủy tất cả tác vụ chưa chạy của bạn.'))) return;
    const products = await allProducts();
    const jobs = products.filter((p) => !state.selected.size || state.selected.has(p.id)).map((p) => p.latest_job).filter((j) => ['queued', 'retry_wait', 'waiting_quota'].includes(j?.state));
    for (const job of jobs) await api(`${jobUrl(job.id)}/cancel`, { method: 'POST', body: {} });
    await loadProducts(); tell(`Đã hủy ${jobs.length} tác vụ đang chờ.`);
  });
  bind('select-all', () => { state.products.forEach((p) => $('select-all').checked ? state.selected.add(p.id) : state.selected.delete(p.id)); renderProducts(); }, 'change');
  let searchTimer;
  $('search').addEventListener('input', () => { clearTimeout(searchTimer); searchTimer = setTimeout(() => run(async () => { state.page = 1; await loadProducts(); }), 250); });
  bind('status-filter', async () => { state.page = 1; await loadProducts(); }, 'change');
  bind('sort-select', async () => { state.page = 1; await loadProducts(); }, 'change');
  bind('page-size', async () => { state.pageSize = Number($('page-size').value); state.page = 1; await loadProducts(); }, 'change');
  bind('previous-page', async () => { state.page -= 1; await loadProducts(); });
  bind('next-page', async () => { state.page += 1; await loadProducts(); });
  bind('close-review', async () => { if (state.editing && !(await confirmAction('Bỏ thay đổi?', 'Nội dung chưa lưu sẽ bị bỏ.'))) return; state.review = null; state.editing = false; $('review-content').hidden = true; $('review-empty').hidden = false; $('review-name').textContent = 'Chọn một sản phẩm'; $('review-panel').classList.remove('open'); renderProducts(); });
  bind('edit-revision', () => { setEditing(true); $('review-title').focus(); });
  bind('cancel-edit', renderReview);
  bind('save-revision', async () => busy($('save-revision'), async () => {
    const data = { title: $('review-title').value, description: $('review-description').value, tags: [...state.tags], base_revision_id: state.review.current_revision_id, confirm_consistent: $('confirm-consistent').checked };
    await api(`${productUrl(state.review.id)}/revisions`, { method: 'POST', body: data });
    state.editing = false; await refreshReview(); tell('Đã lưu bản chỉnh sửa mới.');
  }));
  ['review-title', 'review-description'].forEach((id) => bind(id, updateCounters, 'input'));
  bind('add-tag', () => { const tag = $('new-tag').value.trim(); if (tag) { state.tags.push(tag); $('new-tag').value = ''; renderTags(); } });
  bind('new-tag', (event) => { if (event.key === 'Enter') { event.preventDefault(); $('add-tag').click(); } }, 'keydown');
  document.querySelectorAll('.copy-field').forEach((button) => button.addEventListener('click', () => run(() => copy(metadata()[button.dataset.field]))));
  bind('copy-all', copyAll); bind('approve', approve); bind('acknowledge-warnings', updateApprove, 'change');
  bind('refresh-title', async () => { await busy($('refresh-title'), async () => {
    if (!(await confirmAction('Tạo lại Description & Tags?', 'Sử dụng 1 request bổ sung. Title hiện tại được giữ nguyên.', 'Tạo lại · 1 request'))) return;
    await api(`${productUrl(state.review.id)}/refresh`, { method: 'POST', body: { revision_id: state.review.current_revision.id, idempotency_key: crypto.randomUUID(), confirm_quota: true } });
    await refreshReview(); tell('Đã đưa yêu cầu tạo lại vào hàng đợi.');
  }); $('refresh-title').disabled = state.editing || !state.review?.current_revision?.title || isActive(state.review?.latest_job); });
  bind('retry-job', async () => busy($('retry-job'), async () => {
    if (!(await confirmAction('Thử lại tác vụ?', 'Sử dụng tối đa 1 request cho lần thử này. Request trước có thể đã tiêu quota.'))) return;
    await api(`${jobUrl(state.review.latest_job.id)}/retry`, { method: 'POST', body: { confirm_quota: true } }); await refreshReview();
  }));
  bind('reject', async () => {
    $('reject-reason').value = '';
    const dialog = $('reject-dialog'); dialog.returnValue = 'cancel'; dialog.showModal();
    const rejected = await new Promise((resolve) => dialog.addEventListener('close', () => resolve(dialog.returnValue === 'reject'), { once: true }));
    if (!rejected) return;
    await api(`${productUrl(state.review.id)}/reject`, { method: 'POST', body: { revision_id: state.review.current_revision.id, reason: $('reject-reason').value.trim() || null } }); await refreshReview();
  });
  bind('import-sku', () => $('sku-dialog').showModal());
  bind('apply-sku', async () => busy($('apply-sku'), async () => {
    const rows = parseCsv($('sku-csv').value.replace(/^\uFEFF/, ''));
    if (rows[0]?.[0].trim().toLowerCase() === 'filename') rows.shift();
    if (rows.some((row) => row.length !== 2)) throw new Error('Mỗi dòng CSV cần đúng hai cột filename,sku.');
    const products = await allProducts(); let count = 0; let unmatched = 0;
    for (const [filename, sku] of rows) {
      const matches = products.filter((p) => p.images.some((image) => image.original_name === filename));
      if (matches.length !== 1) { unmatched += 1; continue; }
      Object.assign(matches[0], await patchProduct(matches[0], { sku })); count += 1;
    }
    await loadProducts(); tell(`Đã cập nhật ${count} SKU. ${unmatched} dòng không khớp duy nhất.`); $('sku-dialog').close();
  }));
  bind('open-export', async () => { $('export-dialog').showModal(); await previewExport(); });
  bind('preview-export', previewExport); bind('include-drafts', previewExport, 'change');
  bind('download-export', async () => busy($('download-export'), async () => {
    const result = await api('/api/exports', { method: 'POST', body: { format: $('export-format').value, filters: exportFilters() } });
    location.assign(`/api/exports/${encodeURIComponent(result.id)}/download`); tell('Đã tạo file xuất.');
  }));
  document.addEventListener('keydown', (event) => {
    if (event.ctrlKey || event.metaKey || event.altKey || event.target.closest('input,textarea,select,[contenteditable]') || document.querySelector('dialog[open]')) return;
    const index = state.visibleProducts?.findIndex((p) => p.id === state.review?.id) ?? -1;
    if (event.key === 'j' || event.key === 'k') { event.preventDefault(); const target = state.visibleProducts[index + (event.key === 'j' ? 1 : -1)]; if (target) run(() => openReview(target.id)); }
    if (event.key === 'a' && state.review) { event.preventDefault(); run(approve); }
    if (event.key === 'c' && state.review) { event.preventDefault(); run(copyAll); }
  });
  // Hydrate once on load; periodic refreshes run only while this tab is visible.
  await poll();
  pollVisible(poll, false);
}
run(initialize);
