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
    assert.equal(path, '/api/keys/ingest');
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
assert.equal(element('key-badge').textContent, 'Đang có 0 key');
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
assert.equal(element('key-badge').textContent, 'Đang có 2 key');
assert.equal(element('key-badge').classList.empty, false);
const mixed = drop([keyFile, image]);
assert.equal(mixed.prevented, true);
assert.equal(mixed.stopped, false);
await settle();
assert.equal(calls.length, 2);
process.exit(0);
'''.replace('MODULE_URI', repr(uri))
    subprocess.run([node, '--input-type=module', '-e', script], check=True, capture_output=True, text=True, encoding='utf-8', timeout=15)


def test_generation_selection_and_recursive_folder_drop():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is required for the DOM event harness')
    uri = (ROOT_DIR / 'app/static/app.js').as_uri()
    script = r'''
import assert from 'node:assert/strict';
function element() {
  return { content:'token', dataset:{}, value:'Auto', hidden:true, textContent:'',
    classList:{toggle(){}}, addEventListener(){}, append(){}, replaceChildren(){}, setAttribute(){} };
}
const elements = new Map();
globalThis.document = {
  hidden:true, body:{dataset:{}}, querySelector:element, createElement:element,
  getElementById(id) { if (!elements.has(id)) elements.set(id,element()); return elements.get(id); },
  addEventListener(){},
};
globalThis.window = {addEventListener(){}, dispatchEvent(){}};
globalThis.fetch = async () => ({ok:true,json:async () => ({user:{},csrf_token:'token',keys:[],count:0,items:[],total:0})});
const {needsGeneration, droppedImages} = await import(MODULE_URI);
const done = {current_revision:{title:'Title',description:'Description',tags:['tag'],errors:[],stale:false},latest_job:{state:'succeeded'}};
assert.equal(needsGeneration(done),false);
assert.equal(needsGeneration({...done,latest_job:{state:'failed'}}),true);
assert.equal(needsGeneration({current_revision:null,latest_job:null}),true);
assert.equal(needsGeneration({...done,current_revision:{...done.current_revision,stale:true}}),true);
assert.equal(needsGeneration({...done,current_revision:{...done.current_revision,errors:['invalid']}}),true);
for (const state of ['queued','running','retry_wait','waiting_quota']) {
  assert.equal(needsGeneration({current_revision:null,latest_job:{state}}),false);
}
const file = name => ({isFile:true,file(resolve){resolve({name});}});
const dir = chunks => ({isDirectory:true,createReader(){let index=0;return {readEntries(resolve){resolve(chunks[index++] || []);}};}});
// Chromium can return several batches for one directory, including nested folders.
const folder = dir([[file('first.png')],[dir([[file('nested.webp')]])],[file('last.jpg')],[]]);
const files = await droppedImages({items:[{webkitGetAsEntry:()=>folder}]});
assert.deepEqual(files.map(f=>f.name),['first.png','nested.webp','last.jpg']);
assert.deepEqual(await droppedImages({files:[{name:'fallback.png'}]}),[{name:'fallback.png'}]);
await new Promise(resolve=>setTimeout(resolve,20));
process.exit(0);
'''.replace('MODULE_URI', repr(uri))
    result = subprocess.run([node, '--input-type=module', '-e', script], capture_output=True,
                            text=True, encoding='utf-8', timeout=15)
    assert result.returncode == 0, result.stderr
