import { $, api, refreshKeys, run, tell } from './common.js';

const isKeyFile = (file) => /\.txt$/i.test(file.name);
const overlay = $('key-drop-overlay');
let dragDepth = 0;

window.addEventListener('dragenter', (event) => {
  if (!Array.from(event.dataTransfer?.types || []).includes('Files')) return;
  dragDepth += 1;
  overlay.hidden = false;
});
window.addEventListener('dragover', (event) => {
  // Filenames are protected until drop in WebView2. Keep the target droppable;
  // the image zone still receives its own drag and drop events.
  if (Array.from(event.dataTransfer?.types || []).includes('Files')) event.preventDefault();
});
window.addEventListener('dragleave', () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (dragDepth === 0) overlay.hidden = true;
});
window.addEventListener('drop', (event) => {
  dragDepth = 0;
  overlay.hidden = true;
  const files = Array.from(event.dataTransfer?.files || []);
  const keys = files.filter(isKeyFile);
  if (!keys.length) return;
  event.preventDefault();
  $('drop-zone')?.classList.toggle('dragging', false);
  $('key-drop-zone')?.classList.toggle('dragging', false);
  // A mixed drop continues to the image zone, which filters out .txt files.
  if (keys.length === files.length) event.stopImmediatePropagation();
  run(() => ingestKeyFiles(keys));
}, true);
window.addEventListener('blur', () => { dragDepth = 0; overlay.hidden = true; });
run(refreshKeys);

export async function ingestKeyFiles(files) {
  const counts = { added: 0, duplicates: 0, invalid: 0 };
  for (const file of Array.from(files).filter(isKeyFile)) {
    if (file.size > 1000000) throw new Error('File API key vượt giới hạn 1 MB.');
    const result = await api('/api/keys/ingest', { method: 'POST', body: { text: await file.text() } });
    for (const name of Object.keys(counts)) counts[name] += result[name];
  }
  await refreshKeys();
  window.dispatchEvent(new Event('keys-changed'));
  tell(`Đã thêm ${counts.added} key, bỏ qua ${counts.duplicates} key trùng, ${counts.invalid} dòng không hợp lệ`);
}
