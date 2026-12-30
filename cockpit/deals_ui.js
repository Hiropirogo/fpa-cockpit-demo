/* 打ち手の登録と成果の画面。計算はすべて deals.js（Deals）の結果を使い、ここでは表示用の足し引きだけをする。
 * 登録は、この画面を開いている間だけメモリに残る。金額は百万円で持ち、億円で見せる。
 * 成果の基準（登録したときの単価・数量・目標）は、いつも基本ケースの値を円で固定する。成果の額は着地に足さない。
 *
 * 正本は book の1冊だけ。書き換える道は commit だけ。commit は、写しを作って直し、直す前と後を guard で比べ、
 * 決まりに反しなければ差し替える。画面の欄（form・costForm など）は打ちかけの控えで、編集を始めたときの写しを正本とみなさない。
 * 値の正本（付録B8.1）。1つの値は、下の1か所だけに持つ。ほかの場所は、ここを見て表示する。
 *   deals[]            打ち手の登録（会社・取引先、責任者、期限、状態、決裁、割合、製品の行、変更の記録）
 *   frozen[打ち手][製品][期]  固定した値 {r, P, Q, target, otherP, otherT}（円）と、目標が自動で決まった印 auto。足すのは freeze だけ、直すのは「固定した値を直す」だけ
 *   costs[]            費用（名前、条件、付く打ち手 deal（1つだけ。登録したあとは変えない）、見込み latest、予算 budget、実績 actual、計画 plan。月ごと、百万円）
 *                      actual は締めた月も、これから締まる月も、ここだけ。plan を直すのは「固定した計画を直す」だけ。planOpen は、まだ固定していない印（中止の間）
 *   facts              一度でもあった事実。減らない（取り消した合意の中身だけは、決められた訂正で変わる）
 *                      deal[打ち手]{decided, agreed, act}、paid[費用]（発生した）、act[費用]（実績を登録した。締めた月も）、cut[打ち手|行]（取り消した合意の、いまの期間・単価・取り消し月。取り消し月は早まるだけ）
 *   itemAct[会社|取引先|製品][期]  製品の実績 {q, sales, other}（入れた文字のまま）。同じ製品を持つ打ち手は、同じ実績を見る
 *   actLog[]           実績の上書きと消去の記録 {p, item か cost, text}。足すだけ
 *   prevs[ケース]       前回の版で打ち手が足していた額 {mode, text}
 * 入力の途中の値（form・costForm・actDrafts・fixes）は、登録するまで正本に入れない。登録するときは、その欄で持つ項目だけを正本に移す。
 * 計算の結果（result・rec・gapList・overList・customers の試算）は、refresh のたびに正本から作り直す。 */
const DealsUI = (function () {
  'use strict';
  /* 使う機能の切り替えは、ここ1か所だけ。cost＝費用の登録、result＝成果の測定（試し入力・目標・締めた月の実績との比べを含む）。
     false の機能は、欄も文も出さず、費用も実績も0件として計算する。true に戻せば、元の画面と同じになる。
     2つとも true か、2つとも false で使う（片方だけの形は確かめていない） */
  const FEATURES = { cost: false, result: false };
  const withCost = function (a, b) { return FEATURES.cost ? a : b; }, withResult = function (a, b) { return FEATURES.result ? a : b; };
  const STATUS = ['案', '決定', '実行中', '完了', '中止'];
  const WHEN = [['decided', '決裁したら'], ['any_agreed', '1つでも合意したら'], ['item_agreed', 'その製品が合意したら']];
  const ERR = {
    range: '開始月と終了月を見直してください（開始が終了より後になっています）。',
    unknown: '取引先・製品・打ち手のどれかが見つかりません。選び直してください。',
    dup: '同じ取引先・製品・月が、もう別の行に登録されています。月をずらすか、登録済みの打ち手を直してください。',
    price: '合意した単価を、0より大きい円で入れてください。',
    recover: '取り戻す割合は、0〜100%で入れてください。',
    reason: '中止にするときは、理由を入れてください。',
    old_form: '前の形の記録があるため、計算を止めています。',
    type: '合意・決裁などの印が、正しい形で渡っていません。計算を止めています。',
    field: '知らない項目が入っているため、計算を止めています。',
    number: '数字だけで入れてください。円・万円・個などの単位は付けません（「1000-2000」「100万」「1000円」は読めません）。',
    negative: '費用にマイナスは入れられません。支払う額を、0以上で入れてください。返金は、この画面では扱いません。',
    revoked: '合意の取り消しは、合意済みの製品だけに付けられます。',
  };
  const FIELD = { dup: 'customer', recover: 'recover', reason: 'reason' };
  const CSS = `
.du{font-size:16px}
.du h3{margin-top:0}
.du-sub{font-size:14px;color:var(--sub);margin-top:4px}
.du-sum{display:grid;grid-template-columns:minmax(0,1.5fr) minmax(0,1fr);gap:12px;margin-top:10px}
.du-box{border:1px solid var(--line);border-radius:4px;padding:10px 14px;min-width:0}
.du-box.du-try{border:2px dashed var(--text)}
.du-cap{font-size:14px;font-weight:700}
.du-row{display:flex;justify-content:space-between;gap:12px;padding:4px 0;border-bottom:1px solid var(--line)}
.du-row:last-child{border-bottom:0}
.du-row b{white-space:nowrap;font-variant-numeric:tabular-nums}
.du-row.du-main b{font-size:22px}
.du-list{margin-top:12px}
.du-item{border:1px solid var(--line);border-radius:4px;padding:10px 14px;margin-top:8px}
.du-line{display:flex;flex-wrap:wrap;gap:4px 18px;align-items:center}
.du-btn{min-height:44px;padding:0 16px;border:1px solid var(--accent);border-radius:4px;background:var(--panel);color:var(--text);cursor:pointer}
.du-btn.du-go{background:var(--accent);color:var(--on-accent);font-weight:700}
.du-btn:disabled{opacity:.5;cursor:not-allowed}
.du-bar{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px}
.du-form{border:2px solid var(--accent);border-radius:4px;padding:14px;margin-top:12px;min-width:0}
.du-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px 16px}
.du-f{display:flex;flex-direction:column;gap:2px;min-width:0}
.du-f span{font-size:14px;color:var(--sub)}
.du input,.du select{font:inherit;color:var(--text);background:var(--panel);border:1px solid var(--sub);border-radius:4px;min-height:44px;padding:0 8px;width:100%;max-width:100%}
.du input[type=checkbox],.du input[type=radio]{width:22px;height:22px;min-height:22px;flex:none}
.du [aria-invalid=true]{border:3px solid var(--neg)}
.du-check{display:flex;align-items:center;gap:8px;min-height:44px}
.du-prod{border-top:1px solid var(--line);padding:8px 0;margin-top:8px;display:grid;grid-template-columns:minmax(170px,1.3fr) repeat(4,minmax(110px,1fr));gap:6px 12px;align-items:end}
.du-prod.du-off .du-f{display:none}
.du-prod .du-more{grid-column:1/-1;justify-self:start}
.du-err{color:var(--neg);font-weight:700;margin-top:8px}
.du-tag{display:inline-block;border:1px solid var(--text);border-radius:2px;padding:0 8px;font-size:14px;font-weight:700}
.du-tag.du-open{border-style:dashed}
.du-tw{overflow-x:auto;max-width:100%}
.du-warn{border:3px solid var(--text);padding:6px 12px;font-weight:700;margin:8px 0}
.du-sr{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(50%);white-space:nowrap}
.du-fold{grid-column:1/-1;border-top:1px dashed var(--line);margin-top:8px}
.du-fold>summary{min-height:44px;display:flex;align-items:center;cursor:pointer;color:var(--accent);font-weight:700}
.du-fold>summary::before{content:"＋";margin-right:6px}.du-fold[open]>summary::before{content:"−"}
.du td{overflow-wrap:anywhere}
.du ul{margin:8px 0 0;padding:0;list-style:none}
@media (min-width:761px){.du table th,.du table td{white-space:normal;padding:8px}}
@media (max-width:760px){.du .stack td::before{font-size:14px}.du .du-wide{grid-column:1/-1}.du [data-t=agree-row]>td{grid-column:span 3}.du [data-t=agree-row] td::before{white-space:nowrap}.du [data-t=act-table] tr>td{grid-column:span 3}.du-sum{grid-template-columns:minmax(0,1fr)}.du-prod{grid-template-columns:minmax(0,1fr) minmax(0,1fr)}.du-prod>:first-child{grid-column:1/-1}}`;

  function el(tag, attrs, kids) {
    const e = document.createElement(tag);
    Object.keys(attrs || {}).forEach(function (k) {
      const v = attrs[k];
      if (v === null || v === undefined || v === false) return;
      if (k === 'text') e.textContent = String(v);
      else if (k.slice(0, 2) === 'on') e.addEventListener(k.slice(2), v);
      else if (k === 'value') e.value = v;
      else e.setAttribute(k, v === true ? '' : String(v));
    });
    [].concat(kids || []).forEach(function (c) { if (c !== null && c !== undefined && c !== false) e.appendChild(typeof c === 'object' ? c : document.createTextNode(String(c))); });
    return e;
  }
  const clear = function (e) { while (e.firstChild) e.removeChild(e.firstChild); return e; };
  /* 四捨五入は、10進の文字のまま（0.5は絶対値の大きい方へ） */
  function round(v, shift, digits) {
    let s = String(Math.abs(v));
    if (/e/.test(s)) s = Math.abs(v) < 1 ? Math.abs(v).toFixed(20) : BigInt(Math.round(Math.abs(v))).toString();
    const p = s.split('.');
    const whole = p[0].padStart(shift + 1, '0'), frac = p[1] || '';
    const all = whole + frac, point = whole.length - shift;
    const kept = (all.slice(0, point) + all.slice(point).padEnd(digits + 1, '0').slice(0, digits + 1));
    let n = BigInt(kept);
    n = (n + 5n) / 10n;
    const t = n.toString().padStart(digits + 1, '0');
    return digits ? t.slice(0, -digits) + '.' + t.slice(-digits) : t;
  }
  /* 小数の計算で出るごく小さな誤差を消す（百万円の値を、1円の100分の1までにそろえる） */
  const tidy = function (v) { return Math.abs(v) < 1e7 ? Math.round(v * 1e8) / 1e8 : v; };
  /* 指数の形（1e-7）を使わずに書く。受け付けた値は、この形で持ち、そのまま読み直せる */
  const plain = function (v) {
    const m = /^(-?)(\d)(?:\.(\d+))?e([+-]\d+)$/.exec(String(v));
    if (!m) return String(v);
    const d = m[2] + (m[3] || ''), e = Number(m[4]);
    return m[1] + (e < 0 ? '0.' + '0'.repeat(-e - 1) + d : d + '0'.repeat(e - d.length + 1));
  };
  /* 丸めた表示が、実際と食い違って見えないように桁を決める、ただ1つの部品（符号は付けない）。
     marks ＝ 意味のある境目（0、判定の70%、100%、0.5%など）。境目と違う値が、丸めて境目と同じ数字になるなら、違いが見える桁まで増やす */
  const beside = function (v, marks, shift, digits) {
    const a = Math.abs(v), same = function (k) { return [].concat(marks).some(function (m) { const b = Math.abs(m); return (b === 0 ? a > 1e-9 : Math.abs(a - b) > 1e-12 * (a + b)) && round(a, shift, k) === round(b, shift, k); }); };
    let k = digits;
    while (k < 12 && same(k)) k += 1;
    return round(a, shift, k);
  };
  /* 率（%）を書く。決めた桁までで境目と見分けられれば数字、見分けられなければ、境目のどちら側かを言葉で書く
     （−0.00003% のような桁の多い数字を並べない。負の値に「○%未満」は使わない。向きを取り違えるため） */
  const rateWord = function (v, marks, digits, most) {
    const a = Math.abs(v), t = beside(v, marks, 0, digits), long = (t.split('.')[1] || '').length > most;
    if (!long) return { t: t, word: false };
    const m = marks.filter(function (x) { return round(a, 0, most) === round(Math.abs(x), 0, most); })[0];
    return { t: m === 0 ? 'ほぼ0%（' + (v < 0 ? 'マイナス' : 'プラス') + '）' : m + '%' + (a > m ? 'をわずかに超える' : 'にわずかに届かない'), word: true };
  };
  const minus = function (v, t) { return v < 0 && /[1-9]/.test(t) ? '−' : ''; };
  /* 円の額 v を「万円」で。万円で0に見えるときは、円も並べる */
  const manYen = function (v) { if (v === null) return '−'; const t = round(v, 4, 1); return minus(v, t) + t + '万円' + (!/[1-9]/.test(t) && Math.abs(v) > 1e-6 ? '（' + yenWord(v) + '）' : ''); };
  const yenWord = function (v) { const t = beside(v, 0, 0, 2).replace(/\.0+$/, ''); return minus(v, t) + t + '円'; };
  /* 百万円の額 v を「億円」で。0.01億円に届かない額は、万円か円も並べる（0.00億円だけにして、増減を見えなくしない） */
  function yen(v, digits, sign) {
    if (typeof v !== 'number' || !isFinite(v)) return 'データなし';
    v = tidy(v);
    const t = round(v, 2, digits), zero = !/[1-9]/.test(t), one = Math.abs(v) * 1e6;
    if (digits === 2 && one >= 0.005 && one < 1e6 - 0.5) { const m = v < 0 ? '−' : sign ? '＋' : ''; return m + t + '億円（' + m + (one >= 1 ? String(Math.round(one) / 1e4) + '万円' : beside(one, 0, 0, 2) + '円') + '）'; }
    /* 1桁で0.0億円になる額も、向きと万円を並べる（足りないのか上回るのかを消さない） */
    if (digits === 1 && zero && one >= 0.005) { const m = v < 0 ? '−' : sign ? '＋' : ''; return m + t + '億円（' + m + (one >= 1000 ? round(one, 4, 1) + '万円' : beside(one, 0, 0, 2) + '円') + '）'; }
    return (zero ? '' : v < 0 ? '−' : sign ? '＋' : '') + t + '億円';
  }
  /* 数字の欄は、文字の欄にして、ここだけで読む。読めない文字を「空」とみなさない。
     全角の数字と、けた区切りのカンマは読む。マイナスは − ー － ▲ △ と、かっこ書きも読む。読めなければ NaN、空なら null */
  const readNum = function (raw) {
    let t = String(raw === undefined || raw === null ? '' : raw).replace(/[！-～]/g, function (c) { return String.fromCharCode(c.charCodeAt(0) - 0xFEE0); }).replace(/\u3000/g, ' ').trim();
    if (t === '') return null;
    let sign = 1;
    const paren = /^\((.*)\)$/.exec(t);
    if (paren) { t = paren[1].trim(); sign = -1; }
    const head = /^([-+−ー‐‑‒–—―▲△])\s*/.exec(t);
    if (head) { if (paren) return NaN; if (head[1] !== '+') sign = -1; t = t.slice(head[0].length); }
    if (!/^(\d+|\d{1,3}(,\d{3})+)(\.\d*)?$|^\.\d+$/.test(t)) return NaN;
    const v = Number(t.replace(/,/g, ''));
    return isFinite(v) ? (v === 0 ? 0 : sign * v) : NaN;
  };
  /* 入力の桁と上限の表。数を入れる欄は、全部この表と faultOf だけで調べる（設計の付録B8 の表と同じ）。
     dec＝小数の桁、top＝上限（絶対値）、under＝上限ちょうども止める、sign＝マイナスも入れられる */
  const LIMIT = {
    price: { dec: 3, top: 1e6, topText: '1個あたり100万円', least: '単価は0.001円以上' },
    q: { dec: 3, top: 1e8, topText: '1億個', sign: true }, sales: { dec: 2, top: 1e12, under: true, topText: '1兆円未満', sign: true }, alt: { dec: 2, top: 1e12, under: true, topText: '1兆円未満', sign: true },
    man: { dec: 4, top: 1e8, under: true, topText: '1兆円未満', unit: '費用は1円単位（万円で、' }, prev: { dec: 4, top: 1e8, under: true, topText: '1兆円未満', unit: '額は1円単位（万円で、', sign: true }, rate: { dec: 2, top: 100, topText: '100%', sign: true }
  };
  const decimals = function (raw) { const m = /\.(\d*)/.exec(String(raw).replace(/[！-～]/g, function (c) { return String.fromCharCode(c.charCodeAt(0) - 0xFEE0); })); return m ? m[1].replace(/0+$/, '').length : 0; };
  /* 入れた文字そのものを調べる（計算の誤差の許容は使わない）。よければ '' */
  const faultOf = function (raw, kind) {
    const v = readNum(raw), w = LIMIT[kind];
    if (v === null) return '';
    if (v !== v) return ERR.number;
    if (v < 0 && !w.sign && kind !== 'price') return ERR.negative;
    if (decimals(raw) > w.dec) return w.unit ? w.unit + '小数' + w.dec + '桁まで）で入れてください。' : '小数は' + w.dec + '桁までで入れてください' + (w.least ? '（' + w.least + '）' : '') + '。';
    if (kind !== 'rate' && (w.under ? Math.abs(v) >= w.top : Math.abs(v) > w.top)) return '数が大きすぎます（上限は' + w.topText + '）。桁を確かめてください。';
    return '';
  };
  const unread = function (raw) { const v = readNum(raw); return v !== null && v !== v; };      // 何か書いてあるのに、数として読めない
  const tone = function (v) { return Math.abs(v) * 1e6 >= 0.005 ? (v < 0 ? 'neg' : 'pos') : ''; };

  function mount(o) {
    LIMIT.price.top = o.Deals.PRICE.most;                      // 単価の上限は、計算の部品と同じ値
    const root = o.root, data = o.data, Deals = o.Deals, input = data.deals_input, meta = data.deals_meta;
    let gapList = [], overList = [], rowNo = 0;
    const shelf = [];                                    // 「やめる」で閉じた打ちかけ {kind, form, was, name}
    let current = o.getCase ? o.getCase() : '基本', form = null, costForm = null, asking = null, askingCost = null, result = null;
    const copy = function (o) { return JSON.parse(JSON.stringify(o)); };
    let book = { deals: [], costs: [], frozen: {}, itemAct: {}, facts: { deal: {}, paid: {}, act: {}, cut: {}, month: {} }, removed: [], actLog: [], seq: 0, dealNo: 0, costNo: 0 };
    let deals, costs, frozen, itemAct, facts, removed;
    const adopt = function (b) { book = b; deals = b.deals; costs = b.costs; frozen = b.frozen; itemAct = b.itemAct; facts = b.facts; removed = b.removed; };
    adopt(book);
    const n = input.n, names = meta.entities;
    /* 暦の違う会社（中国・メキシコ）の月は、いつも「現地10月（日本の1月）」と両方を書く。どの欄も、月はここで書く */
    const apart = function (e) { return meta.months[e][0] !== meta.months['1000'][0]; };
    const month = function (e, p) { const jp = meta.months['1000'][p - 1]; return apart(e) ? '現地' + meta.months[e][p - 1] + '月（日本の' + jp + '月）' : jp + '月'; };
    let rec = null, balanced = true;
    const prevs = {}, opened = {}, fixes = {}, actDrafts = {}, actPick = {}, tidied = {};   // 実績の打ちかけは、打ち手と月ごとに持つ
    const keyOf = function (d, item) { return d.e + '|' + d.c + '|' + item; };
    /* 開け閉めを覚える折りたたみ */
    const fold = function (key, name, title, kids, more) {
      const box = el('details', Object.assign({ 'class': 'du-fold', 'data-t': name, open: !!opened[key], ontoggle: function () { opened[key] = box.open; } }, more || {}), [el('summary', { text: title })].concat(kids));
      return box;
    };
    const closedOnly = function (m) { const o = {}; Object.keys(m).forEach(function (p) { if (Number(p) <= n) o[p] = m[p]; }); return o; };
    const laterOnly = function (m) { const o = {}; Object.keys(m).forEach(function (p) { if (Number(p) > n) o[p] = m[p]; }); return o; };
    const args = function (ds, cs, kase) { return Object.assign({}, input, data.deals_cases[kase || current], { price_range: [Deals.PRICE.least / 1e6, Deals.PRICE.most / 1e6], deals: ds.map(strip), costs: cs.map(function (c) { return cost(c, kase || current); }) }); };
    /* 見込みが未入力の月：そのケースで見通しに入っている額があるのに、見込みの記録がない月。0円と入れてあれば、0円の見込みとみなす。
       必須の月の検査、仮の印、知らせの文は、全部これを使う */
    const lacking = function (c, kase) {
      const K = data.deals_cases[kase || current].cas.K, out = [];
      if (c.known === 'none') return out;
      let carry = 0;
      for (let p = 1; p <= n; p++) carry += (c.actual[p] || 0) - (c.budget[p] || 0);
      for (let p = n + 1; p <= 12; p++) if (c.latest[p] === undefined && Math.abs((c.budget[p] || 0) + (c.once ? 0 : carry / n * K)) > 1e-9) out.push(p);
      return out;
    };
    /* 計算の入口は、この1つ。見込みが未入力の費用も「額が確かめられない」として渡し、着地か試算を仮にする。不発生の費用は見込みを使わないので、未入力でも仮にしない */
    const run = function (ds, cs, kase) {
      const r = Deals.run(args(ds, cs, kase));
      if (r.provisional) {
        r.provisional = r.provisional.filter(function (id) { const c = inList(cs, id), x = inList(r.costs, id); return !c || c.known === 'unknown' || !x || x.state !== '不発生'; });
        if (!r.provisional.length) delete r.provisional;
      }
      return r;
    };
    /* 仮になるわけ。費用1件について、文にする */
    /* 登録しようとしている内容（cs）で、そのケースに見込みが要る月。不発生なら見込みを使わないので、要らない */
    const lackingIn = function (cs, c, kase) { return costState(run(deals, cs, kase), c) === '不発生' ? [] : lacking(c, kase); };
    const unsureWhy = function (c, kase) {
      const ps = lacking(c, kase);
      return [c.known === 'unknown' ? '見通しに入っている額が未確認' : '', ps.length ? ps.map(function (p) { return month(homeOf(c), p); }).join('・') + 'の見込みが未入力（見通しに入っている額がある月。いまは0円として計算している。払わない月は0を入れる）' : ''].filter(Boolean).join('、');
    };
    const strip = function (d) { return { id: d.id, e: d.e, c: d.c, status: d.status, reason: d.reason, decided: d.decided, recover: d.recover, items: d.items.map(function (t) { return { item: t.item, from: t.from, to: t.to, agreed: t.agreed, price: t.agreed ? t.price : null, revoked: t.agreed && t.revoked ? t.revoked : null, since: t.agreed && t.since ? t.since : null }; }) }; };
    const cost = function (c, kase) { return { id: c.id, deals: [c.deal], items: c.items, when: c.when, once: c.known !== 'none' && !!c.once, latest: c.latest, budget: c.known !== 'none' ? c.budget : {}, actual: c.known !== 'none' ? closedOnly(c.actual) : {}, unconfirmed: c.known === 'unknown' || lacking(c, kase).length > 0 }; };
    const byId = function (id) { return deals.filter(function (d) { return d.id === id; })[0]; };
    const lineOf = function (e, c) { return input.lines.filter(function (l) { return l.e === e && l.c === c; }); };
    const left = function (l) { return l.plan.some(function (r, i) { return i >= n && Math.abs(r[0]) > 1e-9; }); };
    const label = function (d) { return (d.no ? '打ち手' + d.no + '：' : '') + names[d.e] + '・取引先 ' + d.c; };
    const span = function (d, s) { return s.from === s.to ? month(d.e, s.from) : apart(d.e) ? '現地' + meta.months[d.e][s.from - 1] + '月〜' + meta.months[d.e][s.to - 1] + '月（日本の' + meta.months['1000'][s.from - 1] + '月〜' + meta.months['1000'][s.to - 1] + '月）' : month(d.e, s.from) + '〜' + month(d.e, s.to); };
    const costName = function (c) { return '費用' + c.no + '：' + c.name; };
    const yenOf = function (v, k) { const t = beside(v * 1e6, 0, 0, k || 3); return minus(v, t) + (t.indexOf('.') >= 0 ? t.replace(/\.?0+$/, '') : t) + '円'; };                  // 単価。百万円 → 円、小数3桁まで
    /* 丸めない書き方。合意した単価・目標・割合と、変更の記録に使う（8370.001円を8370円と書かない） */
    const exact = function (v) { const w = Math.round(v * 1e9) / 1e9; return (v < 0 ? '−' : '') + plain(Math.abs(w === 0 ? v : w)); };
    const priceOf = function (t) { return (readNum(t.priceText) > 0 ? exact(readNum(t.priceText)) : exact(t.price * 1e6)) + '円'; };
    const rateOf = function (v) { return exact(v * 100) + '%'; };
    const manOf = function (v) { const one = Math.abs(v) * 1e6, t = plain(Math.round(one) / 1e4); return t === '0' && one > 1e-6 ? yenWord(v * 1e6) : minus(v, t) + t + '万円'; };
    const total = function (m) { return Object.keys(m).reduce(function (a, k) { return a + m[k]; }, 0); };
    const uniq = function (xs) { return xs.filter(function (x, i) { return xs.indexOf(x) === i; }); };
    const itemsOf = function (rows) { return uniq(rows.map(function (t) { return t.item; })).join('、'); };
    const rowIn = function (d, t) { return d ? d.items.filter(function (x) { return x.rid === t.rid; })[0] : undefined; };   // 直す前と後で、同じ行を見つける
    /* 見通しに入っている額が未確認の費用があると、着地は仮。all なら試算の費用も見る */
    const isProv = function (r, all) { return (r.provisional || []).some(function (id) { return all || r.costs.some(function (c) { return c.id === id && c.state !== '試算'; }); }); };
    const kari = function (r, all) { return isProv(r, all) ? '（仮）' : ''; };     // 着地を書く所には、必ずこれを付ける
    /* 残りの月の、見通しに入っている額（計算の結果から戻す） */
    const included = function (c, r) { return r.adjust + (r.state === '不発生' ? 0 : total(c.latest)); };
    /* 予算か実績の記録があるか。0円も記録とみなす（「0円と書いた」と「書いていない」を取り違えない） */
    const written = function (c) { return Object.keys(c.budget).length > 0 || Object.keys(closedOnly(c.actual)).length > 0; };
    const signed = function (v) { return (v > 0 ? '＋' : '') + manOf(v); };
    /* 費用の状態ごとの言葉。費用のことを書く所は、全部この表を使う。
       where＝反映先、why＝そこへ入れた（入れない）わけ、kariAt＝未確認のとき仮になる額、saved＝持っている見込みの呼び名、unknown＝「分からない」を選んだときの説明 */
    const STATE = {
      '発生': { where: '着地', why: '', kariAt: '着地', saved: '月ごとの見込み', unknown: '条件を満たして発生しているので、着地に「仮」と付きます。分かっている予算と実績があれば、見込みとの差だけを着地に反映します。なければ、見込みの全額を反映します。' },
      '試算': { where: '試算（条件を満たす前の費用）', why: 'まだ発生していないので、着地には反映していない（着地への影響は0円）。', kariAt: '試算', saved: '月ごとの見込み', unknown: 'まだ発生していないので、試算に「仮」と付きます。分かっている予算と実績があれば、見込みとの差だけを試算に反映します。なければ、見込みの全額を反映します。' },
      '不発生': { where: '着地', why: '不発生になったので、見通しに入っていた分だけを戻した。', kariAt: '着地', saved: '不発生になる前の最新の見込み', unknown: '不発生が確定しているので、見込みは反映しません。見通しに入っていた分があれば、その分だけを着地に戻します。その額が未確認なので、着地に「仮」と付きます。' }
    };
    /* これから締まる月に、試しに入れた費用の実績（0円より大きい）があるのに、発生の条件を満たしていない費用。実際の支払いではないので、決裁や合意は促さない */
    const paidMonths = function (c) { return Object.keys(laterOnly(c.actual)).map(Number).filter(function (p) { return c.actual[p] > 0; }).sort(function (a, b) { return a - b; }); };
    /* 成果の表で、その実績をどう扱ったか。成果の計算の結果から書く */
    const inTable = function (c, ps) {
      const d = byId(c.deal), x = d && inList(costs, c.id) ? measured(d) : null;
      if (!x) return '';
      const put = { used: [], aside: [] };
      x.m.months.filter(function (r) { return ps.indexOf(r.p) >= 0; }).forEach(function (r) { (r.judged && (!c.items || c.items.some(function (k) { return r.items[k] && r.items[k].effect !== null; })) ? put.used : put.aside).push(month(d.e, r.p)); });
      return (put.used.length ? '成果の表では、' + put.used.join('・') + 'の判定に入れています。' : '') + (put.aside.length ? '成果の表では、' + put.aside.join('・') + 'の「判定に入れない費用」に出しています。' : '');
    };
    const conflict = function (c, state) {
      const ps = state === '発生' ? [] : paidMonths(c);
      return ps.length ? '試し入力の費用（' + ps.map(function (p) { return month(homeOf(c), p) + ' ' + manOf(c.actual[p]); }).join('、') + '）があります。発生の条件（' + WHEN.filter(function (w) { return w[0] === c.when; })[0][1] + '）は、満たしていません。いまの状態は「' + state + '」で、この額は着地に入っていません。' + inTable(c, ps) + '試すのをやめるときは、実績を0円に直してください。' : '';
    };
    const stateName = function (c, state) { return state + (conflict(c, state) ? '（試し入力の費用あり）' : ''); };
    /* 実際にいくらを、どこに反映したか。計算の結果（状態と額）からだけ作る */
    const reflect = function (c, r) {
      const w = STATE[r.state], zero = Math.abs(r.adjust) < 1e-9, unsure = (result.provisional || []).indexOf(c.id) >= 0;
      const at = zero && r.state === '不発生' ? '反映先：なし。不発生になったので、着地にも試算にも反映していない（どちらも0円）。' : zero && r.state === '発生' ? '反映先：なし。発生済みだが、着地への影響は0円。' : '反映先：' + w.where + 'に ' + signed(r.adjust) + '。' + w.why;
      return at + (unsure ? unsureWhy(c) + 'なので、' + w.kariAt + 'は仮の額。' : '');
    };
    const knownText = function (c, r) {
      if (!r) return '';
      const why = c.known === 'none' ? '見通しに入っていない費用。' + (written(c) ? '入れてある予算と実績は残していて、着地の計算には使っていない（締めた月の実績は、成果の表には出る）。' : '')
        : c.known === 'unknown' && !written(c) ? '対策なしの見通しに入っている額は未確認で、いまは0円として計算している。'
        : (c.known === 'unknown' ? '見通しに入っているかは未確認で、書いてある予算・実績が入っているとみなしている。' : '') + '対策なしの見通しに入っている額（残りの月の合計、' + current + 'ケース）：' + manOf(included(c, r)) + '。最新の見込み：' + manOf(r.state === '不発生' ? 0 : total(c.latest)) + '。差額：' + signed(r.adjust) + '。' + (c.once ? '一度だけの費用（締めた月の差は続けない）。' : '');
      return reflect(c, r) + why;
    };
    /* 見せた2つの単価から計算しても、同じ割合になる桁（1円より小さい単価は、3桁では足りないことがある） */
    const apart9 = function (g) { let k = 3; const as = function (v) { return Number(round(v * 1e6, 0, k)); }; while (k < 9 && !(as(g.agreed_price) > 0 && Math.abs(as(g.actual_price) / as(g.agreed_price) - 1 - g.gap) < 5e-5)) k += 1; return k; };
    const gapText = function (d, g) { return '製品 ' + g.item + 'の' + month(d.e, g.p) + '：実績 ' + yenOf(g.actual_price, apart9(g)) + '、合意 ' + yenOf(g.agreed_price, apart9(g)) + '（' + (function () { const w = rateWord(g.gap * 100, [0.5, 0], 2, 3); return w.word ? '0.5%をわずかに超えて、合意より' + (g.gap < 0 ? '低い' : '高い') : (g.gap < 0 ? '−' : '＋') + w.t + '%'; })() + '）'; };
    const homeOf = function (c) { const d = byId(c.deal); return d ? d.e : c.home || '1000'; };      // 費用の月は、付いた打ち手の会社の暦で書く
    const moneyList = function (m, e) { const ps = Object.keys(m).map(Number).sort(function (a, b) { return a - b; }); return ps.length ? ps.map(function (p) { return month(e, p) + ' ' + manOf(m[p]); }).join('、') : 'なし'; };
    const surplusText = function (x) { return '同じ取引先で、同じ月に売価が予算を上回る製品が' + x.count + '件、この打ち手の範囲に入っていない（製品 ' + x.items.join('、') + '）。超過している製品を合わせると、試算は小さくなることがある。'; };
    const costScope = function (c) {
      const months = Object.keys(c.latest).map(Number).sort(function (a, b) { return a - b; });
      const res = result && result.costs ? result.costs.filter(function (x) { return x.id === c.id; })[0] : null, none = res && res.state === '不発生';
      return '対象：' + (c.items ? '製品 ' + c.items.join('、') : '付いた打ち手の全製品') + (none ? '。いまの支払いの見込み：0円（不発生）。' + STATE['不発生'].saved + '：' : '。' + STATE['試算'].saved + '：') + (months.length ? months.map(function (p) { return month(homeOf(c), p) + ' ' + manOf(c.latest[p]); }).join('、') : 'なし');
    };
    const gap = function (a, b) { return Math.round((a - b) * 1e6) / 1e6; };       // 引き算の小さな誤差を消す（円の単位）
    /* 一覧の対象。未合意が4製品以上なら、期間ごとに数でまとめ、番号は開いたときに見せる */
    const openItems = function (d) { return d.items.filter(function (s) { return !s.agreed; }); };
    const scopeLine = function (d) {
      const free = openItems(d), box = {};
      if (free.length < 4) return el('p', { 'class': 'du-sub', 'data-t': 'scope', text: '対象：' + scope(d) });
      free.forEach(function (s) { const k = span(d, s); (box[k] = box[k] || []).push(s.item); });
      return el('p', { 'class': 'du-sub', 'data-t': 'scope', text: '対象：' + d.items.filter(function (s) { return s.agreed; }).map(function (s) { return scope({ e: d.e, items: [s] }); }).concat(Object.keys(box).map(function (k) { return '未合意' + uniq(box[k]).length + '製品（' + k + '）'; })).join('、') });
    };
    const scopeFold = function (d) { const free = openItems(d); return free.length < 4 ? null : fold('scope:' + d.id, 'scope-items', '未合意の製品の番号を見る', el('p', { 'class': 'du-sub', text: scope({ e: d.e, items: free }) })); };
    const scope = function (d) { return d.items.map(function (s) { return '製品 ' + s.item + '（' + span(d, s) + '、' + (s.agreed ? '合意済み' + (s.price ? ' ' + priceOf(s) : '') + (s.revoked ? '。' + month(d.e, s.revoked) + 'から合意を取り消し' : '') : '未合意') + '）'; }).join('、'); };
    const pct = function (v) {                           // 小数2桁まで。0でない率を0%、100%未満を100%と書かない
      const s = round(v * 100, 0, 2);
      if (v > 0 && s === '0.00') return '0.01%未満';
      if (v < 1 && s === '100.00') return '99.99%超';
      return s.replace(/\.?0+$/, '') + '%';
    };

    if (!document.getElementById('du-style')) document.head.appendChild(el('style', { id: 'du-style', text: CSS }));
    /* 基準日：締めた月の翌月の1日 */
    const basisDay = (function () { const y = /(\d{4})年度/.exec(meta.closed_label || ''), m = meta.months['1000'][n]; return y ? (Number(y[1]) + (m < 4 ? 1 : 0)) + '-' + String(m).padStart(2, '0') + '-01' : ''; })();
    const basis = (function () { const y = /(\d{4})年度/.exec(meta.closed_label || ''), m = meta.months['1000'][n]; return (y ? (Number(y[1]) + (m < 4 ? 1 : 0)) + '年' : '') + m + '月1日'; })();
    /* 見張りが止めた理由。次に正本が変わるまで見せる */
    const stopBox = el('p', { 'class': 'du-warn', role: 'alert', tabindex: '-1', 'data-t': 'guard-stop', style: 'display:none' });
    const stopped = function (bad) { stopBox.textContent = '登録も削除もしていません。' + bad.join(' '); stopBox.style.display = ''; stopBox.focus(); };
    const live = el('p', { 'class': 'du-sr', role: 'status' });
    const sum = el('div'), prevBox = el('div'), todoBox = el('div'), list = el('div'), formBox = el('div'), costBox = el('div'), example = el('div');
    /* 描き直したあと、キーボードの居場所を近い所に置く。前から順に、押せる・見える所を探す */
    const land = function (box, picks) { for (let i = 0; i < picks.length; i++) { const e = box.querySelector(picks[i]); if (e && !e.disabled && e.getClientRects().length) { e.focus(); return; } } };
    const inResult = function (id, key) { return '[data-t="result-box"][data-id="' + id + '"] ' + (key ? '[data-t="' + key + '"]' : 'summary'); };
    const say = function (t) { live.textContent = t; };
    clear(root).appendChild(el('div', { 'class': 'du', 'data-t': 'deals' }, [
      el('h3', { text: '打ち手を登録して、着地がどう変わるかを見る' }),
      el('p', { 'class': 'du-sub', text: '登録はこの画面を開いている間だけ残ります。会社・取引先・金額はすべて架空。' }),
      live, stopBox, sum, prevBox, todoBox, list, formBox, costBox, example,
      el('p', { 'class': 'du-sub', text: '値上げで注文が減る影響は入っていない。' + withCost('', '値上げにかかる費用も入れていない。') + '公式フォーキャストへの反映案：' + meta.official_note + '。表示は四捨五入のため、合計が合わないことがあります。' }),
      el('p', { 'class': 'du-sub', 'data-t': 'not-here', text: 'この版では扱わないこと：' + withCost('複数の打ち手で共通の費用（1件の打ち手にまとめて登録する）、', '値上げにかかる費用の登録、') + withResult('', '成果の測定（値上げがどれだけ効いたかを、登録のあとに確かめること）、合意した単価を、締めた月の単価と比べること、') + '前倒しの出荷の登録、予算にない製品の登録と承認、反映案の補足の明細の入力、四半期の末に控除の計上の時期の差を突き合わせること、登録を次の締めの版へ引き継ぐこと、担当者の見積もりで足す打ち手。' })
    ]));

    /* 前の形の記録や、画面に読み込めない記録があれば、件名と理由を示して止める。黙って捨てない・額を変えない（付録 BS の7） */
    const olds = Deals.oldForm(input).map(function (x) { return x.name + '：' + x.reason; });
    [['deals', '打ち手'], ['costs', '費用']].forEach(function (x) { if (!olds.length && (input[x[0]] || []).length) olds.push(x[1] + ' ' + input[x[0]].length + '件（' + input[x[0]].map(function (y) { return y.name || y.id; }).join('、') + '）：保存した登録を読み込む仕組みは、この版にはない'); });
    if (olds.length) {
      sum.appendChild(el('div', { 'class': 'du-warn', role: 'alert', 'data-t': 'old-form' }, [el('p', { text: '扱えない記録があるため、読み込みを止めました。記録は変えていません。着地も出していません。' }), el('ul', null, olds.map(function (t) { return el('li', { text: '・' + t }); }))]));
      return { setCase: function () {}, peek: function () { return null; } };
    }

    /* 取引先の一覧。全製品を、これからの月で登録したときの試算の大きい順 */
    const customers = [];
    input.lines.forEach(function (l) {
      if (!customers.some(function (x) { return x.e === l.e && x.c === l.c; })) customers.push({ e: l.e, c: l.c });
    });
    function rank() {
      customers.forEach(function (x) { x.effect = undefined; });
      const ds = customers.filter(function (x) { return input.start[x.e] <= 12; }).map(function (x, i) {
        return { id: 'x' + i, e: x.e, c: x.c, status: '案', reason: '', decided: false, recover: 0.3, items: lineOf(x.e, x.c).filter(left).map(function (l) { return { item: l.item, from: input.start[x.e], to: 12, agreed: false }; }) };
      });
      const r = run(ds, []);
      if (r.errors.length) return;
      r.deals.forEach(function (d, i) { customers.forEach(function (x) { if (x.e === ds[i].e && x.c === ds[i].c) x.effect = d.trial_price; }); });
      customers.sort(function (a, b) { return (b.effect || 0) - (a.effect || 0); });
    }
    /* 消す確認で見せた中身（番号と額） */
    let askSig = '', askSigC = '';
    const askWhat = function () { const d = byId(asking); return d ? [look('deal', d.id), costsOf(d).map(function (c) { return [c.id, look('cost', c.id)]; }), openOf(d, costsOf(d))] : null; };
    const askWhatC = function () { const c = inList(costs, askingCost); return c ? [look('cost', c.id), openOf(null, [c])] : null; };
    /* 確認を開いたまま、どこかの欄に手を入れたら、確認の文をその場で書き直す（入力の場所は動かさない） */
    const freshAsk = function () {
      const again = function (box, name, make) {
        const old = box.querySelector('[data-t="' + name + '"]');
        if (!old) return;
        const now = make();
        now.insertBefore(el('p', { role: 'alert', 'data-t': 'ask-renewed', text: '確認を開いたあとで内容が変わったので、書き直しました。消える内容を、もう一度確かめてください。' }), now.firstChild);
        old.parentNode.insertBefore(now, old); old.remove();
      };
      if (asking && byId(asking) && !holds(askSig, askWhat())) { askSig = JSON.stringify(askWhat()); again(list, 'delete-ask', function () { return askDelete(byId(asking)); }); }
      if (askingCost && inList(costs, askingCost) && !holds(askSigC, askWhatC())) { askSigC = JSON.stringify(askWhatC()); again(costBox, 'delete-cost-ask', function () { return askDeleteCost(inList(costs, askingCost)); }); }
    };
    ['input', 'change', 'click'].forEach(function (k) { root.addEventListener(k, freshAsk); });
    /* 画面の上の帯に渡す結論。登録がなければ null。額は、登録欄と同じ結果・同じ部品（landing）から作る */
    const headline = function () {
      if (result.errors.length || !(deals.length || costs.length)) return null;
      const left = meta.budget - result.after;
      return 'この画面で登録した打ち手を入れた着地（' + current + 'ケース） ' + landing(result) + (landOK(result) ? kari(result) + '（' + (left === 0 ? '予算とちょうど同じ' : left > 0 ? '予算まで あと' + yen(left, 1) : '予算を' + yen(-left, 1) + '上回る') + '）' : '') + '。' + withCost('', '値上げにかかる費用は入れていない。') + '未合意の試算も入れていない。下の3つと会議資料は、登録する前の数字。';
    };
    function refresh() {                                // 正本から、結果と表示を全部作り直す
      stopBox.style.display = 'none'; stopBox.textContent = '';
      if ((asking && !holds(askSig, askWhat())) || (askingCost && !holds(askSigC, askWhatC()))) { if (asking && !holds(askSig, askWhat())) asking = null; if (askingCost && !holds(askSigC, askWhatC())) askingCost = null; stopBox.textContent = '消す確認を開いたあとで、消える内容が変わったので、確認を閉じました。もう一度「消す」を押して、確かめてください。'; stopBox.style.display = ''; }
      sync();
      rank();
      result = run(deals, costs);
      gapList = result.errors.length || !FEATURES.result ? [] : Deals.gaps(args(deals, costs)).gaps || [];
      overList = result.errors.length ? [] : Deals.surplus(args(deals, costs));
      balanced = result.errors.length ? true : Deals.balance(result).ok;
      settle(); drawPrevInput(); drawTodo(); deals.forEach(tidyActs); drawList(); drawForm(); drawCosts();
    }
    /* ==== 正本を書き換える、ただ1つの道 ==== */
    const inList = function (xs, id) { return xs.filter(function (x) { return x.id === id; })[0]; };
    const inForce = function (t, p) { return t.from <= p && p <= t.to && !(t.agreed && t.revoked && p >= t.revoked); };       // その月に効いている行（未合意も含む）
    /* 事実を書き足す。前にあった事実は消さない */
    const stamp = function (b, r, may) {
      const F = b.facts;
      Object.keys(b.itemAct).forEach(function (k) { Object.keys(b.itemAct[k]).forEach(function (p) { F.month['i|' + k + '|' + p] = true; }); });
      b.costs.forEach(function (c) { Object.keys(c.actual).forEach(function (p) { if (Number(p) > n || c.actual[p] !== 0) F.month['c|' + c.id + '|' + p] = true; }); });
      b.costs.forEach(function (c) {
        if (costState(r, c) === '発生') F.paid[c.id] = true;
        if (Object.keys(c.actual).length) F.act[c.id] = true;                                   // 締めた月の実績も、実績に数える
      });
      b.deals.forEach(function (d) {
        const w = F.deal[d.id] || {}, box = b.frozen[d.id] || {};
        const act = b.costs.some(function (c) { return c.deal === d.id && F.act[c.id]; }) || Object.keys(box).some(function (k) { return Object.keys(box[k]).some(function (p) { return (b.itemAct[keyOf(d, k)] || {})[p]; }); });
        const own = !!w.own || b.costs.some(function (c) { return c.deal === d.id && F.act[c.id]; }) || (act && !!may.act && may.act.d === d.id);      // この打ち手の欄から入れた（ほかの打ち手が入れた、同じ製品の実績と分ける）
        F.deal[d.id] = { decided: !!w.decided || !!d.decided, agreed: !!w.agreed || d.items.some(function (t) { return t.agreed; }), act: !!w.act || act, own: own };
        d.items.forEach(function (t) { const k = d.id + '|' + t.rid; if (t.agreed && t.revoked) F.cut[k] = { deal: d.id, rid: t.rid, item: t.item, from: t.from, to: t.to, price: t.price, revoked: t.revoked }; });
      });
    };
    /* 費用の計画を固定する時。費用が発生したかどうかでは決めない（発生は着地の話、計画は成果の目標の話）。
       打ち手が動いている（中止でない）か、その費用の対象の製品の合意が成立したときに、その時の最新の見込みで固定する */
    const planTime = function (d, c) { return d.status !== '中止' || d.items.some(function (t) { return t.agreed && (!c.items || c.items.indexOf(t.item) >= 0); }); };
    const fixPlans = function (b) {
      b.costs.forEach(function (c) { const d = inList(b.deals, c.deal); if (c.planOpen && d && planTime(d, c)) { c.plan = copy(c.latest); c.planOpen = false; } });
    };
    /* 一度でもあった事実（消せない理由）。消す前の案内も、最後の見張りも、これを使う */
    const pastOf = function (w) { return [['decided', '決裁したことがある'], ['agreed', '合意したことがある（取り消した合意も含む）'], ['act', w.own ? '実績（試し入力を含む）を登録したことがある' : '同じ製品の実績（試し入力を含む）が登録されたことがある']].filter(function (x) { return w[x[0]]; }); };
    /* 見張り。登録の前の正本 a と、登録の後の正本 b を比べ、減ったり変わったりした事実を言葉で返す。空なら通す。
       may ＝ この操作で変えてよい所 {deal, cost, act: {d, p}, value: [{d, item, ps, field}], plan: {c, p}, cut: {打ち手|行: 区分}} */
    const guard = function (a, b, r, may) {
      const out = [], F = a.facts, put = function (t) { if (out.indexOf(t) < 0) out.push(t); }, nameD = function (id) { return label(inList(a.deals, id)); };
      /* (1) 発生した費用は、発生したまま */
      Object.keys(F.paid).forEach(function (id) {
        const was = inList(a.costs, id), now = inList(b.costs, id);
        if (!now || now.deal !== was.deal || costState(r, now) !== '発生') put('「' + costName(was) + '」は発生した費用です。支払いが決まっているので、試算や不発生に戻すことも、消すこともできません。払わずに済むときや入れ間違いのときは、最新の見込みを0円に直してください。');
      });
      /* (2) 取り消した事実は消えない。取り消した月から先に、同じ行の合意は効かない。期間と単価は「入力の訂正」でだけ、取り消し月は早めるときだけ変わる */
      Object.keys(F.cut).forEach(function (k) {
        const w = F.cut[k], d = inList(b.deals, w.deal), t = d && d.items.filter(function (x) { return x.rid === w.rid; })[0], o = inList(a.deals, w.deal), name = '製品 ' + w.item + '（' + terms(o, w) + '）は取り消した合意です。', kind = (may.cut || {})[k];
        if (!t || !t.agreed || t.item !== w.item || !t.revoked) put(name + '取り消した記録は消せません。新しい合意は「期間を追加する」で別の行に入れてください。');
        else if (t.revoked > w.revoked) put(name + '取り消しの月は、早めることだけできます。遅くするときは、「期間を追加する」で' + month(o.e, w.revoked) + 'からの新しい行を足してください。');
        else if (((t.from !== w.from || t.to !== w.to || t.price !== w.price) && kind !== 'fix') || (t.revoked !== w.revoked && kind !== 'fix' && kind !== 'change')) put(name + '単価と期間は、「入力の訂正」でだけ直せます。');
      });
      /* (3)(4) 決裁・合意・実績が一度でもあった打ち手と費用は、残る */
      Object.keys(F.deal).forEach(function (id) {
        const w = F.deal[id], g = b.facts.deal[id] || {}, had = pastOf(w);
        if (!inList(a.deals, id)) return;
        if (had.length && !inList(b.deals, id)) put('「' + nameD(id) + '」は、' + had.map(function (x) { return x[1]; }).join('、') + 'ので消せません。やめるときは、状態を「中止」にしてください。');
        else if (had.some(function (x) { return !g[x[0]]; })) put('「' + nameD(id) + '」の、' + had.map(function (x) { return x[1]; }).join('、') + 'という記録は消せません。');
      });
      Object.keys(F.act).forEach(function (id) { const c = inList(a.costs, id); if (c && (!inList(b.costs, id) || !b.facts.act[id])) put('「' + costName(c) + '」は、実績（試し入力を含む）を登録したことがあるので消せません。'); });
      /* (5) 固定した目標と計画は、その項目を直す操作のほかでは変わらない */
      a.deals.forEach(function (d) {
        const box = a.frozen[d.id] || {}, nowD = inList(b.deals, d.id);
        if (!nowD) return;
        Object.keys(box).forEach(function (k) { 
          const hit = Object.keys(box[k]).filter(function (p) { return Object.keys(box[k][p]).some(function (x) {
            const ok = (may.value || []).some(function (v) { return v.d === d.id && v.item === k && v.ps.indexOf(p) >= 0 && (x === v.field || (x === 'auto' && v.field === 'target')); }), n1 = ((b.frozen[d.id] || {})[k] || {})[p];
            return !ok && (!n1 || n1[x] !== box[k][p][x]);
          }); });
          if (hit.length) put('「' + label(d) + '」の製品 ' + k + '（' + hit.map(function (p) { return month(d.e, Number(p)); }).join('・') + '）の、登録したときに固定した値が変わる登録です。固定した値は、「固定した値を直す」でだけ直せます。');
        });
      });
      a.costs.forEach(function (c) {
        const now = inList(b.costs, c.id);
        if (now) for (let p = 1; p <= 12; p++) if (!c.planOpen && c.plan[p] !== now.plan[p] && !(may.plan && may.plan.c === c.id && Number(may.plan.p) === p)) put('「' + costName(c) + '」の固定した計画が変わる登録です。計画は、「固定した計画を直す」でだけ直せます。');
      });
      /* この操作と関係のない打ち手・費用・実績は、1つも変わらない。変更の記録は、足すだけ */
      const same = function (x, y) { return JSON.stringify(x) === JSON.stringify(y); }, kept = function (x, y) { return (x || []).every(function (t, i) { return (y || [])[i] === t; }); };
      a.deals.forEach(function (d) { const y = inList(b.deals, d.id); if ((d.id !== may.deal && !same(d, y)) || (y && !kept(d.history, y.history))) put('「' + label(d) + '」が、この操作と関係なく変わる登録です。'); });
      a.costs.forEach(function (c) {
        const y = inList(b.costs, c.id), own = may.cost === c.id || (y === undefined && c.deal === may.deal), byAct = may.act && c.deal === may.act.d;
        const past = function (z) { return Object.assign({}, z, { actual: null }); }, bare = function (z) { return Object.assign({}, z, { plan: null, planOpen: null }); };
        const settled = c.planOpen && c.deal === may.deal && y && same(bare(c), bare(y));          // 再開・合意で、計画をここで固定した
        if ((!own && !settled && !(byAct && y && same(past(c), past(y))) && !same(c, y)) || (y && (!kept(c.history, y.history) || y.deal !== c.deal))) put('「' + costName(c) + '」が、この操作と関係なく変わる登録です。');
        if (y) for (let p = 1; p <= 12; p++) if (c.actual[p] !== y.actual[p] && !(p > n ? byAct && may.act.p === p : may.cost === c.id)) put('「' + costName(c) + '」の' + month(homeOf(c), p) + 'の実績が、この操作と関係なく変わる登録です。');
      });
      Object.keys(F.month).forEach(function (k) { if (!b.facts.month[k] && !(may.drop && may.drop.indexOf(k) >= 0)) put('実績を登録した月の記録が消える登録です。'); });
      if (!kept(a.actLog.map(function (x) { return x.text; }), b.actLog.map(function (x) { return x.text; }))) put('実績の変更の記録が減る登録です。');
      if (!may.act && !same(a.itemAct, b.itemAct)) put('製品の実績が、この操作と関係なく変わる登録です。');
      return out;
    };
    /* change(写し) は、写しだけを直す。誤りの文を返せば止める。dry なら、確かめるだけで差し替えない */
    const commit = function (change, may, dry) {
      const next = copy(book), said = change(next, may);
      if (typeof said === 'string' && said) return [said];
      const r = run(next.deals, next.costs);
      if (r.errors.length) return uniq(r.errors.map(function (x) { return ERR[x.code]; }));
      fixPlans(next);
      stamp(next, r, may);
      const bad = guard(book, next, r, may);
      if (dry) may.next = next;
      if (!bad.length && !dry) adopt(next);
      return bad;
    };
    const costState = function (r, c) { const x = r && r.costs ? r.costs.filter(function (y) { return y.id === c.id; })[0] : null; return x ? x.state : ''; };
    function row(name, value, key, main, cls) {
      return el('div', { 'class': 'du-row' + (main ? ' du-main' : '') }, [el('span', { text: name }), el('b', { 'data-t': key, 'class': cls || '', style: /^[−＋]?[0-9]/.test(value) ? null : 'white-space:normal;text-align:right;font-size:16px', text: value })]);
    }
    /* ---- 前回の版との差の照合（付録B7） ---- */
    const closeOf = function (p) { return p < 1 ? '前の版' : month('1000', p) + '締め'; };
    const prevHas = function (k) { return k === '基本' && !!(data.previous && data.previous.common); };   // 前回の見通しのデータがあるケース
    /* 前回の版が、どの月まで締めていたか。データにあればそれを使う（同じ月の中での変更、2か月以上まとめて締めた場合も同じ道）。なければ1か月前 */
    const pn = (function () { const v = data.previous && data.previous.n; return typeof v === 'number' && Math.floor(v) === v && v >= 1 && v <= n ? v : n - 1; })();
    const newly = (function () { const ps = []; for (let p = pn + 1; p <= n; p++) ps.push(month('1000', p)); return ps.length ? '新しく締めた月（' + ps.join('・') + '）' : '新しく締めた月（なし。同じ月の中での変更）'; })();
    function previous(kase) {
      const at = kase || current;
      const v = prevs[at] || { mode: 'unknown', text: {} }, months = {};
      let whole = prevHas(at) && v.mode !== 'unknown';
      if (whole) for (let p = pn + 1; p <= 12; p++) {
        const t = v.mode === 'none' ? '0' : (v.text[p] || '').trim();
        const x = readNum(t);
        if (x === null || faultOf(t, 'prev')) whole = false; else months[p] = x / 100;
      }
      return { n: pn, common: prevHas(at) ? data.previous.common : null, by_month: whole ? months : null };
    }
    let told = null; const repaint = {};                  // repaint：開いている下見（form・cost）と、消す確認（ask・askCost）の、着地の書き直し
    function settle() {
      rec = result.errors.length ? null : Deals.reconcile(previous(), result, n);
      drawSum(); drawPrev();
      const line = headline();                              // 帯。同じ中身なら、呼び直さない（打つたびに読み上げない）
      if (o.onChange && (!told || told.result !== result || told.line !== line)) { told = { result: result, line: line }; o.onChange(result, line); }
    }
    /* 前回の額だけが変わったとき。打ちかけの欄は描き直さず、着地の文だけを書き直す */
    const prevChanged = function () { settle(); say(''); Object.keys(repaint).forEach(function (k) { if (repaint[k]) repaint[k](); }); };
    /* 着地（とそこから出す額）は、必ずここを通す。前回との照合か、内訳の合計が合わなければ、額を出さない。
       r ＝ 計算の結果（登録の前の下見も同じ）、value ＝ 出す額（なければ対策後の着地）、kase ＝ その結果のケース */
    const landOK = function (r, kase) { const c = r === result ? rec : r.errors.length ? null : Deals.reconcile(previous(kase), r, n); return Deals.balance(r).ok && !(c && c.state === '不一致'); };
    /* 登録の前と後の着地。照合が合わないほうは、額を出さない */
    const landPair = function (r0, r1, step) { return [landOK(r0) ? step.before : landing(r0), landOK(r1) ? step.after : landing(r1)]; };
    const landing = function (r, value, kase, digits) { return landOK(r, kase) ? yen(value === undefined ? r.after : value, digits || 1) : '照合が合わないため、出していない'; };
    const broken = function () { return !landOK(result); };   // 合わなければ、対策後の着地を出さない
    const afterText = function () { return landing(result); };
    const prevTable = el('div'), prevInput = el('div');
    prevBox.setAttribute('class', 'du-box'); prevBox.setAttribute('style', 'margin-top:12px'); prevBox.setAttribute('data-t', 'prev');
    const prevIn = el('div'), prevFold = fold('prev-closed', 'prev-closed', '前回からの差の照合を見る（打ち手の登録は、まだない）', prevIn);
    const placePrev = function () {                     // 登録があれば、そのまま出す。なければ、閉じた折りたたみの中に置く
      const none = !(deals.length || costs.length), home = none ? prevIn : prevBox;
      if (none && prevFold.parentNode !== prevBox) prevBox.appendChild(prevFold);
      if (!none && prevFold.parentNode === prevBox) prevFold.remove();
      if (prevTable.parentNode !== home) { home.appendChild(prevTable); home.appendChild(prevInput); }
    };
    placePrev();
    function drawPrevInput() {
      clear(prevInput);
      if (!prevHas(current)) { prevInput.appendChild(el('p', { 'class': 'du-sub', 'data-t': 'prev-none', text: current + 'ケースは、前回の見通しのデータがないので、前回の額を入れられない。' })); return; }
      const v = prevs[current] || (prevs[current] = { mode: 'unknown', text: {} });
      const pick = el('select', { 'data-t': 'prev-mode', onchange: function () { v.mode = pick.value; drawPrevInput(); prevChanged(); const a = prevInput.querySelector('[data-t="prev-mode"]'); if (a) a.focus(); } }, [['unknown', '分からない（未確認）'], ['none', withCost('打ち手も費用も足していなかった（0円）', '打ち手の額を足していなかった（0円）')], ['input', '月ごとの額を入れる']].map(function (x) { return el('option', { value: x[0], text: x[1] }); }));
      pick.value = v.mode;
      prevInput.appendChild(el('label', { 'class': 'du-f', style: 'margin-top:8px' }, [el('span', { text: '前回の版（' + closeOf(pn) + '、' + current + 'ケース）で、' + withCost('打ち手と費用', '打ち手') + 'が着地に足していた額' }), pick]));
      if (v.mode !== 'input') return;
      const cells = el('div', { 'class': 'du-grid' });
      for (let p = pn + 1; p <= 12; p++) (function (q) {
        const mark = function () { if (faultOf(i.value, 'prev')) { i.setAttribute('aria-invalid', 'true'); i.setAttribute('aria-describedby', 'du-prev-error'); } else { i.removeAttribute('aria-invalid'); i.removeAttribute('aria-describedby'); } };
        const i = el('input', { type: 'text', 'data-num': '1', autocomplete: 'off', 'data-t': 'prev-amount', 'data-p': q, value: v.text[q] || '', oninput: function () { v.text[q] = i.value; mark(); prevChanged(); } });
        mark();
        cells.appendChild(el('label', { 'class': 'du-f' }, [el('span', { text: month('1000', q) + '（万円）' }), i]));
      })(p);
      prevInput.appendChild(el('p', { 'class': 'du-sub', text: '足した額はプラス、引いた額はマイナスで、全部の月に入れる。足していない月は0。' }));
      prevInput.appendChild(cells);
    }
    function drawPrev() {
      clear(prevTable); placePrev();
      const was = closeOf(pn), now = closeOf(n);
      prevTable.appendChild(el('p', { 'class': 'du-cap', text: '前回からの差の照合：' + was + ' → ' + now + '（どちらも' + current + 'ケース、対策後の着地）' }));
      if (!rec) return;
      const cellsOf = function (a, b) { return [[newly, a], ['残りの月', b], ['合計', a === null || b === null ? null : a + b]].map(function (x) { return el('td', { 'data-l': x[0], 'class': x[1] === null ? '' : tone(x[1]), text: x[1] === null ? '未確認' : yen(x[1], 2, true) }); }); }, hide = rec && rec.state === '未確認';          // 前回の額が1か月でも欠けていれば、どの行も額を出さない（付録B8.1）
      const line = function (name, a, b, key) { return el('tr', { 'data-t': 'prev-row', 'data-k': key }, [el('th', { scope: 'row', text: name })].concat(hide ? cellsOf(null, null) : cellsOf(a, b))); };
      const c = rec.closed, r = rec.rest;
      if (c) {
        const rows = [line('数量', c.volume, r.volume, 'volume'), line('単価', c.price, r.price, 'price'), line('連動する控除', c.rebate, r.rebate, 'rebate'), line('1個あたりの変動費', c.varcost, r.varcost, 'varcost'), line('そのほかの差・未説明', c.other, r.other, 'other')];
        if (c.fx !== undefined) rows.splice(4, 0, line('為替', c.fx, r.fx, 'fx'));          // 為替を着地に入れた版だけ
        rows.push(line(withCost('打ち手（費用を含む）', '打ち手'), c.deals, r.deals, 'deals'));
        const open9 = opened['prev-table'] === undefined && rec.state === '不一致';                     // 合わないときだけ、最初から開く
        prevTable.appendChild(fold('prev-table', 'prev-table', '前回からの差の内訳を見る', el('div', { 'class': 'du-tw', tabindex: '0', role: 'region', 'aria-label': '前回からの差の照合の表' }, el('table', { 'class': 'stack' }, [el('thead', null, el('tr', null, ['行', newly, '残りの月', '合計'].map(function (t) { return el('th', { scope: 'col', text: t }); }))), el('tbody', null, rows)])), open9 ? { open: true } : null));
      }
      if (c && c.fx !== undefined) prevTable.appendChild(el('p', { 'class': 'du-sub', 'data-t': 'fx-note', text: '着地には為替の影響が入っている。打ち手の効果' + withResult('と成果', '') + 'は、予算のレートの円で計算している。' }));
      const why = { common: current === '基本' ? '前回の版の見通しが、この画面にない' : '前回の版の' + current + 'ケースの見通しが、この画面にない', by_month: prevHas(current) && prevs[current] && prevs[current].mode === 'input' && Object.keys(prevs[current].text).some(function (p) { return faultOf(prevs[current].text[p], 'prev'); }) ? '前回の額に、数として読めない欄か、決まりに合わない欄（万円で小数4桁まで、1兆円未満）がある' : prevHas(current) && prevs[current] && prevs[current].mode === 'input' ? '前回の版で打ち手が足していた額に、まだ入っていない月がある' : '前回の版で打ち手が足していた額が分からない' };
      prevTable.appendChild(el('p', { 'class': rec.state === '一致' || (rec.state === '未確認' && !(deals.length || costs.length)) ? 'du-sub' : 'du-warn', id: 'du-prev-error', 'data-t': 'prev-state', text: rec.state === '未確認'
        ? '照合：未確認（' + rec.why.map(function (k) { return why[k]; }).filter(Boolean).join('、') + '）。前回との差の合計は出していない。'
        : '照合：' + rec.state + '。前回 ' + yen(rec.before, 1) + ' → 今回 ' + (broken() ? '（出していない）' : landing(result) + kari(result)) + '、差 ' + yen(rec.total, 2, true) + (broken() ? '（合っていないので、この差から今回の着地を計算しないこと）' : kari(result)) + '。行の合計との食い違い ' + yen(rec.diff, 2) + '。' }));
      if (!balanced) prevTable.appendChild(el('p', { 'class': 'du-err', text: '打ち手ごと・月ごとの額の合計が、着地の変化と合わない。対策を入れた後の着地は出していない。' }));
      if (current !== '基本') {
        const b = run(deals, costs, '基本');
        if (!b.errors.length) prevTable.appendChild(el('p', { 'class': 'du-sub', 'data-t': 'case-gap', text: 'ケースの切り替えによる差（前回からの差には入れない）：基本ケース ' + landing(b, b.after, '基本') + kari(b) + ' → ' + current + 'ケース ' + landing(result) + kari(result) + '、差 ' + (landOK(b, '基本') && landOK(result) ? yen(gap(result.after, b.after), 2, true) : '出していない') }));
      }
    }
    /* ---- 今月決めること（登録した打ち手の分） ---- */
    /* 知らせの行き先は、この関数だけで決める。'todo'＝今月決めること、'try'＝試し入力による判定、''＝出さない。
       x ＝ {kind, text, deal, ps（元になった月。月に関係なければ書かない）, off（ほかの所で扱うので出さない）} */
    const whereTo = function (x) {
      if (x.off) return '';
      if (x.kind === 'owner' || x.kind === 'stale') return alive(x.deal, result) ? 'todo' : '';
      if (x.kind === 'due') return pastDue(x.deal, result) ? 'todo' : '';
      return x.ps && x.ps.length && x.ps.every(function (p) { return p > n; }) ? 'try' : 'todo';       // 締めた月か、月に関係のない知らせは、本物
    };
    /* 登録した内容から出る知らせの全部。行き先は決めない */
    const notices = function () {
      const first = [], rest = [];
      deals.forEach(function (d) {
        const who = d.owner || '責任者は未定', at = label(d) + '：', no = missing(d), r = inList(result.deals || [], d.id), x = measured(d);
        if (no.length) first.push({ kind: 'owner', deal: d, text: '未定：' + label(d) + 'の' + no.join('・') + (over(d) ? '（状態は「' + d.status + '」だが、' + remains(d, result).join('と') + 'がある）' : '') });
        first.push({ kind: 'due', deal: d, text: '期限超過：' + label(d) + '（期限 ' + d.due + '、見通しの基準日 ' + basis + '）。まだ決裁していない（' + who + '）' });
        if (r && r.stale) rest.push({ kind: 'stale', deal: d, text: at + '開始月の見直しが必要（' + who + '）' });
        if (x) resultNotes(x).forEach(function (y) { rest.push(Object.assign({}, y, { deal: d, text: at + y.text })); });
        gapList.filter(function (g) { return g.deal === d.id; }).forEach(function (g) { rest.push({ kind: 'gap', deal: d, ps: [g.p], text: at + '合意どおりになっていない。' + gapText(d, g) + '（' + who + '）' }); });
      });
      costs.forEach(function (c) { const st = costState(result, c), w = conflict(c, st); if (w) rest.push({ kind: 'conflict', ps: paidMonths(c), text: costName(c) + '：' + w }); });
      costs.forEach(function (c) { if ((result.provisional || []).indexOf(c.id) >= 0) rest.push({ kind: 'unsure', text: costName(c) + '：' + unsureWhy(c) }); });      // 見込みの入れ忘れ。試し入力の話ではないので、月は書かない
      return first.concat(rest);
    };
    function drawTodo() {
      const all = notices(), to = function (w) { return el('ul', null, all.filter(function (x) { return whereTo(x) === w; }).map(function (x) { return el('li', { 'data-kind': x.kind, text: '・' + x.text }); })); }, real = to('todo'), tries = to('try');
      clear(todoBox);
      if (real.firstChild) todoBox.appendChild(el('div', { 'class': 'du-box', style: 'margin-top:12px', 'data-t': 'todo' }, [el('p', { 'class': 'du-cap', text: '今月決めること（登録した打ち手の分）' }), real]));
      if (tries.firstChild) todoBox.appendChild(el('div', { 'class': 'du-box du-try', style: 'margin-top:12px', 'data-t': 'trial-judge' }, [el('p', { 'class': 'du-cap', text: '試し入力による判定（実績ではない。「これから締まる月の実績を入れる（試し入力）」に入れた数字から出している）' }), tries]));
    }
    /* 足し算の1行。丸めた数字どうしを足しても合う桁（小数2〜4桁）で書く。4桁でも合わないか、0に見える項が残るときは、円で書く。円に丸めて最後の1けたが合わなければ、そう書く */
    const num9 = function (v, k) { return Number((v < 0 ? '-' : '') + round(v, 2, k)); };
    /* 出ている数字どうしで合い、0に見える項もない桁（2〜4）。なければ 0。式は {parts: [足す数], all: 答え} */
    const fitDigits = function (eqs) {
      return [2, 3, 4].filter(function (k) { return eqs.every(function (e) { return !e.parts.some(function (v) { return Math.abs(v) > 1e-9 && num9(v, k) === 0; }) && Math.abs(e.parts.reduce(function (s, v) { return s + num9(v, k); }, 0) - num9(e.all, k)) < 1e-9; }); })[0] || 0;
    };
    const yen9 = function (v) { return Math.round(v * 1e6); }, comma9 = function (v) { return String(Math.abs(yen9(v))).replace(/\B(?=(\d{3})+$)/g, ',') + '円'; };
    const OFF9 = '（四捨五入のため、最後の1けたが合わない）', even9 = function (e) { return e.parts.reduce(function (s, v) { return s + yen9(v); }, 0) === yen9(e.all); };
    const abs9 = function (v, k) { return k ? round(v, 2, k) + '億円' : comma9(v); }, show9 = function (v, k) { return ((k ? num9(v, k) : yen9(v)) < 0 ? '−' : '') + abs9(v, k); };
    const sumLine = function (parts, all) {
      const xs = parts.filter(function (v, i) { return i === 0 || Math.abs(v) > 1e-9; }), e = { parts: xs, all: all }, k = fitDigits([e]);          // 0円の項は書かない
      return '足し算：' + show9(xs[0], k) + xs.slice(1).map(function (v) { return (v < 0 ? ' − ' : ' ＋ ') + abs9(v, k); }).join('') + ' ＝ ' + show9(all, k) + (k || even9(e) ? '' : OFF9);
    };
    /* 前・差・あと。more は、同じ桁で合わせたいほかの式。円に丸めて合わない式には、答えの側に断り書き（tail）を付ける */
    const stepOf = function (before, after, more) {
      const change = gap(after, before), e = { parts: [before, change], all: after }, k = fitDigits([e].concat(more || []));
      const tail = function (x) { return k || even9(x) ? '' : OFF9; };
      return { k: k, before: show9(before, k), after: show9(after, k) + tail(e), tail: tail(e), tails: (more || []).map(tail), diff: function (v) { return (v > 0 && Math.abs(v) > 1e-9 ? '＋' : '') + show9(v, k) + (k && Math.abs(v) > 1e-9 && Math.abs(v) < 1 ? '（' + (v > 0 ? '＋' : '') + manOf(v) + '）' : ''); }, change: change };
    };
    function drawSum() {
      const r = result;
      clear(sum);
      if (r.errors.length) { sum.appendChild(el('p', { 'class': 'du-err', text: r.errors.map(function (x) { return ERR[x.code]; }).join(' ') })); return; }
      const short = meta.budget - r.after_trial, paid9 = r.costs.filter(function (c) { return c.state === '発生'; }), lat9 = paid9.reduce(function (a, c) { return a + total(inList(costs, c.id).latest); }, 0), in9 = paid9.reduce(function (a, c) { return a + included(inList(costs, c.id), c); }, 0), back = Deals.returned(r), own = r.deals.reduce(function (a, x) { return a + x.cost; }, 0), trialP = r.deals.reduce(function (a, x) { return a + x.trial_price; }, 0), prov = isProv(r), provTry = isProv(r, true);
      if (provTry) sum.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'provisional', text: '額が確かめられない費用がある。確かめるまで、' + [[prov, '対策を入れた後の着地', function (x) { return x.state !== '試算'; }], [true, '試算', function (x) { return x.state === '試算'; }]].map(function (g) { const hit = costs.filter(function (c) { return (r.provisional || []).indexOf(c.id) >= 0 && g[2](inList(r.costs, c.id)); }); return g[0] && hit.length ? g[1] + 'は仮の額（' + hit.map(function (c) { return costName(c) + '：' + unsureWhy(c); }).join('、') + '）。' : ''; }).join('') }));
      sum.appendChild(el('div', { 'class': 'du-sum' }, [
        el('div', { 'class': 'du-box' }, [el('p', { 'class': 'du-cap', text: current + 'ケースの着地（' + withCost('合意済みの価格の効果と、発生した費用を反映', '合意済みの価格の効果を反映') + '）' }),
          row('対策なしの着地', yen(r.none, 1), 'none'), row('合意済みの効果', yen(r.agreed, 2, true), 'agreed', false, tone(r.agreed)),
          !FEATURES.cost ? null : row('発生した費用' + (costs.length ? 'の着地への影響' : '') + (back ? '（不発生で戻した費用を含む）' : ''), yen(r.cost, 2, true), 'cost', false, tone(r.cost)), back ? row('　打ち手ごとの費用の合計', yen(own, 2, true), 'cost-own', false, tone(own)) : null, Math.abs(in9) > 1e-9 ? row('　' + (back ? '　' : '') + '内訳：見通しに織り込み済み ' + manOf(in9) + ' − 支払いの見込み ' + manOf(lat9) + ' ＝', signed(in9 - lat9), 'cost-breakdown') : null, back ? row('　不発生で戻した費用（どの打ち手にも置かない）', yen(back, 2, true), 'cost-returned', false, tone(back)) : null, row('対策を入れた後の着地' + kari(r), afterText(), 'after', true), landOK(r) && (Math.abs(r.agreed) > 1e-4 || Math.abs(r.cost) > 1e-4) ? el('p', { 'class': 'du-sub', 'data-t': 'after-sum', text: sumLine([r.none, r.agreed, r.cost], r.after) }) : null, FEATURES.cost ? null : el('p', { 'class': 'du-sub', 'data-t': 'no-cost', text: '値上げにかかる費用は入れていない。' })]),
        el('div', { 'class': 'du-box du-try' }, [el('p', { 'class': 'du-cap', text: '試算：' + withCost('未合意の価格と、条件を満たす前の費用', '未合意の価格') + '（着地には足していない）' }),
          row(withCost('試算の合計', '未合意の価格の試算'), yen(r.trial, 2, true), 'trial', false, tone(r.trial)), !FEATURES.cost ? null : row('　未合意の価格の試算', yen(trialP, 2, true), 'trial-price', false, tone(trialP)), !FEATURES.cost ? null : row('　条件を満たす前の費用', yen(gap(r.trial, trialP), 2, true), 'trial-cost', false, tone(gap(r.trial, trialP))), row('試算どおりなら' + kari(r, true), landing(r, r.after_trial), 'after-trial'), landOK(r) && Math.abs(r.trial) > 1e-4 ? el('p', { 'class': 'du-sub', 'data-t': 'trial-sum', text: sumLine([r.after, r.trial], r.after_trial) }) : null,
          row((short === 0 ? '予算とちょうど同じ' : short > 0 ? '予算までの不足' : '予算を上回る額') + '（試算どおりの場合）' + kari(r, true), landing(r, short >= 0 ? short : -short), 'short')])
      ]));
    }
    /* 合意が、これからの月に効いているか */
    const agreedLive = function (d) { return d.items.some(function (t) { return t.agreed && [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12].some(function (p) { return p > n && inForce(t, p); }); }); };
    /* その打ち手で、いまも残っているもの。1つでもあれば、中止・完了でも「終わっていない」とみなす。未定・期限超過・開始月の見直しは、全部これを使う */
    const remains = function (d, r) {
      const x = r.deals ? inList(r.deals, d.id) : null, some = function (v) { return !!x && Math.abs(v) > 1e-9; };
      return [agreedLive(d) ? '効いている合意' : '', costsOf(d).some(function (c) { return costState(r, c) === '発生'; }) ? '発生した費用' : '', x && some(x.trial_price) ? '未合意の試算' : '', x && some(x.trial_cost) ? '条件を満たす前の費用' : ''].filter(Boolean);
    };
    const over = function (d) { return d.status === '中止' || d.status === '完了'; };
    const alive = function (d, r) { return !over(d) || remains(d, r).length > 0; };
    /* 未定の欄。知らせ、並べる順、どちらもこれを使う */
    const missing = function (d) { return [['責任者', d.owner], ['決裁する人', d.approver], ['期限', d.due]].filter(function (x) { return !x[1]; }).map(function (x) { return x[0]; }); };
    /* 始まりの月から取り消した行（合意の効く月がない） */
    const cutWhole = function (t) { return t.agreed && !!t.revoked && t.revoked <= t.from; };
    /* 期限が見通しの基準日より前で、まだ決裁していない */
    /* 予告（登録の欄）と、登録したあとの知らせは、同じこの判定を使う。中止は出さない。完了は、合意か試算が残っているときだけ */
    const pastDue = function (d, r) {
      return !!d.due && !d.decided && !!basisDay && d.due < basisDay && d.status !== '中止' && alive(d, r);
    };
    /* 合意が効いているのに、まだ決裁していない打ち手 */
    const agreedFirst = function (d) { return !d.decided && agreedLive(d); };
    const agreedNote = function (d) { return d.status === '中止' && agreedLive(d) ? '中止しても、成立した合意は着地に入る。' : agreedFirst(d) ? '合意済みの分は、決裁の前でも着地に入る。' : ''; };
    /* 表示した桁では対策なしと同じ単価なのに、効果が0円でない製品。端数だけの差だと分かるように書く */
    const tiny = function (d, r) {
      const ks = uniq(d.items.filter(function (t) {
        const st = (r.state || {})[keyOf(d, t.item)] || {}, ps = Object.keys(st).filter(function (p) { return Number(p) > n && inForce(t, Number(p)); });
        return t.agreed && t.price > 0 && ps.length && ps.every(function (p) { return yenOf(st[p].P) === yenOf(t.price); }) && ps.some(function (p) { return Math.abs(st[p].Q * (t.price - st[p].P)) > 1e-9; });
      }).map(function (t) { return t.item; }));
      return ks.length ? '製品 ' + ks.join('、') + '：合意した単価は、表示した桁では対策なしの単価と同じ。効果が0円にならないのは、表示の前の端数による差。' : '';
    };
    const rankOf = function (d) { const no = missing(d); return no.indexOf('責任者') >= 0 || no.indexOf('期限') >= 0 ? 0 : no.length ? 1 : 2; };      // 責任者か期限が未定なら先頭、次に決裁する人が未定
    function drawList() {
      clear(list).setAttribute('class', 'du-list');
      const order = deals.slice().sort(function (a, b) { return rankOf(a) - rankOf(b); });
      if (!order.length) list.appendChild(el('p', { 'class': 'du-sub', text: '登録した打ち手は、まだありません。' }));
      order.forEach(function (d) {
        const r = result.deals ? result.deals.filter(function (x) { return x.id === d.id; })[0] : null;
        const ag = d.items.some(function (t) { return t.agreed && !cutWhole(t); }), cutAll = d.items.some(cutWhole), cutPart = d.items.some(function (t) { return t.agreed && t.revoked > t.from; }), op = d.items.some(function (t) { return !t.agreed; });
        list.appendChild(el('div', { 'class': 'du-item', 'data-t': 'deal-row' }, [
          el('div', { 'class': 'du-line' }, [el('b', { text: label(d) }), ag ? el('span', { 'class': 'du-tag', text: '合意済みあり' }) : null, cutAll || cutPart ? el('span', { 'class': 'du-tag du-open', text: cutAll && !ag ? '合意は取り消し済み' : '一部の合意を取り消し' }) : null, op ? el('span', { 'class': 'du-tag du-open', text: '未合意あり' }) : null,
            el('span', { text: '状態：' + d.status }), el('span', { text: '責任者：' + (d.owner || '未定') }), el('span', { text: d.decided && !d.approver ? '決裁済み（決裁した人は未記入）' : '決裁する人：' + (d.approver || '未定') + (d.decided ? '（決裁済み）' : '（決裁前）') }), el('span', { text: '期限：' + (d.due || '未定') }), Math.abs(d.recover - 0.3) > 1e-9 ? el('span', { text: '取り戻す割合：' + rateOf(d.recover) + '（理由：' + d.why + '）' }) : null, d.status === '中止' ? el('span', { text: '中止の理由：' + d.reason }) : null]),
          agreedNote(d) ? el('p', { 'class': 'du-sub', 'data-t': 'agreed-note', text: agreedNote(d) }) : null, tiny(d, result) ? el('p', { 'class': 'du-sub', 'data-t': 'tiny-note', text: tiny(d, result) }) : null,
          scopeLine(d), scopeFold(d),
          gapList.some(function (g) { return g.deal === d.id; }) ? el('p', { 'class': 'du-warn', 'data-t': 'price-gap', text: '合意どおりになっていない（差が0.5%を超えた月）：' + gapList.filter(function (g) { return g.deal === d.id; }).map(function (g) { return gapText(d, g); }).join('、') + (agreedLive(d) ? '。残りの月は、合意が効いている月だけ、合意した単価のまま計算している。' : '。合意が効いている月は、残っていない。') }) : null,
          overList.some(function (x) { return x.deal === d.id; }) ? el('p', { 'class': 'du-warn', 'data-t': 'surplus', text: surplusText(overList.filter(function (x) { return x.deal === d.id; })[0]) }) : null,
          d.history && d.history.length ? el('p', { 'class': 'du-sub', 'data-t': 'history', text: '変更の記録：' + d.history.join('、') }) : null,
          r ? el('div', { 'class': 'du-line' }, [el('span', null, ['合意済みの効果 ', el('b', { 'class': tone(r.agreed), text: yen(r.agreed, 2, true) })]), !FEATURES.cost ? null : el('span', null, ['発生した費用の着地への影響 ', el('b', { 'data-t': 'deal-cost', 'class': tone(r.cost), text: yen(r.cost, 2, true) })]),
            el('span', null, ['未合意の価格の試算 ', el('b', { 'class': tone(r.trial_price), text: yen(r.trial_price, 2, true) })]), !FEATURES.cost ? null : el('span', null, ['試算の費用 ', el('b', { 'data-t': 'deal-trial-cost', 'class': tone(r.trial_cost), text: yen(r.trial_cost, 2, true) })]), r.stale ? el('span', { 'class': 'du-err', text: '開始月の見直しが必要' }) : null]) : null,
          resultPart(d),
          asking === d.id
            ? askDelete(d)
            : el('div', { 'class': 'du-bar' }, [el('button', { type: 'button', 'class': 'du-btn', 'data-t': 'edit-deal', disabled: !!form, 'aria-label': label(d) + 'を直す', text: '直す', onclick: function () { open(d); } }), el('button', { type: 'button', 'class': 'du-btn', 'data-t': 'delete-deal', 'data-id': d.id, 'aria-label': label(d) + 'を消す', text: '消す', onclick: function () { asking = d.id; askSig = JSON.stringify(askWhat()); drawList(); land(list, ['[data-t="confirm-delete"]', '[data-t="cancel-delete"]']); } })])
        ]));
      });
      if (removed.length) list.appendChild(el('p', { 'class': 'du-sub', 'data-t': 'removed', text: '消した登録の記録：' + removed.join('／') }));
      { const s9 = shelfPart('deal'); if (s9) list.appendChild(s9); }
      if (!form) list.appendChild(el('div', { 'class': 'du-bar' }, el('button', { type: 'button', 'class': 'du-btn du-go', 'data-t': 'add-deal', text: '打ち手を足す', onclick: function () { open(null); } })));
    }
    const costsOf = function (d) { return costs.filter(function (c) { return c.deal === d.id; }); };
    /* 消せない理由。1つでもあれば消せず、「中止」を案内する */
    const keepWhy = function (d) {
      const paid = costsOf(d).filter(function (c) { return facts.paid[c.id]; }), w = facts.deal[d.id] || {};
      return pastOf(w).map(function (x) { return x[1]; }).concat(paid.length ? ['発生済みの費用がある（' + paid.map(costName).join('、') + '）'] : []);
    };
    const keepCostWhy = function (c) { return facts.paid[c.id] ? '発生済みな' : facts.act[c.id] ? '実績（試し入力を含む）を登録したことがある' : ''; };
    /* 消したあとの着地と試算の変化を、文にする */
    const afterDrop = function (ds, cs) {
      const r = run(ds, cs), a = gap(r.after, result.after), t = gap(r.trial, result.trial);
      return '消したあとの着地：' + landing(r) + kari(r) + '（変化 ' + (Math.abs(a) > 1e-9 ? yen(a, 2, true) + '、' + (a > 0 ? '＋' : '') + manOf(a) : 'なし') + '）。試算の変化：' + (Math.abs(t) > 1e-9 ? yen(t, 2, true) : 'なし') + '。';
    };
    function askDelete(d) {
      const effect = el('p', { 'data-t': 'delete-effect' }), say9 = function () { effect.textContent = afterDrop(deals.filter(function (x) { return x !== d; }), costs.filter(function (c) { return c.deal !== d.id; })); };
      const why = keepWhy(d), gone = costsOf(d), left9 = [gone.some(function (c) { return facts.paid[c.id]; }) ? '発生済みの費用' : '', (facts.deal[d.id] || {}).agreed ? '成立した合意の記録' : ''].filter(Boolean).join('と、'), stay = left9 ? left9 + 'は残ります。' : '', back = function () { asking = null; drawList(); const b = list.querySelector('[data-t="delete-deal"][data-id="' + d.id + '"]'); if (b) b.focus(); };
      if (why.length) return el('div', { 'class': 'du-warn', 'data-t': 'delete-blocked' }, [el('p', { text: '「' + label(d) + '」は消せません。理由：' + why.join('、') + '。' }), el('p', { text: d.status === '中止' ? 'もう「中止」になっています。' + stay : '交渉をやめるときは、「直す」から状態を「中止」にしてください。' + stay }), el('div', { 'class': 'du-bar' }, sideButton('cancel-delete', '閉じる', false, back))]);
      say9(); repaint.ask = function () { if (asking === d.id) say9(); };
      return el('div', { 'class': 'du-warn', 'data-t': 'delete-ask' }, [el('p', { text: '「' + label(d) + '」を消しますか。' + (gone.length ? 'まだ発生していない次の費用も、一緒に消えます。' : withCost('付いている費用はありません。', '')) + '交渉をやめたときは、消さずに、状態を「中止」にしてください。' + openOf(d, gone) }),
        gone.length ? el('ul', { 'data-t': 'delete-costs' }, gone.map(function (c) { return el('li', { text: '・' + costName(c) + '：' + (costState(result, c) === '不発生' ? 'いまの支払いの見込み 0円（不発生）。' + STATE['不発生'].saved + 'の合計 ' : '最新の見込みの合計 ') + manOf(total(c.latest)) + '（' + moneyList(c.latest, homeOf(c)) + '）' }); })) : null,
        effect,
        el('div', { 'class': 'du-bar' }, [sideButton('confirm-delete', '消す', true, function () { drop(d); }), sideButton('cancel-delete', 'やめる', false, back)])]);
    }
    const within = function (items, d) { return items.filter(function (x) { return d && d.items.some(function (t) { return t.item === x; }); }); };
    function sync() {                                   // 入力中の費用から、なくなった打ち手と製品を外す
      if (!costForm) return;
      if (!deals.length && !costForm.id) { shelve('cost', costForm); costForm = null; return; }          // 付ける打ち手がなくなった。打ちかけは残す
      if (!deals.length || (costForm.id && !costs.some(function (x) { return x.id === costForm.id; }))) { costForm = null; return; }
      if (!byId(costForm.deal)) costForm.deal = '';
      if (costForm.askDeal && !byId(costForm.askDeal)) costForm.askDeal = '';
      if (costForm.items) { costForm.picked = uniq((costForm.picked || []).concat(costForm.items)); costForm.items = within(costForm.picked, byId(costForm.deal)); }
    }
    /* 消した費用の記録。単独で消しても、打ち手と一緒に消しても同じ */
    const costGone = function (c) { return costName(c) + '（付いていた打ち手：' + label(byId(c.deal)) + '）。' + costScope(c) + (c.history && c.history.length ? '。変更の記録：' + c.history.join('、') : ''); };
    function drop(d) {
      if (!holds(askSig, askWhat())) { freshAsk(); return; }
      const gone = costsOf(d);
      const bad = commit(function (b) {
        b.removed.push(label(d) + '。' + scope(d) + (d.history && d.history.length ? '。変更の記録：' + d.history.join('、') : ''));
        gone.forEach(function (c) { b.removed.push(costGone(c)); });
        b.costs = b.costs.filter(function (c) { return c.deal !== d.id; });
        b.deals = b.deals.filter(function (x) { return x.id !== d.id; });
        delete b.frozen[d.id];
      }, { deal: d.id });
      if (bad.length) { drawList(); stopped(bad); return; }
      Object.keys(actDrafts).forEach(function (k) { if (k.split('|')[0] === d.id) delete actDrafts[k]; });
      if (form && form.id === d.id) form = null;
      forget();
      asking = null; refresh(); say(label(d) + 'の打ち手を消しました。' + (gone.length ? '費用（' + gone.map(costName).join('、') + '）も消しました。' : ''));
      land(root, ['[data-t="add-deal"]', '[data-t="cancel-deal"]', '[data-t="deals"] button']);
    }

    /* 誤りのある欄だけに印を付け、説明の文と結び付ける */
    const flag = function (box, marks, id) {
      box.querySelectorAll('[aria-invalid]').forEach(function (e) { e.removeAttribute('aria-invalid'); e.removeAttribute('aria-describedby'); });
      marks.filter(Boolean).forEach(function (e) { e.setAttribute('aria-invalid', 'true'); e.setAttribute('aria-describedby', id); });
    };

    /* ---- 登録の欄 ---- */
    function blank(e, c) {
      return { e: e, c: c, owner: '', approver: '', due: '', status: '案', reason: '', decided: false, recover: 0.3, why: '', items: lineOf(e, c).filter(left).map(function (l) { return { rid: ++rowNo, item: l.item, on: input.start[e] <= 12, from: Math.min(12, input.start[e]), to: 12, agreed: false, price: null, priceText: '', revoked: null, since: null }; }) };
    }
    /* 成果を測る基準の欄に、手で入れた値があるか */
    const typedBase = function (b) { return !!b && (b.target.trim() !== '' || b.otherP.trim() !== '0' || b.otherT.trim() !== '0'); };
    /* 打ちかけの中身。開いたときと比べて、手を入れたかどうかを見る */
    const coreOf = function (z) {
      const o = Object.assign({}, z, { first: 0, seen: 0, others: 0, paidOk: 0, voidOk: 0, home: 0, askDeal: 0, picked: 0, history: 0, plan: 0, planOpen: 0 });
      if (z.base) { o.base = {}; Object.keys(z.base).forEach(function (k) { if (typedBase(z.base[k])) o.base[k] = z.base[k]; }); }
      return JSON.stringify(o);
    };
    /* ==== 打ちかけの見張り。打ちかけを持つ欄は、全部この1つを使う ====
       look(種類, 番号) ＝ 登録済みの値を、名前→文 にしたもの。打ちかけを始めたときに seen として控え、
       登録の直前（と描き直すたび）に moved で正本と比べる。違えば登録を止め、clash で3つの値を並べて選んでもらう。
       種類：deal 打ち手／cost 費用／item 実績（打ち手|製品|月）／paid 費用の実績（費用|月）／value 固定した値（打ち手|製品と月|項目）／plan 固定した計画（費用|月） */
    const look = function (kind, key) {
      const o = {}, k = String(key).split('|'), blankless = function (v) { return v === undefined || v === null || v === '' ? 'なし' : String(v); };
      if (kind === 'deal') {
        const d = byId(key); if (!d) return { '登録': 'なし（消えた）' };
        o['責任者'] = blankless(d.owner); o['決裁する人'] = blankless(d.approver); o['期限'] = blankless(d.due); o['状態'] = d.status + (d.reason ? '（' + d.reason + '）' : ''); o['決裁'] = d.decided ? '決裁済み' : '決裁前'; o['取り戻す割合'] = rateOf(d.recover);
        d.items.forEach(function (t, i) { o['製品 ' + t.item + '（登録の' + (i + 1) + '行目）'] = (t.agreed ? '合意済み ' + terms(d, t) : '未合意 ' + span(d, t)) + (t.since ? '、' + month(d.e, t.since) + 'から比べる' : ''); });
      } else if (kind === 'cost') {
        const c = inList(costs, key); if (!c) return { '登録': 'なし（消えた）' };
        const h = homeOf(c);
        o['名前'] = c.name; o['発生の条件'] = WHEN.filter(function (w) { return w[0] === c.when; })[0][1]; o['対象の製品'] = c.items ? c.items.join('・') : '全製品'; o['最新の見込み'] = moneyList(c.latest, h);
        o['見通しに入っているか'] = c.known; o['予算'] = moneyList(c.budget, h); o['締めた月の実績'] = moneyList(closedOnly(c.actual), h); o['一度だけ'] = c.once ? 'はい' : 'いいえ';
      } else if (kind === 'item') {
        const d = byId(k[0]), a = (d && (itemAct[keyOf(d, k[1])] || {})[k[2]]) || {};
        [['q', '販売数量', '個'], ['sales', '売上', '円'], ['other', '別の理由の額', '円']].forEach(function (x) { o['製品 ' + k[1] + 'の' + x[1]] = a[x[0]] === undefined ? 'なし' : a[x[0]] + x[2]; });
      } else if (kind === 'paid') { const c = inList(costs, k[0]); if (c) o[costName(c) + 'の実績'] = c.actual[k[1]] === undefined ? 'なし' : manOf(c.actual[k[1]]); }
      else if (kind === 'plan') { const c = inList(costs, k[0]); if (c) o[costName(c) + 'の計画'] = c.plan[k[1]] === undefined ? 'なし' : manOf(c.plan[k[1]]); }
      else if (kind === 'value') {
        const box = (frozen[k[0]] || {})[k[1]] || {};
        (k[2] === 'all' ? Object.keys(box) : [k[2]]).forEach(function (p) { if (box[p]) o['製品 ' + k[1] + 'の' + month(byId(k[0]).e, Number(p))] = exact(box[p][k[3]]) + (k[3] === 'Q' ? '個' : '円'); });
      }
      return o;
    };
    const moved = function (seen, kind, key) {
      if (!seen) return [];
      const now = look(kind, key);
      return uniq(Object.keys(seen).concat(Object.keys(now))).filter(function (x) { return seen[x] !== now[x]; }).map(function (x) { return { name: x, was: seen[x] === undefined ? 'なし' : seen[x], now: now[x] === undefined ? 'なし' : now[x] }; });
    };
    /* 食い違いを並べて選んでもらう。mine(名前) ＝ 打ちかけの値の文 */
    const clash = function (diffs, mine, keepIt, forceIt) {
      return el('div', { 'class': 'du-warn', role: 'alert', 'data-t': 'clash' }, [el('p', { text: '打ちかけを始めたあとで、登録が変わりました。どちらを使うかを選ぶまで、登録できません。' }),
        el('ul', null, diffs.map(function (x) { return el('li', { text: '・' + x.name + '：始めたとき ' + x.was + '／いまの登録 ' + x.now + '／打ちかけ ' + mine(x.name) }); })),
        el('div', { 'class': 'du-bar' }, [sideButton('clash-keep', 'いまの登録を残す（この打ちかけは捨てる）', false, keepIt), sideButton('clash-force', '打ちかけを使う（登録するときに置き換える）', false, forceIt)])]);
    };
    /* 確認の印。何を確かめたか（番号と額）を一緒に持ち、中身が変わったら外す */
    const holds = function (mark, what) { return !!mark && mark === JSON.stringify(what); };
    const whenNow = function () { const t = new Date(), z = function (x) { return String(x).padStart(2, '0'); }; return (t.getMonth() + 1) + '/' + t.getDate() + ' ' + z(t.getHours()) + ':' + z(t.getMinutes()); };
    /* 打ちかけの中身を文にする（開いたときから変えた所だけ） */
    const NOTHING = '内容の変更なし';
    const toldOf = function (z) {
      const a = JSON.parse(z.first), b = JSON.parse(coreOf(z)), out = [], NAME = { owner: '責任者', approver: '決裁する人', due: '期限', status: '状態', reason: '中止の理由', decided: '決裁した', recoverText: '取り戻す割合', why: z.latest ? '直した理由' : '割合を変えた理由', extendWhy: '期間を延ばす理由', revokeWhy: z.items && z.recoverText !== undefined ? whyName(z, z.agreeKind, '合意を取り消した理由') : '', agreeWhy: '合意の内容を変えた理由', agreeKind: '合意を変えた区分', targetFix: '固定した目標の単価', name: '名前', when: '発生の条件', known: '見通しに入っているか', once: '一度だけの費用' }, WORD = { decided: '決裁したら', any_agreed: '1つでも合意したら', item_agreed: 'その製品が合意したら', none: '入っていない', input: '入っている', unknown: '分からない', fix: '入力の訂正', change: '合意の取り消し・変更' }, EMPTY = { owner: '未定', approver: '未定', due: '未定' };
      const sayOf = function (k, v) { return v === true ? 'はい' : v === false ? 'いいえ' : k === 'targetFix' ? (v === 'fix' ? '合意と同じ単価に直す' : 'そのまま') : (k === 'when' || k === 'known' || k === 'agreeKind') && WORD[v] || v; }, none9 = function (v) { return v === undefined || v === null || String(v).trim() === ''; };
      Object.keys(NAME).forEach(function (k) { if ((none9(a[k]) && none9(b[k])) || JSON.stringify(a[k]) === JSON.stringify(b[k])) return; out.push(NAME[k] + ' ' + (none9(a[k]) || !z.id ? '' : sayOf(k, a[k]) + '→') + (none9(b[k]) ? EMPTY[k] || '空' : sayOf(k, b[k]))); });
      const e = z.e || homeOf(z);
      [['text', '最新の見込み'], ['budgetText', '予算'], ['actualText', '締めた月の実績']].forEach(function (x) { const m = b[x[0]] || {}, w = Object.keys(m).filter(function (p) { return m[p] !== ((a[x[0]] || {})[p] || ''); }).map(function (p) { return month(e, Number(p)) + ' ' + (m[p] === '' ? '空' : m[p] + '万円'); }); if (w.length) out.push(x[1] + ' ' + w.join('・')); });
      const gone9 = [];
      const rowSay = function (t) { return t.on ? span(z, t) + '、' + (t.agreed ? '合意 ' + (t.priceText || '単価なし') + (t.priceText ? '円' : '') : '未合意' + (t.priceText ? '（単価 ' + t.priceText + '）' : '')) + (t.revoked ? '、' + month(z.e, t.revoked) + 'から取り消し' : '') + (t.since ? '、' + month(z.e, t.since) + 'から比べる' : '') : '対象から外す'; };
      if (z.items && z.recoverText !== undefined) b.items.forEach(function (t) {
        const o = (a.items || []).filter(function (y) { return y.rid === t.rid; })[0], was = o ? rowSay(o) : '', now = rowSay(t);
        if (was !== now && !t.on) { gone9.push(t.item); return; }
        if (was !== now) out.push('製品 ' + t.item + ' ' + (o && z.id ? (o.on ? was : '対象の外') + '→' : '') + now);
      });
      else if (JSON.stringify(a.items) !== JSON.stringify(b.items)) out.push('対象の製品 ' + (b.items ? b.items.join('・') || 'なし' : '全製品'));
      if (gone9.length) out.push(gone9.length > 3 ? (z.items.some(function (t) { return t.on; }) ? 'ほか' : '') + uniq(gone9).length + '製品は対象から外す' : '製品 ' + gone9.join('、') + 'は対象から外す');
      Object.keys(b.base || {}).forEach(function (k) { const w = b.base[k]; out.push('成果の基準 目標 ' + (w.target || '自動') + '・別の理由の額 ' + w.otherP + '／' + w.otherT); });
      return out.join('、') || NOTHING;
    };
    const touched = function (z) { return coreOf(z) !== z.first && toldOf(z) !== NOTHING; };
    /* 「やめる」で閉じた打ちかけを、捨てずに残す。続きを開くか、捨てるかは本人が選ぶ */
    function shelve(kind, z) {
      if (z && z.others) { const more = z.others; delete z.others; Object.keys(more).forEach(function (k) { delete more[k].others; shelve(kind, more[k]); }); }      // 選び直す前の取引先の分も、1つずつ残す
      if (!z || !z.first || !touched(z)) return;
      shelf.push({ kind: kind, form: z, name: kind === 'deal' ? (z.id ? '打ち手' + z.no + 'の直し' : label(z) + 'の新しい打ち手') : (z.id ? costName(z) + 'の直し' : '新しい費用「' + (z.name.trim() || '名前なし') + '」') });
      say('打ちかけの内容は残してあります。続きから入れられます。');
    }
    function shelfPart(kind) {
      const mine = shelf.filter(function (x) { return x.kind === kind; });
      return mine.length ? el('div', { 'class': 'du-warn', 'data-t': 'shelf-' + kind }, [el('p', { text: 'まだ登録していない打ちかけを残しています。' })].concat(mine.map(function (x) {
        const old = !!x.form.id && moved(x.form.seen, kind, x.form.id).length > 0, drop9 = function () { shelf.splice(shelf.indexOf(x), 1); };
        return el('div', { 'class': 'du-bar' }, [el('span', { 'data-t': 'shelf-text', text: x.name + '：' + toldOf(x.form) + (old ? '。登録があとで変わったので、続きは開けない（変わった所：' + moved(x.form.seen, kind, x.form.id).map(function (y) { return y.name + ' ' + y.was + '→' + y.now; }).join('、') + '）。要るものは、「直す」から入れ直す。' : '') }),
          old ? null : sideButton('resume-' + kind, '続きを入れる', false, function () { drop9(); if (kind === 'deal') { form = x.form; drawList(); drawForm(); land(formBox, ['[data-t="owner"]']); } else { costForm = x.form; sync(); drawCosts(); land(costBox, ['[data-t="cost-name"]']); } }, kind === 'deal' ? !!form : !!costForm || !deals.length),
          sideButton('discard-' + kind, '捨てる', false, function () { drop9(); if (kind === 'deal') { drawList(); land(list, ['[data-t="add-deal"]', '[data-t="edit-deal"]']); } else { drawCosts(); land(costBox, ['[data-t="add-cost"]', '[data-t="cost-name"]']); } })]);
      }))) : null;
    }
    /* 登録すると残らない打ちかけ。黙って消さないように、登録の前に言う */
    const lostOf = function (d) {
      const out = [], old = form.id && byId(form.id), free = blank(form.e, form.c).items, words = function (t, ref) {
        const w = [];
        if (t.priceText.trim() !== '' && t.priceText !== ref.priceText) w.push('単価 ' + t.priceText);
        if (t.agreed && !ref.agreed) w.push('合意済みの印');
        if (t.from !== ref.from || t.to !== ref.to) w.push('期間 ' + span(d, t));
        if (t.revoked && t.revoked !== ref.revoked) w.push(month(d.e, t.revoked) + 'からの取り消し');
        if (t.since && t.since !== ref.since) w.push('締めた月の実績と比べる始まり');
        return w;
      };
      form.items.forEach(function (t) {
        const ref = (old && rowIn(old, t)) || free.filter(function (x) { return x.item === t.item; })[0] || { priceText: '', agreed: false, from: Math.min(12, input.start[form.e]), to: 12, revoked: null, since: null }, w = [], b = form.base[t.rid];
        if (!t.on) w.push.apply(w, words(t, ref).map(function (x) { return x + '（対象から外している）'; }));
        else if (!t.agreed) { if (t.priceText.trim() !== '') w.push('合意した単価 ' + t.priceText); if (t.revoked) w.push(month(d.e, t.revoked) + 'からの取り消し'); if (t.since) w.push('締めた月の実績と比べる始まり'); w.forEach(function (x, i) { w[i] = x + '（合意済みの印がない）'; }); }
        if (typedBase(b) && !(t.on && newMonths(d, t).length)) w.push('成果を測る基準 目標 ' + (b.target.trim() || '自動') + '・別の理由の額 ' + b.otherP + '／' + b.otherT + '（' + (t.on && waits(d, t) ? '中止の間は固定しない' : 'これから固定する月がない') + '）');
        if (w.length) out.push('製品 ' + t.item + '：' + w.join('、'));
      });
      [['reason', '中止の理由', d.status === '中止'], ['why', '割合を変えた理由', rateChanged()], ['extendWhy', '期間を延ばす理由', extended(d).length], ['revokeWhy', whyName(d, form.agreeKind, '合意を取り消した理由'), revokedNow(d).length], ['agreeWhy', '合意の内容を変えた理由', agreeChanges(d).length]].forEach(function (x) {
        const v = (form[x[0]] || '').trim();
        if (v && !x[2] && !(old && x[0] === 'reason' && v === old.reason)) out.push(x[1] + '「' + v + '」（いまの内容では使わない）');
      });
      return out;
    };
    /* 消すと一緒になくなる、開いたままの打ちかけ */
    const openOf = function (d, cs) {
      const out = [], has = function (id) { return cs.some(function (c) { return c.id === id; }); };
      if (d && form && form.id === d.id) out.push('開いている「打ち手を直す」の欄（' + toldOf(form) + '）');
      if (costForm && costForm.id && has(costForm.id)) out.push('開いている「' + costName(inList(costs, costForm.id)) + 'を直す」の欄（' + (costForm.first ? toldOf(costForm) : NOTHING) + '）');
      Object.keys(actDrafts).forEach(function (k) {
        const a = k.split('|'), ed = actDrafts[k].edits, mine = Object.keys(ed).filter(function (x) { return (d && a[0] === d.id) || cs.some(function (c) { return x === 'c|' + c.id; }); });
        if (mine.length) out.push(month(byId(a[0]).e, Number(a[1])) + 'の打ちかけの実績（' + mine.map(function (x) { const y = x.split('|'); return (y[0] === 'c' ? costName(inList(costs, y[1])) + ' ' : '製品 ' + y[1] + 'の' + { q: '販売数量 ', sales: '売上 ', other: '別の理由の額 ' }[y[2]]) + (ed[x] === '' ? '空' : ed[x]); }).join('、') + '）');
      });
      shelf.forEach(function (x) { if (x.form.id && ((d && x.kind === 'deal' && x.form.id === d.id) || (x.kind === 'cost' && has(x.form.id)))) out.push(x.name + 'の打ちかけ（' + toldOf(x.form) + '）'); });
      Object.keys(fixes).forEach(function (k) { const v = fixes[k]; if ((v.to || v.why || v.how === 'drop') && ((d && k === 'd:' + d.id) || has(k.slice(2)))) out.push((k[0] === 'd' ? '固定した値' : '固定した計画') + 'を直す欄の打ちかけ（' + [v.how === 'drop' ? '計画を取り消す' : '', v.to ? '正しい値 ' + v.to : '', v.why ? '理由 ' + v.why : ''].filter(Boolean).join('、') + '）'); });
      return out.length ? '次の打ちかけも、一緒に消えます：' + uniq(out).join('、') + '。' : '';
    };
    const forget = function () { for (let i = shelf.length; i--;) if (shelf[i].form.id && !inList(shelf[i].kind === 'deal' ? deals : costs, shelf[i].form.id)) shelf.splice(i, 1); Object.keys(fixes).forEach(function (k) { if (!(k[0] === 'd' ? byId(k.slice(2)) : inList(costs, k.slice(2)))) delete fixes[k]; }); };
    function open(d) {
      if (d) {
        const kept = [];
        blank(d.e, d.c).items.forEach(function (t) {     // 同じ製品に期間が2つ以上あれば、その数だけ行を出す
          const s = d.items.filter(function (x) { return x.item === t.item; });
          if (s.length) s.forEach(function (x) { kept.push(Object.assign({}, x, { on: true })); }); else kept.push(Object.assign(t, { on: false }));
        });
        form = Object.assign({}, d, { items: kept, base: {} });
        form.recoverText = d.rateText; form.why = '';
      } else {
        const free = customers.filter(function (x) { return !deals.some(function (y) { return y.e === x.e && y.c === x.c; }); })[0] || customers[0];
        form = blank(free.e, free.c); form.recoverText = '30'; form.base = {};
      }
      if (form.id) form.seen = look('deal', form.id);
      form.first = coreOf(form);
      drawList(); drawForm();
      const first = formBox.querySelector(form.id ? '[data-t="owner"]' : '[data-t="customer"]'); if (first) first.focus();
    }
    const f = function (name, control, wide) { return el('label', { 'class': 'du-f' + (wide ? ' du-wide' : '') }, [el('span', { text: name }), control]); };
    const select = function (key, options, value, change, locked) {
      const s = el('select', { 'data-t': key, disabled: locked, onchange: function () { change(s.value); } }, options.map(function (x) { return el('option', { value: x[0], text: x[1], disabled: !!x[2] }); }));
      s.value = String(value);
      return s;
    };
    const text = function (key, type, value, change, more) { const num = type === 'number', i = el('input', Object.assign({ 'data-t': key, type: num ? 'text' : type, 'data-num': num ? '1' : null, autocomplete: num ? 'off' : null, value: value, oninput: function () { change(i.value); } }, more || {})); return i; };
    /* 登録したときより期間が延びた行と、登録になかった月を足した行。取り消した月は、もう登録にない月とみなす */
    const extended = function (d) {
      const old = d.id !== 'new' && byId(d.id);
      return old ? d.items.map(function (t) {
        const s = rowIn(old, t), before = old.items.filter(function (x) { return x.item === t.item; });
        if (s) return !(s.agreed && s.revoked) && (t.from < s.from || t.to > s.to) ? { text: '製品 ' + t.item + ' ' + span(d, s) + '→' + span(d, t) } : null;
        if (!before.length) return null;
        for (let p = t.from; p <= t.to; p++) if (!before.some(function (x) { return inForce(x, p); })) return { text: '製品 ' + t.item + ' ' + span(d, t) + 'を追加' };
        return null;
      }).filter(Boolean) : [];
    };
    const terms = function (d, s) { return span(d, s) + '、' + (s.price > 0 ? priceOf(s) : '単価なし') + (s.revoked ? '、' + month(d.e, s.revoked) + 'から取り消し' : '') + (s.agreed && s.since ? '、' + month(d.e, s.since) + 'の実績から比べる' : ''); };
    /* 新しく取り消した、または取り消しの月が変わった行（元の合意も残す） */
    const revokedNow = function (d) {
      const old = d.id !== 'new' && byId(d.id);
      return d.items.filter(function (t) { return t.agreed; }).map(function (t) {
        const s = rowIn(old, t), was = s && s.agreed ? s.revoked || null : null, now = t.revoked || null;
        if (was === now) return null;
        return (now ? '合意の取り消し 製品 ' + t.item + ' ' + month(d.e, now) + 'から' : '合意の取り消しをやめる 製品 ' + t.item) + (s && s.agreed ? '（元の合意：' + terms(d, s) + '）' : '');
      }).filter(Boolean);
    };
    /* 登録済みの合意（s）と、欄のいまの行（t）で、何が変わったか。合意の変更にかかわる判定は、全部これを使う。
       mark＝対象か合意済みの印を外した、price＝単価、from・to＝月（−1 早めた、1 遅らせた・延ばした）、cut＝取り消しの月、was＝もう取り消してあった合意か */
    const diffOf = function (d, s) {
      const t = rowIn(d, s), mark = !t || !t.agreed, side = function (a, b) { return a < b ? -1 : a > b ? 1 : 0; };
      return { s: s, t: t, was: !!s.revoked, mark: mark, price: !mark && t.price !== s.price, from: mark ? 0 : side(t.from, s.from), to: mark ? 0 : side(t.to, s.to), cut: !mark && (s.revoked || null) !== (t.revoked || null) };
    };
    const diffs = function (d) { const old = d.id !== 'new' && byId(d.id); return old ? old.items.filter(function (s) { return s.agreed; }).map(function (s) { return diffOf(d, s); }) : []; };
    /* 「合意の取り消し・変更」で、どう記録するか。設計の変更案の表と、上から順に1対1。1つの行に、答えは必ず1つ */
    const ruleOf = function (x) {
      const terms9 = x.price || x.from !== 0 || x.to !== 0;                                      // 取り消しの月のほかに、条件が変わったか
      if (x.mark) return 'mark';                                                                 // 止める：印を外した
      if (x.was) return terms9 ? 'closed' : 'asis';                                              // 止める：取り消し済みの合意の条件を変えた（月を早めるだけなら、そのまま）
      if (!terms9) return 'asis';                                                                // 何も変えていないか、取り消しの月だけ
      if (!x.price && x.from === 0 && x.to < 0) return 'short';                                  // 終了月だけを早めた：選んである取り消しの月か、終わりの次の月から取り消し
      if (x.cut) return 'both';                                                                  // 止める：条件の変更と、取り消しの月の両方
      if (x.price) return 'swap';                                                                // 単価を変えた：開始月から新しい合意
      if (x.from > 0) return 'late';                                                             // 止める：開始月を遅らせた
      return x.from < 0 && x.to < 0 ? 'swap' : 'asis';                                           // 早めて縮めた：入れた期間が新しい合意。延ばしただけなら、そのまま
    };
    /* 理由の欄の呼び名。「取り消し・変更」で、合意を置き換えただけ（取り消した所がない）なら「変えた」と書く */
    const whyName = function (d, kind, usual) {
      const xs = diffs(d), fresh = d.items.some(function (t) { const s = rowIn(byId(d.id), t); return t.agreed && t.revoked && !(s && s.agreed); });
      return kind === 'change' && !fresh && xs.some(function (x) { return ruleOf(x) === 'swap'; }) && xs.every(function (x) { return !x.cut && ['swap', 'asis'].indexOf(ruleOf(x)) >= 0; }) ? '合意を変えた理由' : usual;
    };
    /* 登録済みの合意を外した、または単価を変えた・期間を短くした行（区分がいる変更）。取り消しの月だけの変更は cutChanges */
    const agreeChanges = function (d) {
      return diffs(d).filter(function (x) { return x.mark || x.price || (x.was ? x.from !== 0 || x.to !== 0 : x.from > 0 || x.to < 0); }).map(function (x) {
        return { old: x.s, off: x.mark, text: '製品 ' + x.s.item + '（' + terms(d, x.s) + '）→' + (!x.t ? '対象から外す' : x.mark ? '未合意' : terms(d, x.t)) };
      });
    };
    /* 登録したあとの行。欄（draft）と区分だけから計算し、欄には何も書き戻さない。下見も、検査も、登録も、これを使う。
       入力の訂正：欄のとおりに置き換える。取り消し・変更：元の合意は消さず、ruleOf のとおりに記録する。決められないときは stop に、何を入れればよいかを書く */
    const finalOf = function (d) {
      const old = d.id !== 'new' && byId(d.id), stop = [];
      if (!old || form.agreeKind !== 'change') return { d: d, stop: stop };
      const rule = {}, items = [], no = function (s, t) { stop.push({ rid: s.rid, text: '製品 ' + s.item + '：' + t + '入れ間違いなら、区分で「入力の訂正」を選んでください。' }); };
      diffs(d).forEach(function (x) {
        const s = x.s, t = x.t, k = rule[s.rid] = ruleOf(x), was = '元の合意（' + terms(d, s) + '）';
        if (k === 'mark') no(s, was + 'を取り消すときは、' + (t ? '' : '製品の対象の印と、') + '「合意済み」の印を付けたまま、「合意の取り消し」で取り消す月を選んでください。');
        else if (k === 'closed') no(s, '取り消した合意（' + terms(d, s) + '）の単価と期間は、「合意の取り消し・変更」では変えられません（取り消しの月を早めることだけできます）。新しい合意は、値を元に戻してから、「期間を追加する」で別の行に入れてください。');
        else if (k === 'late') no(s, '開始月だけを遅らせると、' + was + 'をいつ取り消すのかが決まりません。開始月を' + month(d.e, s.from) + 'に戻し、「合意の取り消し」で取り消す月を選び、「期間を追加する」で新しい期間を入れてください。');
        else if (k === 'both') {
          const back = [x.price ? '単価を' + priceOf(s) : '', x.from ? '開始月を' + month(d.e, s.from) : '', x.to ? '終了月を' + month(d.e, s.to) : ''].filter(Boolean).join('、');
          no(s, '「合意の取り消し」の月（' + month(d.e, t.revoked) + '）と、ほかの条件が、両方変わっています。取り消すのが' + was + 'か、新しい条件か決まりません。元の合意を取り消すだけなら、' + back + 'に戻してください。条件が変わったのなら、「合意の取り消し」を「取り消しなし」に戻してください。');
        }
      });
      d.items.forEach(function (t) {
        const s = rowIn(old, t), k = s && rule[s.rid];
        if (k === 'short') items.push(Object.assign({}, s, { on: true, revoked: t.revoked || t.to + 1, since: t.since }));
        else if (k === 'swap') {
          const from = Math.max(s.from, t.from);
          items.push(Object.assign({}, s, { on: true, revoked: from <= s.to ? from : null, since: t.since }), { rid: ++rowNo, src: t.rid, item: t.item, on: true, from: t.from, to: t.to, agreed: true, price: t.price, priceText: t.priceText, revoked: null, since: null });
        } else items.push(t);
      });
      return { d: Object.assign({}, d, { items: items }), stop: stop };
    };
    const KIND = { fix: '合意の入力の訂正', change: '合意の変更' }, KIND2 = { fix: '入力の訂正', change: '合意の取り消し・変更' };
    /* 登録済みで、取り消した合意の行。対象と合意の印は変えられない。単価と期間は「入力の訂正」で直せ、取り消しの月は早めるだけ */
    const cutRow = function (t) { return !!(form && form.id && facts.cut[form.id + '|' + t.rid]); };
    /* 登録済みの合意で、取り消しの月だけを変えた行 */
    const cutChanges = function (d) {
      const old = d.id !== 'new' && byId(d.id);
      return old ? diffs(d).filter(function (x) { return x.cut; }).map(function (x) { return x.t; }) : [];
    };
    /* 合意の「入力の訂正」で「目標も直す」を選んだときの、目標の合わせ方。月ごとに、訂正のあとでその月に効いている合意の単価へ合わせる。
       効いている合意がない月（取り消したあとなど）は変えない。手で入れた目標（hand）も変えない */
    const targetMoves = function (d) {
      const items = uniq(agreeChanges(d).map(function (x) { return x.old.item; }).concat(cutChanges(d).map(function (t) { return t.item; }))), out = { moves: [], hand: [] };
      items.forEach(function (k) {
        const box = (frozen[d.id] || {})[k] || {};
        Object.keys(box).map(Number).sort(function (a, b) { return a - b; }).forEach(function (p) {
          const t = d.items.filter(function (y) { return y.item === k && y.agreed && inForce(y, p); })[0], v = t && t.price > 0 ? Math.round(t.price * 1e12) / 1e6 : null;
          const o = { item: k, p: p, was: box[p].target, now: v === null ? box[p].target : v, none: v === null };
          if (box[p].auto) out.moves.push(o); else if (v !== null && v !== o.was) out.hand.push(o);
        });
      });
      return out;
    };
    /* 中止の間は、未合意の月の目標を固定しない。再開したとき、または合意したときに固定する */
    const waits = function (d, t) { return d.status === '中止' && !t.agreed; };
    /* まだ固定していない期。登録すると、ここだけが固定される */
    const newMonths = function (d, t) {
      const st = ((result.state || {})[keyOf(d, t.item)]) || {}, has = (frozen[d.id] || {})[t.item] || {}, out = [];
      if (!FEATURES.result || waits(d, t)) return out;               // 成果を測らないときは、何も固定しない
      for (let p = Math.max(n + 1, t.from); p <= t.to; p++) if (inForce(t, p) && st[p] && !has[p]) out.push(p);
      return out;
    };
    const baseOf = function (t) { const k = t.src || t.rid; return form.base[k] || (form.base[k] = { target: '', otherP: '0', otherT: '0' }); };
    /* 登録したときの値を固定する（円、基本ケース）。すでに固定した期には、何があっても触らない */
    const check9 = function (bad) { const e = formBox.querySelector('[data-t="error"]'); if (e) e.textContent = bad.join(' '); say(bad.join(' ')); };
    const freeze = function (b0, d, base) {
      if (!FEATURES.result) return;
      const box = b0.frozen[d.id] || (b0.frozen[d.id] = {}), r = run(b0.deals, b0.costs, '基本');
      if (r.errors.length) return;
      const mine = r.deals.filter(function (x) { return x.id === d.id; })[0], yen6 = function (v) { return Math.round(v * 1e12) / 1e6; };
      d.items.forEach(function (t, i) {
        if (waits(d, t)) return;
        const st = r.state[keyOf(d, t.item)] || {}, b = base[t.rid] || { target: '', otherP: '0', otherT: '0' }, it = box[t.item] || (box[t.item] = {});
        for (let p = Math.max(n + 1, t.from); p <= t.to; p++) {
          if (!inForce(t, p) || !st[p] || it[p]) continue;             // 取り消した月より後は、その月に効いている行の目標で固定する
          it[p] = { r: input.rates[d.e].r, P: yen6(st[p].P), Q: st[p].Q, auto: b.target.trim() === '', target: b.target.trim() !== '' ? readNum(b.target) : t.agreed ? yen6(t.price) : yen6(st[p].P + (mine.items[i].uplift || 0)), otherP: readNum(b.otherP), otherT: readNum(b.otherT) };
        }
      });
    };
    const baseRate = function () { const old = form.id && byId(form.id); return old ? old.recover : 0.3; };
    const baseWhy = function () { const old = form.id && byId(form.id); return old ? old.why : ''; };
    const rateChanged = function () { return !(Math.abs(readNum(form.recoverText) / 100 - baseRate()) < 1e-9); };
    function draft() {
      const got = readNum(form.recoverText), r = got === null ? NaN : got / 100;
      return Object.assign({}, form, { id: form.id || 'new', recover: r, reason: form.status === '中止' ? form.reason.trim() : '', owner: form.owner.trim(), approver: form.approver.trim(), why: rateChanged() ? form.why.trim() : baseWhy(), items: form.items.filter(function (t) { return t.on; }) });
    }
    /* 元の合意 → 登録したあと。区分を替えると、この表だけが替わる。
       出す製品は、変え方の種類では決めない。登録の前と後で、月ごとの合意の単価を比べ、1か月でも違う製品を全部出す（期間を延ばす、合意を足す、も入る） */
    const agreeResult = function (typed, d, changes, moved) {
      const old = byId(d.id), rows = [], said = [];
      const at = function (list9, k, p) { const xs = list9.filter(function (t) { return t.item === k && inForce(t, p); }); return xs.length ? uniq(xs.map(function (t) { return t.agreed ? (t.price > 0 ? priceOf(t) : '単価なし') : '未合意'; })).join('・') : '合意なし'; };
      const works = function (list9, k, p) { return list9.filter(function (t) { return t.item === k && t.agreed && inForce(t, p); }).map(priceOf).join('・'); };
      const items = uniq(old.items.concat(d.items).map(function (t) { return t.item; })).filter(function (k) {
        if (changes.some(function (x) { return x.old.item === k; }) || moved.some(function (t) { return t.item === k; })) return true;
        for (let p = n + 1; p <= 12; p++) if (works(old.items, k, p) !== works(d.items, k, p)) return true;
        return false;
      });
      if (!items.length) return null;
      items.forEach(function (k) {
        let run9 = null;
        for (let p = n + 1; p <= 13; p++) {
          const a = p > 12 ? '' : at(old.items, k, p), b = p > 12 ? '' : at(d.items, k, p);
          if (run9 && run9.a === a && run9.b === b) { run9.to = p; continue; }
          if (run9 && !(run9.a === '合意なし' && run9.b === '合意なし')) rows.push(run9);
          run9 = { k: k, a: a, b: b, from: p, to: p };
        }
      });
      if (form.agreeKind === 'fix') changes.forEach(function (x) { said.push(x.text + '（入れた値に置き換える）'); });
      else d.items.forEach(function (t) {
        const s = rowIn(old, t), from = s && s.agreed && (s.revoked || null) !== (t.revoked || null), out = t.src && old.items.filter(function (y) { return y.rid === t.src; })[0];
        if (from) said.push('製品 ' + t.item + '：元の合意（' + terms(d, s) + '）は、' + month(d.e, t.revoked) + 'から取り消す');
        else if (s && d.items.some(function (y) { return y.src === s.rid; })) said.push('製品 ' + t.item + '：元の合意（' + terms(d, s) + '）は、そのまま');
        if (out) said.push('製品 ' + t.item + '：新しい合意（' + terms(d, t) + '）が、' + month(d.e, t.from) + 'から始まる');
      });
      if (form.agreeKind === 'fix') revokedNow(d).forEach(function (t) { said.push(t); });
      /* 区分に関係のない変更：合意を足した、合意の期間を延ばした */
      d.items.filter(function (t) { return t.agreed && !t.src; }).forEach(function (t) {
        const s = rowIn(old, t);
        if (!s || !s.agreed) said.push('製品 ' + t.item + '：合意を足す（' + terms(d, t) + '）');
        else if (!changes.some(function (x) { return x.old.rid === s.rid; }) && (t.from < s.from || t.to > s.to)) said.push('製品 ' + t.item + '：合意の期間を延ばす（' + span(d, s) + '→' + span(d, t) + '、' + priceOf(t) + '）');
      });
      return el('div', { 'class': 'du-box', style: 'margin-top:12px' }, [el('p', { 'class': 'du-cap', text: '合意は、登録するとこうなる' + (changes.length || moved.length ? '（区分：' + KIND2[form.agreeKind] + '）' : '') }), el('ul', null, said.map(function (t) { return el('li', { text: '・' + t }); })),
        table('元の合意と、登録したあとの合意の表', ['製品と月', '元の合意', '登録したあと'], rows.map(function (x) { return el('tr', { 'data-t': 'agree-row', 'data-item': x.k, 'data-from': x.from, 'data-to': x.to }, [el('th', { scope: 'row', text: '製品 ' + x.k + '（' + span(d, x) + '）' }), el('td', { 'data-l': '元の合意', text: x.a }), el('td', { 'data-l': '登録したあと', text: x.b + (x.a === x.b ? '（同じ）' : '') })]); }))]);
    };
    function drawForm() {
      { const e = formBox.querySelector('[data-t="due"]'); if (e && form && e.validity && e.validity.badInput) form.dueLost = true; }
      clear(formBox); repaint.form = null;
      if (!form) return;
      const agreeBox = el('div', { 'data-t': 'agree-result' }), preview = el('div', { 'class': 'du-box du-try', 'data-t': 'preview', style: 'margin-top:12px' }), error = el('p', { 'class': 'du-err', 'data-t': 'error', id: 'du-error', role: 'alert' });
      const save = el('button', { type: 'button', 'class': 'du-btn du-go', 'data-t': 'save-deal', style: 'scroll-margin-bottom:16px', text: form.id ? '直した内容で登録する' : '登録する', onclick: function () { if (check()) keep(); } });
      const check = function () {
        const typed = draft(), decided = finalOf(typed), d = decided.d, others = deals.filter(function (x) { return x.id !== d.id; }), messages = [], marks = [];
        const add = function (m) { if (messages.indexOf(m) < 0) messages.push(m); };
        const cell = function (t, key) { const w = formBox.querySelector('[data-t="item-row"][data-rid="' + (t.src || t.rid) + '"]'); return w && w.querySelector('[data-t="' + key + '"]'); };
        const pct = /[%％]/.test(form.recoverText);
        if (pct || faultOf(form.recoverText, 'rate')) { add('取り戻す割合：' + (pct ? '％は付けずに、数だけを入れてください（例：50）。' : faultOf(form.recoverText, 'rate'))); marks.push(formBox.querySelector('[data-t="recover"]')); }
        d.items.filter(function (t) { return t.agreed && faultOf(t.priceText, 'price'); }).forEach(function (t) { add('製品 ' + t.item + 'の合意した単価：' + faultOf(t.priceText, 'price')); marks.push(cell(t, 'item-price')); });
        const dueBox = formBox.querySelector('[data-t="due"]');
        if (dueBox && dueBox.validity && dueBox.validity.badInput) { add('期限の日付が途中です。年月日を全部入れるか、消してください。'); marks.push(dueBox); }
        else if (form.due && !/^20\d\d-\d\d-\d\d$/.test(form.due)) { add('期限の年は、2000〜2099年の4けたで入れてください。'); marks.push(dueBox); }
        const lostItems = d.id !== 'new' && costsOf(d).some(function (c) { return c.items && within(c.items, d).length < c.items.length; });
        const bad = d.recover !== d.recover ? { errors: [{ code: 'recover', id: d.id }] } : run(others.concat([d]), costs);
        duePast.style.display = pastDue(d, bad) ? '' : 'none';
        if (d.recover >= 0 && d.recover <= 1 && rateChanged() && !d.why) { add('取り戻す割合を' + rateOf(baseRate()) + 'から変えた理由を入れてください。'); marks.push(formBox.querySelector('[data-t="recover-why"]')); }
        const outside = typed.items.filter(function (t) { return t.agreed && t.revoked && (t.revoked < t.from || t.revoked > t.to) && !cutRow(t); });
        if (outside.length) {
          add('製品 ' + outside.map(function (t) { return t.item + '（' + month(d.e, t.revoked) + 'から取り消し）'; }).join('、') + '：合意の取り消しの月が、期間の外になっています。期間か、取り消しの月を直してください。');
          outside.forEach(function (t) { marks.push(cell(t, 'item-revoked')); });
        }
        const cuts = revokedNow(d);
        revokeWhy.style.display = cuts.length ? '' : 'none';
        revokeWhy.firstChild.textContent = whyName(typed, form.agreeKind, '合意を取り消した（変えた）理由') + '（必須）';
        if (cuts.length && !(form.revokeWhy || '').trim()) { add(whyName(typed, form.agreeKind, '合意を取り消した理由') + 'を入れてください。'); marks.push(formBox.querySelector('[data-t="revoke-why"]')); }
        const changes = agreeChanges(typed), moved = cutChanges(typed);          // 本人が変えた所（欄と、登録済みの合意の違い）
        agreeKind.style.display = changes.length || moved.length ? '' : 'none';
        agreeWhy.style.display = changes.length && form.agreeKind !== 'change' ? '' : 'none';
        const swaps = form.agreeKind === 'change' ? diffs(typed).filter(function (x) { return x.price && ruleOf(x) === 'swap'; }) : [];
        swapNote.style.display = swaps.length ? '' : 'none';
        swapNote.textContent = swaps.length ? swaps.map(function (x) { return '製品 ' + x.t.item + 'は' + month(d.e, x.t.from); }).join('、') + 'から新しい単価にする（開始月から変わる）。途中の月から変わったときは、開始月をその月にする。' : '';
        clear(agreeBox);
        const showResult = function () { const e = d.id === 'new' ? null : agreeResult(typed, d, changes, moved); if (e) agreeBox.appendChild(e); };
        if (!changes.length && !moved.length) showResult();             // 区分のいらない変更（合意を足す、期間を延ばす）
        else {
          const what = changes.map(function (x) { return x.text; }).concat(moved.length ? revokedNow(typed) : []).join('、');
          if (!KIND[form.agreeKind]) { add('登録済みの合意を変えようとしています：' + what + '。「入力の訂正」か「合意の取り消し・変更」かを選んでください。'); marks.push(formBox.querySelector('[data-t="agree-kind"]')); }
          else if (decided.stop.length) { decided.stop.forEach(function (x) { add(x.text); marks.push(formBox.querySelector('[data-t="item-row"][data-rid="' + x.rid + '"] [data-t="item-agreed"]')); }); marks.push(formBox.querySelector('[data-t="agree-kind"]')); }
          else {
            showResult();
            if (changes.length && form.agreeKind === 'fix' && !(form.agreeWhy || '').trim()) { add('合意の内容を変えた理由を入れてください（' + what + '）。'); marks.push(formBox.querySelector('[data-t="agree-why"]')); }
          }
        }
        const num = function (v) { const x = readNum(v); return x !== null && x === x; };
        d.items.filter(function (t) { return newMonths(d, t).length; }).forEach(function (t) {
          const b = baseOf(t), at = function (key) { return formBox.querySelector('[data-t="' + key + '"][data-rid="' + (t.src || t.rid) + '"]'); };
          if (b.target.trim() !== '' && !(readNum(b.target) > 0)) { add('製品 ' + t.item + '：目標の単価は、0より大きい円で入れてください（空なら自動）。'); marks.push(at('base-target')); }
          [['target', 'base-target', 'price'], ['otherP', 'base-other-p', 'alt'], ['otherT', 'base-other-t', 'alt']].forEach(function (x) { const e = faultOf(b[x[0]], x[2]); if (e) { add('製品 ' + t.item + 'の成果を測る基準：' + e); marks.push(at(x[1])); } });
          [['otherP', 'base-other-p'], ['otherT', 'base-other-t']].forEach(function (x) { if (!num(b[x[0]])) { add('製品 ' + t.item + '：別の理由の額を入れてください。なければ0を入れてください。'); marks.push(at(x[1])); } });
        });
        if (marks.some(function (e) { return e && baseBox.contains(e); })) baseBox.open = true;
        const plan9 = form.agreeKind === 'fix' ? targetMoves(d) : { moves: [], hand: [] }, fixT = form.targetFix === 'fix';
        const differ = plan9.moves.filter(function (o) { return o.now !== o.was; }), said9 = function (o) { return '製品 ' + o.item + 'の' + month(d.e, o.p) + ' ' + exact(o.was) + '円'; };
        targetPick.style.display = differ.length ? '' : 'none';
        targetNote.textContent = (differ.length && !fixT ? '固定した目標は、いまのまま変わりません（' + differ.map(said9).join('、') + '）。合意した単価と合わせるときは、「目標も同じ単価に直す」を選んでください。' : '')
          + (plan9.hand.length ? '手で入れた目標は変わりません（' + plan9.hand.map(said9).join('、') + '）。直すときは「固定した値を直す」で直してください。' : '');
        targetNote.style.display = targetNote.textContent ? '' : 'none';
        clear(targetBox);
        if (differ.length && fixT) targetBox.appendChild(table('変わる目標の表', ['製品と月', '前の目標', '後の目標'], plan9.moves.map(function (o) { return el('tr', null, [el('th', { scope: 'row', text: '製品 ' + o.item + '（' + month(d.e, o.p) + '）' }), el('td', { 'data-l': '前の目標', text: exact(o.was) + '円' }), el('td', { 'data-l': '後の目標', text: o.none ? 'この月は変えません（効いている合意がない）。直すときは「固定した値を直す」で' : exact(o.now) + '円' + (o.now === o.was ? '（同じ）' : '') })]); }), 'target-moves'));
        const longer = extended(d);
        extendWhy.style.display = longer.length ? '' : 'none';
        if (longer.length && !(form.extendWhy || '').trim()) { add('期間を延ばす理由を入れてください（' + longer.map(function (x) { return x.text; }).join('、') + '）。'); marks.push(formBox.querySelector('[data-t="extend-why"]')); }
        if (!d.items.length) { add('製品を1つ以上選んでください。'); form.items.forEach(function (t) { marks.push(cell(t, 'item-on')); }); }
        const lo = Math.max(n + 1, input.start[d.e]), late = d.items.filter(function (t) { return !t.agreed && t.from < lo; }), closed = lo > 12;
        if (closed ? d.items.some(function (t) { return !t.agreed; }) : late.length) {
          const hit = closed ? d.items.filter(function (t) { return !t.agreed; }) : late;
          add('製品 ' + itemsOf(hit) + '：' + (closed ? '未合意で選べる月が、今年度はもうありません。合意済みにするか、対象から外してください。' : 'いまの期間は' + hit.map(function (t) { return span(d, t); }).join('、') + '。未合意で選べるのは' + month(d.e, lo) + 'から後なので、期間を選び直してください。'));
          hit.forEach(function (t) { marks.push(cell(t, 'item-from')); if (t.to < lo) marks.push(cell(t, 'item-to')); });
        }
        (bad.errors || []).forEach(function (x) {
          if (x.code === 'recover' && pct) return;            // ％の付け方は、上で言ってある
          if (x.code === 'unknown' && lostItems) return;      // 下で、費用の名前を付けて説明する
          const hit = d.items.filter(function (t) {
            if (x.code === 'range') return t.from > t.to;
            if (x.code === 'price') return t.agreed && !(t.price > 0 && isFinite(t.price));
            const lastOf = function (s) { return s.agreed && s.revoked ? Math.min(s.to, s.revoked - 1) : s.to; };
            const dead = waits, same = function (s) { return s.item === t.item && Math.max(s.from, t.from) <= Math.min(lastOf(s), lastOf(t)); };
            return x.code === 'dup' && !dead(d, t) && (d.items.some(function (s) { return s !== t && !dead(d, s) && same(s); }) || others.some(function (y) { return y.e === d.e && y.c === d.c && y.items.some(function (s) { return !dead(y, s) && same(s); }); }));
          });
          if (x.code === 'price' && hit.every(function (t) { return faultOf(t.priceText, 'price'); }) && d.items.some(function (t) { return t.agreed && faultOf(t.priceText, 'price'); })) return;      // 桁と上限の誤りは、上で言ってある
          add((hit.length ? '製品 ' + itemsOf(hit) + '：' : '') + ERR[x.code]);
          if (x.code === 'range' || (x.code === 'dup' && hit.length)) hit.forEach(function (t) { marks.push(cell(t, 'item-from'), cell(t, 'item-to')); });
          else if (x.code === 'price') hit.forEach(function (t) { marks.push(cell(t, 'item-price')); });
          else marks.push(formBox.querySelector('[data-t="' + FIELD[x.code] + '"]'));
        });
        costs.forEach(function (c) {
          if (d.id === 'new' || !c.items || c.deal !== d.id) return;
          const left = within(c.items, d);
          if (left.length < c.items.length) {
            add('「' + costName(c) + '」の対象の製品が、この打ち手からなくなります。先に費用の「対象の製品」を直してください。');
            form.items.filter(function (t) { return c.items.indexOf(t.item) >= 0 && left.indexOf(t.item) < 0; }).forEach(function (t) { marks.push(cell(t, 'item-on')); });
          }
        });
        /* 一度発生した費用は、決裁や合意を外しても支払いが残る。編集で消えて見えないように止める */
        if (d.id !== 'new' && bad.costs) costs.forEach(function (c) {
          if (c.deal !== d.id || !facts.paid[c.id] || costState(bad, c) === '発生') return;
          add('「' + costName(c) + '」は、この打ち手の' + (c.when === 'decided' ? '決裁' : '合意') + 'で発生済みです。外すと、支払いが残るのに費用が消えて見えるため、登録できません。交渉をやめたときは、' + (c.when === 'decided' ? '決裁' : '合意') + 'を残したまま、状態を「中止」にしてください。' + (c.when === 'decided' ? '' : '値上げの合意も取り消されたときは、「合意の取り消し」で月を選んでください（値上げの効果だけが止まり、費用は残ります）。') + '費用の入れ間違いなら、費用の最新の見込みを0円に直してください。');
          if (c.when === 'decided') marks.push(formBox.querySelector('[data-t="decided"]'));
          else form.items.forEach(function (t) { const old = rowIn(byId(d.id), t); if (old && old.agreed && !(t.on && t.agreed)) marks.push(cell(t, t.on ? 'item-agreed' : 'item-on')); });
        });
        const trial = {};
        if (!messages.length) commit(writeDeal, trial, true).forEach(add);
        const lost = lostOf(d);
        lostNote.style.display = lost.length ? '' : 'none';
        lostNote.textContent = lost.length ? '登録すると残らない打ちかけがあります：' + lost.join('／') + '。要るものは、登録の前に直してください。' : '';
        flag(formBox, marks, 'du-error');
        error.textContent = messages.join(' ');
        save.disabled = messages.length > 0;
        if (messages.length) { moveNote.style.display = 'none'; paidOk.style.display = 'none'; voidOk.style.display = 'none'; clear(preview); preview.appendChild(el('p', { 'class': 'du-cap', text: 'この内容で登録した場合（' + current + 'ケース）' })); preview.appendChild(el('p', { text: '入力を直すと、ここに試算が出ます。' })); return false; }
        clear(preview).appendChild(el('p', { 'class': 'du-cap', text: 'この内容で登録した場合（' + current + 'ケース）' }));
        const mine = bad.deals.filter(function (x) { return x.id === d.id; })[0];
        const dA = gap(bad.agreed, result.agreed), dC = gap(bad.cost, result.cost), step = stepOf(result.after, bad.after, [{ parts: [dA, dC], all: gap(bad.after, result.after) }]), pair = landPair(result, bad, step);
        const was9 = inList(result.deals || [], d.id), trial0 = was9 ? was9.trial_price : 0, tstep = stepOf(trial0, mine.trial_price);
        [row('合意済みの効果の変化', step.diff(dA), 'pre-agreed', false, tone(dA)), !FEATURES.cost ? null : row('費用の着地への影響の変化', step.diff(dC), 'pre-cost', false, tone(dC)), row('着地の変化', step.diff(step.change) + step.tails[0], 'pre-change', false, tone(step.change)), row('登録する前の着地' + kari(result), pair[0], 'pre-before'), row('登録したあとの着地' + kari(bad), pair[1], 'pre-after'),
          row('この打ち手の未合意の価格の試算（着地には足さない）', tstep.diff(mine.trial_price) + tstep.tail, 'pre-trial', false, tone(mine.trial_price)),
          Math.abs(tstep.change) > 1e-9 ? row('　未合意の試算の変化（登録する前 ' + tstep.before + '）', tstep.diff(tstep.change), 'pre-trial-change', false, tone(tstep.change)) : null].filter(Boolean).forEach(function (x) { preview.appendChild(x); });
        /* この登録で、付いている費用の扱いが変わるとき（発生する・不発生になる）は、名前と着地の変化を出す */
        const moves2 = d.id === 'new' ? [] : costsOf(d).map(function (c) { return { c: c, was: costState(result, c), now: costState(bad, c) }; }).filter(function (x) { return x.was !== x.now; });
        moveNote.style.display = moves2.length ? '' : 'none';
        moveNote.textContent = moves2.length ? 'この登録で、費用の扱いが変わります。' + moves2.map(function (x) { return costName(x.c) + '（見込み ' + manOf(total(x.c.latest)) + '）が「' + x.was + '」から「' + x.now + '」に'; }).join('、') + '。費用による着地の変化：' + yen(gap(bad.cost, result.cost), 2, true) + '。' : '';
        paidWhat = moves2.filter(function (x) { return x.now === '発生'; }).map(function (x) { const k = inList(bad.costs, x.c.id); return [x.c.id, x.c.latest, x.c.budget, closedOnly(x.c.actual), x.c.known, k.adjust]; });
        if (paidWhat.length) paidWhat = [current, paidWhat, gap(bad.after, result.after)];         // 確かめる中身：ケース、費用の番号・見込み・織り込みずみの額・反映する額、着地の変化
        const redo = !!form.paidOk && !holds(form.paidOk, paidWhat);
        if (redo) form.paidOk = '';
        paidOk.querySelector('input').checked = holds(form.paidOk, paidWhat);
        clashWhat = moves2.filter(function (x) { return x.now === '不発生' && conflict(x.c, '不発生'); }).map(function (x) { return [x.c.id, laterOnly(x.c.actual)]; });
        if (form.voidOk && !holds(form.voidOk, clashWhat)) form.voidOk = '';
        voidOk.querySelector('input').checked = holds(form.voidOk, clashWhat);
        voidOk.style.display = clashWhat.length ? '' : 'none';
        if (clashWhat.length && !form.voidOk) { error.textContent = moves2.filter(function (x) { return x.now === '不発生'; }).map(function (x) { return conflict(x.c, '不発生') ? '「' + costName(x.c) + '」：' + conflict(x.c, '不発生') : ''; }).filter(Boolean).join(' ') + 'それでも不発生にするときは、確認のチェックを入れてください。'; flag(formBox, [voidOk.querySelector('input')], 'du-error'); save.disabled = true; return false; }
        const lateCost = d.status === '中止' && moves2.some(function (x) { return x.now === '発生'; });
        paidOk.style.display = lateCost ? '' : 'none';
        if (lateCost && !form.paidOk) { error.textContent = (redo ? '確かめたあとで、ケースか、支払う費用か、着地の変化が変わりました。もう一度確かめてください。' : '') + '状態が「中止」のまま、費用が発生します。着地の変化を確かめて、確認のチェックを入れてください。'; flag(formBox, [paidOk.querySelector('input')], 'du-error'); save.disabled = true; return false; }
        if (tiny(d, bad)) preview.appendChild(el('p', { 'class': 'du-sub', 'data-t': 'pre-tiny-note', text: tiny(d, bad) }));
        if (agreedNote(d)) preview.appendChild(el('p', { 'class': 'du-sub', 'data-t': 'pre-agreed-note', text: agreedNote(d) }));
        /* これから固定する値を、登録の前に全部見せる */
        const fixed = [];
        if (trial.next) Object.keys(trial.next.frozen[trial.deal] || {}).forEach(function (k) { Object.keys(trial.next.frozen[trial.deal][k]).forEach(function (p) {
          if ((((frozen[form.id] || {})[k]) || {})[p]) return;
          const m = trial.next.frozen[trial.deal][k][p];
          fixed.push('製品 ' + k + '（' + month(d.e, Number(p)) + '）：目標の単価 ' + exact(m.target) + '円' + (m.auto ? '（自動）' : '（入力した値）') + '、別の理由の額 登録時 ' + exact(m.otherP) + '円・目標 ' + exact(m.otherT) + '円、登録時の単価 ' + yenOf(m.P / 1e6) + '、評価の数量 ' + qtyWhole(m.Q));
        }); });
        if (fixed.length) preview.appendChild(fold('pre-freeze', 'pre-freeze', '登録すると固定する値を見る（' + fixed.length + '件）', [el('ul', null, fixed.map(function (t) { return el('li', { text: '・' + t }); }))]));
        if (isProv(bad)) preview.appendChild(el('p', { 'class': 'du-sub', text: '額が確かめられない費用があるため、着地は仮の額（' + costs.filter(function (c) { return bad.provisional.indexOf(c.id) >= 0 && inList(bad.costs, c.id).state !== '試算'; }).map(function (c) { return costName(c) + '：' + unsureWhy(c); }).join('、') + '）。' }));
        const far = d.items.filter(function (t) { const ms = bad.state[d.e + '|' + d.c + '|' + t.item] || {}, m = ms[Object.keys(ms).filter(function (p) { return Number(p) >= t.from && Number(p) <= t.to; })[0]]; return t.agreed && m && Math.abs(t.price / m.P - 1) > 0.3; });
        if (far.length) preview.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'price-check', text: '製品 ' + itemsOf(far) + '：合意した単価が、対策なしの単価と30%を超えて違います。1個あたりの円で入れたか、確かめてください。' }));
        const off = (FEATURES.result ? Deals.gaps(args(others.concat([d]), costs)).gaps || [] : []).filter(function (g) { return g.deal === d.id; });
        if (off.length) preview.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'pre-gap', text: '合意どおりになっていない（差が0.5%を超えた月）：' + off.map(function (g) { return gapText(d, g); }).join('、') }));
        const more9 = Deals.surplus(args(others.concat([d]), costs)).filter(function (x) { return x.deal === d.id; })[0];
        if (more9) preview.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'pre-surplus', text: surplusText(more9) }));
        if (mine.stale) preview.appendChild(el('p', { 'class': 'du-err', text: '開始月の見直しが必要' }));
        return true;
      };
      /* 成果を測る基準：まだ固定していない月がある行だけに出す。固定したあとは「成果の測定」の欄で直す */
      const baseBody = el('tbody');
      const baseBox = fold('base', 'base-box', '成果を測る基準（登録したときに固定する）', [
        el('p', { 'class': 'du-sub', text: '登録したときの単価・評価の数量・連動割合は、基本ケースの値を自動で固定する。目標の単価が空なら、合意済みは合意した単価、未合意は試算の値上げ後の単価にする。別の理由とは、契約で決まっていた改定など、この交渉のほかの値動き。固定したあとは、「成果の測定」の欄でだけ直せる。' }),
        el('div', { 'class': 'du-tw', tabindex: '0', role: 'region', 'aria-label': '成果を測る基準の表' }, el('table', { 'class': 'stack' }, [el('thead', null, el('tr', null, ['製品と、これから固定する月', '目標の単価（円）', '登録時の単価に入っている別の理由の額（円）', '目標に入っている別の理由の額（円）'].map(function (t) { return el('th', { scope: 'col', text: t }); }))), baseBody]))]);
      const drawBase = function () {
        clear(baseBody);
        const me = { id: form.id, e: form.e, c: form.c, status: form.status }, rowsOf = form.items.filter(function (t) { return t.on && newMonths(me, t).length; });
        baseBox.style.display = rowsOf.length ? '' : 'none';
        rowsOf.forEach(function (t) {
          const b = baseOf(t), name = '製品 ' + t.item + '（' + newMonths(me, t).map(function (p) { return month(form.e, p); }).join('・') + '）';
          const box = function (key, k, title, hint) { return el('td', { 'data-l': title }, text(key, 'number', b[k], function (v) { b[k] = v; check(); }, { 'data-rid': t.rid, 'aria-label': name + 'の' + title, placeholder: hint })); };
          baseBody.appendChild(el('tr', null, [el('th', { scope: 'row', text: name }), box('base-target', 'target', '目標の単価（円）', '自動'), box('base-other-p', 'otherP', '登録時の単価に入っている額（円）'), box('base-other-t', 'otherT', '目標に入っている額（円）')]));
        });
      };
      const state = result.state || {};
      /* 同じ製品のほかの行も描き直す（対象・合意・開始月を変えると、比べる月の欄を出す行が変わる） */
      const drawers = [], kin = function (t) { drawers.forEach(function (x) { if (x.t !== t && x.t.item === t.item) x.draw(); }); };
      const rows = form.items.map(function (t) {
        const box = el('div', { 'class': 'du-prod' + (t.on ? '' : ' du-off'), 'data-t': 'item-row', 'data-item': t.item, 'data-rid': t.rid });
        const mates = form.items.filter(function (x) { return x.item === t.item; }), nth = mates.indexOf(t) + 1;
        const line = lineOf(form.e, form.c).filter(function (l) { return l.item === t.item; })[0];
        const st = state[form.e + '|' + form.c + '|' + t.item] || {}, note = el('small', { style: 'font-size:14px', 'data-t': 'item-unit' });
        const unit = function (v) { return typeof v === 'number' ? yenOf(v) : 'データなし'; };
        const prices = function () {
          const ps = Object.keys(st).map(Number), p0 = ps.filter(function (p) { return p >= t.from; })[0] || ps[0];
          note.textContent = p0 ? month(form.e, p0) + 'の単価：対策なし ' + unit(st[p0].P) + '／予算 ' + unit(line.plan[p0 - 1][0] ? line.plan[p0 - 1][1] / line.plan[p0 - 1][0] : null) : '単価のデータなし';
        };
        const draw = function () {
          drawBase();
          const lo = t.agreed ? n + 1 : Math.max(n + 1, input.start[form.e]), months = [];
          for (let p = lo; p <= 12; p++) months.push([String(p), month(form.e, p)]);
          const none = !months.length;            // 未合意で選べる月が、もうない
          if (none) months.push([String(t.from), '選べる月なし']);
          const listed = function (p) {                    // いまの値が選べない月でも、消さずに見せる
            return none || p >= lo ? months : [[String(p), month(form.e, p) + '（選べない月）', true]].concat(months);
          };
          prices();
          clear(box);
          box.appendChild(el('label', { 'class': 'du-check' }, [(function () { const c = el('input', { type: 'checkbox', 'data-t': 'item-on', disabled: cutRow(t), onchange: function () { t.on = c.checked; box.setAttribute('class', 'du-prod' + (t.on ? '' : ' du-off')); draw(); kin(t); check(); const a = box.querySelector('[data-t="item-on"]'); if (a) a.focus(); } }); c.checked = t.on; return c; })(),
            el('span', null, ['製品 ' + t.item + (mates.length > 1 ? '（期間' + nth + '）' : ''), el('br'), note])]));
          box.appendChild(f('開始月', select('item-from', listed(t.from), t.from, function (v) { t.from = Number(v); draw(); kin(t); check(); const a = box.querySelector('[data-t="item-from"]'); if (a) a.focus(); }), apart(form.e)));
          box.appendChild(f('終了月', select('item-to', none ? [[String(t.to), '選べる月なし']] : listed(t.to), t.to, function (v) { t.to = Number(v); draw(); check(); const a = box.querySelector('[data-t="item-to"]'); if (a) a.focus(); }), apart(form.e)));
          box.appendChild(el('label', { 'class': 'du-check du-f', style: 'flex-direction:row' }, [(function () { const c = el('input', { type: 'checkbox', 'data-t': 'item-agreed', disabled: cutRow(t), onchange: function () {
              t.agreed = c.checked;                                             // 期間は自動でずらさない。選べない月なら、選び直してもらう
              draw(); kin(t); check(); const a = box.querySelector('[data-t="item-agreed"]'); if (a) a.focus(); } }); c.checked = t.agreed; return c; })(), el('span', { style: 'color:var(--text);font-size:16px', text: '合意済み' })]));
          box.appendChild(f('合意した単価（円、値引・リベートを引く前）', text('item-price', 'number', t.priceText, function (v) { t.priceText = v; const x = readNum(v); t.price = x === null ? null : x / 1e6; check(); }, { disabled: !t.agreed }), true));
          box.lastChild.firstChild.setAttribute('style', 'font-feature-settings:"palt"');     // 幅390で、欄の名前を1行に収める（かっこと読点を詰める）
          if (t.agreed && t.on) box.appendChild(el('p', { 'class': 'du-sub', style: 'grid-column:1/-1', 'data-t': 'price-note', text: '値引・リベート' + (input.rates && input.rates[form.e] ? '（約' + pct(input.rates[form.e].r) + '。会社の実績からの推計）' : '') + 'は、計算のときに自動で引く。' }));
          if (t.agreed) {
            const was = cutRow(t) ? facts.cut[form.id + '|' + t.rid].revoked : null, cut = was ? [] : [['', '取り消しなし']];
            for (let p = Math.max(n + 1, t.from); p <= (was ? was - 1 : t.to); p++) cut.push([String(p), month(form.e, p) + 'から']);
            if (was) cut.push([String(was), month(form.e, was) + 'から']);
            if (t.revoked && !cut.some(function (x) { return x[0] === String(t.revoked); })) cut.push([String(t.revoked), month(form.e, t.revoked) + 'から取り消し（期間の外）', true]);
            box.appendChild(f('合意の取り消し', select('item-revoked', cut, t.revoked || '', function (v) { t.revoked = v ? Number(v) : null; draw(); check(); const a = box.querySelector('[data-t="item-revoked"]'); if (a) a.focus(); }), apart(form.e)));
            if (t.revoked) box.appendChild(el('p', { 'class': 'du-sub', style: 'grid-column:1/-1', 'data-t': 'cut-note', text: was ? '取り消した合意。入れ間違いは「入力の訂正」で、単価・開始月・終了月を直せる。取り消しの月は、早めることだけできる。遅くするときや、また合意したときは、「期間を追加する」で' + month(form.e, was) + 'からの新しい行を足す。' : '登録したあとは、取り消しの月を早めることしかできない。月を確かめてから登録する。' }));
            /* 比べる始まりの欄は、その製品の合意した行のうち、いちばん早い行に出す（前から入っている行にも） */
            const inUse = function (y) { return y.on && y.agreed && !cutWhole(y); };         // 始まりの月から取り消した行は、比べる相手にしない（前の記録は残して見せる）
            if (FEATURES.result && t.since || FEATURES.result && (inUse(t) || !mates.some(inUse)) && !mates.some(function (y) { return y !== t && inUse(y) && (y.from < t.from || (y.from === t.from && mates.indexOf(y) < mates.indexOf(t))); })) {
              const past = [['', '比べない']];
              for (let p = 1; p <= n; p++) past.push([String(p), month(form.e, p) + 'から']);
              box.appendChild(f('締めた月の実績と比べる', select('item-since', past, t.since || '', function (v) { t.since = v ? Number(v) : null; check(); }, cutRow(t)), apart(form.e)));
            }
          }
            if (t.on && !mates.slice(nth).some(function (x) { return x.on; })) box.appendChild(el('button', { type: 'button', 'class': 'du-btn du-more', 'data-t': 'add-period', 'aria-label': '製品 ' + t.item + 'に期間を追加する', text: '期間を追加する（途中の月を空けるとき、単価が変わるとき）', onclick: function () {
              const from = Math.min(12, Math.max(t.agreed && t.revoked || t.to + 1, lo)), more = { rid: ++rowNo, item: t.item, on: true, from: from, to: 12, agreed: t.agreed, price: null, priceText: '', revoked: null, since: null };
              form.items.splice(form.items.indexOf(t) + 1, 0, more); drawForm();
              const a = formBox.querySelector('[data-rid="' + more.rid + '"] [data-t="item-from"]'); if (a) a.focus();
            } }));
        };
        drawers.push({ t: t, draw: draw });
        draw();
        return box;
      });
      const why = f('割合を' + rateOf(baseRate()) + 'から変えた理由（必須）', text('recover-why', 'text', form.why, function (v) { form.why = v; check(); }));
      why.style.display = rateChanged() ? '' : 'none';
      const extendWhy = f('期間を延ばす理由（必須）', text('extend-why', 'text', form.extendWhy || '', function (v) { form.extendWhy = v; check(); }));
      const revokeWhy = f('合意を取り消した（変えた）理由（必須）', text('revoke-why', 'text', form.revokeWhy || '', function (v) { form.revokeWhy = v; check(); }));
      const agreeKind = f('合意を変えた区分（必須）', select('agree-kind', [['', '選んでください'], ['fix', '入力の訂正（入れ間違い）'], ['change', '合意の取り消し・変更（合意のあとで変わった）']], form.agreeKind || '', function (v) {
        form.agreeKind = v; check();                     // 区分は、登録のときの記録のしかただけを決める。欄には触らない
      }));
      const swapNote = el('p', { 'class': 'du-sub', style: 'grid-column:1/-1;display:none', 'data-t': 'swap-note' });
      const agreeWhy = f('合意の内容を変えた理由（必須）', text('agree-why', 'text', form.agreeWhy || '', function (v) { form.agreeWhy = v; check(); }));
      const duePast = el('p', { 'class': 'du-warn', 'data-t': 'due-past', style: 'display:none', text: '期限が、見通しの基準日（' + basis + '）より前です。まだ決裁していないので、「期限超過」として「今月決めること」に出ます。日付を確かめてください。' });
      let paidWhat = [], clashWhat = [];
      const voidOk = el('label', { 'class': 'du-check', style: 'display:none' }, [el('input', { type: 'checkbox', 'data-t': 'void-ok', onchange: function () { form.voidOk = this.checked ? JSON.stringify(clashWhat) : ''; check(); } }), '試し入力の費用が残ったまま、この費用を不発生にすることを確かめた']);
      const moveNote = el('p', { 'class': 'du-warn', 'data-t': 'cost-moves' }), lostNote = el('p', { 'class': 'du-warn', 'data-t': 'lost-note', style: 'display:none' });
      const paidOk = el('label', { 'class': 'du-check' }, [(function () { const c = el('input', { type: 'checkbox', 'data-t': 'paid-ok', onchange: function () { form.paidOk = c.checked ? JSON.stringify(paidWhat) : ''; check(); } }); return c; })(), '中止のまま、この費用を支払うことを確かめた']);
      /* 合意の単価を「入力の訂正」で直したとき、固定した目標をどうするか。黙っては変えない */
      const targetPick = f('固定した目標の単価', select('target-fix', [['keep', '目標はそのままにする'], ['fix', '目標も同じ単価に直す']], form.targetFix || 'keep', function (v) { form.targetFix = v; check(); })), targetNote = el('p', { 'class': 'du-warn', 'data-t': 'target-note' }), targetBox = el('div');
      const reason = f('中止の理由（必須）', text('reason', 'text', form.reason, function (v) { form.reason = v; check(); }));
      reason.style.display = form.status === '中止' ? '' : 'none';
      formBox.appendChild(el('div', { 'class': 'du-form' }, [
        el('h3', { text: form.id ? '打ち手を直す' : '打ち手を足す' }), form.others && Object.keys(form.others).length ? el('p', { 'class': 'du-warn', 'data-t': 'reset-note', text: '取引先を選び直したので、' + Object.keys(form.others).map(function (k) { return label(form.others[k]); }).join('、') + 'で入れた内容は、この登録に入りません。その取引先に戻すと、続きから入れられます。このまま登録したら、「残した打ちかけ」に移します。' }) : null,
        form.dueLost ? el('p', { 'class': 'du-warn', 'data-t': 'due-lost', text: '期限は、年月日が途中だったので残っていません。もう一度入れてください。' }) : null,
        el('div', { 'class': 'du-grid' }, [
          f('会社と取引先（取り戻す割合30%で、試算が大きい順）', select('customer', customers.map(function (x) { return [x.e + '|' + x.c, label(x)]; }), form.e + '|' + form.c, function (v) { const k = v.split('|'), b = blank(k[0], k[1]); 
            /* 取引先ごとに打ちかけを持つ。選び直しても消さず、戻せば続きから入れられる */
            const bag = form.others || {}, key = form.e + '|' + form.c, filled = touched(form);
            delete form.others;
            if (filled) bag[key] = form;
            if (bag[v]) { form = bag[v]; delete bag[v]; } else { form = b; form.base = {}; form.recoverText = '30'; form.first = coreOf(form); }
            form.others = bag; drawForm(); if (filled) say('前の取引先で入れた内容は、外して残してあります。その取引先に戻すと、続きから入れられます。'); const s = formBox.querySelector('[data-t="customer"]'); if (s) s.focus(); }, !!form.id)),
          el('p', { 'class': 'du-sub', style: 'grid-column:1/-1', 'data-t': 'customer-effect', text: (function () { const x = customers.filter(function (y) { return y.e === form.e && y.c === form.c; })[0]; return label({ e: form.e, c: form.c }) + 'の全製品を、これからの月で、取り戻す割合30%で登録したときの試算（取引先を比べるための額）：' + (x && x.effect !== undefined ? yen(x.effect, 2, true) + '（未合意）' : '今年度は対象の月なし'); })() }),
          f('責任者', text('owner', 'text', form.owner, function (v) { form.owner = v; })), f('決裁する人', text('approver', 'text', form.approver, function (v) { form.approver = v; })), f('期限', text('due', 'date', form.due, function (v) { form.due = v; form.dueLost = false; const e = formBox.querySelector('[data-t="due-lost"]'); if (e) e.remove(); check(); }, { min: '2000-01-01', max: '2099-12-31' })),
          f('状態', select('status', STATUS.map(function (x) { return [x, x]; }), form.status, function (v) { form.status = v; reason.style.display = v === '中止' ? '' : 'none'; drawBase(); check(); })), reason,
          f('取り戻す割合（%。未合意の製品に使う仮定）', text('recover', 'number', form.recoverText, function (v) { form.recoverText = v; why.style.display = rateChanged() ? '' : 'none'; check(); }, {})), el('p', { 'class': 'du-sub', style: 'grid-column:1/-1', 'data-t': 'recover-note', text: '取り戻す割合：見通しで予算の単価に届かない分のうち、交渉で取り戻せるとみる割合。' }), why, extendWhy, revokeWhy, agreeKind, swapNote, agreeWhy, withResult(targetPick, null),
          el('label', { 'class': 'du-check' }, [(function () { const c = el('input', { type: 'checkbox', 'data-t': 'decided', onchange: function () { form.decided = c.checked; check(); } }); c.checked = form.decided; return c; })(), '決裁した'])
        ]),
        el('p', { 'class': 'du-sub', text: '合意済みの値上げは、状態を「中止」にしても続く。合意も取り消されたときは「合意の取り消し」で月を選ぶ。月は、その会社の現地の月で選ぶ' + (apart(form.e) ? '（日本の月も並べて書く）' : '') + '。見通しの基準日は' + basis + '（現地の暦）。未合意は、これからの月（初日が基準日か、それより後の月）だけを選べる。合意済みは、まだ締めていない月をすべて選べる。' + (['3000', '4000'].indexOf(form.e) >= 0 ? names[form.e] + 'は決算が3か月早い。' : '') + (form.id ? '会社と取引先は、登録したあとは変えられない（' + withCost('決裁や費用', '決裁') + 'が別の取引先に移るのを防ぐため）。変えるときは、新しい打ち手として足す。' : '') }),
        el('div', { 'class': 'du-bar' }, sideButton('to-preview', '下見と登録へ', false, function () { save.scrollIntoView({ block: 'end' }); preview.setAttribute('tabindex', '-1'); preview.focus({ preventScroll: true }); }))
      ].concat(rows, [duePast, withResult(baseBox, null), withResult(targetNote, null), withResult(targetBox, null), agreeBox, preview, lostNote, withCost(moveNote, null), withCost(paidOk, null), withCost(voidOk, null), error, el('div', { 'class': 'du-bar' }, [save, el('button', { type: 'button', 'class': 'du-btn', 'data-t': 'cancel-deal', text: 'やめる', onclick: function () { shelve('deal', form); form = null; drawForm(); drawList(); const b = list.querySelector('[data-t="add-deal"]'); if (b) b.focus(); } })])])));
      check(); repaint.form = check;
    }
    /* 区分や理由の要らない変更。黙って変わらないように、記録には残す */
    const plainChanges = function (d, old) {
      if (!old) return [];
      const out = [], put = function (name, a, b) { if (a !== b) out.push(name + ' ' + (a || '未定') + '→' + (b || '未定')); };
      put('責任者', old.owner, d.owner); put('決裁する人', old.approver, d.approver); put('期限', old.due, d.due);
      const free = function (s) { return '製品 ' + s.item + '（' + span(d, s) + '、未合意）'; };
      old.items.filter(function (s) { return !s.agreed; }).forEach(function (s) {
        const t = rowIn(d, s);
        if (!t) out.push(free(s) + '→対象から外す');
        else if (t.agreed) out.push(free(s) + '→合意 ' + terms(d, t));
        else if (t.from >= s.from && t.to <= s.to && (t.from !== s.from || t.to !== s.to)) out.push(free(s) + '→' + span(d, t));
      });
      d.items.filter(function (t) { return !rowIn(old, t); }).forEach(function (t) { out.push('製品 ' + t.item + '（' + (t.agreed ? terms(d, t) : span(d, t) + '、未合意') + '）を足す'); });
      d.items.forEach(function (t) { const s = rowIn(old, t); if (s && s.agreed && t.agreed && (s.since || null) !== (t.since || null)) out.push('製品 ' + t.item + ' 締めた月と比べる始まり ' + (s.since ? month(d.e, s.since) : 'なし') + '→' + (t.since ? month(d.e, t.since) : 'なし')); });
      return out;
    };
    /* 登録の欄の内容で、写しを直す。確かめる（check）ときも、登録するときも、同じこの1つを使う */
    function writeDeal(b, may) {
      const d = finalOf(draft()).d, src = {},  old = d.id !== 'new' && inList(b.deals, d.id);
      if (old) { d.e = old.e; d.c = old.c; d.no = old.no; }                // 会社と取引先、番号は、いつも正本から取る
      const longer = extended(d);
      d.history = (old && old.history || []).concat(rateChanged() ? ['取り戻す割合 ' + rateOf(old ? old.recover : 0.3) + '→' + rateOf(d.recover) + '（理由：' + d.why + '）'] : [],
        longer.map(function (x) { return '期間の延長 ' + x.text + '（理由：' + form.extendWhy.trim() + '）'; }), revokedNow(d).map(function (x) { return x + '（' + (old && cutChanges(d).length ? '区分：' + KIND2[form.agreeKind] + '、' : '') + '理由：' + form.revokeWhy.trim() + '）'; }),
        agreeChanges(d).map(function (x) { return KIND[form.agreeKind] + ' ' + x.text + '（理由：' + form.agreeWhy.trim() + '）'; }),
        old && old.status !== d.status ? ['状態 ' + old.status + (old.status === '中止' ? '（理由：' + old.reason + '）' : '') + '→' + d.status + (d.status === '中止' ? '（理由：' + d.reason + '）' : '')] : [],
        old && old.status === '中止' && d.status === '中止' && old.reason !== d.reason ? ['中止の理由 ' + old.reason + '→' + d.reason] : [],
        old && !!old.decided !== !!d.decided ? [d.decided ? '決裁した' : '決裁を取り消した'] : [], plainChanges(d, old));
      d.rateText = plain(readNum(form.recoverText));
      delete d.recoverText; delete d.extendWhy; delete d.revokeWhy; delete d.reset; delete d.agreeKind; delete d.agreeWhy; delete d.first; delete d.seen; delete d.others; delete d.dueLost; delete d.base; delete d.paidOk; delete d.voidOk; delete d.targetFix;
      d.items.forEach(function (t) { if (t.src) src[t.rid] = t.src; });
      d.items = d.items.map(function (t) { return { rid: t.rid, item: t.item, from: t.from, to: t.to, agreed: t.agreed, price: t.agreed ? t.price : null, priceText: t.agreed ? plain(readNum(t.priceText)) : '', revoked: t.agreed ? t.revoked : null, since: t.agreed ? t.since : null }; });
      if (!old) { d.id = 'd' + (++b.seq); d.no = ++b.dealNo; }
      may.deal = d.id; may.cut = {};
      d.items.forEach(function (t) { const k = d.id + '|' + t.rid; if (b.facts.cut[k]) may.cut[k] = form.agreeKind; });     // 取り消した行を直してよいかは、選んだ区分で決まる
      const base = Object.assign({}, form.base); Object.keys(src).forEach(function (k) { if (form.base[src[k]]) base[k] = form.base[src[k]]; });      // 手で入れた基準は、新しい合意の行に付ける
      if (old && form.agreeKind === 'fix' && form.targetFix === 'fix') {
        const moves = targetMoves(d).moves.filter(function (o) { return o.now !== o.was; });
        uniq(moves.map(function (o) { return o.item; })).forEach(function (k) {
          const mine = moves.filter(function (o) { return o.item === k; });
          d.history = d.history.concat(['固定した値の訂正 製品 ' + k + ' 目標の単価 ' + mine.map(function (o) { return month(d.e, Number(o.p)) + ' ' + exact(o.was) + '円→' + exact(o.now) + '円'; }).join('・') + '（合意の単価の訂正と一緒に直した。理由：' + form.agreeWhy.trim() + '）']);
          mine.forEach(function (o) { b.frozen[d.id][k][o.p].target = o.now; });
          may.value = (may.value || []).concat([{ d: d.id, item: k, ps: mine.map(function (o) { return String(o.p); }), field: 'target' }]);
        });
      }
      if (old) b.deals[b.deals.indexOf(old)] = d; else b.deals.push(d);
      freeze(b, d, base);
    }
    function keep() {
      const later = form.id ? moved(form.seen, 'deal', form.id) : [];
      if (later.length) { check9(['この欄を開いたあとで、登録が変わりました（' + later.map(function (x) { return x.name + ' ' + x.was + '→' + x.now; }).join('、') + '）。「やめる」で閉じて、「直す」から入れ直してください。打ちかけは残ります。']); return; }
      const may = {}, old = !!form.id, bad = commit(writeDeal, may);
      if (bad.length) { check9(bad); return; }
      const d = byId(may.deal), aside = Object.keys(form.others || {}).map(function (k) { return form.others[k]; });
      aside.forEach(function (z) { delete z.others; shelve('deal', z); });
      form = null; refresh();
      say(label(d) + 'の打ち手を' + (old ? '直しました。' : '登録しました。') + '対策を入れた後の着地は' + (isProv(result) ? '仮で' : '') + afterText() + '。前回からの差の照合は' + rec.state + '。' + (aside.length ? '前の取引先の打ちかけは、残してあります。' : ''));
      land(root, ['[data-t="add-deal"]', '[data-t="cancel-deal"]', '[data-t="deals"] button']);
    }

    /* ---- 費用 ---- */
    function drawCosts() {
      if (!FEATURES.cost) return;
      clear(costBox).setAttribute('class', 'du-list'); repaint.cost = repaint.askCost = null;
      costBox.appendChild(el('h3', { text: '費用' }));
      costBox.appendChild(el('p', { 'class': 'du-sub', text: '1つの費用に付く打ち手は1つだけ。1件の打ち手に、費用はいくつでも付けられる。対策なしの見通しに既に入っている費用は、最新の見込みとの差額だけを反映する。' }));
      costs.forEach(function (c) {
        const r = result.costs ? result.costs.filter(function (x) { return x.id === c.id; })[0] : null;
        costBox.appendChild(el('div', { 'class': 'du-item', 'data-t': 'cost-row' }, [el('div', { 'class': 'du-line' }, [el('b', { text: costName(c) }), el('span', { 'class': 'du-tag' + (r && r.state === '試算' ? ' du-open' : ''), text: r ? stateName(c, r.state) : '' }), c.known === 'unknown' ? el('span', { 'class': 'du-tag du-open', text: '入っている額は未確認' }) : null, el('span', { 'data-t': 'cost-owner', text: label(byId(c.deal)) }),
          el('span', { text: WHEN.filter(function (w) { return w[0] === c.when; })[0][1] }), r ? el('span', null, [r.state === '試算' ? '試算に効く額 ' : '着地に効く額 ', el('b', { 'class': tone(r.adjust), text: yen(r.adjust, 2, true) })]) : null]),
          r && conflict(c, r.state) ? el('p', { 'class': 'du-warn', 'data-t': 'cost-conflict', text: conflict(c, r.state) }) : null,
          el('p', { 'class': 'du-sub', 'data-t': 'cost-scope-text', text: costScope(c) }),
          el('p', { 'class': 'du-sub', 'data-t': 'cost-plan', text: c.planOpen ? '計画：まだ固定していない（中止していて、対象の製品が未合意の間は固定しない。再開したときか合意したときに、その時の最新の見込みで固定する）' : '計画（登録したときに固定。成果の目標に使う）：' + moneyList(c.plan, homeOf(c)) }),
          c.planOpen ? null : planFix(c),
          c.history && c.history.length ? el('p', { 'class': 'du-sub', 'data-t': 'cost-history', text: '変更の記録：' + c.history.join('、') }) : null,
          r ? el('p', { 'class': 'du-sub', 'data-t': 'cost-known-text', text: knownText(c, r) }) : null,
          r && r.state === '不発生' ? el('p', { 'class': 'du-sub', 'data-t': 'cost-void', text: '不発生が確定。' + (Math.abs(r.adjust) > 1e-9 ? '見通しに入っていた ' + manOf(r.adjust) + ' は、どの打ち手にも置かず、全社の「不発生で戻した費用」に入れた。' : '') + (result.deals.some(function (y) { return y.id === c.deal && y.stale; }) ? '開始月の見直しが必要。' : '') }) : null,
          askingCost === c.id
            ? askDeleteCost(c)
            : el('div', { 'class': 'du-bar' }, [el('button', { type: 'button', 'class': 'du-btn', 'data-t': 'edit-cost', 'data-id': c.id, disabled: !!costForm, 'aria-label': costName(c) + 'を直す', text: '費用を直す', onclick: function () { openCost(c); } }), el('button', { type: 'button', 'class': 'du-btn', 'data-t': 'delete-cost', 'data-id': c.id, 'aria-label': costName(c) + 'を消す', text: '費用を消す', onclick: function () { askingCost = c.id; askSigC = JSON.stringify(askWhatC()); drawCosts(); land(costBox, ['[data-t="confirm-delete-cost"]', '[data-t="cancel-delete-cost"]']); } })])]));
      });
      { const s9 = shelfPart('cost'); if (s9) costBox.appendChild(s9); }
      if (costForm) { drawCostForm(); return; }
      costBox.appendChild(el('div', { 'class': 'du-bar' }, el('button', { type: 'button', 'class': 'du-btn', 'data-t': 'add-cost', disabled: !deals.length, text: deals.length ? '費用を足す' : '費用を足す（先に打ち手を登録）', onclick: function () { costForm = { name: '', deal: deals.length === 1 ? deals[0].id : '', home: deals.length === 1 ? deals[0].e : '', items: null, when: 'any_agreed', latest: {}, text: {}, known: 'none', once: false, budget: {}, budgetText: {}, actual: {}, actualText: {}, }; drawCosts(); const i = costBox.querySelector('[data-t="cost-name"]'); if (i) i.focus(); } })));
    }
    function askDeleteCost(c) {
      const why = keepCostWhy(c), back = function () { askingCost = null; drawCosts(); const b = costBox.querySelector('[data-t="delete-cost"][data-id="' + c.id + '"]'); if (b) b.focus(); };
      if (why) return el('div', { 'class': 'du-warn', 'data-t': 'delete-cost-blocked' }, [el('p', { text: '「' + costName(c) + '」は' + why + 'ので、消せません。' + (facts.paid[c.id] ? '支払いが決まった費用は、着地に残します。払わずに済むときや入れ間違いのときは、「費用を直す」で最新の見込みを0円にしてください。' : '実績を登録した記録は残します。払わずに済むときや入れ間違いのときは、見込みと実績を0円に直してください。') }), el('div', { 'class': 'du-bar' }, sideButton('cancel-delete-cost', '閉じる', false, back))]);
      const back2 = costState(result, c) === '不発生' ? '不発生で着地に戻していた分も、なくなります。' : '', effect = el('p', { 'data-t': 'delete-effect' }), say9 = function () { effect.textContent = back2 + afterDrop(deals, costs.filter(function (x) { return x !== c; })); };
      say9(); repaint.askCost = function () { if (askingCost === c.id) say9(); };
      return el('div', { 'class': 'du-warn', 'data-t': 'delete-cost-ask' }, [el('p', { text: '「' + costName(c) + '」（付いている打ち手：' + label(byId(c.deal)) + '）を消しますか。' + costScope(c) + '。' + openOf(null, [c]) }), effect, el('div', { 'class': 'du-bar' }, [sideButton('confirm-delete-cost', '消す', true, function () {
        if (!holds(askSigC, askWhatC())) { freshAsk(); return; }
        const bad = commit(function (b) {
          b.removed.push(costGone(c));
          b.costs = b.costs.filter(function (x) { return x.id !== c.id; });
        }, { cost: c.id });
        if (bad.length) { drawCosts(); stopped(bad); return; }
        Object.keys(actDrafts).forEach(function (k) {          // 消した費用だけの打ちかけの実績も消す
          if (k.split('|')[0] !== c.deal) return;
          delete actDrafts[k].edits['c|' + c.id];
          if (!Object.keys(actDrafts[k].edits).length) delete actDrafts[k];
        });
        forget(); askingCost = null; refresh(); say(c.name + 'の費用を消しました。'); land(root, ['[data-t="add-cost"]', '[data-t="save-cost"]', '[data-t="cost-name"]']);
      }), sideButton('cancel-delete-cost', 'やめる', false, back)])]);
    }
    /* 1件で10億円以上なら、円と万円の取り違えを確かめる */
    const bigOf = function (maps) { const most = Math.max.apply(null, maps.map(function (m) { return Math.abs(total(m)); })); return most >= 1000 ? '費用の合計が' + yen(most, 1) + 'です。この欄は万円で入れます。円で入れていないか、確かめてください。' : ''; };
    function openCost(c) {
      const words = function (m) { const o = {}; Object.keys(m).forEach(function (p) { o[p] = String(Math.round(m[p] * 1e6) / 1e4); }); return o; };
      costForm = Object.assign({}, c, { home: homeOf(c), items: c.items ? c.items.slice() : null, latest: copy(c.latest), text: words(c.latest), budget: copy(c.budget), budgetText: words(c.budget), actual: closedOnly(c.actual), actualText: words(closedOnly(c.actual)), kind: '', why: '' });
      drawCosts();
      const i = costBox.querySelector('[data-t="cost-name"]'); if (i) i.focus();
    }
    /* 登録済みの費用で、変えた所。元の値も残す */
    const costChanges = function (c) {
      const old = c.id && costs.filter(function (x) { return x.id === c.id; })[0], out = [];
      if (!old) return out;
      const put = function (name, a, b) { if (a !== b) out.push(name + ' ' + a + '→' + b); };
      const whenOf = function (x) { return WHEN.filter(function (w) { return w[0] === x.when; })[0][1]; };
      put('名前', old.name, c.name.trim()); put('最新の見込み', moneyList(old.latest, homeOf(old)), moneyList(c.latest, homeOf(old))); put('発生の条件', whenOf(old), whenOf(c));
      put('対象の製品', old.items ? old.items.slice().sort().join('・') : '全製品', c.items ? c.items.slice().sort().join('・') : '全製品');
      const NAMES = { none: '入っていない', input: '入っている', unknown: '未確認' };
      put('見通しに入っているか', NAMES[old.known], NAMES[c.known]);
      put('見通しに入っている予算', moneyList(old.budget, homeOf(old)), moneyList(c.budget, homeOf(old))); put('締めた月の実績', moneyList(closedOnly(old.actual), homeOf(old)), moneyList(closedOnly(c.actual), homeOf(old)));
      put('一度だけの費用', old.once ? 'はい' : 'いいえ', c.once ? 'はい' : 'いいえ');
      return out;
    };
    function drawCostForm() {
      const c = costForm, error = el('p', { 'class': 'du-err', id: 'du-cost-error', role: 'alert' }), effect = el('div', { 'class': 'du-box du-try', 'data-t': 'cost-preview', style: 'margin-top:12px' }), products = el('div', { 'class': 'du-line', role: 'group', 'aria-label': '対象の製品', 'data-t': 'cost-items' });
      const costAhead = el('p', { 'class': 'du-warn', 'data-t': 'cost-lacking', style: 'display:none' });
      const costLost = el('p', { 'class': 'du-warn', 'data-t': 'cost-lost', style: 'display:none' });
      const save = el('button', { type: 'button', 'class': 'du-btn du-go', 'data-t': 'save-cost', text: c.id ? '直した内容で登録する' : '費用を登録する', onclick: function () {
        if (!check()) return;                              // 登録の直前に、正本との差をもう一度調べる
        const later = c.id ? moved(c.seen, 'cost', c.id) : [];
        if (later.length) { error.textContent = 'この欄を開いたあとで、登録が変わりました（' + later.map(function (x) { return x.name + ' ' + x.was + '→' + x.now; }).join('、') + '）。「やめる」で閉じて、「費用を直す」から入れ直してください。打ちかけは残ります。'; return; }
        const may = {}, bad = commit(writeCost, may);
        if (bad.length) { error.textContent = bad.join(' '); return; }
        const old = !!c.id, done = inList(costs, may.cost);
        costForm = null; refresh(); say(done.name + 'の費用を' + (old ? '直しました。' : '登録しました。') + '前回からの差の照合は' + rec.state + '。'); land(root, ['[data-t="add-cost"]']); } });
      /* 費用の欄の内容で、写しを直す。付いた打ち手・計画・これから締まる月の実績・記録は、いつも正本から取る */
      const writeCost = function (b, may) {
        const old = c.id && inList(b.costs, c.id), moves = costChanges(c);       // 「入っていない」でも、入れた予算・実績・一度だけの印は残す。計算から外すのは cost()
        const now = { name: c.name.trim(), items: c.items, when: c.when, latest: c.latest, known: c.known, once: !!c.once, budget: c.budget, actual: Object.assign(closedOnly(c.actual), old ? laterOnly(old.actual) : {}), picked: c.items ? c.items.slice() : c.picked || null };
        if (old) Object.assign(old, copy(now), { history: (old.history || []).concat(moves.length ? [moves.join('、') + '（区分：' + (c.kind === 'fix' ? '入力の訂正' : '見込みなどの変更') + '、理由：' + (c.why || '').trim() + '）'] : []) });
        else b.costs.push(Object.assign({ id: 'k' + (++b.seq), no: ++b.costNo, deal: c.deal }, copy(now), { plan: {}, planOpen: true, history: [] }));
        may.cost = old ? old.id : 'k' + b.seq;
      };
      const check = function () {
        const m = [], marks = [];
        const all = function (q) { return Array.prototype.slice.call(costBox.querySelectorAll(q)); };
        const no = function (text, cells) { m.push(text); cells.forEach(function (e) { marks.push(e); }); };
        if (!c.name.trim()) no('費用の名前を入れてください。', all('[data-t="cost-name"]'));
        if (c.askDeal) no('付ける打ち手の、月の対応を確かめてください。', all('[data-t="deal-move-ok"]'));
        else if (!c.deal) no('付ける打ち手を1つ選んでください。', all('[data-t="cost-deals"] input'));
        if (c.items && !c.items.length) no('対象の製品を選んでください。', all('[data-t="cost-items"] input'));
        const lists = [['cost-amount', c.latest]].concat(c.known !== 'none' ? [['cost-budget', c.budget], ['cost-actual', c.actual]] : []);
        const cells = function (test) { return [].concat.apply([], lists.map(function (x) { return all('[data-t="' + x[0] + '"]').filter(function (e) { const v = x[1][e.getAttribute('data-p')]; return v !== undefined && test(v); }); })); };
        const at = function (key, ps) { return all('[data-t="' + key + '"]').filter(function (e) { return ps.indexOf(Number(e.getAttribute('data-p'))) >= 0; }); };
        const me9 = Object.assign({}, c, { id: c.id || 'new-cost' }), cs9 = c.id ? costs.map(function (x) { return x.id === c.id ? me9 : x; }) : costs.concat([me9]);          // 登録した場合の費用の一覧
        const texts = [['cost-amount', c.text]].concat(c.known !== 'none' ? [['cost-budget', c.budgetText], ['cost-actual', c.actualText]] : []);
        const wrong = [].concat.apply([], texts.map(function (x) { return Object.keys(x[1]).map(function (p) { return { e: at(x[0], [Number(p)])[0], t: faultOf(x[1][p], 'man') }; }).filter(function (y) { return y.t; }); }));
        const hidden = c.known === 'none' && [c.budgetText, c.actualText].some(function (y) { return Object.keys(y).some(function (p) { return faultOf(y[p], 'man'); }); });
        if (hidden) no('入れてある予算・実績に、直す必要のある数があります。「入っていない」でも控えとして残すので、「入っている」に戻して、直すか空にしてください。', all('[data-t="cost-known"]'));
        if (wrong.length) no(wrong[0].t, wrong.filter(function (y) { return y.t === wrong[0].t; }).map(function (y) { return y.e; }));
        else if (c.known === 'input' || (c.known === 'unknown' && (written(c) || Object.keys(c.budget).length || Object.keys(closedOnly(c.actual)).length))) {
          const half = [], need = [];
          for (let p = 1; p <= n; p++) { if ((c.budget[p] === undefined) !== (c.actual[p] === undefined)) half.push(p); }
          need.push.apply(need, lackingIn(cs9, me9, current));                    // 必須の月は、いま選んでいるケースで決める
          if (c.known === 'input' && !written(c)) no('見通しに入っている額が「入っている」なら、予算か実績を入れてください。', all('[data-t="cost-budget"]'));
          else if (half.length) no('締めた月は、予算と実績の両方を入れてください。なければ0を入れてください。', at('cost-budget', half).concat(at('cost-actual', half)).filter(function (e) { return e.value === ''; }));
          else if (need.length) no('見通しに費用が入っている月は、最新の見込みも入れてください。払わない月は0を入れてください。', at('cost-amount', need));
        } else if (!Object.keys(c.latest).length) no('月ごとの見込みを、1つ以上入れてください（0円の計画なら0）。', all('[data-t="cost-amount"]'));
        const moves = costChanges(c);
        [kindBox, whyBox].forEach(function (e) { e.style.display = moves.length ? '' : 'none'; });
        if (moves.length && !c.kind) no('費用を直した区分を選んでください。', all('[data-t="cost-kind"]'));
        else if (moves.length && !c.why.trim()) no('費用を直した理由を入れてください。', all('[data-t="cost-why"]'));
        const cid = c.id || 'new-cost', mine = Object.assign({}, c, { id: cid }), others = costs.map(function (x) { return x.id === cid ? mine : x; });
        const next = m.length ? null : run(deals, c.id ? others : costs.concat([mine]));
        if (next) (next.errors || []).forEach(function (x) { if (m.indexOf(ERR[x.code]) < 0) m.push(ERR[x.code]); });
        if (next && !m.length) { const bad = commit(writeCost, {}, true); if (bad.length) no(bad.join(' '), all('[data-t="cost-when"]')); }
        const heavy = bigOf([c.latest, c.budget, closedOnly(c.actual)]);
        clear(effect).appendChild(el('p', { 'class': 'du-cap', text: 'この費用を登録した場合（' + current + 'ケース）' }));
        { const h = known.querySelector('[data-t="known-help"]'); if (h) h.textContent = '確かめるまで、仮の額として扱います。'; }      // 入力に誤りがある間は、状態を言わない（前の状態の文を残さない）
        if (m.length) effect.appendChild(el('p', { text: '入力を直すと、ここに着地への影響が出ます。' }));
        else {
          if (heavy) effect.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'cost-check', text: heavy }));
          const k = next.costs.filter(function (x) { return x.id === cid; })[0], help = known.querySelector('[data-t="known-help"]');
          if (help) help.textContent = '確かめるまで、仮の額として扱います。' + STATE[k.state].unknown;
          if (conflict(c, k.state)) effect.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'cost-conflict', text: conflict(c, k.state) }));
          const step = stepOf(result.after, next.after), pair = landPair(result, next, step);
          [row('費用の状態', stateName(c, k.state), 'cost-pre-state'), c.known !== 'none' && written(c) ? row('対策なしの見通しに入っている額（残りの月）', manOf(included(c, k)), 'cost-pre-included') : null, c.known !== 'none' && written(c) ? row('差額（この額だけを反映する）', (k.adjust > 0 ? '＋' : '') + manOf(k.adjust), 'cost-pre-diff') : null, row('着地の変化', step.diff(step.change), 'cost-pre-change', false, tone(step.change)), row('登録する前の着地' + kari(result), pair[0], 'cost-pre-before'), row('登録したあとの着地' + kari(next), pair[1], 'cost-pre-after'), row('試算の変化（着地には足さない）', yen(gap(next.trial, result.trial), 2, true), 'cost-pre-trial', false, tone(gap(next.trial, result.trial)))].filter(Boolean).forEach(function (x) { effect.appendChild(x); });
        }
        const ahead = wrong.length || !byId(c.deal) ? [] : Object.keys(data.deals_cases).filter(function (k) { return k !== current; }).map(function (k) { return { k: k, ps: lackingIn(cs9, me9, k) }; }).filter(function (x) { return x.ps.length; });
        costAhead.textContent = ahead.length ? 'ケースを替えると、見込みが未入力になる月があります：' + ahead.map(function (x) { return x.k + 'ケースは ' + x.ps.map(function (p) { return month(homeOf(c), p); }).join('・'); }).join('／') + '。その月にも、見通しに入っている額があるためです。入れないまま登録すると、そのケースの着地か試算は仮の額になります。払わない月は0を入れてください。' : '';
        costAhead.style.display = ahead.length ? '' : 'none';
        flag(costBox, marks, 'du-cost-error');
        costLost.textContent = c.id && !moves.length && ((c.why || '').trim() || c.kind) ? '登録すると残らない打ちかけがあります：費用を直した' + [c.kind ? '区分' : '', (c.why || '').trim() ? '理由「' + c.why.trim() + '」' : ''].filter(Boolean).join('と') + '（登録済みの内容から変えた所がないので、使わない）。' : '';
        costLost.style.display = costLost.textContent ? '' : 'none';
        error.textContent = m.join(' '); save.disabled = m.length > 0;
        return !m.length;
      };
      const drawItems = function () {
        clear(products);
        if (c.items && byId(c.deal)) uniq(byId(c.deal).items.map(function (t) { return t.item; })).forEach(function (x) { products.appendChild(el('label', { 'class': 'du-check' }, [(function () { const b = el('input', { type: 'checkbox', value: x, onchange: function () { c.items = b.checked ? c.items.concat([x]) : c.items.filter(function (y) { return y !== x; }); c.picked = (c.picked || []).filter(function (y) { return y !== x; }).concat(b.checked ? [x] : []); drawItems(); const a = products.querySelector('input[value="' + x + '"]'); if (a) a.focus(); check(); } }); b.checked = c.items.indexOf(x) >= 0; return b; })(), '製品 ' + x])); });
        const out = c.items ? (c.picked || []).filter(function (x) { return c.items.indexOf(x) < 0; }) : c.picked || [];
        if (out.length) products.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'items-out', text: '選んでいた製品 ' + out.join('、') + 'は、' + (c.items ? 'この打ち手にないので、対象に入らない。' : '「打ち手の全製品」の間は使わない。「選んだ製品だけ」に戻すと、また出る。') }));
      };
      /* 付く打ち手は1つだけ。登録したあとは変えられない */
      const about = function (d) { return scope(d) + '。' + (d.decided ? '決裁済み' : '決裁前'); };
      const pick = c.id ? el('p', { 'data-t': 'cost-deal-fixed', text: label(byId(c.deal)) + '。登録したあとは変えられない。' + (keepCostWhy(inList(costs, c.id)) ? '付け先を間違えたとき：この費用は' + keepCostWhy(inList(costs, c.id)) + 'ので消せない。見込みを0円に直し、正しい打ち手に新しい費用を足す。' : '付け先を間違えたときは、この費用を消して、入れ直す。') })
        : el('div', { 'class': 'du-line', role: 'radiogroup', 'aria-label': '付ける打ち手', 'data-t': 'cost-deals' }, deals.map(function (d) {
          const b = el('input', { type: 'radio', name: 'du-cost-deal', value: d.id, onchange: function () { if (!b.checked) return;
            const from = homeOf(c);
            if (typedMonths().length && apart(from) !== apart(d.e)) { c.askDeal = d.id; drawCosts(); land(costBox, ['[data-t="deal-move-ok"]']); return; }        // 暦の違う会社へ。月の対応を見せて確かめる
            c.askDeal = ''; c.home = d.e; c.deal = d.id; if (c.items) { c.picked = uniq((c.picked || []).concat(c.items)); c.items = within(c.picked, d); } drawCosts(); const a = costBox.querySelector('[data-t="cost-deals"] input[value="' + d.id + '"]'); if (a) a.focus(); } });
          b.checked = (c.askDeal || c.deal) === d.id;
          return el('label', { 'class': 'du-check' }, [b, el('span', null, [label(d), el('br'), el('small', { style: 'font-size:14px', text: about(d) })])]);
        }));
      const money = function (key, values, texts, from, to) {
        const out = [];
        for (let p = from; p <= to; p++) (function (q) { out.push(f(month(homeOf(c), q) + '（万円）', text(key, 'number', texts[q] || '', function (v) { texts[q] = v; const x = readNum(v); if (x === null) delete values[q]; else values[q] = x / 100; check(); }, { 'data-p': q, disabled: !c.deal || !!c.askDeal }))); })(p);
        return el('div', { 'class': 'du-grid' }, out);
      };
      const typedMonths = function () { const ps = {}; [c.text, c.budgetText, c.actualText].forEach(function (m) { Object.keys(m).forEach(function (p) { if (String(m[p]).trim() !== '') ps[p] = 1; }); }); return Object.keys(ps).map(Number).sort(function (a, b) { return a - b; }); };
      const moveTo = function (d) { c.askDeal = ''; c.home = d.e; c.deal = d.id; if (c.items) { c.picked = uniq((c.picked || []).concat(c.items)); c.items = within(c.picked, d); } };
      const moveBox = c.askDeal && byId(c.askDeal) ? (function () {
        const d = byId(c.askDeal), from = homeOf(c), done = function () { drawCosts(); land(costBox, ['[data-t="cost-deals"] input[value="' + (c.deal || deals[0].id) + '"]']); };
        return el('div', { 'class': 'du-warn', role: 'alert', 'data-t': 'deal-move' }, [el('p', { text: label(d) + 'は、月の数え方が違う会社です。入れてある金額の月は、次のように書き方が変わります（日本の月で見れば同じ月）。' }),
          el('ul', null, typedMonths().map(function (p) { return el('li', { text: '・' + month(from, p) + ' → ' + month(d.e, p) + '：' + [[c.text, '見込み'], [c.budgetText, '予算'], [c.actualText, '実績']].filter(function (x) { return String(x[0][p] || '').trim() !== ''; }).map(function (x) { return x[1] + ' ' + x[0][p] + '万円'; }).join('、') }); })),
          el('p', { text: '現地の月で数えて入れたつもりなら、「やめる」を押すか、付け替えたあとで月を直してください。' }),
          el('div', { 'class': 'du-bar' }, [sideButton('deal-move-ok', 'この月の対応で付ける', true, function () { moveTo(d); done(); }), sideButton('deal-move-cancel', 'やめる', false, function () { c.askDeal = ''; done(); })])]);
      })() : null;
      const cap = function (t) { return el('p', { 'class': 'du-cap', style: 'margin-top:10px', text: t }); };
      const kindBox = f('費用を直した区分（必須。固定した計画は、ここでは変わらない）', select('cost-kind', [['', '選んでください'], ['change', '見込みなどの変更'], ['fix', '入力の訂正（入れ間違い）']], c.kind || '', function (v) { c.kind = v; check(); })), whyBox = f('費用を直した理由（必須）', text('cost-why', 'text', c.why || '', function (v) { c.why = v; check(); }));
      const known = el('div', { 'data-t': 'cost-known-box' });
      const drawKnown = function () {
        clear(known);
        if (c.known === 'unknown') known.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'known-help', text: '確かめるまで、仮の額として扱います。' }));
        if (c.known === 'none') { if (written(c) || c.once) known.appendChild(el('p', { 'class': 'du-sub', 'data-t': 'cost-kept', text: '入れてある予算・実績は消えない。着地の計算には使わず、控えとして残す（予算：' + moneyList(c.budget, homeOf(c)) + '。実績：' + moneyList(closedOnly(c.actual), homeOf(c)) + (c.once ? '。一度だけの費用' : '') + '）。「入っている」に戻すと、また使う。' })); return; }
        const once = el('input', { type: 'checkbox', 'data-t': 'cost-once', onchange: function () { c.once = once.checked; check(); } });
        once.checked = c.once;
        [cap('入っている予算（12か月）'), money('cost-budget', c.budget, c.budgetText, 1, 12), cap('締めた月の実績'), money('cost-actual', c.actual, c.actualText, 1, n),
          el('label', { 'class': 'du-check' }, [once, '一度だけの費用（締めた月の予算との差を、残りの月に続けない）'])].forEach(function (e) { known.appendChild(e); });
      };
      costBox.appendChild(el('div', { 'class': 'du-form' }, [el('h3', { text: c.id ? costName(c) + 'を直す' : '費用を足す' }), el('div', { 'class': 'du-grid' }, [f('名前', text('cost-name', 'text', c.name, function (v) { c.name = v; check(); })), f('発生の条件', select('cost-when', WHEN, c.when, function (v) { c.when = v; check(); })),
        f('対象の製品', select('cost-scope', [['all', '打ち手の全製品'], ['some', '選んだ製品だけ']], c.items ? 'some' : 'all', function (v) { if (v === 'all') { c.picked = c.items; c.items = null; } else c.items = byId(c.deal) ? within(c.picked || [], byId(c.deal)) : (c.picked || []).slice(); drawItems(); check(); })),
        f('対策なしの見通しに、この費用は入っているか', select('cost-known', [['none', '入っていない'], ['input', '入っている（予算と実績を入れる）'], ['unknown', '分からない（未確認）']], c.known, function (v) { c.known = v; drawKnown(); check(); }))]),
        el('p', { 'class': 'du-cap', style: 'margin-top:10px', text: '付ける打ち手（1つだけ）' }), pick, moveBox, products, c.deal || c.askDeal ? null : el('p', { 'class': 'du-warn', 'data-t': 'cost-first', text: '先に、付ける打ち手を選んでください。月の書き方が会社で違うため、選ぶまで金額は入れられません。' }), el('p', { 'class': 'du-cap', style: 'margin-top:10px', text: '月ごとの最新の見込み（円でなく万円で入れる）' }), money('cost-amount', c.latest, c.text, n + 1, 12), known, el('div', { 'class': 'du-grid', style: 'margin-top:10px' }, [kindBox, whyBox]), effect, costAhead, costLost, error,
        el('div', { 'class': 'du-bar' }, [save, el('button', { type: 'button', 'class': 'du-btn', 'data-t': 'cancel-cost', text: 'やめる', onclick: function () { shelve('cost', costForm); costForm = null; drawCosts(); const b = costBox.querySelector('[data-t="add-cost"]'); if (b) b.focus(); } })])]));
      drawItems(); drawKnown(); check(); repaint.cost = check;
      if (!c.first) { if (c.id) c.seen = look('cost', c.id); c.first = coreOf(c); }
    }

    const table = function (name, heads, rows, key) {
      return el('div', { 'class': 'du-tw', tabindex: '0', role: 'region', 'aria-label': name, 'data-t': key }, el('table', { 'class': 'stack' }, [el('thead', null, el('tr', null, heads.map(function (t) { return el('th', { scope: 'col', text: t }); }))), el('tbody', null, rows)]));
    };
    const qtyWhole = function (v) { const t = beside(v, 0, 0, 0); return minus(v, t) + t + '個'; };          // 見せるだけのときは整数（計算と「固定した値を直す」は丸めない）
    const sideButton = function (key, t, go, act, off) { return el('button', { type: 'button', 'class': 'du-btn' + (go ? ' du-go' : ''), 'data-t': key, text: t, disabled: off, onclick: act }); };
    /* ---- 成果の測定（付録B6）。x ＝ {reg, act, m, name(製品), cost(費用の番号), mo(期), owner, more} ---- */
    const floor = data.deals_example && data.deals_example.floor || 100000;
    /* 製品の様子。合意を取り消したあとの月は、未合意（まだ合意していない）と分けて書く */
    const cutWord = function (x, k, p) { const m = x.cut ? x.cut(k, p) : ''; return m ? '合意を取り消したあと（' + m + 'から）' : ''; };
    /* 判定の欄に添える内わけ。判定の対象・未合意は数だけ（番号は「製品ごとの内訳」）、入力が要るものは名前で書き、混ぜない */
    const needOf = function (r) { return r.pending.filter(function (p) { return p.state !== '未合意'; }); };
    const pendLine = function (x, r) {
      if (!r.pending.length) return '';
      const n9 = {}, put = function (k) { n9[k] = (n9[k] || 0) + 1; }, need = needOf(r), names = need.map(function (p) { return x.reg.items[p.item] ? x.name(p.item) : x.cost(p.item); });
      r.pending.forEach(function (p) { if (p.state === '未合意') { const w = x.why0 ? x.why0(p.item, r.p) : ''; put(cutWord(x, p.item, r.p) ? '合意を取り消したあと' : w && w !== '中止' ? w : '未合意'); } });
      return ['判定の対象 ' + Object.keys(r.items).filter(function (k) { return r.items[k].effect !== null; }).length + '製品'].concat(Object.keys(n9).map(function (k) { return k + ' ' + n9[k] + '製品'; }), need.length ? ['入力が要る ' + need.length + '件：' + names.slice(0, 3).join('・') + (names.length > 3 ? ' ほか' + (names.length - 3) + '件' : '')] : []).join('、');
    };
    /* 端数だけをなくして計算し直し、それで100%になる月だけ、端数のせいだと言う。ほかの理由が混じる月は、理由を言わない */
    const fraction = function (x, r) {
      if (!r.judged || r.ratio === null || !(r.ratio < 1 && r.ratio > 0.999)) return '';
      const ks = Object.keys(r.items).filter(function (k) { const m = (x.reg.items[k].months || {})[r.p], a = (x.act.items[k] || {})[r.p]; return r.items[k].effect !== null && m && a && m.Q !== Math.round(m.Q) && a.q === Math.floor(m.Q); });
      if (!ks.length) return '';
      const reg = JSON.parse(JSON.stringify(x.reg));
      ks.forEach(function (k) { const m = reg.items[k].months[r.p]; m.Q = Math.floor(m.Q); });
      const again = Deals.measure(reg, x.act, x.floor === undefined ? floor : x.floor).months.filter(function (y) { return y.p === r.p; })[0];
      if (!again || again.ratio === null || Math.abs(again.ratio - 1) > 1e-9) return '';
      return '。評価の数量に端数（' + ks.slice(0, 2).map(function (k) { return exact(Math.round(x.reg.items[k].months[r.p].Q * 1000) / 1000) + '個'; }).join('・') + '）があるため、100%にわずかに届かない';
    };
    /* 高い・低いは、実際の単価の差で言う。別の理由を除いた差は、分けて書く */
    const riseText = function (e) {
      const more = function (v) { const t = yenOf(Math.abs(v) / 1e6).replace('円', ''); return /[1-9]/.test(t) ? 'より' + t + '円' + (v > 0 ? '高い' : '低い') : 'と同じ'; };
      return '実績の単価は、登録したとき' + more(e.diff) + (Math.abs(e.rise - e.diff) > 1e-6 ? '。別の理由を除くと、登録したとき' + more(e.rise) : '');
    };
    function resultNotes(x) {                             // 返すのは {kind, ps, text, off} の一覧。行き先は whereTo が決める
      const m = x.m, out = [], put = function (kind, ps, text, off) { out.push({ kind: kind, ps: ps, text: text, off: !!off }); }, WHY = { other: '値上げの確認がまだ。別の理由の額が空なので、なければ0を入れる', sales: '売上の金額が確かめられない', quantity: '販売数量の記録がない', quantity_minus: '販売数量がマイナス（返品だけの月か、符号の入れ間違い）', quantity_zero: '販売数量が0個なのに、売上がある。数量か売上を確かめる', plan: '登録したときの単価・数量・目標が足りない' };
      const miss = function (w, item) {
        if (w.consecutive) return '2か月連続で未達（' + w.months.map(x.mo).join('・') + '）';
        const mid = m.months.filter(function (r) { return r.p > w.months[0] && r.p < w.months[1]; }).map(function (r) { return x.mo(r.p) + 'は' + (item ? (r.items[item] ? r.items[item].state : '対象の外') : uniq(r.pending.map(function (p) { return p.state; })).join('・') || '判定なし'); });
        return '直近の判定できた2回で未達（' + w.months.map(x.mo).join('・') + '）' + (mid.length ? '。' + mid.join('、') : '');
      };
      if (m.review) put('review', m.review.months, '要確認：' + miss(m.review));
      m.warnings.forEach(function (w) { put('warning', w.months, x.name(w.item) + 'の警告：' + miss(w, w.item)); });
      Deals.notes(x.reg, x.act).forEach(function (e) { const no = x.why0 ? x.why0(e.item, e.p) : ''; put(e.kind, [e.p], x.mo(e.p) + 'の' + x.name(e.item) + '：' + (e.kind === 'unattributed' ? (cutWord(x, e.item, e.p) || '未合意') + (no ? '（' + no + '）' : '') + '。' + riseText(e) + '。帰属未確認として、成果に入れていない' : WHY[e.kind]) + '（' + x.owner + '）', e.kind === 'unattributed' && no && no !== '中止'); });
      const waiting = function (r) { return Object.keys(r.items).some(function (k) { return r.items[k].state !== '未合意'; }); };          // 判定を待っている製品がある月か
      m.months.forEach(function (r) { r.pending.filter(function (p) { return p.state === '費用の確認待ち'; }).forEach(function (p) {
        const at = x.mo(r.p) + 'の' + x.cost(p.item) + '：', by = '（' + x.owner + '）', gone = !!((x.act.erased || {})[p.item] || {})[r.p], none = !gone && ((x.act.costs || {})[p.item] || {})[r.p] === undefined;
        /* 締めた月の実績を消したことは、費用がいま発生・試算・不発生のどれでも残す。だから、発生の状態より先に見る */
        if (r.p <= x.n && gone) put('erased', [r.p], at + '締めた月の実績を消したまま、確認待ち（「実績を入れる月」でこの月を選んで片付ける）' + by);
        else if (gone) put('erased', [r.p], at + '実績を消したまま、確認待ち。払っていなければ、0円を登録する' + by, x.voided(p.item) && !waiting(r));
        else if (none) put('empty', [r.p], at + (x.voided && x.voided(p.item) ? '不発生になったが、実績の記録がない。払っていなければ、0円を登録する' : '実績が空。払った額を入れる。払っていなければ0') + by, x.voided && x.voided(p.item) && !waiting(r));
        else put('broken', [r.p], at + '金額か、対象の製品が確かめられない' + by);
      }); });
      return out.concat(x.more || []);
    }
    function resultTable(x) {
      const m = x.m, marks = Deals.notes(x.reg, x.act);
      const stateText = function (r, k) {
        const e = marks.filter(function (y) { return y.p === r.p && y.item === k; })[0], no = r.items[k].state === '未合意' && x.why0 ? x.why0(k, r.p) : '';
        const gone = r.items[k].state === '未合意' ? cutWord(x, k, r.p) : '';
        return (gone || r.items[k].state) + (no ? '（' + no + '）' : '') + (no && no !== '中止' ? '' : e && (e.kind === 'unattributed' || e.kind === 'other') ? '・帰属未確認' : '');
      };
      const rate = function (r) {                          // 70%に届かない月を「70%」と書かない
        const w = rateWord(r.ratio * 100, r.ratio < 0 ? [0] : [0, 70, 100], 0, 2);
        return w.word ? w.t : minus(r.ratio, w.t) + w.t + '%';
      };
      const td = function (name, t, wide) { return el('td', { 'data-l': name, text: t, style: wide ? 'grid-column:1/-1' : null }); };
      const heads = ['月', '目標', '利益に出た効果', '達成率', '判定に入れない費用', '判定'], heads2 = ['製品と月', '様子', '単価の改善', '単価の改善額', '効果（価格の分）', '目標（価格の分）'];
      const room = Math.max(Math.abs(m.annual || 0) * 0.05, x.floor === undefined ? floor : x.floor);       // 許す幅（年間の目標の絶対額の5%と10万円の大きい方）
      const rows2 = [];
      m.months.forEach(function (r) { Object.keys(r.items).forEach(function (k) { const i = r.items[k]; rows2.push(el('tr', null, [el('th', { scope: 'row', text: x.name(k) + '（' + x.mo(r.p) + '）' }), td(heads2[1], stateText(r, k)), td(heads2[2], i.d === null ? (i.state === '販売なし' ? '販売なし' : '−') : yenOf(i.d / 1e6)), td(heads2[3], i.improve === null ? (i.state === '販売なし' ? '販売なし' : '−') : manYen(i.improve)), td(heads2[4], manYen(i.effect)), td(heads2[5], manYen(i.goal))])); }); });
      return [table('成果の表', heads, m.months.map(function (r) {
        const pend = pendLine(x, r);
        return el('tr', { 'data-t': 'result-month', 'data-p': r.p }, [el('th', { scope: 'row', text: x.mo(r.p) }), td(heads[1], manYen(r.goal)), td(heads[2], manYen(r.effect)), td(heads[3], r.ratio === null ? '−' : rate(r)), td(heads[4], r.other_cost ? manYen(-r.other_cost) : !r.judged && x.paid && x.paid(r.p) ? '0万円' : 'なし'), td(heads[5], !r.judged ? '判定しない' + (pend ? '（' + pend + '）' : '') : (!r.miss ? '範囲内' : r.goal > 0 ? '目標の70%未満' : '目標から、決めた幅を超えて下回る') + (r.goal > 0 ? '' : '（目標との差 ' + (r.effect < r.goal ? '−' : '＋') + beside((r.effect - r.goal) / 1e4, room / 1e4, 0, 1) + '万円、許す幅 ' + round(room / 1e4, 0, 1) + '万円）') + (pend ? '（' + pend + '）' : '') + fraction(x, r), true)]);
      }), 'result-table'), rows2.length ? fold('items:' + x.key, 'items-box', '製品ごとの内訳を見る（価格の分だけ。費用を引く前）', table('製品ごとの成果の表', heads2, rows2, 'result-items')) : null, el('p', { 'class': 'du-sub', text: '年間の目標 ' + manYen(m.annual) + '（登録した全製品・全費用の合計。固定した値は変えない。製品や費用を足すと、合計は変わる）。成果の額は、着地には足さない。控除は売れた月に対応させて引いている。' })];
    }
    const RULE = '目標がプラスの月は、実績が目標の70%を下回ると未達。目標が0以下の月は、実績が目標より許す幅を超えて低いと未達（許す幅は、年間の目標の絶対額の5%と10万円の大きい方）。判定できた月で2回続けて未達なら、要確認か警告を出す。';
    const noteList = function (x) { const ns = resultNotes(x).filter(function (y) { return whereTo(y); }).map(function (y) { return y.text; }); return ns.length ? el('ul', { 'data-t': 'result-notes' }, ns.map(function (t) { return el('li', { text: '・' + t }); })) : null; };

    /* 登録した打ち手の基準。合意の期間は、いまの合意から取る */
    const inYen = function (m) { const o = {}; Object.keys(m).forEach(function (p) { o[p] = Math.round(m[p] * 1e6 * 100) / 100; }); return o; };
    const frozenItems = function (d) { return Object.keys(frozen[d.id] || {}).filter(function (k) { return Object.keys(frozen[d.id][k]).length; }); };
    function regOf(d) {
      const items = {};
      frozenItems(d).forEach(function (k) {
        const months = frozen[d.id][k];
        items[k] = { r: months[Object.keys(months)[0]].r, months: months, agreed: Object.keys(months).map(Number).filter(function (p) { return d.items.some(function (t) { return t.item === k && t.agreed && inForce(t, p); }); }).map(function (p) { return { from: p, to: p }; }) };      // 基準を固定した月だけを渡す（見通しの数量がない月は、もともと測れない）
      });
      d.items.forEach(function (t) { if (!items[t.item]) items[t.item] = { r: input.rates[d.e].r, months: {}, agreed: [] }; });          // 基準のない製品も、登録した製品として渡す（費用の対象を確かめるため）
      return { items: items, costs: costsOf(d).map(function (c) { return { id: c.id, items: c.items, plan: inYen(c.plan) }; }) };
    }
    /* 締めた月の費用の実績。記録があるかどうかで数え、0円も記録とみなす。算入の区分（着地の計算だけに使う）には左右されない */
    const paidBefore = function (c) { return closedOnly(c.actual); };
    /* これから締まる月で、一度でも実績を登録した月。消しても残り、「確認待ち」として出す */
    const everItem = function (d, k, p) { return !!facts.month['i|' + keyOf(d, k) + '|' + p]; }, everPaid = function (c, p) { return !!facts.month['c|' + c.id + '|' + p]; };
    const everAct = function (d, p) { return (p > n && frozenItems(d).some(function (k) { return frozen[d.id][k][p] && everItem(d, k, p); })) || costsOf(d).some(function (c) { return everPaid(c, p); }); };
    /* 成果の対象の月：製品の適用の月と、費用の計画・見込み・実績がある月 */
    const resultMonths = function (d) {
      const ps = {};
      frozenItems(d).forEach(function (k) { Object.keys(frozen[d.id][k]).forEach(function (p) { ps[p] = 1; }); });
      costsOf(d).forEach(function (c) { [c.plan, c.latest, laterOnly(c.actual)].forEach(function (m) { Object.keys(m).forEach(function (p) { if (Number(p) > n) ps[p] = 1; }); }); Object.keys(paidBefore(c)).forEach(function (p) { ps[p] = 1; }); for (let p = 1; p <= 12; p++) if (everPaid(c, p)) ps[p] = 1; });
      return Object.keys(ps).map(Number).sort(function (a, b) { return a - b; });
    };
    /* 実績を入れられる月。費用が付いた打ち手では、計画のない月にも費用だけを入れられる */
    const inputMonths = function (d) {
      const ps = resultMonths(d);
      if (costsOf(d).length) for (let p = n + 1; p <= 12; p++) if (ps.indexOf(p) < 0) ps.push(p);
      return ps.sort(function (a, b) { return a - b; });
    };
    const asNum = function (t) { const v = readNum(t); return v !== v ? null : v; };
    const actOf = function (d, k, p) { return (itemAct[keyOf(d, k)] || {})[p]; };
    const hasAct = function (d, p) { return frozenItems(d).some(function (k) { return frozen[d.id][k][p] && actOf(d, k, p); }) || costsOf(d).some(function (c) { return p > n ? c.actual[p] !== undefined : paidBefore(c)[p] !== undefined; }); };
    /* 入れた実績。最後に入れた月までは締めたとみなし、記録のない月は確認待ちになる */
    function measured(d) {
      const all = resultMonths(d), ps = all.filter(function (p) { return hasAct(d, p) || everAct(d, p); });
      /* 実績がどこまで入ったかは、会社・取引先・製品で共有する。別の打ち手から先の月が入っていれば、この打ち手の前の月の空も「確認待ち」 */
      let last = ps.length ? ps[ps.length - 1] : 0;
      frozenItems(d).forEach(function (k) { for (let p = n + 1; p <= 12; p++) if (actOf(d, k, p) || everItem(d, k, p)) last = Math.max(last, p); });
      const months = all.filter(function (p) { return p <= last; });
      if (!months.length) return null;
      const act = { months: months, items: {}, costs: {}, erased: {} }, more = [];
      frozenItems(d).forEach(function (k) {
        act.items[k] = {};
        months.forEach(function (p) {
          const a = actOf(d, k, p);
          if (!a || !frozen[d.id][k][p]) return;
          const v = { q: asNum(a.q), sales: asNum(a.sales), other: asNum(a.other) };
          act.items[k][p] = v;
          const t = d.items.filter(function (y) { return y.item === k && y.agreed && y.from <= p && p <= y.to && !(y.revoked && p >= y.revoked); })[0];
          if (!t || !(v.q > 0) || v.sales === null || v.sales < 0) return;
          if (v.sales === 0) more.push({ kind: 'zero', ps: [p], text: month(d.e, p) + 'の製品 ' + k + '：数量があるのに、売上が0円。入れ忘れでないか確かめる（' + (d.owner || '責任者は未定') + '）' });
          const g = Deals.priceGap(t.price * 1e6, v.sales / v.q);
          if (g !== null) more.push({ kind: 'gap', ps: [p], text: '合意どおりになっていない。' + gapText(d, { item: k, p: p, actual_price: v.sales / v.q / 1e6, agreed_price: t.price, gap: g }) + '（' + (d.owner || '責任者は未定') + '）' });
        });
      });
      costsOf(d).forEach(function (c) {
        act.costs[c.id] = inYen(Object.assign({}, paidBefore(c), laterOnly(c.actual)));
        const off = Object.keys(laterOnly(c.actual)).filter(function (p) { return c.actual[p] > 0 && c.plan[p] === undefined; }), wait = Object.keys(c.plan).filter(function (p) { return c.plan[p] > 0 && c.actual[p] === undefined; });
        if (off.length && wait.length && costState(result, c) !== '不発生') more.push({ kind: 'month', ps: off.map(Number), text: costName(c) + '：' + off.map(function (p) { return month(d.e, Number(p)); }).join('・') + 'に実績があるが、計画は' + wait.map(function (p) { return month(d.e, Number(p)); }).join('・') + '。月を取り違えていないか確かめる（' + (d.owner || '責任者は未定') + '）' });
      });
      /* 登録したあとで消した費用の実績。0円とみなさず、確認待ちとして計算に渡す */
      costsOf(d).forEach(function (c) { months.forEach(function (p) { if (everPaid(c, p) && c.actual[p] === undefined) (act.erased[c.id] = act.erased[c.id] || {})[p] = true; }); });
      const reg = regOf(d);
      /* 同じ製品・同じ月に、いま効いている合意を持つほかの打ち手 */
      const holder = function (k, p) { return deals.filter(function (x) { return x !== d && x.e === d.e && x.c === d.c && x.items.some(function (t) { return t.item === k && t.agreed && t.from <= p && p <= t.to && !(t.revoked && p >= t.revoked); }); })[0]; };
      const why0 = function (k, p) { const h = holder(k, p); return h ? '打ち手' + h.no + 'で合意' : !d.items.some(function (t) { return t.item === k; }) ? '対象から外した' : d.status === '中止' ? '中止' : ''; };
      const cut9 = function (k, p) { if (d.items.some(function (t) { return t.item === k && t.agreed && inForce(t, p); })) return ''; const t = d.items.filter(function (y) { return y.item === k && y.agreed && y.revoked && y.from <= p && p <= y.to && p >= y.revoked; })[0]; return t ? month(d.e, t.revoked) : ''; };
      return { key: d.id, n: n, why0: why0, cut: cut9, voided: function (id) { const c = inList(costs, id); return !!c && costState(result, c) === '不発生'; },  reg: reg, act: act, m: Deals.measure(reg, act, floor), name: function (k) { return '製品 ' + k + (d.items.some(function (t) { return t.item === k; }) ? '' : '（対象から外した）'); }, cost: function (id) { const c = costs.filter(function (y) { return y.id === id; })[0]; return c ? costName(c) : '費用'; }, mo: function (p) { return month(d.e, p); }, owner: d.owner || '責任者は未定', more: more, paid: function (p) { return costsOf(d).some(function (c) { return (act.costs[c.id] || {})[p] !== undefined; }); }, count: ps.filter(function (p) { return hasAct(d, p); }).length };
    }
    /* 固定した値を直す小さな欄。1つの項目だけを、理由を付けて直す */
    /* 固定した値と計画の訂正欄で、いま選んでいる項目が表のどの行か */
    const kindOf = function (v) { return v.field === undefined ? 'man' : v.field === 'Q' ? 'q' : v.field === 'P' || v.field === 'target' ? 'price' : 'alt'; };
    function fixBox(key, name, title, picks, now, apply) {
      const v = fixes[key] || { at: '', to: '', why: '' }, spot = function () { return key[0] === 'd' ? ['value', key.slice(2) + '|' + v.at + '|' + (v.field || 'target')] : ['plan', key.slice(2) + '|' + v.at]; }, gone9 = function () { return v.at && v.seen && (v.to || v.how === 'drop') ? moved(v.seen, spot()[0], spot()[1]) : []; }, error = el('p', { 'class': 'du-err', role: 'alert', 'data-t': name + '-error' });
      const box9 = el('div', { 'data-fix-clash': key });
      if (gone9().length && v.how !== 'drop' && !faultOf(v.to, kindOf(v))) {
        const x = readNum(v.to), now9 = look(spot()[0], spot()[1]), want = spot()[0] === 'plan' ? manOf(x / 100) : exact(x) + (v.field === 'Q' ? '個' : '円');
        if (x !== null && Object.keys(now9).length && Object.keys(now9).every(function (k) { return now9[k] === want; })) { box9.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'draft-tidied', text: tidyWords(Object.keys(now9).join('、')) })); delete fixes[key]; v.to = ''; v.why = ''; v.seen = null; ['fix:' + key].concat(key[0] === 'd' ? ['frozen:' + key.slice(2), 'result:' + key.slice(2)] : []).forEach(function (o) { opened[o] = true; }); }
      }
      const put = function (k) { return function (x) { fixes[key] = v; v[k] = x; if (v.at && (k === 'at' || k === 'field' || !v.seen)) v.seen = look(spot()[0], spot()[1]); error.textContent = ''; if (k !== 'why') was.textContent = now(v); noTo(); showClash(); }; };
      const was = el('p', { 'class': 'du-sub', 'data-t': name + '-now', text: now(v) });
      const toBox = f('正しい値', text(name + '-to', 'number', v.to, put('to'))), noTo = function () { toBox.style.display = v.how === 'drop' ? 'none' : ''; };
      const hit9 = gone9();
      const showClash = function () { clear(box9); const g = gone9(); if (g.length) box9.appendChild(clash(g, function () { return v.how === 'drop' ? '計画を取り消す' : v.to; }, function () { delete fixes[key]; drawList(); drawCosts(); land(root, ['[data-fix="' + key + '"] select']); }, function () { v.seen = look(spot()[0], spot()[1]); showClash(); land(root, ['[data-fix="' + key + '"] [data-t="' + name + '-save"]']); })); return g.length; };
      if (hit9.length) { showClash(); opened['fix:' + key] = true; if (key[0] === 'd') { opened['frozen:' + key.slice(2)] = true; opened['result:' + key.slice(2)] = true; } }
      const body = [
        el('div', { 'class': 'du-grid' }, picks.map(function (p) { if (v[p.key] === undefined || !p.options.some(function (o) { return o[0] === v[p.key]; })) v[p.key] = p.options[0][0]; return f(p.title, select(name + '-' + p.key, p.options, v[p.key], put(p.key))); })
          .concat([toBox, f('直す理由（必須）', text(name + '-why', 'text', v.why, put('why')))])), was, box9, error,
        el('div', { 'class': 'du-bar' }, sideButton(name + '-save', 'この項目だけを直す', false, function () {
          const m = showClash() ? '登録が変わっています。どちらを使うかを選んでください。' : v.at === '' ? '直す所を選んでください。' : v.how === 'drop' ? (!v.why.trim() ? '直す理由を入れてください。' : apply(v, null).join(' ')) : asNum(v.to) === null && !unread(v.to) ? '正しい値を、数字で入れてください。' : faultOf(v.to, kindOf(v)) ? faultOf(v.to, kindOf(v)) : asNum(v.to) === null ? '正しい値を、数字で入れてください。' : !v.why.trim() ? '直す理由を入れてください。' : apply(v, readNum(v.to)).join(' ');
          if (m) { error.textContent = m; return; }
          delete fixes[key]; refresh(); land(root, ['[data-fix="' + key + '"] select', '[data-fix="' + key + '"] summary']); say('固定した値を直しました。');
        }))];
      noTo();
      return fold('fix:' + key, name, title, body, { 'data-fix': key });
    }
    const FIELDS = [['target', '目標の単価（円）'], ['otherP', '登録時の単価に入っている別の理由の額（円）'], ['otherT', '目標に入っている別の理由の額（円）'], ['P', '登録したときの単価（円）'], ['Q', '評価の数量（個）']];
    function valueFix(d) {
      const spots = [['', '選んでください']];
      frozenItems(d).forEach(function (k) { const ps = Object.keys(frozen[d.id][k]); if (ps.length > 1) spots.push([k + '|all', '製品 ' + k + '（固定した全部の月）']); ps.forEach(function (p) { spots.push([k + '|' + p, '製品 ' + k + '（' + month(d.e, Number(p)) + '）']); }); });
      const cells = function (v) { const i = v.at.lastIndexOf('|'), k = v.at.slice(0, i), p = v.at.slice(i + 1), box = frozen[d.id][k] || {}; return { item: k, months: (p === 'all' ? Object.keys(box) : [p]).filter(function (x) { return box[x]; }), box: box }; };
      const show = function (field, x) { return exact(x) + (field === 'Q' ? '個' : '円'); };
      return fixBox('d:' + d.id, 'fix-value', '固定した値を直す（入力の訂正）', [{ key: 'at', title: '製品と月', options: spots }, { key: 'field', title: '直す項目', options: FIELDS }],
        function (v) { if (!v.at) return '選んだ項目だけが変わる。ほかの項目と、着地は変わらない。'; const c = cells(v), field = v.field || 'target'; return '製品 ' + c.item + ' ' + c.months.map(function (p) { return month(d.e, Number(p)); }).join('・') + ' の、いまの値：' + uniq(c.months.map(function (p) { return show(field, c.box[p][field]); })).join('、'); },
        function (v, x) {
          if ((v.field === 'P' || v.field === 'target') && !(x > 0)) return ['単価は、0より大きい円で入れてください。'];
          if (v.field === 'Q' && x < 0) return ['数量は、0以上で入れてください。'];
          const c = cells(v), moved = c.months.filter(function (p) { return c.box[p][v.field] !== x; });
          if (!moved.length) return ['いまの値と同じです。'];
          const text = '固定した値の訂正 製品 ' + c.item + ' ' + FIELDS.filter(function (y) { return y[0] === v.field; })[0][1].replace(/（(円|個)）$/, '') + ' ' + moved.map(function (p) { return month(d.e, Number(p)) + ' ' + show(v.field, c.box[p][v.field]) + '→' + show(v.field, x); }).join('・') + '（理由：' + v.why.trim() + '）';
          return commit(function (b) {
            moved.forEach(function (p) { const y = b.frozen[d.id][c.item][p]; y[v.field] = x; if (v.field === 'target') y.auto = false; });
            const y = inList(b.deals, d.id); y.history = (y.history || []).concat([text]);
          }, { deal: d.id, value: [{ d: d.id, item: c.item, ps: moved, field: v.field }] });
        });
    }
    function planFix(c) {
      const ps = [['', '選んでください']];
      for (let p = n + 1; p <= 12; p++) ps.push([String(p), month(homeOf(c), p)]);
      return fixBox('c:' + c.id, 'fix-plan', '固定した計画を直す（入力の訂正）', [{ key: 'at', title: '月', options: ps }, { key: 'how', title: '直し方', options: [['set', '正しい値を入れる'], ['drop', 'この月の計画を取り消す（計画なしに戻す）']] }],
        function (v) { if (v.how === 'drop') return (v.at ? 'いまの計画：' + (c.plan[v.at] === undefined ? 'なし' : manOf(c.plan[v.at])) + '。' : '') + 'その月の計画をなくす。0円の計画とは違い、' + (v.at && everPaid(c, Number(v.at)) && c.actual[v.at] === undefined ? 'ふつうは実績の記録がなくても確認待ちにしないが、この月は一度登録した実績を消しているので、計画をなくしても確認待ちが続く。' : '実績の記録がなくても確認待ちにしない。') + '最新の見込みと着地は変わらない。' + (v.to ? '「正しい値」に入れた ' + v.to + ' は使わない。' : ''); const big = readNum(v.to) >= 1e5 ? bigOf([{ a: readNum(v.to) / 100 }]) : ''; return big + (v.at ? 'いまの計画：' + (c.plan[v.at] === undefined ? 'なし' : manOf(c.plan[v.at])) + '。万円で入れる。' : '選んだ月の計画だけが変わる。最新の見込みと着地は変わらない。万円で入れる。'); },
        function (v, x) {
          if (v.how === 'drop') {
            if (c.plan[v.at] === undefined) return ['その月には、計画がありません。'];
            const gone = '固定した計画の取り消し ' + month(homeOf(c), Number(v.at)) + ' ' + manOf(c.plan[v.at]) + '→計画なし（理由：' + v.why.trim() + '）';
            return commit(function (b) { const y = inList(b.costs, c.id); y.history = (y.history || []).concat([gone]); delete y.plan[v.at]; }, { cost: c.id, plan: { c: c.id, p: v.at } });
          }
          if (x < 0) return [ERR.negative];
          const was = c.plan[v.at];
          if (was === x / 100) return ['いまの値と同じです。'];
          const text = '固定した計画の訂正 ' + month(homeOf(c), Number(v.at)) + ' ' + (was === undefined ? 'なし' : manOf(was)) + '→' + manOf(x / 100) + '（理由：' + v.why.trim() + '）';
          return commit(function (b) { const y = inList(b.costs, c.id); y.history = (y.history || []).concat([text]); y.plan[v.at] = x / 100; }, { cost: c.id, plan: { c: c.id, p: v.at } });
        });
    }
    /* 成果を測る月がないわけを、製品ごとに分けて書く */
    const noMonths = function (d) {
      const why = { cut: [], none: [], other: [] }, st = result.state || {};
      d.items.forEach(function (t) {
        const ms = st[keyOf(d, t.item)] || {}, some = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12].some(function (p) { return p > n && t.from <= p && p <= t.to && ms[p]; });
        (cutWhole(t) ? why.cut : some ? why.other : why.none).push(t.item);
      });
      const say9 = function (ks, t) { return ks.length ? '製品 ' + uniq(ks).join('、') + t : ''; };
      return say9(why.cut, 'は、合意を始まりの月から取り消してある。成果を測る月はない。') + say9(why.none, 'は、適用の月に、対策なしの見通しの数量と単価がない。成果は測れない。') + say9(why.other, 'は、成果を測る月がない。');
    };
    /* 試し入力（これから締まる月の入力）が、どこまで済んだか */
    const progress = function (d, x) {
      const mine = x.m.months.filter(function (r) { return r.p > n; }), has = mine.filter(function (r) { return hasAct(d, r.p); }), part = has.filter(function (r) { return needOf(r).length; }).length, none = mine.length - has.length;
      const past = x.m.months.some(function (r) { return r.p <= n; });
      return has.length || none ? '試し入力 ' + has.length + 'か月分（入力が終わった月 ' + (has.length - part) + '、途中の月 ' + part + (none ? '、まだの月 ' + none : '') + '）' + (past ? '、締めた月の費用の実績あり' : '') : '締めた月の費用の実績だけ';
    };
    function resultPart(d) {
      if (!FEATURES.result) return null;
      const x = measured(d), months = resultMonths(d), kids = [], add = function (e) { if (e) kids.push(e); };
      if (!months.length) add(el('p', { text: d.status === '中止' && d.items.some(function (t) { return !t.agreed; }) ? '中止の間は、未合意の月の目標を固定しない。再開したとき、または合意したときに固定する。' : noMonths(d) }));
      else {
        if (!x) add(el('p', { 'class': 'du-warn', 'data-t': 'no-actual', text: 'まだ実績がない。' + closeOf(n) + 'の時点では、' + month(d.e, months.filter(function (p) { return p > n; })[0] || n + 1) + 'から後の実績は、まだ出ていない。下の「これから締まる月の実績を入れる（試し入力）」で、出たときの見え方を確かめられる。' }));
        else { resultTable(x).forEach(add); add(el('p', { 'class': 'du-sub', text: RULE })); add(noteList(x)); }
        const early = months.filter(function (p) { return p <= n; });
        /* 締めた月の費用の実績。着地に入っているかどうかは、算入の区分で書き分ける */
        if (early.length) {
          const listed9 = function (test) { return early.map(function (p) { const cs = costsOf(d).filter(function (c) { return test(c) && paidBefore(c)[p] !== undefined; }); return cs.length ? month(d.e, p) + ' ' + cs.map(function (c) { return costName(c) + ' ' + manOf(paidBefore(c)[p]); }).join('・') : ''; }).filter(Boolean).join('、'); };
          const inside9 = listed9(function (c) { return c.known !== 'none'; }), outside9 = listed9(function (c) { return c.known === 'none'; });
          add(el('p', { 'class': 'du-sub', 'data-t': 'paid-before', text: '締めた月の費用の実績は、「判定に入れない費用」に出している。' + (inside9 ? '見通しに入っている費用（' + inside9 + '）：着地には、締めた月の実績として入っている。重ねて足さない。' : '') + (outside9 ? '見通しに入っていない費用（' + outside9 + '）：着地の計算には使っていない。' : '') + '直すときは「費用を直す」で直す。' }));
        }
        add(actInput(d, inputMonths(d)));
        const log9 = book.actLog.filter(function (x) { return x.item ? frozenItems(d).some(function (k) { return keyOf(d, k) === x.item && frozen[d.id][k][x.p]; }) : costsOf(d).some(function (c) { return c.id === x.cost; }); });
        if (log9.length) add(el('p', { 'class': 'du-sub', 'data-t': 'act-history', text: '実績の変更の記録（試し入力を含む）：' + log9.map(function (x) { return x.text; }).join('、') }));
      }
      const heads = ['製品と月', '登録したときの単価', '評価の数量', '目標の単価', '別の理由の額（登録時・目標）', '目標（価格の分）'], rows = [];
      frozenItems(d).forEach(function (k) { Object.keys(frozen[d.id][k]).forEach(function (p) { const m = frozen[d.id][k][p]; rows.push(el('tr', { 'data-t': 'base-row', 'data-item': k, 'data-p': p }, [el('th', { scope: 'row', text: '製品 ' + k + '（' + month(d.e, Number(p)) + '）' })].concat([yenOf(m.P / 1e6), qtyWhole(m.Q), exact(m.target) + '円', exact(m.otherP) + '円・' + exact(m.otherT) + '円', manYen(m.Q * (m.target - m.P - (m.otherT - m.otherP)) * (1 - m.r))].map(function (t, i) { return el('td', { 'data-l': heads[i + 1], text: t }); })))); }); });
      if (rows.length) add(fold('frozen:' + d.id, 'frozen-box', '登録したときに固定した基準を見る・直す', [el('p', { 'class': 'du-sub', text: '円、基本ケース。合意、ケース、費用を変えても動かない。' }), table('登録したときに固定した基準の表', heads, rows, 'base-table'),
        el('p', { 'class': 'du-sub', text: '連動割合 ' + pct(input.rates[d.e].r) + '。計画の費用：' + (costsOf(d).map(function (c) { return costName(c) + ' ' + moneyList(c.plan, d.e); }).join('／') || 'なし') }), valueFix(d)]));
      return fold('result:' + d.id, 'result-box', '成果の測定：' + (x ? progress(d, x) : 'まだ実績がない（' + closeOf(n) + 'の時点）'), kids, { 'data-id': d.id });
    }
    /* 同じ製品・同じ月の実績を見ている、ほかの打ち手 */
    const sharers = function (d, k, p) { return deals.filter(function (x) { return x !== d && x.e === d.e && x.c === d.c && ((frozen[x.id] || {})[k] || {})[p]; }); };
    const actWords = function (o) { return [['q', '数量', '個'], ['sales', '売上', '円'], ['other', '別の理由', '円']].filter(function (c) { return o[c[0]] !== undefined; }).map(function (c) { return c[1] + ' ' + o[c[0]] + c[2]; }).join('・'); };
    /* 実績の入力。打ち込んだ欄だけを、登録するときに正本へ移す */
    /* 打ちかけを始めたあとで登録が変わったが、打ちかけと同じ値になっただけのとき。どちらを使うかは聞かず、打ちかけを片付けて一言出す（登録は変えない） */
    const tidyWords = function (what) { return what + 'は、打ちかけと同じ値が先に登録されたので、打ちかけを片付けました。登録は変えていません。'; };
    /* 打ちかけの値が、いまの登録と全部同じか */
    const sameAct = function (d, p, edits, keys) {
      return keys.every(function (x) {
        const y = x.split('|'), v = readNum(edits[x]), o = y[0] === 'i' ? (actOf(d, y[1], p) || {})[y[2]] : inList(costs, y[1]).actual[p];
        return v === null ? o === undefined : v === v && o !== undefined && (y[0] === 'i' ? plain(v) === o : Math.abs(v / 100 - o) < 1e-12);
      });
    };
    /* 登録が変わったとき（refresh）だけ呼ぶ */
    const tidyActs = function (d) {
      const done = [];
      Object.keys(actDrafts).filter(function (k) { return k.split('|')[0] === d.id; }).forEach(function (k) {
        const p = k.split('|')[1], w = actDrafts[k], by = {};
        Object.keys(w.edits).forEach(function (x) { const y = x.split('|'), u = y[0] === 'i' ? ['item', d.id + '|' + y[1] + '|' + p] : ['paid', y[1] + '|' + p]; (by[u.join(':')] = by[u.join(':')] || { u: u, name: y[0] === 'i' ? '製品 ' + y[1] : costName(inList(costs, y[1])), edits: [] }).edits.push(x); });
        Object.keys(by).forEach(function (id) {
          const g = by[id], same = sameAct(d, p, w.edits, g.edits);
          if (!same || !moved((w.seen || {})[id], g.u[0], g.u[1]).length) return;
          g.edits.forEach(function (x) { delete w.edits[x]; }); delete w.seen[id];
          done.push(month(d.e, Number(p)) + 'の' + g.name);
        });
        if (!Object.keys(w.edits).length && !w.clearing) delete actDrafts[k];
      });
      if (done.length) { tidied[d.id] = tidyWords(done.join('、')); say(tidied[d.id]); }
    };
    function actInput(d, months) {
      const area = el('div', { 'data-t': 'act-box' }), a = { p: actPick[d.id] || '' }, D9 = function (p) { return actDrafts[d.id + '|' + p]; };
      area.appendChild(el('p', { 'class': 'du-cap', style: 'margin-top:10px', text: 'これから締まる月の実績を入れる（試し入力）' }));
      area.appendChild(el('p', { 'class': 'du-sub', text: '' + closeOf(n) + 'より後の月は、まだ実績が出ていない。出たときに成果がどう見えるかを、試しに入れて確かめる欄。成果の測定だけに使い、着地は変わらない。元の仕訳とは照合していない。同じ製品の実績は1つだけで、その製品を持つほかの打ち手にも同じ値が出る。間の月に記録がなければ、その月は確認待ちになる。' }));
      if (a.p && months.indexOf(Number(a.p)) < 0) a.p = '';
      if (tidied[d.id]) area.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'draft-tidied', text: tidied[d.id] }));
      area.appendChild(f('実績を入れる月', select('act-month', [['', '選んでください']].concat(months.map(function (p) { return [String(p), month(d.e, p) + (p <= n ? '（締めた月・費用だけ）' : frozenItems(d).some(function (k) { return frozen[d.id][k][p]; }) ? '' : '（費用だけ）') + (hasAct(d, p) ? '（入力済み）' : '') + (String(p) !== a.p && D9(p) && Object.keys(D9(p).edits).length ? '（打ちかけ）' : '')]; })), a.p, function (v) { actPick[d.id] = v; delete tidied[d.id]; opened['result:' + d.id] = true; drawList(); const s = list.querySelector('[data-t="result-box"][data-id="' + d.id + '"] [data-t="act-month"]'); if (s) s.focus(); })));
      const halves = months.filter(function (p) { return String(p) !== a.p && D9(p) && Object.keys(D9(p).edits).length; });
      if (halves.length) area.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'act-half', text: 'まだ登録していない打ちかけの実績があります：' + halves.map(function (p) { return month(d.e, p); }).join('・') + '。その月を選ぶと、続きから入れられます。' }));
      if (!a.p) return area;
      const key9 = d.id + '|' + a.p, w9 = actDrafts[key9] || { edits: {} };
      a.edits = w9.edits;
      if (!w9.seen) w9.seen = {};
      /* 1つの単位（製品の3つの値、または1つの費用）に手を入れ始めたとき、登録済みの値を控える */
      const unitOf = function (k) { const x = k.split('|'); return x[0] === 'i' ? ['item', d.id + '|' + x[1] + '|' + a.p] : ['paid', x[1] + '|' + a.p]; };
      const touch = function (k) { if (tidied[d.id]) { delete tidied[d.id]; const e = area.querySelector('[data-t="draft-tidied"]'); if (e) e.remove(); } actDrafts[key9] = w9; if (k) { const u = unitOf(k), id = u.join(':'); if (!w9.seen[id]) w9.seen[id] = look(u[0], u[1]); } };
      const units = function () { const o = {}; Object.keys(a.edits).forEach(function (k) { const u = unitOf(k); (o[u.join(':')] = o[u.join(':')] || { kind: u[0], key: u[1], edits: [] }).edits.push(k); }); return o; };
      const stale9 = function () { const o = units(); return Object.keys(o).filter(function (id) { return moved(w9.seen[id], o[id].kind, o[id].key).length && !sameAct(d, a.p, a.edits, o[id].edits); }).map(function (id) { return Object.assign({ id: id, diffs: moved(w9.seen[id], o[id].kind, o[id].key) }, o[id]); }); };
      if (Number(a.p) <= n) {
        area.appendChild(el('p', { 'class': 'du-cap', 'data-t': 'act-chosen', text: month(d.e, Number(a.p)) + 'の実績（締めた月。費用だけ）' }));
        area.appendChild(el('ul', { 'data-t': 'act-closed' }, costsOf(d).filter(function (c) { return paidBefore(c)[a.p] !== undefined; }).map(function (c) { return el('li', { text: '・' + costName(c) + '：実績 ' + manOf(c.actual[a.p]) }); })));
        const lost9 = costsOf(d).filter(function (c) { return everPaid(c, Number(a.p)) && c.actual[a.p] === undefined; });
        if (lost9.length) area.appendChild(el('div', { 'class': 'du-warn', 'data-t': 'clear-ask' }, [el('p', { text: lost9.map(costName).join('、') + 'の' + month(d.e, Number(a.p)) + 'の実績は、もう消してあり、「確認待ち」で残っています。' + (lost9.some(function (c) { return c.known !== 'none'; }) ? '払ったのなら額を、払っていなければ0円を、「費用を直す」の「締めた月の実績」に入れてください。' : '') + '入れ間違いだったときは、「月ごと外す」を選んでください（記録には残ります）。' }), el('div', { 'class': 'du-bar' }, sideButton('confirm-drop-act', '月ごと外す（月の入れ間違い）', false, function () {
          const p9 = Number(a.p), keys = lost9.map(function (c) { return 'c|' + c.id + '|' + p9; });
          const bad = commit(function (b) { keys.forEach(function (k) { delete b.facts.month[k]; }); b.actLog.push({ p: p9, cost: lost9[0].id, text: month(d.e, p9) + ' ' + lost9.map(costName).join('、') + ' 確認待ち→月ごと外した（' + whenNow() + '、打ち手' + d.no + 'の欄から、理由：月の入れ間違い）' }); }, { drop: keys });
          if (bad.length) { stopped(bad); return; }
          actPick[d.id] = ''; refresh(); land(list, [inResult(d.id, 'act-month'), inResult(d.id)]); say(month(d.e, p9) + 'の実績を、月ごと外しました。');
        }))]));
        area.appendChild(el('p', { 'class': 'du-sub', text: '締めた月の費用の実績は、「費用を直す」の「締めた月の実績」で直す。' }));
        return area;
      }
      const p = Number(a.p), here = frozenItems(d).filter(function (k) { return frozen[d.id][k][p]; }), mineCosts = costsOf(d), cols = [['q', '販売数量（個）', 'act-q'], ['sales', '売上（円）', 'act-sales'], ['other', '別の理由の額（1個あたり、円）', 'act-other']];
      area.appendChild(el('p', { 'class': 'du-cap', 'data-t': 'act-chosen', text: month(d.e, p) + 'の実績' + (here.length ? '' : '（費用だけ）') + (hasAct(d, p) ? '（入力済み）' : '（まだ入力していない）') }));
      const box = function (key, name, saved, more) { return text(name, 'number', a.edits[key] !== undefined ? a.edits[key] : saved, function (v) { touch(key); a.edits[key] = v; ready(); }, more); };
      if (here.length) {
        const shared = here.map(function (k) { return { k: k, who: sharers(d, k, p) }; }).filter(function (x) { return x.who.length; });
        if (shared.length) area.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'act-shared', text: shared.map(function (x) { return '製品 ' + x.k + 'は、' + x.who.map(label).join('、') + 'と同じ実績を見ています。'; }).join('') + 'ここで直すと、その打ち手の成果も変わります。' }));
        area.appendChild(el('p', { 'class': 'du-sub', text: '別の理由（契約で決まっていた改定など）がないと確かめたら0を入れる。確かめていない欄は空のままにする（確認待ちになる）。売れなかった月は、数量0・売上0と入れる。金額は予算レートの円。' }));
        area.appendChild(table(month(d.e, p) + 'の実績の入力の表', ['製品'].concat(cols.map(function (c) { return c[1]; })), here.map(function (k) { const o = actOf(d, k, p) || {}; return el('tr', null, [el('th', { scope: 'row', text: '製品 ' + k })].concat(cols.map(function (c) { return el('td', { 'data-l': c[1] }, box('i|' + k + '|' + c[0], c[2], o[c[0]] || '', { 'data-item': k, 'data-was': o[c[0]] === undefined ? null : '製品 ' + k + 'の' + c[1] + ' ' + o[c[0]], 'aria-label': '製品 ' + k + 'の' + c[1] })); }))); }), 'act-table'));
      } else area.appendChild(el('p', { 'class': 'du-sub', text: 'この月は、費用だけを入れる（製品の適用の月ではない）。' }));
      area.appendChild(el('div', { 'class': 'du-grid' }, mineCosts.map(function (c) { return f(costName(c) + 'の実績（万円）。' + (c.plan[p] !== undefined ? 'この月の計画 ' + manOf(c.plan[p]) + '。払わなければ0' : 'この月の計画はない。計画があるのは ' + moneyList(c.plan, d.e)), box('c|' + c.id, 'act-cost', c.actual[p] === undefined ? '' : String(Math.round(c.actual[p] * 1e6) / 1e4), { 'data-id': c.id, 'data-was': c.actual[p] === undefined ? null : costName(c) + ' ' + manOf(c.actual[p]) })); })));
      const errId = 'du-act-error-' + d.id + '-' + p, error = el('p', { 'class': 'du-err', role: 'alert', id: errId, 'data-t': 'act-error' });
      const saveAct = sideButton('save-act', 'この月の実績を登録する', true, function () {
        if (!ready()) return;
        const olds = replaced(), why9 = (w9.why || '').trim();
        const bad = commit(function (b) {
          olds.forEach(function (x) { b.actLog.push(Object.assign({ p: p, text: month(d.e, p) + ' ' + x.name + ' ' + x.was + '→' + x.now + '（' + whenNow() + '、打ち手' + d.no + 'の欄から、理由：' + (why9 || (x.now === '記録なし' ? '消去' : '上書き')) + '）' }, x.at)); });
          here.forEach(function (k) { cols.forEach(function (c) {
            const v = a.edits['i|' + k + '|' + c[0]];
            if (v === undefined) return;
            const all = b.itemAct[keyOf(d, k)] || (b.itemAct[keyOf(d, k)] = {}), o = Object.assign({}, all[p]);
            const x = readNum(v);
            if (x === null) delete o[c[0]]; else o[c[0]] = plain(x);
            if (Object.keys(o).length) all[p] = o; else delete all[p];
          }); });
          mineCosts.forEach(function (c) { const v = a.edits['c|' + c.id]; if (v === undefined) return; const x = readNum(v), y = inList(b.costs, c.id); if (x === null) delete y.actual[p]; else y.actual[p] = x / 100; });
        }, { act: { d: d.id, p: p } });
        if (bad.length) { error.textContent = bad.join(' '); return; }
        delete actDrafts[key9]; actPick[d.id] = ''; refresh(); land(list, [inResult(d.id, 'act-month'), inResult(d.id)]); say(month(d.e, p) + 'の実績（試し入力）を登録しました。');
      });
      const hint = el('p', { 'class': 'du-warn', 'data-t': 'act-check' });
      /* 登録済みの値を置き換える所。前の値を記録に残す */
      const replaced = function () {
        const out = [];
        Object.keys(a.edits).forEach(function (k) {
          const x = k.split('|'), v = readNum(a.edits[k]);
          if (x[0] === 'i') { const o = (actOf(d, x[1], p) || {})[x[2]], c = { q: ['販売数量', '個'], sales: ['売上', '円'], other: ['別の理由の額', '円'] }[x[2]]; if (o !== undefined && (v === null || plain(v) !== o)) out.push({ name: '製品 ' + x[1] + 'の' + c[0], was: o + c[1], now: v === null ? '記録なし' : plain(v) + c[1], at: { item: keyOf(d, x[1]) } }); }
          else { const c = inList(costs, x[1]), o = c && c.actual[p]; if (o !== undefined && (v === null || Math.abs(v / 100 - o) > 1e-12)) out.push({ name: costName(c) + 'の実績', was: manOf(o), now: v === null ? '記録なし' : manOf(v / 100), at: { cost: c.id } }); }
        });
        return out;
      };
      const actWhy = f('実績を直す・消す理由（空なら「上書き」「消去」と記録する）', text('act-why', 'text', w9.why || '', function (v) { w9.why = v; touch(); }));
      const clashAt = el('div', { 'data-t': 'act-clash' });
      const drawClash = function () {
        clear(clashAt);
        const g = stale9();
        if (!g.length) return 0;
        const all = [].concat.apply([], g.map(function (x) { return x.diffs; })), mine = function (nm) {
          for (let i = 0; i < g.length; i++) for (let y = 0; y < g[i].edits.length; y++) { const k = g[i].edits[y], x = k.split('|'); if (x[0] === 'c' ? nm === costName(inList(costs, x[1])) + 'の実績' : nm === '製品 ' + x[1] + 'の' + { q: '販売数量', sales: '売上', other: '別の理由の額' }[x[2]]) return a.edits[k] === '' ? '空（記録を消す）' : a.edits[k]; }
          return '打っていない（いまの登録のまま）';
        };
        clashAt.appendChild(clash(all, mine, function () { g.forEach(function (x) { x.edits.forEach(function (k) { delete a.edits[k]; }); delete w9.seen[x.id]; }); if (!Object.keys(a.edits).length) delete actDrafts[key9]; drawList(); land(list, [inResult(d.id, 'act-month')]); say('いまの登録を残しました。'); },
          function () { g.forEach(function (x) { w9.seen[x.id] = look(x.kind, x.key); }); ready(); land(area, ['[data-t="save-act"]']); say('打ちかけを使います。登録すると置き換わります。'); }));
        return g.length;
      };
      /* 打ち込んだ値と、もとの値から、登録したあとの1行を作る */
      const afterRow = function (k) { const o = Object.assign({}, actOf(d, k, p)), r = {}; cols.forEach(function (c) { const v = a.edits['i|' + k + '|' + c[0]]; r[c[0]] = readNum(v === undefined ? o[c[0]] : v); }); return r; };
      const ready = function () {
        const KIND9 = { 'act-q': 'q', 'act-sales': 'sales', 'act-other': 'alt', 'act-cost': 'man' }, cellsIn = Array.prototype.slice.call(area.querySelectorAll('[data-num]'));
        const wrong = cellsIn.map(function (e) { return { e: e, t: faultOf(e.value, KIND9[e.getAttribute('data-t')]) }; }).filter(function (x) { return x.t; });
        const costsIn = mineCosts.map(function (c) { return { c: c, v: readNum(a.edits['c|' + c.id]) }; }).filter(function (x) { return a.edits['c|' + x.c.id] !== undefined && x.v !== null; });
        error.textContent = wrong.length ? wrong[0].t : '';
        flag(area, wrong.filter(function (x) { return x.t === wrong[0].t; }).map(function (x) { return x.e; }), errId);
        /* 止めはしないが、確かめてほしいこと */
        const notes = [];
        const free = here.filter(function (k) { const r = afterRow(k); return r.q > 0 && r.sales === 0; });
        const odd0 = here.filter(function (k) { const r = afterRow(k); return r.q === 0 && r.sales !== null && r.sales !== 0; });
        if (odd0.length) notes.push('製品 ' + odd0.join('、') + '：数量が0個なのに、売上があります。数量か売上を確かめてください。このまま登録すると、確認待ちになります。');
        const neg = here.filter(function (k) { return afterRow(k).q < 0; });
        if (neg.length) notes.push('製品 ' + neg.join('、') + '：数量がマイナスです。返品だけの月なら、このまま登録すると確認待ちになります。');
        if (free.length) notes.push('製品 ' + free.join('、') + '：数量があるのに、売上が0円です。売上の入れ忘れでないか、確かめてください。');
        costsIn.forEach(function (x) {
          if (x.v > 0 && x.c.plan[p] === undefined) notes.push(costName(x.c) + '：' + month(d.e, p) + 'に計画はありません。計画があるのは ' + moneyList(x.c.plan, d.e) + 'です。月を取り違えていないか、確かめてください。');
          if (x.v > 0 && costState(result, x.c) !== '発生') notes.push(costName(x.c) + '：発生の条件を満たしていない費用（いまは「' + costState(result, x.c) + '」）です。登録すると成果の表には出ますが、着地には入りません。試し入力の額なので、決裁や合意を登録する必要はありません。');
          if (x.v >= 1e5) notes.push(costName(x.c) + '：' + bigOf([{ a: x.v / 100 }]));
        });
        const gone = cellsIn.filter(function (e) { return e.value.trim() === '' && e.getAttribute('data-was'); });
        if (gone.length) notes.push('空にした欄（' + gone.map(function (e) { return e.getAttribute('data-was'); }).join('、') + '）は、記録が消えて確認待ちになります。0のときは、0と入れてください。');
        hint.textContent = notes.join(' '); hint.style.display = notes.length ? '' : 'none';
        const held = drawClash();
        actWhy.style.display = replaced().length || w9.clearing ? '' : 'none';
        saveAct.disabled = !Object.keys(a.edits).length || error.textContent !== '' || held > 0;
        return !saveAct.disabled;
      };
      area.appendChild(clashAt);
      area.appendChild(hint);
      area.appendChild(actWhy);
      area.appendChild(error);
      const back = function (key) { drawList(); const b = list.querySelector('[data-t="result-box"][data-id="' + d.id + '"] [data-t="' + key + '"]'); if (b) b.focus(); };
      const keepDraft = function () { touch(); opened['result:' + d.id] = true; };
      /* 消す確認。見せた値と打ちかけを控え、あとで変わったら確認を閉じる */
      let clearBox = null;
      const clearWhat = function () { return [a.edits, here.filter(function (k) { return actOf(d, k, p); }).map(function (k) { return look('item', d.id + '|' + k + '|' + p); }), mineCosts.filter(function (c) { return c.actual[p] !== undefined; }).map(function (c) { return look('paid', c.id + '|' + p); })]; };
      if (w9.clearing && !holds(w9.clearing, clearWhat())) { w9.clearing = ''; area.appendChild(el('p', { 'class': 'du-warn', 'data-t': 'clear-moved', text: '消す確認を開いたあとで、登録が変わったので、確認を閉じました。もう一度確かめてください。' })); }
      const drops = here.map(function (k) { return 'i|' + keyOf(d, k) + '|' + p; }).concat(mineCosts.map(function (c) { return 'c|' + c.id + '|' + p; }));
      const wipe = function (out) {
          if (!holds(w9.clearing, clearWhat())) { drawList(); return; }
          const why9 = '（' + whenNow() + '、打ち手' + d.no + 'の欄から、理由：' + ((w9.why || '').trim() || (out ? '月の入れ間違い' : '消去')) + '）';
          const bad = commit(function (b) {
            here.forEach(function (k) { if (actOf(d, k, p)) b.actLog.push({ p: p, item: keyOf(d, k), text: month(d.e, p) + ' 製品 ' + k + ' ' + actWords(actOf(d, k, p)) + (out ? '→月ごと外した' : '→記録なし') + why9 }); });
            mineCosts.forEach(function (c) { if (c.actual[p] !== undefined) b.actLog.push({ p: p, cost: c.id, text: month(d.e, p) + ' ' + costName(c) + 'の実績 ' + manOf(c.actual[p]) + (out ? '→月ごと外した' : '→記録なし') + why9 }); });
            here.forEach(function (k) { if (b.itemAct[keyOf(d, k)]) delete b.itemAct[keyOf(d, k)][p]; });
            mineCosts.forEach(function (c) { delete inList(b.costs, c.id).actual[p]; });
            if (out && !hasAct(d, p)) b.actLog.push({ p: p, item: here.length ? keyOf(d, here[0]) : undefined, cost: here.length ? undefined : (mineCosts[0] || {}).id, text: month(d.e, p) + ' 確認待ち→月ごと外した' + why9 });
            if (out) drops.forEach(function (k) { delete b.facts.month[k]; });
          }, { act: { d: d.id, p: p }, drop: out ? drops : null });
          if (bad.length) { stopped(bad); return; }
          delete actDrafts[key9]; actPick[d.id] = ''; refresh(); land(list, [inResult(d.id, 'act-month'), inResult(d.id)]); say(month(d.e, p) + (out ? 'の実績を、月ごと外しました。' : 'の実績を消しました。確認待ちとして残しています。'));
        };
      if (w9.clearing && (hasAct(d, p) || everAct(d, p))) {
        const lines = here.filter(function (k) { return actOf(d, k, p); }).map(function (k) { const w = sharers(d, k, p); return '製品 ' + k + '：' + actWords(actOf(d, k, p)) + (w.length ? '（' + w.map(label).join('、') + 'の成果からも消える）' : ''); })
          .concat(mineCosts.filter(function (c) { return c.actual[p] !== undefined; }).map(function (c) { return costName(c) + '：実績 ' + manOf(c.actual[p]); }));
        area.appendChild(clearBox = el('div', { 'class': 'du-warn', 'data-t': 'clear-ask' }, [el('p', { text: (hasAct(d, p) ? month(d.e, p) + 'の次の実績を消しますか。着地は変わりません。消した月は「確認待ち」で残ります。' : month(d.e, p) + 'の実績は、もう消してあり、「確認待ち」で残っています。') + '月を間違えて入れたときは、「月ごと外す」を選んでください（記録には残ります）。' + (Object.keys(a.edits).length ? 'この月の、まだ登録していない打ちかけも消えます（' + Object.keys(a.edits).map(function (x) { const y = x.split('|'); return (y[0] === 'c' ? costName(inList(costs, y[1])) + ' ' : '製品 ' + y[1] + 'の' + { q: '販売数量 ', sales: '売上 ', other: '別の理由の額 ' }[y[2]]) + (a.edits[x] === '' ? '空' : a.edits[x]); }).join('、') + '）。' : '') }), el('ul', null, lines.map(function (t) { return el('li', { text: '・' + t }); })), el('div', { 'class': 'du-bar' }, [hasAct(d, p) ? sideButton('confirm-clear-act', '消す', true, function () { wipe(false); }) : null, sideButton('confirm-drop-act', '月ごと外す（月の入れ間違い）', false, function () { wipe(true); }), sideButton('cancel-clear-act', 'やめる', false, function () { w9.clearing = ''; back('clear-act'); })])]));
      }
      const clearGo = hasAct(d, p) || everAct(d, p) ? sideButton('clear-act', hasAct(d, p) ? 'この月の実績を消す' : 'この月を外す（月の入れ間違い）', false, function () { w9.clearing = JSON.stringify(clearWhat()); keepDraft(); back(hasAct(d, p) ? 'confirm-clear-act' : 'confirm-drop-act'); }) : null;
      if (clearGo && w9.clearing) clearGo.style.display = 'none';
      area.appendChild(el('div', { 'class': 'du-bar' }, [saveAct, clearGo]));
      area.addEventListener('input', function () {              // 確認を開いたまま打ち込んだら、確認を閉じる
        if (!w9.clearing || holds(w9.clearing, clearWhat())) return;
        w9.clearing = ''; clearGo.style.display = '';
        if (clearBox) { clearBox.parentNode.insertBefore(el('p', { 'class': 'du-warn', role: 'alert', 'data-t': 'clear-moved', text: '消す確認を開いたあとで打ち込んだので、確認を閉じました。もう一度確かめてください。' }), clearBox); clearBox.remove(); clearBox = null; }
        ready();
      });
      ready();
      return area;
    }

    /* ---- 成果の例 ---- */
    (function () {
      const e = data.deals_example;
      if (!e || !FEATURES.result) return;
      const x = { key: 'example', floor: e.floor, reg: e.reg, act: e.act, m: Deals.measure(e.reg, e.act, e.floor), name: function (k) { return e.item_names[k]; }, cost: function (id) { return '費用「' + id + '」'; }, mo: function (p) { return month(e.deal.entity, p); }, owner: e.deal.owner };
      example.setAttribute('class', 'du-list'); example.setAttribute('data-t', 'example');
      [el('h3', { text: e.title }), el('p', { 'class': 'du-warn', text: e.note }), el('p', { 'class': 'du-sub', text: e.deal.agreed_label + '。' + RULE })].concat(resultTable(x), [noteList(x)]).forEach(function (y) { if (y) example.appendChild(y); });
    })();

    refresh();
    return { setCase: function (c) { current = c; say(''); refresh(); },          // 読み上げの欄に、前のケースの着地を残さない
     
      /* 点検の道具が、正本を読むための口。写しを返すので、ここから値は変えられない */
      peek: function () { return copy({ facts: facts, deals: deals, frozen: frozen, costs: costs, itemAct: itemAct, actLog: book.actLog, prevs: prevs, args: args(deals, costs) }); } };
  }
  return { mount: mount };
})();
