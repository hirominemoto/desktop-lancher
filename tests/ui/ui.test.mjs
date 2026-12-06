// 画面（ui/index.html）のテスト。jsdom の中で画面を動かし、API 呼び出しは bridge.py が
// 本物の LauncherAPI（一時フォルダ・偽物つき）に渡す。持ち主の画面には何も出さない。
//
//   cd tests\ui && npm install && npm test
//   持ち主の設定のコピーでも試す:  set LAUNCHER_SETTINGS_COPY=C:\...\settings-backup.json
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { spawn } from 'node:child_process';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { JSDOM } from 'jsdom';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const RAW_HTML = readFileSync(path.join(HERE, '..', '..', 'ui', 'index.html'), 'utf8');
const PY = process.env.LAUNCHER_PY || 'py';

class Bridge {
  constructor(args, env = {}) {
    this.p = spawn(PY, [path.join(HERE, 'bridge.py'), ...args], {
      env: { ...process.env, PYTHONIOENCODING: 'utf-8', ...env }, stdio: ['pipe', 'pipe', 'pipe'] });
    this.n = 0; this.wait = new Map(); this.err = '';
    let buf = '';
    this.ready = new Promise((res, rej) => {
      this.p.on('exit', c => rej(new Error('bridge exited ' + c + '\n' + this.err)));
      this.p.stdout.setEncoding('utf8');
      this.p.stdout.on('data', d => {
        buf += d;
        let i;
        while ((i = buf.indexOf('\n')) >= 0) {
          const line = buf.slice(0, i); buf = buf.slice(i + 1);
          if (!line.trim()) continue;
          const m = JSON.parse(line);
          if (m.ready) { res(); continue; }
          const w = this.wait.get(m.id); this.wait.delete(m.id);
          if (w) m.error ? w.rej(new Error(m.error + '\n' + (m.trace || ''))) : w.res(m.result);
        }
      });
    });
    this.p.stderr.setEncoding('utf8');
    this.p.stderr.on('data', d => { this.err += d; });
  }
  call(method, args = []) {
    const id = ++this.n;
    return new Promise((res, rej) => {
      this.wait.set(id, { res, rej });
      this.p.stdin.write(JSON.stringify({ id, method, args }) + '\n');
    });
  }
  close() { try { this.p.stdin.write('{"method":"__exit"}\n'); } catch (e) {} setTimeout(() => this.p.kill(), 500); }
}

const sleep = ms => new Promise(r => setTimeout(r, ms));
async function waitFor(fn, ms = 5000, what = '') {
  const end = Date.now() + ms;
  let last;
  while (Date.now() < end) {
    try { last = await fn(); if (last) return last; } catch (e) { last = e; }
    await sleep(25);
  }
  throw new Error('待ちきれない: ' + what + ' ' + (last instanceof Error ? last.message : ''));
}

async function startApp({ args = ['fixture'], env = {}, lateApi = false, themed = false } = {}) {
  const br = new Bridge(args, env);
  await br.ready;
  // themed: 着せ替えの部品（ui/themes/*.html）を main._page_html で差し込んだ、本番と同じ画面を使う
  const HTML = themed ? await br.call('__page', typeof themed === 'string' ? [themed] : []) : RAW_HTML;
  const apiCalls = [];
  const api = new Proxy({}, { get: (_, name) => (typeof name !== 'string' || name === 'then') ? undefined
    : (...a) => { apiCalls.push(name); return br.call(name, a); } });
  const t0 = Date.now();
  const dom = new JSDOM(HTML, {
    runScripts: 'dangerously', pretendToBeVisual: true,
    beforeParse(win) {
      win.CSS = { escape: s => String(s).replace(/["\\\]\[#.:()]/g, '\\$&') };
      Object.defineProperty(win.navigator, 'clipboard', { value: { writeText: async t => { win.__clip = t; } } });
      win.document.elementFromPoint = () => win.__hit || null;
      if (!lateApi) win.pywebview = { api };
    },
  });
  const win = dom.window, doc = win.document;
  const app = {
    br, dom, win, doc, apiCalls, api, t0,
    $: s => doc.querySelector(s),
    $$: s => [...doc.querySelectorAll(s)],
    shown: id => doc.getElementById(id).style.display === 'flex',
    toast: () => doc.getElementById('toast').textContent,
    tiles: () => [...doc.querySelectorAll('#grid .tile')],
    names: () => [...doc.querySelectorAll('#grid .tile .tile-name')].map(e => e.textContent),
    tile: name => [...doc.querySelectorAll('#grid .tile')].find(t => t.querySelector('.tile-name').textContent === name),
    click: el => { assert.ok(el, 'ボタンが無い'); el.click(); },
    btn: (scope, text) => [...doc.querySelectorAll(scope + ' button')].find(b => b.textContent.includes(text)),
    ctx: async (name, label) => {
      const t = app.tile(name); assert.ok(t, 'カードが無い: ' + name);
      t.dispatchEvent(new win.MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 5, clientY: 5 }));
      const item = [...doc.querySelectorAll('#ctx .ctx-i')].find(e => e.textContent.includes(label));
      assert.ok(item, 'メニューが無い: ' + label);
      item.click();
    },
    type: (sel, v) => { const e = doc.querySelector(sel); e.value = v; e.dispatchEvent(new win.Event('input', { bubbles: true })); },
    calls: kind => br.call('__calls').then(c => c.filter(x => x.kind === kind)),
    ready: () => waitFor(() => win.__startup && doc.getElementById('app').style.display === 'flex', 8000, '起動'),
    close: async () => {
      await waitFor(() => br.wait.size === 0, 2000).catch(() => {});   // 返事待ちを片付けてから閉じる
      try { win.close(); } catch (e) {}
      br.close();
    },
  };
  return app;
}

async function withApp(opts, fn) {
  const app = await startApp(opts);
  try { await fn(app); } finally { await app.close(); }
}

// ── 起動 ─────────────────────────────────────────────────────────────────────
test('起動: 画面が出て、全部のカードが描かれ、3 秒以内に終わる', () => withApp({}, async a => {
  await a.ready();
  const items = JSON.parse(await a.br.call('get_items'));
  assert.equal(a.tiles().length, items.length);
  assert.equal(items.length, 8);
  assert.ok(a.win.__startup.total < 3000, JSON.stringify(a.win.__startup));
  assert.equal(a.$('#loading').style.display, 'none');
  assert.ok(a.apiCalls.includes('ui_ready'));
  assert.match(await a.br.call('__log'), /stage ui ready/);
  // お気に入りの区切り
  assert.match(a.$('#grid .sec-label').textContent, /お気に入り/);
  assert.deepEqual([...a.doc.querySelectorAll('.fav-grid .tile-name')].map(e => e.textContent), ['台帳', '経費アプリ']);
  // 最近のタスクの候補
  assert.deepEqual([...a.doc.querySelectorAll('#recents option')].map(o => o.value), ['会議', '資料作成']);
  // 共有デスクトップの印
  assert.equal(a.tile('共有アプリ').querySelector('.tile-badge').textContent, '共有');
  // アイコンは後から付く（Windows の本物のアイコン）
  await waitFor(() => a.tile('台帳').querySelector('.tile-icon img'), 5000, 'アイコン');
}));

test('起動: pywebview の準備があとから来ても（pywebviewready）初期化される', () => withApp({ lateApi: true }, async a => {
  await sleep(300);
  assert.equal(a.$('#app').style.display, 'none');
  a.win.pywebview = { api: a.api };
  a.win.dispatchEvent(new a.win.Event('pywebviewready'));
  await a.ready();
  assert.equal(a.tiles().length, 8);
}));

test('起動: 前回の未完了の記録を聞かれ、今の時刻で終了できる', () => withApp({ env: { BRIDGE_UNFINISHED: '1' } }, async a => {
  await a.ready();
  assert.ok(a.shown('uf-dlg'));
  assert.match(a.$('#uf-desc').textContent, /落ちた作業/);
  a.click(a.btn('#uf-dlg', '今の時刻で終了'));
  await waitFor(async () => (await a.br.call('__records'))[0]['終了'] !== '', 3000, '未完了を閉じる');
  assert.ok(!a.shown('uf-dlg'));
}));

// ── 検索・絞り込み・開く ──────────────────────────────────────────────────────
test('検索と絞り込みチップ（アプリ/フォルダ/ファイル/Webページ/お気に入り）', () => withApp({}, async a => {
  await a.ready();
  a.type('#search-input', '台帳');
  assert.deepEqual(a.names(), ['台帳']);
  a.type('#search-input', '');
  const chip = f => a.click(a.$(`.chip[data-f="${f}"]`));
  chip('app');  assert.deepEqual(a.names().sort(), ['Zoom', '共有アプリ'].sort());
  chip('dir');  assert.deepEqual(a.names(), ['資料']);
  chip('file'); assert.deepEqual(a.names().sort(), ['メモ', '台帳', '請求書'].sort());
  chip('web');  assert.deepEqual(a.names().sort(), ['社内ポータル', '経費アプリ'].sort());
  chip('fav');  assert.deepEqual(a.names().sort(), ['台帳', '経費アプリ'].sort());
  chip('all');  assert.equal(a.tiles().length, 8);
  a.type('#search-input', 'zzz');
  assert.match(a.$('#grid').textContent, /見つかりません/);
}));

test('カードを押すと開く（偽物の os.startfile / ブラウザ）', () => withApp({}, async a => {
  await a.ready();
  a.click(a.tile('台帳'));
  a.click(a.tile('経費アプリ'));
  await waitFor(async () => (await a.calls('browser')).length === 1, 3000, 'ブラウザ');
  const sf = await a.calls('startfile');
  assert.equal(sf.length, 1);
  assert.match(sf[0].args[0], /台帳\.xlsx$/);
}));

test('↻ 更新: デスクトップに増えたものが出る', () => withApp({}, async a => {
  await a.ready();
  const info = await a.br.call('__info');
  await a.br.call('__write', [info.desk + '\\新しい資料.docx', 'x']);
  a.click(a.$('#refresh-btn'));
  await waitFor(() => a.tile('新しい資料'), 3000, '新しいカード');
  assert.match(a.toast(), /読み直しました/);
}));

// ── 並べ替え ─────────────────────────────────────────────────────────────────
function rect(el, left) {
  el.getBoundingClientRect = () => ({ left, right: left + 100, top: 0, bottom: 80, width: 100, height: 80, x: left, y: 0 });
}
async function drag(a, fromName, toName, after) {
  const src = a.tile(fromName), dst = a.tile(toName);
  rect(src, 0); rect(dst, 300);
  const down = new a.win.MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 });
  src.dispatchEvent(down);
  // jsdom は onpointerdown 属性を動かさない（WebView2 は動かす）ので、カードの属性のコードをそのまま実行する
  if (!a.win.eval('drag')) new a.win.Function('event', src.getAttribute('onpointerdown')).call(src, down);
  a.win.__hit = dst;
  const x = after ? 390 : 310;
  a.doc.dispatchEvent(new a.win.MouseEvent('pointermove', { bubbles: true, clientX: x, clientY: 20 }));
  a.doc.dispatchEvent(new a.win.MouseEvent('pointermove', { bubbles: true, clientX: x + 1, clientY: 21 }));
  a.doc.dispatchEvent(new a.win.MouseEvent('pointerup', { bubbles: true, clientX: x + 1, clientY: 21 }));
  a.win.__hit = null;
}
const order = async a => (await a.br.call('__settings')).order || [];

test('ドラッグで並べ替え（保存され、開き直しても同じ）', () => withApp({}, async a => {
  await a.ready();
  const before = a.names();
  const main = before.filter(n => !['台帳', '経費アプリ'].includes(n));
  await drag(a, main[0], main[2], true);         // 1 番目を 3 番目の後ろへ
  await waitFor(async () => (await order(a)).length > 0, 3000, '並びの保存');
  const after = a.names().filter(n => !['台帳', '経費アプリ'].includes(n));
  assert.deepEqual(after, [main[1], main[2], main[0], ...main.slice(3)]);
  const items = JSON.parse(await a.br.call('get_items')).filter(i => !i.pinned).map(i => i.label);
  assert.deepEqual(items, after);
  assert.equal((await a.calls('startfile')).length, 0, 'ドラッグで開いてはいけない');
}));

test('ドラッグでお気に入りへ入れる・外す', () => withApp({}, async a => {
  await a.ready();
  await drag(a, 'メモ', '台帳', false);
  await waitFor(async () => (await a.br.call('__settings')).pinned.some(p => p.endsWith('メモ.txt')), 3000, 'お気に入りへ');
  assert.ok(a.tile('メモ').classList.contains('fav'));
  await drag(a, 'メモ', '資料', false);
  await waitFor(async () => !(await a.br.call('__settings')).pinned.some(p => p.endsWith('メモ.txt')), 3000, 'お気に入りから外す');
}));

test('ドラッグ中: つかんだカードがその場所へ動いて見える → Esc で元に戻り、保存しない', () => withApp({}, async a => {
  await a.ready();
  const main = () => [...a.doc.querySelectorAll('.main-grid .tile-name')].map(e => e.textContent);
  const m0 = main();
  const src = a.tile(m0[0]), dst = a.tile(m0[2]);
  rect(src, 0); rect(dst, 300);
  const down = new a.win.MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 });
  src.dispatchEvent(down);
  if (!a.win.eval('drag')) new a.win.Function('event', src.getAttribute('onpointerdown')).call(src, down);
  a.win.__hit = dst;
  a.doc.dispatchEvent(new a.win.MouseEvent('pointermove', { bubbles: true, clientX: 320, clientY: 20 }));
  a.doc.dispatchEvent(new a.win.MouseEvent('pointermove', { bubbles: true, clientX: 321, clientY: 21 }));
  assert.deepEqual(main().slice(0, 3), [m0[1], m0[2], m0[0]], '落とす前から並びが見える');
  assert.ok(a.tile(m0[0]).classList.contains('drag-src'));
  a.win.__hit = null;
  a.doc.dispatchEvent(new a.win.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  assert.deepEqual(main(), m0, 'Esc で元の並び');
  await sleep(300);
  assert.deepEqual(await order(a), []);
}));

test('ドラッグ: お気に入りが 1 枚だけのとき、持ち出してから空いたお気に入りへ戻すと、お気に入りのまま', () => withApp({}, async a => {
  await a.ready();
  await a.ctx('経費アプリ', 'お気に入り切り替え');                          // お気に入りを 台帳 の 1 枚だけに
  await waitFor(() => !a.tile('経費アプリ').classList.contains('fav'), 3000, '1 枚に');
  const src = a.tile('台帳'), other = a.tile('メモ');
  rect(src, 0); rect(other, 300);
  const down = new a.win.MouseEvent('pointerdown', { bubbles: true, button: 0, clientX: 10, clientY: 10 });
  src.dispatchEvent(down);
  if (!a.win.eval('drag')) new a.win.Function('event', src.getAttribute('onpointerdown')).call(src, down);
  a.win.__hit = other;                                                       // 下の一覧へ持ち出す
  a.doc.dispatchEvent(new a.win.MouseEvent('pointermove', { bubbles: true, clientX: 320, clientY: 20 }));
  const fav = a.$('#grid .fav-grid');
  assert.ok(fav, 'お気に入りの区切りは残っている');
  assert.equal(fav.querySelectorAll('.tile').length, 0);
  assert.equal(a.$('.drag-hint').textContent, 'お気に入りから外す');
  a.win.__hit = fav;                                                         // 空いたお気に入りへ戻す
  a.doc.dispatchEvent(new a.win.MouseEvent('pointermove', { bubbles: true, clientX: 30, clientY: 30 }));
  assert.equal(fav.querySelectorAll('.tile').length, 1, '戻せる');
  a.doc.dispatchEvent(new a.win.MouseEvent('pointerup', { bubbles: true, clientX: 30, clientY: 30 }));
  a.win.__hit = null;
  await sleep(400);
  assert.ok(a.tile('台帳').classList.contains('fav'));
  assert.ok((await a.br.call('__settings')).pinned.some(p => p.endsWith('台帳.xlsx')), 'お気に入りのまま保存');
}));

test('コピー: クリップボードが使えないときは「コピーできませんでした」と出す', () => withApp({}, async a => {
  await a.ready();
  a.win.navigator.clipboard.writeText = async () => { throw new Error('denied'); };
  a.doc.execCommand = () => false;
  await a.ctx('経費アプリ', 'URLをコピー');
  await waitFor(() => /コピーできませんでした/.test(a.toast()), 2000, '失敗の表示');
  a.doc.execCommand = () => true;                                            // 昔ながらの方法でコピーできたとき
  await a.ctx('経費アプリ', 'URLをコピー');
  await waitFor(() => /コピーしました/.test(a.toast()), 2000, '成功の表示');
}));

test('右クリック: 左へ / 右へ / 先頭へ / 最後へ', () => withApp({}, async a => {
  await a.ready();
  const sec = () => [...a.doc.querySelectorAll('.main-grid .tile-name')].map(e => e.textContent);
  const s0 = sec();
  await a.ctx(s0[1], '右へ');
  await waitFor(() => sec()[2] === s0[1], 3000, '右へ');
  await a.ctx(s0[1], '先頭へ');
  await waitFor(() => sec()[0] === s0[1], 3000, '先頭へ');
  await a.ctx(s0[1], '最後へ');
  await waitFor(() => sec().at(-1) === s0[1], 3000, '最後へ');
  await a.ctx(s0[1], '左へ');
  await waitFor(() => sec().at(-2) === s0[1], 3000, '左へ');
  await a.ctx(sec()[0], '左へ');
  assert.match(a.toast(), /もう先頭/);
  await waitFor(async () => (await order(a)).length >= 6, 3000, '保存');
}));

test('お気に入り切り替え（右クリック）', () => withApp({}, async a => {
  await a.ready();
  await a.ctx('請求書', 'お気に入り切り替え');
  await waitFor(() => a.tile('請求書').classList.contains('fav'), 3000, '★');
  assert.ok((await a.br.call('__settings')).pinned.some(p => p.endsWith('請求書.pdf')));
}));

// ── 種類・追加・外す・名前 ───────────────────────────────────────────────────
test('種類を変える: Webアプリを「アプリ」に（Web 印・絞り込み）→ 自動に戻す', () => withApp({}, async a => {
  await a.ready();
  await a.ctx('社内ポータル', '種類を変える');
  assert.ok(a.shown('kind-dlg'));
  a.click(a.btn('#kind-btns', 'アプリ'));
  await waitFor(() => a.tile('社内ポータル')?.querySelector('.tile-badge')?.textContent === 'Web', 3000, 'Web 印');
  a.click(a.$('.chip[data-f="app"]'));
  assert.ok(a.names().includes('社内ポータル'));
  a.click(a.$('.chip[data-f="web"]'));
  assert.ok(!a.names().includes('社内ポータル'));
  a.click(a.$('.chip[data-f="all"]'));
  assert.equal((await a.br.call('__settings')).kinds['https://portal.example/'], 'app');
  await a.ctx('社内ポータル', '種類を変える');
  a.click(a.$('#kind-auto'));
  await waitFor(async () => !(await a.br.call('__settings')).kinds['https://portal.example/'], 3000, '自動に戻す');
}));

test('追加: 引用符つきで貼ったパス・URL・見つからないパス', () => withApp({}, async a => {
  await a.ready();
  const info = await a.br.call('__info');
  a.click(a.btn('.search-row', '追加'));
  assert.ok(a.shown('add-dlg'));
  a.$('#add-path').value = `"${info.other}\\見積書.xlsx"`;
  a.click(a.btn('#add-dlg', '追加'));
  await waitFor(() => a.tile('見積書'), 3000, '追加したカード');
  assert.ok(!a.shown('add-dlg'));
  a.click(a.btn('.search-row', '追加'));
  a.$('#add-label').value = '勤怠';
  a.$('#add-path').value = 'https://kintai.example/';
  a.$('#add-kind').value = 'app';
  a.click(a.btn('#add-dlg', '追加'));
  await waitFor(() => a.tile('勤怠')?.querySelector('.tile-badge')?.textContent === 'Web', 3000, 'Webアプリ');
  a.click(a.btn('.search-row', '追加'));
  a.$('#add-path').value = 'C:\\無い\\x.xlsx';
  a.click(a.btn('#add-dlg', '追加'));
  await waitFor(() => /見つかりません/.test(a.toast()), 3000, 'エラー表示');
  assert.ok(a.shown('add-dlg'));
}));

test('追加: 参照…（ファイル選択は偽物）', () => withApp({}, async a => {
  await a.ready();
  const info = await a.br.call('__info');
  await a.br.call('__set', [{ dialog: info.other + '\\見積書.xlsx' }]);
  a.click(a.btn('.search-row', '追加'));
  a.click(a.$('#add-dlg button[title="ファイルを参照"]'));
  await waitFor(() => a.$('#add-path').value.endsWith('見積書.xlsx'), 3000, '参照');
  assert.equal(a.$('#add-label').value, '見積書');
  await a.br.call('__set', [{ dialog: info.other }]);
  a.$('#add-label').value = '';
  a.click(a.$('#add-dlg button[title="フォルダを参照"]'));
  await waitFor(() => a.$('#add-path').value === info.other, 3000, 'フォルダ参照');
  a.click(a.btn('#add-dlg', '追加'));
  await waitFor(() => a.tile('ほか'), 3000, 'フォルダのカード');
  a.click(a.$('.chip[data-f="dir"]'));
  assert.ok(a.names().includes('ほか'));
}));

test('ランチャーから外す（ファイルは残る）→ 設定から戻す', () => withApp({}, async a => {
  await a.ready();
  const info = await a.br.call('__info');
  await a.ctx('メモ', 'ランチャーから外す');
  await waitFor(() => !a.tile('メモ'), 3000, '外す');
  assert.match(a.toast(), /ファイルはそのまま/);
  assert.equal(await a.br.call('__exists', [info.desk + '\\メモ.txt']), true);
  assert.deepEqual((await a.br.call('__settings')).hidden_desktop, [info.desk + '\\メモ.txt']);
  await a.ctx('社内ポータル', 'ランチャーから外す');
  await waitFor(() => !a.tile('社内ポータル'), 3000, '追加したものを外す');
  a.click(a.$('button[title="設定"]'));
  await waitFor(() => a.shown('settings-dlg'), 3000, '設定');
  assert.match(a.$('#hidden-list').textContent, /メモ/);
  a.click(a.btn('#hidden-list', '戻す'));
  await waitFor(() => a.tile('メモ'), 3000, '戻す');
}));

test('名前を変える（表示名だけ・ファイル名はそのまま）', () => withApp({}, async a => {
  await a.ready();
  const info = await a.br.call('__info');
  await a.ctx('請求書', '名前を変える');
  assert.ok(a.shown('ren-dlg'));
  assert.equal(a.$('#ren-input').value, '請求書');
  a.$('#ren-input').value = '11月の請求書';
  a.click(a.btn('#ren-dlg', '変える'));
  await waitFor(() => a.tile('11月の請求書'), 3000, '新しい名前');
  assert.equal(await a.br.call('__exists', [info.desk + '\\請求書.pdf']), true);
  assert.equal(JSON.parse(await a.br.call('get_items')).find(i => i.path.endsWith('請求書.pdf')).label, '11月の請求書');
}));

// ── タイマー・記録 ──────────────────────────────────────────────────────────
test('タイマー: 開始→経過表示→メモつきで停止→記録の表示・棒グラフ・直す・消す', () => withApp({}, async a => {
  await a.ready();
  a.$('#task-input').value = '企画書';
  a.click(a.$('#dial-btn'));
  await waitFor(() => a.$('#dial-btn').textContent === '■', 3000, '開始');
  assert.equal(a.$('#timer-task-name').textContent, '企画書');
  assert.equal((await a.br.call('__records'))[0]['終了'], '');          // 開始した時点で書かれる
  assert.equal(a.$('#recents option').value, '企画書');
  a.click(a.$('#dial-btn'));                                           // 計測中にもう 1 つは始まらない（停止になる）
  await waitFor(() => a.$('#dial-btn').textContent === '▶', 3000, '停止');
  a.$('#task-input').value = '会議';
  a.click(a.$('#dial-btn'));
  await waitFor(() => a.$('#dial-btn').textContent === '■', 3000, '開始2');
  await waitFor(() => /^0:0[1-9]$/.test(a.$('#timer-display').textContent), 4000, '経過時間の表示');
  a.$('#memo-input').value = '定例';
  a.click(a.$('#dial-btn'));
  await waitFor(() => a.$('#dial-btn').textContent === '▶', 3000, '停止2');
  const recs = await a.br.call('__records');
  assert.equal(recs.length, 2);
  assert.equal(recs[1]['メモ'], '定例');
  assert.equal(a.$('#memo-input').value, '');
  // 記録
  a.click(a.btn('.action-row', '記録'));
  await waitFor(() => a.shown('rec-dlg'), 3000, '記録');
  assert.equal(a.$$('#rec-body tr[data-i]').length, 2);
  assert.equal(a.$$('#rec-bars .bar-row').length, 2);
  a.click(a.$$('#rec-body tr[data-i]')[0].querySelector('button[title="直す"]'));
  assert.ok(a.shown('red-dlg'));
  a.$('#red-task').value = '企画書（初稿）';
  a.$('#red-memo').value = '半分まで';
  a.click(a.btn('#red-dlg', '保存'));
  await waitFor(async () => (await a.br.call('__records'))[0]['タスク'] === '企画書（初稿）', 3000, '直す');
  assert.equal((await a.br.call('__records'))[0]['メモ'], '半分まで');
  await waitFor(() => /企画書（初稿）/.test(a.$('#rec-body').textContent), 3000, '表示更新');
  a.click(a.$$('#rec-body tr[data-i]')[1].querySelector('button[title="消す"]'));
  await waitFor(() => a.shown('cf-dlg'), 3000, '確認');
  a.click(a.$('#cf-no'));
  assert.equal((await a.br.call('__records')).length, 2);
  a.click(a.$$('#rec-body tr[data-i]')[1].querySelector('button[title="消す"]'));
  await waitFor(() => a.shown('cf-dlg'), 3000, '確認2');
  a.click(a.$('#cf-yes'));
  await waitFor(async () => (await a.br.call('__records')).length === 1, 3000, '消す');
}));

test('記録: 開始・終了の時刻を直すと、分と今日の合計が計算し直される', () => withApp({}, async a => {
  await a.ready();
  await a.br.call('__write_records', [[
    { '開始': '09:00:00', '終了': '10:00:00', '分': '60', 'タスク': '企画書', 'メモ': '' },
    { '開始': '10:00:00', '終了': '10:30:00', '分': '30', 'タスク': '会議', 'メモ': '' }]]);
  a.click(a.btn('.action-row', '記録'));
  await waitFor(() => a.shown('rec-dlg') && /90分/.test(a.$('#rec-total').textContent), 3000, '記録');
  a.click(a.$$('#rec-body tr[data-i]')[0].querySelector('button[title="直す"]'));
  assert.equal(a.$('#red-start').value, '09:00:00');
  assert.equal(a.$('#red-end').value, '10:00:00');
  a.$('#red-start').value = '08:30:00';
  a.$('#red-end').value = '10:15:00';
  a.$('#red-end').dispatchEvent(new a.win.Event('input', { bubbles: true }));
  assert.match(a.$('#red-time').textContent, /作業時間 105分（いまは 60分）/);
  a.$('#red-end').value = '08:00:00';
  a.$('#red-end').dispatchEvent(new a.win.Event('input', { bubbles: true }));
  assert.match(a.$('#red-time').textContent, /開始より後/);
  a.click(a.btn('#red-dlg', '保存'));                                   // だめな時刻は保存されない
  await waitFor(() => /開始より後/.test(a.toast()), 3000, 'エラー');
  assert.equal((await a.br.call('__records'))[0]['分'], '60');
  a.$('#red-end').value = '10:15:00';
  a.click(a.btn('#red-dlg', '保存'));
  await waitFor(async () => (await a.br.call('__records'))[0]['分'] === '105', 3000, '保存');
  const r = (await a.br.call('__records'))[0];
  assert.equal(r['開始'], '08:30:00'); assert.equal(r['終了'], '10:15:00');
  await waitFor(() => /135分/.test(a.$('#rec-total').textContent), 3000, '合計の表示');
  await waitFor(() => a.$('#total-min').textContent === '135分', 3000, '今日合計');
  assert.match(a.$('#rec-body').textContent, /105/);
}));

// ── 日報 ────────────────────────────────────────────────────────────────────
test('日報: 作成中…→保存→ファイルを開く→もう一度押すと上書き確認→失敗時は要約だけ', () => withApp({}, async a => {
  await a.ready();
  const info = await a.br.call('__info');
  a.$('#task-input').value = '企画書';
  a.click(a.$('#dial-btn'));
  await waitFor(() => a.$('#dial-btn').textContent === '■', 3000, '開始');
  a.click(a.$('#dial-btn'));
  await waitFor(() => a.$('#dial-btn').textContent === '▶', 3000, '停止');
  await a.br.call('__clear_calls');
  a.click(a.$('#nip-btn'));
  await waitFor(() => a.$('#nip-btn').textContent.includes('作成中'), 3000, '作成中…');
  assert.equal(a.$('#nip-btn').disabled, true);
  await waitFor(() => a.shown('nip-dlg'), 8000, '日報ダイアログ');
  assert.match(a.$('#nip-body').value, /Claude が書いた日報の本文/);
  assert.match(a.$('#nip-body').value, /企画書/);
  assert.match(a.$('#nip-info').textContent, /_日報\.md/);
  assert.equal(a.$('#nip-btn').disabled, false);
  const sf = await a.calls('startfile');
  assert.deepEqual(sf.map(c => c.args[0]), [info.nippo]);
  assert.equal((await a.calls('claude')).length, 1);
  a.click(a.btn('#nip-dlg', 'コピー'));
  await waitFor(() => a.win.__clip && a.win.__clip.includes('日報'), 2000, 'コピー');
  a.click(a.btn('#nip-dlg', '閉じる'));
  // もう一度 → 上書きの確認 → やめる
  a.click(a.$('#nip-btn'));
  await waitFor(() => a.shown('cf-dlg'), 3000, '上書き確認');
  assert.match(a.$('#cf-msg').textContent, /_日報\.md/);
  a.click(a.$('#cf-no'));
  await sleep(300);
  assert.equal((await a.calls('claude')).length, 1);
  // claude が失敗 → 要約だけ保存
  await a.br.call('__set', [{ claude: 'fail' }]);
  a.click(a.$('#nip-btn'));
  await waitFor(() => a.shown('cf-dlg'), 3000, '上書き確認2');
  a.click(a.$('#cf-yes'));
  await waitFor(() => a.shown('nip-dlg') && /⚠/.test(a.$('#nip-info').textContent), 8000, '失敗時');
  assert.match(a.$('#nip-body').value, /生成失敗/);
  assert.match(await a.br.call('__read', [info.nippo]), /企画書/);
}));

// ── リンク先（右クリック） ─────────────────────────────────────────────────
test('右クリック: URL・パスをコピー／リンク先を確認・編集（追加したものだけ編集できる）', () => withApp({}, async a => {
  await a.ready();
  await a.ctx('経費アプリ', 'URLをコピー');
  await waitFor(() => a.win.__clip === 'https://keihi.example/', 2000, 'URL のコピー');
  a.tile('台帳').dispatchEvent(new a.win.MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 5, clientY: 5 }));
  assert.match(a.$('#ctx-path').title, /台帳\.xlsx$/);                 // メニューの頭に場所が出る
  a.click([...a.doc.querySelectorAll('#ctx .ctx-i')].find(e => e.textContent.includes('パスをコピー')));
  await waitFor(() => /台帳\.xlsx$/.test(a.win.__clip || ''), 2000, 'パスのコピー');
  // デスクトップのものは確認とコピーだけ
  await a.ctx('台帳', 'リンク先を確認');
  await waitFor(() => a.shown('path-dlg'), 3000, 'リンク先');
  assert.match(a.$('#pi-path').value, /台帳\.xlsx$/);
  assert.equal(a.$('#pi-path').readOnly, true);
  assert.equal(a.$('#pi-save').style.display, 'none');
  a.click(a.btn('#path-dlg', '閉じる'));
  // 追加したものは書きかえられる（お気に入りはそのまま）
  await a.ctx('経費アプリ', 'リンク先を確認');
  await waitFor(() => a.shown('path-dlg') && a.$('#pi-path').value === 'https://keihi.example/', 3000, 'リンク先2');
  assert.equal(a.$('#pi-path').readOnly, false);
  assert.equal(a.$('#pi-save').disabled, true);
  a.type('#pi-path', 'https://keihi.example/v2');
  assert.equal(a.$('#pi-save').disabled, false);
  a.click(a.$('#pi-save'));
  await waitFor(async () => (await a.br.call('__settings')).custom_items.some(i => i.path === 'https://keihi.example/v2'), 3000, '保存');
  const s = await a.br.call('__settings');
  assert.ok(s.pinned.includes('https://keihi.example/v2') && !s.pinned.includes('https://keihi.example/'));
  await waitFor(() => a.tile('経費アプリ')?.dataset.p === 'https://keihi.example/v2', 3000, 'カードの更新');
  assert.ok(a.tile('経費アプリ').classList.contains('fav'));
  a.click(a.tile('経費アプリ'));
  await waitFor(async () => (await a.calls('browser')).some(c => c.args[0] === 'https://keihi.example/v2'), 3000, '新しい URL で開く');
}));

// ── 設定 ────────────────────────────────────────────────────────────────────
test('設定: ホットキー（間違いは表示）・自動起動・スタートメニュー・終了', () => withApp({}, async a => {
  await a.ready();
  const info = await a.br.call('__info');
  assert.match(a.$('#hotkey-footer').textContent, /<ctrl>\+<shift>\+<space>/);
  a.click(a.$('button[title="設定"]'));
  await waitFor(() => a.shown('settings-dlg'), 3000, '設定');
  assert.equal(a.$('#hotkey-input').value, '<ctrl>+<shift>+<space>');
  assert.match(a.$('#hotkey-status').textContent, /有効/);
  a.$('#hotkey-input').value = '<ctrl>+<nokey>';
  a.click(a.btn('#settings-dlg', 'ホットキーを保存'));
  await waitFor(() => /⚠/.test(a.toast()), 3000, 'ホットキーの間違い');
  a.$('#hotkey-input').value = '<ctrl>+<alt>+k';
  a.click(a.btn('#settings-dlg', 'ホットキーを保存'));
  await waitFor(() => /変更しました/.test(a.toast()), 3000, 'ホットキー保存');
  assert.equal((await a.br.call('__settings')).hotkey, '<ctrl>+<alt>+k');
  await waitFor(() => /<ctrl>\+<alt>\+k/.test(a.$('#hotkey-footer').textContent), 5000, 'フッター更新');
  // 自動起動
  const chk = a.$('#startup-chk');
  chk.checked = true; chk.dispatchEvent(new a.win.Event('change', { bubbles: true }));
  await waitFor(() => a.br.call('__exists', [info.startup_lnk]), 3000, '自動起動オン');
  assert.equal((await a.br.call('__settings')).startup, true);
  chk.checked = false; chk.dispatchEvent(new a.win.Event('change', { bubbles: true }));
  await waitFor(async () => !(await a.br.call('__exists', [info.startup_lnk])), 3000, '自動起動オフ');
  // スタートメニュー
  a.click(a.btn('#settings-dlg', 'スタートメニュー'));
  await waitFor(async () => (await a.calls('lnk')).some(c => c.args[0].endsWith('Programs\\デスクトップランチャー.lnk')), 3000, 'スタートメニュー');
  // 終了
  a.click(a.$('#quit-btn'));
  await waitFor(async () => (await a.calls('quit')).length === 1, 3000, '終了');
  assert.equal((await a.calls('quit'))[0].args[0], 'ui');
}));

// ── 着せ替え ────────────────────────────────────────────────────────────────
const themeOf = a => a.doc.documentElement.dataset.theme;
const cards = a => a.$$('#th-grid .th-card').map(c => c.dataset.t);

test('着せ替え: 🎨 から選ぶとその場で切り替わり、保存され、次の起動もその見た目で開く', () => withApp({ themed: true }, async a => {
  await a.ready();
  assert.equal(themeOf(a), 'standard');
  assert.equal(a.$('#theme-status').textContent, '');
  a.click(a.$('#theme-btn'));
  assert.ok(a.shown('theme-dlg'));
  assert.deepEqual(cards(a), ['standard', 'cockpit', 'xmas', 'edo']);
  assert.equal(a.$('#th-grid .th-card.on').dataset.t, 'standard');
  assert.equal(a.$$('#th-grid .th-card svg').length, 4);                    // 見本の絵

  a.click(a.$('#th-grid .th-card[data-t="cockpit"]'));
  assert.equal(themeOf(a), 'cockpit');                                      // 返事を待たずに切り替わる
  await waitFor(async () => (await a.br.call('__settings')).theme === 'cockpit', 3000, '保存');
  assert.equal(a.$('#th-grid .th-card.on').dataset.t, 'cockpit');
  await waitFor(() => /^LCL \d\d:\d\d:\d\d/.test(a.$('#theme-status').textContent), 3000, '時計');
  // 着せ替えの CSS が時計を描けるように、いまの時・分と経過秒を渡している
  const rootVar = n => a.doc.documentElement.style.getPropertyValue(n).trim();
  assert.equal(rootVar('--h'), String(new Date().getHours()));
  assert.match(rootVar('--m'), /^([0-9]|[1-5][0-9])$/);
  assert.equal(rootVar('--el'), '0');

  a.click(a.$('#th-grid .th-card[data-t="xmas"]'));
  assert.equal(themeOf(a), 'xmas');
  assert.ok(a.$('#scene .xm-lights') && a.$('#scene .xm-snow'), '雪と電飾');
  assert.match(a.$('#theme-status').textContent, /クリスマス|よいお年を/);

  a.click(a.$('#th-grid .th-card[data-t="edo"]'));
  assert.equal(themeOf(a), 'edo');
  assert.equal(a.$('#scene').children.length, 0);                           // 前の着せ替えの絵は片付く
  assert.match(a.$('#theme-status').textContent, /^(睦月|如月|弥生|卯月|皐月|水無月|文月|葉月|長月|神無月|霜月|師走) .+日 ・ .の刻$/);
  await waitFor(async () => (await a.br.call('__settings')).theme === 'edo', 3000, '保存2');
  assert.match(await a.br.call('__page'), /<html lang="ja" data-theme="edo">/);   // 次の起動

  // タイマーの動きが着せ替えに伝わる（計器の点灯・電飾の速さなど）
  a.click(a.btn('#theme-dlg', '閉じる'));
  assert.ok(!a.shown('theme-dlg'));
  a.click(a.$('#dial-btn'));
  await waitFor(() => a.doc.documentElement.classList.contains('timer-on'), 3000, '動作中の印');
  a.click(a.$('#dial-btn'));
  await waitFor(() => !a.doc.documentElement.classList.contains('timer-on'), 3000, '停止の印');

  // カードの柄の番号は、並べ替えても変わらないようにパスから決まる
  const v = Object.fromEntries(a.tiles().map(t => [t.dataset.p, t.dataset.v]));
  assert.ok(Object.values(v).every(x => /^[0-7]$/.test(x)));
  await a.ctx(a.names().at(-1), '先頭へ');
  await waitFor(async () => ((await a.br.call('__settings')).order || []).length > 0, 3000, '並べ替え');
  assert.deepEqual(Object.fromEntries(a.tiles().map(t => [t.dataset.p, t.dataset.v])), v);
}));

test('着せ替え: 保存してある着せ替えで起動する・保存できないときは元に戻す', () => withApp({ themed: 'xmas' }, async a => {
  assert.equal(themeOf(a), 'xmas');                                         // 初期化の前から（色がちらつかない）
  await a.ready();
  assert.equal(themeOf(a), 'standard');                                     // 設定は standard なので、設定のほうに合わせる
  await a.br.call('set_theme', ['cockpit']);
  await a.win.pickTheme('nazo');                                            // 知らない名前は保存されない
  assert.match(a.toast(), /知らない着せ替え/);
  assert.equal(themeOf(a), 'standard');
  assert.equal((await a.br.call('__settings')).theme, 'cockpit');
}));

test('着せ替え: 部品が無くても（ui/index.html だけでも）スタンダードで動く', () => withApp({}, async a => {
  await a.ready();
  assert.equal(themeOf(a), 'standard');
  a.click(a.$('#theme-btn'));
  assert.deepEqual(cards(a), ['standard']);
  await a.br.call('set_theme', ['edo']);                                    // 設定は edo でも、部品が無ければ標準
  a.win.applyTheme('edo');
  assert.equal(themeOf(a), 'standard');
}));

// ── 持ち主の設定のコピーで（持ち主のパソコンだけ） ─────────────────────────────
const COPY = process.env.LAUNCHER_SETTINGS_COPY;
test('本物のデスクトップ（読むだけ）＋設定のコピーで: 起動・検索・絞り込み・並べ替え', { skip: !COPY && 'LAUNCHER_SETTINGS_COPY なし' }, () =>
  withApp({ args: ['real', COPY || ''] }, async a => {
    await a.ready();
    const items = JSON.parse(await a.br.call('get_items'));
    assert.ok(items.length > 10, 'アイテムが少なすぎる: ' + items.length);
    assert.equal(a.tiles().length, items.length);
    assert.ok(a.win.__startup.total < 3000, JSON.stringify(a.win.__startup));
    console.log(`[real] cards=${items.length} startup=${JSON.stringify(a.win.__startup)}`);
    const favs = items.filter(i => i.pinned).length;
    assert.equal(a.$$('.fav-grid .tile').length, favs);
    for (const f of ['app', 'dir', 'file', 'web']) {
      a.click(a.$(`.chip[data-f="${f}"]`));
      assert.equal(a.tiles().length, items.filter(i => i.kind === f).length, f);
    }
    a.click(a.$('.chip[data-f="all"]'));
    const first = items[0].label;
    a.type('#search-input', first);
    assert.ok(a.names().includes(first));
    a.type('#search-input', '');
    const sec = [...a.doc.querySelectorAll('.main-grid .tile-name')].map(e => e.textContent);
    await a.ctx(sec[0], '右へ');
    await waitFor(async () => (await a.br.call('__settings')).order.length > 0, 3000, '並びの保存（コピーにだけ）');
    await waitFor(() => a.$$('.tile .tile-icon img').length > 0, 8000, 'アイコン');
    assert.equal((await a.calls('startfile')).length, 0);
  }));

// ── 更新 ─────────────────────────────────────────────────────────────────────
test('更新: 設定で確認 → 新しい版があれば更新ボタン → 確認して更新係を起動し、ランチャーは閉じる', () => withApp({}, async a => {
  await a.ready();
  await a.win.showSettings();
  await waitFor(() => a.shown('settings-dlg'), 3000, '設定');
  assert.match(a.$('#upd-status').textContent, /まだ更新していません/);
  assert.equal(a.$('#upd-go-btn').style.display, 'none');
  assert.equal(a.$('#upd-back-btn').style.display, 'none');
  a.click(a.$('#upd-check-btn'));
  await waitFor(() => /新しい版があります/.test(a.$('#upd-status').textContent), 3000, '確認');
  assert.match(a.$('#upd-status').textContent, /更新ボタンを追加/);
  assert.equal(a.$('#upd-go-btn').style.display, 'flex');
  a.click(a.$('#upd-go-btn'));
  await waitFor(() => a.shown('cf-dlg'), 3000, '確認の窓');
  assert.ok(!a.shown('settings-dlg'), '確認の窓が設定の後ろに隠れない');
  a.click(a.btn('#cf-dlg', '更新する'));
  const up = await waitFor(async () => (await a.calls('updater'))[0], 3000, '更新係');
  assert.deepEqual(up.args.slice(-2), ['--sha', '0123abcd']);
  await waitFor(async () => (await a.calls('quit')).length, 3000, '終了');
}));

test('更新: 最新ならボタンは出ない・つながらないときは理由を出す', () => withApp({}, async a => {
  await a.ready();
  await a.br.call('__write', [(await a.br.call('__info')).tmp + '/app/data/update_state.json', JSON.stringify({ sha: '0123abcd' })]);
  await a.win.showSettings();
  await waitFor(() => a.shown('settings-dlg'), 3000, '設定');
  a.click(a.$('#upd-check-btn'));
  await waitFor(() => /最新版です/.test(a.$('#upd-status').textContent), 3000, '最新');
  assert.equal(a.$('#upd-go-btn').style.display, 'none');
  await a.br.call('__set', [{ latest: null }]);
  a.click(a.$('#upd-check-btn'));
  await waitFor(() => /インターネット/.test(a.$('#upd-status').textContent), 3000, 'オフライン');
  assert.equal(a.$('#upd-go-btn').style.display, 'none');
}));

test('更新: 前回の更新の結果を起動のあとに一度だけ知らせる', async () => {
  await withApp({}, async a => {
    await a.ready();
    // 起動時の結果表示は、結果ファイルがあるときだけ。ここでは書いてから知らせ役を直接呼ぶ
    await a.br.call('__write', [(await a.br.call('__info')).tmp + '/app/data/update_result.json',
      JSON.stringify({ ok: false, message: '新しい版がうまく起動しなかったので、元の版に戻しました' })]);
    await a.win.showUpdateResult();
    assert.match(a.toast(), /元の版に戻しました/);
    assert.deepEqual(await a.br.call('get_update_result'), '{}');
  });
});
