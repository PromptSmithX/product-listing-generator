"""Exercise window drop events without a browser or a native window."""
import shutil
import subprocess

import pytest

from app.config import ROOT_DIR


def test_drop_files_badge_overlay_and_csrf():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for the DOM event harness')
    uri = (ROOT_DIR / 'app/static/desktop.js').as_uri()
    script = r'''
import assert from 'node:assert/strict';
const elements = new Map();
function element(id) {
  if (!elements.has(id)) elements.set(id, { hidden: true, content: 'launch-token', textContent: '', classList: { toggle(name, value) { this[name] = value; } } });
  return elements.get(id);
}
const handlers = new Map();
globalThis.document = { querySelector: () => element('meta'), getElementById: element };
globalThis.window = {
  addEventListener(name, fn) { handlers.set(name, fn); },
  dispatchEvent(event) { handlers.get(event.type)?.(event); },
};
let calls = [];
let count = 0;
globalThis.fetch = async (path, options) => {
  if (options.method === 'POST') {
    assert.equal(path, '/api/admin/apikeys/ingest');
    assert.equal(options.headers.get('X-CSRF-Token'), 'launch-token');
    const body = JSON.parse(options.body);
    calls.push(body.text);
    count = 2;
    return { ok: true, json: async () => ({ added: 2, duplicates: 1, invalid: 1 }) };
  }
  return { ok: true, json: async () => ({ keys: Array.from({length:count}, () => ({state:'ready'})) }) };
};
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
await import(MODULE_URI);
await settle();
assert.equal(element('key-badge').textContent, '0 key hoạt động');
assert.equal(element('key-badge').classList.empty, true);
handlers.get('dragenter')({ dataTransfer: {types:['Files']} });
assert.equal(element('key-drop-overlay').hidden, false);
handlers.get('dragleave')({});
assert.equal(element('key-drop-overlay').hidden, true);
function drop(files) {
  const event = { dataTransfer:{files}, prevented:false, stopped:false,
    preventDefault(){this.prevented=true;}, stopImmediatePropagation(){this.stopped=true;} };
  handlers.get('drop')(event);
  return event;
}
const image = {name:'design.png'};
const keyFile = {name:'keys.TXT', size:80, text:async () => 'key-a\nkey-b\nkey-a\nbad'};
const imageOnly = drop([image]);
assert.equal(imageOnly.prevented, false);
assert.equal(imageOnly.stopped, false);
assert.equal(calls.length, 0);
const txtOnly = drop([keyFile]);
assert.equal(txtOnly.prevented, true);
assert.equal(txtOnly.stopped, true);
await settle();
assert.equal(calls.length, 1);
assert.equal(element('notice').textContent, 'Đã thêm 2 key, bỏ qua 1 key trùng, 1 dòng không hợp lệ');
assert.equal(element('key-badge').textContent, '2 key hoạt động');
assert.equal(element('key-badge').classList.empty, false);
const mixed = drop([keyFile, image]);
assert.equal(mixed.prevented, true);
assert.equal(mixed.stopped, false);
await settle();
assert.equal(calls.length, 2);
process.exit(0);
'''.replace('MODULE_URI', repr(uri))
    subprocess.run([node, '--input-type=module', '-e', script], check=True, capture_output=True, text=True, encoding='utf-8', timeout=15)
