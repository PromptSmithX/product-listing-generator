import { $, api, bind, busy, copy, node, pollVisible, refreshKeys, run, safeImage, session, tell, uploadForm } from './common.js';
import { ingestKeyFiles } from './desktop.js';

const activeStates = new Set(['queued', 'running', 'retry_wait', 'waiting_quota']);
const failedStates = new Set(['failed', 'interrupted', 'canceled']);
const state = { products: [], visible: 20, uploading: false, generating: false, batch: new Set(), rendered: '' };
const noKeys = 'Chưa có API key – hãy thả file .txt vào ô API key';
const dailyWait = 'Tất cả key đã hết lượt hôm nay, app sẽ tự chạy lại sau';
const typeValue = () => $('product-type').value.trim() || 'Auto';
const active = (product) => activeStates.has(product.latest_job?.state);
export function hasResult(product) {
  const revision = product.current_revision;
  return Boolean(revision?.title && revision.description && revision.tags?.length && !revision.stale && !revision.errors?.length);
}
export function needsGeneration(product) {
  return !active(product) && (!hasResult(product) || failedStates.has(product.latest_job?.state));
}
async function allProducts() {
  const items = [];
  for (let page = 1; ; page += 1) {
    const data = await api(`/api/products?page=${page}&page_size=100`);
    items.push(...data.items);
    if (!data.items.length || items.length >= data.total) return items;
  }
}
function action(label, fn, className) {
  const button = node('button', label, className);
  button.type = 'button';
  button.addEventListener('click', () => run(() => busy(button, fn)));
  return button;
}
function field(label, value) {
  const section = node('section', null, 'field');
  const heading = node('div', null, 'field-heading');
  heading.append(node('h4', label), action('Sao chép', () => copy(value), 'copy-button'));
  section.append(heading, node('p', value));
  return section;
}
function status(product) {
  if (product.latest_job?.state === 'running') return ['Đang tạo', ''];
  if (active(product)) return ['Đang chờ', ''];
  if (needsGeneration(product) && product.latest_job) return ['Lỗi', 'failed'];
  return hasResult(product) ? ['Xong', 'done'] : ['Đang chờ', ''];
}
function productCard(product) {
  const card = node('article', null, 'result-card');
  const image = node('img', null, 'product-image');
  const imageUrl = safeImage(product.images[0]?.thumb_url);
  if (imageUrl) image.src = imageUrl;
  image.alt = product.display_name || 'Ảnh sản phẩm'; image.loading = 'lazy';
  const content = node('div', null, 'result-content');
  const heading = node('div', null, 'product-heading');
  const actions = node('div', null, 'product-actions');
  const [label, kind] = status(product);
  actions.append(node('span', label, `status ${kind}`));
  if (kind === 'failed') actions.append(action('Thử lại', () => generate([product.id])));
  const remove = action('Xóa', async () => {
    if (!window.confirm('Xóa sản phẩm này?')) return;
    await api(`/api/products/${encodeURIComponent(product.id)}`, { method: 'DELETE' });
    await poll();
  }, 'delete-product');
  remove.setAttribute('aria-label', `Xóa sản phẩm ${product.display_name}`);
  remove.disabled = active(product);
  actions.append(remove);
  heading.append(node('h3', product.display_name || 'Sản phẩm'), actions);
  content.append(heading);
  const revision = product.current_revision;
  if (revision) content.append(field('Tiêu đề', revision.title), field('Mô tả', revision.description), field('Từ khóa', revision.tags.join(', ')));
  else content.append(node('p', kind === 'failed' ? 'Chưa tạo được nội dung. Bấm Thử lại để tạo lại.' : 'Nội dung sẽ hiện ở đây sau khi tạo.', 'muted'));
  card.append(image, content);
  return card;
}
function renderProducts() {
  const visible = state.products.slice(0, state.visible);
  const signature = JSON.stringify(visible);
  // Preserve selection and keyboard focus while polling unchanged content.
  if (signature !== state.rendered) {
    $('products-list').replaceChildren(...visible.map(productCard));
    state.rendered = signature;
  }
  $('product-total').textContent = state.products.length;
  $('empty-products').hidden = state.products.length > 0;
  $('load-more').hidden = state.visible >= state.products.length;
  const batch = state.batch.size ? state.products.filter((product) => state.batch.has(product.id)) : state.products.filter(active);
  const complete = batch.filter((product) => !active(product)).length;
  $('batch-progress').hidden = batch.length === 0;
  $('batch-progress').max = Math.max(batch.length, 1);
  $('batch-progress').value = complete;
  $('batch-label').textContent = batch.length ? (complete < batch.length ? `Đang tạo ${complete}/${batch.length}` : `Đã xử lý ${complete}/${batch.length} sản phẩm`) : 'Sẵn sàng khi bạn chọn ảnh';
}
async function renderKeys() {
  const result = await refreshKeys();
  const rows = result.keys.map((key) => {
    const row = node('li');
    const label = key.state === 'disabled' ? 'Lỗi key' : key.daily_exhausted || key.state === 'blocked' ? 'Tạm hết lượt' : 'Sẵn sàng';
    const remove = action('✕', async () => {
      if (!window.confirm(`Xóa key ••••${key.last4 || 'mock'}?`)) return;
      await api(`/api/keys/${encodeURIComponent(key.id)}`, { method: 'DELETE' });
      await renderKeys();
    });
    remove.setAttribute('aria-label', `Xóa key kết thúc bằng ${key.last4 || 'mock'}`);
    row.append(node('span', `••••${key.last4 || 'mock'}`), node('span', label, 'key-state'), remove);
    return row;
  });
  const signature = JSON.stringify(result.keys);
  if ($('key-list').dataset.signature !== signature) {
    $('key-list').replaceChildren(...rows);
    $('key-list').dataset.signature = signature;
  }
  $('generation-hint').textContent = result.count === 0 ? noKeys : result.all_daily_exhausted ? dailyWait : result.keys.every((key) => key.state === 'disabled') ? 'API key bị lỗi. Hãy thêm file .txt chứa key mới.' : '';
  return result;
}
async function poll() {
  const [products] = await Promise.all([allProducts(), renderKeys()]);
  state.products = products;
  renderProducts();
}
async function upload(files) {
  if (state.uploading || state.generating) { tell('Đang xử lý ảnh. Vui lòng chờ một chút.'); return; }
  const images = Array.from(files).filter((file) => /\.(png|jpe?g|webp)$/i.test(file.name));
  if (!images.length) { tell('Hãy chọn ảnh PNG, JPEG hoặc WEBP.', true); return; }
  const maxFiles = Math.max(1, Number(document.body.dataset.maxFilesPerUpload) || 100);
  if (images.length > maxFiles) { tell(`Chọn tối đa ${maxFiles} ảnh mỗi lần. Hãy chia thành nhiều lần tải.`, true); return; }
  state.uploading = true;
  $('generate-all').disabled = true;
  $('upload-errors').replaceChildren(); $('upload-errors').hidden = true;
  $('upload-progress').hidden = false; $('upload-progress').value = 0;
  let completed = 0; let added = 0; let failed = 0;
  const productType = typeValue();
  function errors(items) {
    for (const item of items) { $('upload-errors').append(node('p', `${item.filename}: Ảnh không đọc được hoặc vượt giới hạn. Hãy chọn ảnh khác.`)); failed += 1; }
    $('upload-errors').hidden = failed === 0;
  }
  try {
    const size = Math.min(maxFiles, Math.max(1, Number(document.body.dataset.uploadRequestFiles) || 20));
    for (let start = 0; start < images.length; start += size) {
      const chunk = images.slice(start, start + size);
      const form = new FormData();
      chunk.forEach((file) => form.append('files', file, file.name));
      form.set('profile_id', 'general-en'); form.set('language', 'en-US'); form.set('product_type', productType);
      $('upload-label').textContent = `Đang tải ${completed}/${images.length} ảnh`;
      try {
        const result = await uploadForm('/api/products', form, (fraction) => { $('upload-progress').value = (completed + fraction * chunk.length) / images.length * 100; });
        added += result.items.length; errors(result.errors || []);
      } catch (error) {
        if (error.status === 422 && error.fileErrors?.length) errors(error.fileErrors);
        else throw error;
      }
      completed += chunk.length; $('upload-progress').value = completed / images.length * 100;
    }
    tell(`Đã thêm ${added} sản phẩm${failed ? `, ${failed} ảnh bị lỗi` : ''}. Bấm Tạo nội dung khi sẵn sàng.`);
  } finally {
    state.uploading = false; $('generate-all').disabled = false;
    $('upload-label').textContent = `Đã thêm ${added} sản phẩm${failed ? `, ${failed} ảnh bị lỗi` : ''}`;
    $('image-input').value = ''; $('folder-input').value = '';
    await poll();
  }
}
// Chromium exposes directories through entries; read every chunk in each directory.
export async function droppedImages(transfer) {
  const entries = Array.from(transfer.items || []).map((item) => item.webkitGetAsEntry?.()).filter(Boolean);
  if (!entries.length) return Array.from(transfer.files || []);
  async function walk(entry) {
    if (entry.isFile) return [await new Promise((resolve, reject) => entry.file(resolve, reject))];
    if (!entry.isDirectory) return [];
    const reader = entry.createReader(); const children = [];
    for (;;) {
      const chunk = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
      if (!chunk.length) break;
      children.push(...chunk);
    }
    const files = [];
    for (const child of children) files.push(...await walk(child));
    return files;
  }
  const files = [];
  for (const entry of entries) files.push(...await walk(entry));
  return files;
}
async function generate(ids = null) {
  if (state.generating || state.uploading) return;
  state.generating = true; $('generate-all').disabled = true;
  try {
    const keys = await renderKeys();
    if (!keys.count) { tell(noKeys, true); return; }
    const products = (await allProducts()).filter((product) => needsGeneration(product) && (!ids || ids.includes(product.id)));
    if (!products.length) { tell('Tất cả sản phẩm đã có nội dung hoặc đang được tạo.'); return; }
    const productType = typeValue();
    for (const product of products) {
      const patch = {};
      if (product.profile_id !== 'general-en') patch.profile_id = 'general-en';
      if (product.language !== 'en-US') patch.language = 'en-US';
      if (product.product_type !== productType) patch.product_type = productType;
      if (Object.keys(patch).length) await api(`/api/products/${encodeURIComponent(product.id)}`, { method: 'PATCH', body: { expected_updated_at: product.updated_at, ...patch } });
    }
    state.batch = new Set(products.map((product) => product.id));
    for (let start = 0; start < products.length; start += 100) {
      await api('/api/jobs', { method: 'POST', body: { product_ids: products.slice(start, start + 100).map((product) => product.id), mode: 'generate_all', idempotency_key: crypto.randomUUID() } });
    }
    tell(keys.all_daily_exhausted ? dailyWait : 'Đã bắt đầu tạo nội dung. Bạn có thể chờ kết quả ở bên dưới.');
    await poll();
  } finally { state.generating = false; $('generate-all').disabled = false; }
}
async function exportExcel() {
  await busy($('export-excel'), async () => {
    const desktop = document.body.dataset.desktop === 'true';
    const result = await api('/api/exports', { method: 'POST', body: { format: 'xlsx', filters: { include_drafts: true }, save_local: desktop } });
    const output = $('export-result'); output.replaceChildren(); output.hidden = false;
    if (desktop) {
      const openFolder = action('Mở thư mục', () => api('/api/exports/open-folder', { method: 'POST', body: {} }));
      openFolder.id = 'open-export-folder';
      output.append(node('span', `Đã lưu ${result.row_count} sản phẩm vào: ${result.saved_path}`), openFolder);
    }
    else {
      const link = node('a', 'Tải lại file Excel'); link.href = result.download_url; link.download = result.filename;
      output.append(node('span', `Đã xuất ${result.row_count} sản phẩm.`), link);
      location.assign(result.download_url);
    }
  });
}
async function initialize() {
  await session();
  bind('choose-keys', () => $('key-input').click());
  bind('key-input', async (event) => { try { await ingestKeyFiles(event.target.files); } finally { event.target.value = ''; } }, 'change');
  bind('choose-images', () => $('image-input').click());
  bind('choose-folder', () => $('folder-input').click());
  for (const id of ['image-input', 'folder-input']) bind(id, (event) => upload(event.target.files), 'change');
  for (const id of ['drop-zone', 'key-drop-zone']) {
    for (const type of ['dragover', 'dragleave', 'drop']) $(id).addEventListener(type, (event) => {
      event.preventDefault(); $(id).classList.toggle('dragging', type === 'dragover');
      if (type === 'drop' && id === 'drop-zone') run(async () => upload(await droppedImages(event.dataTransfer)));
    });
  }
  bind('generate-all', () => generate());
  bind('export-excel', exportExcel);
  bind('load-more', () => { state.visible += 20; renderProducts(); });
  window.addEventListener('keys-changed', () => run(renderKeys));
  await poll();
  pollVisible(poll, false);
}
run(initialize);
