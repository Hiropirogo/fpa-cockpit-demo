/* 部品5：打ち手の計算（deals.js）
 * Deals = {PRICE, run, inspect, oldForm, gaps, priceGap, dealRow, returned, surplus, balance, reconcile, official, measure, notes}。画面と Node の両方で動く。
 *
 * ===== run（仕様の1〜5）=====
 * 今回の範囲（設計の付録 BS）：1つの費用に付く打ち手は1つだけ（costs[].deals は要素1つの配列。配分率はない）。前倒しの出荷と、予算にない製品の承認は扱わない。
 * 決まり：前の形の記録（打ち手が2つ以上の費用、100%でない配分率、前倒し、承認）が1つでもあれば、計算せずに止める。errors は old_form だけ（id は、その記録の id）。
 *         理由と件名は oldForm(input) が返す。空の forwards・approvals と、100%の share はあってもよい（使わない）。
 * あいまい：結果の −0 は 0 にそろえる。
 *
 * あいまい：足し算は誤差の出にくい足し方（Python の math.fsum と同じ考え方）にした。
 * あいまい：v・m・予算単価は、いつも年間の予算から出す。u は、予算と実績の数量がどちらも0でない締めた月だけで出す。
 * あいまい：締めた月の予算が0なら、実績によらず倍率1・u＝0。予算が残りの月にもない製品は、残りの月に何も出さない（過去の分は base に入ったまま）。
 * あいまい：未合意の「有効な月」は、from〜to、p＞n、p≧start のうち、Q・Pが出ている月だけ（3の最初の文を、有効な月にも当てはめる）。
 *           Q・Pが出ている月が1つもない未合意の行は、費用の「これから満たせるか」に数えない。
 * あいまい：未合意の行で配分がない（a≦0、中止）とき、effect＝0、uplift＝0（null ではない）。
 * あいまい：完了の打ち手の未合意の行は、中止ではないので効果を計算する（stale も見る）。
 * 決まり：revoked（合意の取り消し月）は合意済みの行だけが持てる。未合意の行にあれば revoked の誤り（二重の計上を防ぐ）。
 *         1〜13 の整数でなければ range（13 なら取り消しなしと同じ）。dup と効果は、同じ期間（from〜to のうち revoked より前）を見る。
 * 決まり：since（任意）は、合意済みの行で、締めた月の実績の単価と比べ始める期。1〜n かつ from より前の整数。違えば range。
 *         効果には使わない。gaps の比較に使う。dup は、価格が効く期間どうしと、比べるだけの期間どうしを、別々に見る。
 *         比べるだけの月に、別の合意（ほかの打ち手も含む）が効いていれば、その合意とだけ比べる。
 * 決まり：費用の latest・budget・actual にマイナスがあれば negative（id は費用の id）。返金はここでは扱わない。
 * 決まり：費用の items が空、または、ひも付く打ち手にない製品なら unknown。
 * 決まり：費用に unconfirmed（見通しに入っている額が分からない）が付いていれば、結果に provisional（費用の id の一覧）と、
 *         その費用の unconfirmed: true を足す。付いていなければ、結果の鍵は増えない。
 * 決まり：決裁が条件の費用は、中止でなく、まだ締めていない適用の月がある行（合意・未合意を問わない）を1つでも持つ打ち手なら「試算」。
 *         適用の月は、現地の基準日（start）以後で、取り消しより前のものだけを数える。基準日より前の月しかなければ不発生（合意した価格の効果は、別に、まだ締めていない月すべてに足す）。
 *         未決裁で中止でない打ち手の会社に start がなければ number（id は会社）。
 *         合意が条件の費用は、中止でなく、有効な月のある未合意の行（item_agreed なら対象の製品）があれば「試算」。完了の打ち手も同じ。
 * あいまい：dup は from〜to のすべての期（締めた月も含む）で見る。id は、あとから重なった行の打ち手の id。
 * あいまい：「同じidが2つ」は、deals・costs それぞれの中で見る（種類が違えば同じ id でもよい）。id は重なった id。
 * あいまい：lines に同じ会社×取引先×製品が2つあれば unknown（id は "会社|取引先|製品"）。
 * あいまい：deals・costs の id（文字列か数）がなければ unknown。
 * あいまい：errors の id ＝ deals・costs はその要素の id。number は、n・base・K・volume・material・s・g・lines・rates・start は項目の名前、
 *           r・f・start の値は会社、明細は "会社|取引先|製品"、費用の額は費用の id。
 * あいまい：errors の順序 ＝ 見つけた順（全体の数 → rates → start → lines → deals → costs、それぞれ入力の順）。同じ {code,id} は1回だけ。
 * あいまい：volume・material は、ない（undefined・null）ときは基本の0。数でなければ number。K は必ず要る。
 * あいまい：数は typeof が number で有限のものだけ。文字列の数（"6"）は誤り。from・to などの期も同じ（オブジェクトの鍵の期だけ文字列でよい）。
 * あいまい：act は先頭の n 行だけを使う（n 行より多くてもよい。少なければ number）。plan は先頭の12行。
 * あいまい：start は、中止でない打ち手に未合意の行がある会社だけ必ず要る（なければ number、id は会社）。
 * あいまい：recover は、未合意の行がなくても 0〜1 の数でなければ recover。
 * あいまい：reason が文字列でない、または空白だけなら「空」。
 * あいまい：誤りが重なっても、それぞれの検査はできるだけ続ける（dup は期が正しい行すべてで見る）。
 * 決まり：費用の latest・budget・actual の鍵が 1〜12 の整数でなければ range（黙って捨てない）。値が有限の数でなければ number。
 * 決まり：agreed・decided・once・unconfirmed は、論理値（true・false）だけ。違えば type。知らない項目名があれば field。値の形の検査は inspect にまとめてある。
 * あいまい：state には lines のすべての製品の鍵を出す（残りの月がなければ空の {}）。
 * あいまい：一覧（deals・costs）が配列でない、要素がオブジェクトでないときは unknown。
 * あいまい：入力がすべて有限でも、計算の結果が有限でなくなったとき（桁あふれ）は number（id は null）。入力そのものがオブジェクトでないときも同じ。
 */
function run(input) {
  'use strict';
  var EPS = 1e-9;
  var STATUSES = ['案', '決定', '実行中', '完了', '中止'];
  var WHENS = ['decided', 'any_agreed', 'item_agreed'];
  var errors = [];
  var errSeen = Object.create(null);

  function err(code, id) {
    if (id === undefined) id = null;
    var k = code + '\u0001' + (typeof id) + '\u0001' + String(id);
    if (errSeen[k]) return;
    errSeen[k] = true;
    errors.push({ code: code, id: id });
  }
  function fail() {
    if (errors.length === 0) err('number', null);
    return {
      errors: errors, none: null, agreed: null, cost: null, after: null,
      trial: null, after_trial: null, by_month: null, deals: null, costs: null, state: null
    };
  }
  function isNum(x) { return typeof x === 'number' && isFinite(x); }
  function isObj(x) { return x !== null && typeof x === 'object' && !Array.isArray(x); }
  function isPeriod(x) { return isNum(x) && Math.floor(x) === x && x >= 1 && x <= 12; }
  function isZero(x) { return Math.abs(x) < EPS; }
  function idStr(x) {
    if (typeof x === 'string') return x;
    if (typeof x === 'number' && isFinite(x)) return String(x);
    return null;
  }
  function outId(x) { return x === undefined ? null : x; }
  // 誤差の出にくい足し算
  function fsum(xs) {
    var parts = [];
    for (var a = 0; a < xs.length; a++) {
      var x = xs[a];
      var i = 0;
      for (var b = 0; b < parts.length; b++) {
        var y = parts[b];
        if (Math.abs(x) < Math.abs(y)) { var t = x; x = y; y = t; }
        var hi = x + y;
        var lo = y - (hi - x);
        if (lo !== 0) parts[i++] = lo;
        x = hi;
      }
      parts.length = i;
      parts.push(x);
    }
    var total = 0;
    for (var c = parts.length - 1; c >= 0; c--) total += parts[c];
    return total;
  }
  // 期の鍵（文字列でも数でもよい）を 1〜12 にそろえる。値はそのまま
  function periodEntries(obj) {
    var out = [];
    if (!isObj(obj)) return out;
    var keys = Object.keys(obj);
    for (var i = 0; i < keys.length; i++) {
      var k = keys[i];
      var p = k.trim() === '' ? NaN : Number(k);
      out.push({ p: p, ok: isPeriod(p), v: obj[k] });
    }
    return out;
  }
  function periodNums(obj) { // {1..12: 数}。ない期は0
    var m = [];
    for (var p = 0; p <= 12; p++) m.push(0);
    var es = periodEntries(obj);
    for (var i = 0; i < es.length; i++) if (es[i].ok) m[es[i].p] += es[i].v;
    return m;
  }
  function listOf(x, name) { // なければ空
    if (x === undefined || x === null) return [];
    if (!Array.isArray(x)) { err('unknown', name); return []; }
    return x;
  }

  function main() {
    if (!isObj(input)) { err('number', null); return fail(); }
    var olds = oldForm(input);
    if (olds.length) { olds.forEach(function (x) { err('old_form', x.id); }); return fail(); }
    inspect(input).forEach(function (x) { err(x.code, x.id); });     // 値の形の検査は、この1か所

    // ---------- 全体の数 ----------
    var n = input.n;
    var nOK = isNum(n) && Math.floor(n) === n && n >= 3 && n <= 11;
    if (!nOK) err('number', 'n');
    var base = input.base;
    if (!isNum(base)) err('number', 'base');
    var cas = isObj(input.cas) ? input.cas : {};
    var K = cas.K;
    if (!isNum(K)) err('number', 'K');
    var volume = (cas.volume === undefined || cas.volume === null) ? 0 : cas.volume;
    if (!isNum(volume)) err('number', 'volume');
    var material = (cas.material === undefined || cas.material === null) ? 0 : cas.material;
    if (!isNum(material)) err('number', 'material');
    var s = input.s;
    if (!isNum(s)) err('number', 's');
    var g = input.g;
    if (!isNum(g)) err('number', 'g');

    var rates = Object.create(null);
    if (isObj(input.rates)) {
      var rk = Object.keys(input.rates);
      for (var i0 = 0; i0 < rk.length; i0++) {
        var rt = input.rates[rk[i0]];
        if (isObj(rt) && isNum(rt.r) && isNum(rt.f)) rates[rk[i0]] = { r: rt.r, f: rt.f };
        else err('number', rk[i0]);
      }
    } else if (input.rates !== undefined && input.rates !== null) {
      err('number', 'rates');
    }
    var start = Object.create(null);
    if (isObj(input.start)) {
      var sk = Object.keys(input.start);
      for (var i1 = 0; i1 < sk.length; i1++) {
        if (isNum(input.start[sk[i1]])) start[sk[i1]] = input.start[sk[i1]];
        else err('number', sk[i1]);
      }
    } else if (input.start !== undefined && input.start !== null) {
      err('number', 'start');
    }

    // ---------- 明細 ----------
    var lineMap = Object.create(null);
    var lineList = [];
    function rowsOK(rows, count) {
      if (!Array.isArray(rows) || rows.length < count) return false;
      for (var i = 0; i < count; i++) {
        var row = rows[i];
        if (!Array.isArray(row) || !isNum(row[0]) || !isNum(row[1]) || !isNum(row[2])) return false;
      }
      return true;
    }
    if (!Array.isArray(input.lines)) {
      err('number', 'lines');
    } else {
      for (var i2 = 0; i2 < input.lines.length; i2++) {
        var L = input.lines[i2];
        if (!isObj(L)) { err('number', null); continue; }
        var le = idStr(L.e), lc = idStr(L.c), li = idStr(L.item);
        if (le === null || lc === null || li === null) { err('unknown', null); continue; }
        var key = le + '|' + lc + '|' + li;
        if (lineMap[key]) { err('unknown', key); continue; }
        var ok = true;
        if (!rowsOK(L.plan, 12)) ok = false;
        if (nOK) { if (!rowsOK(L.act, n)) ok = false; }
        else if (!Array.isArray(L.act) || !rowsOK(L.act, L.act.length)) ok = false;
        if (!ok) err('number', key);
        var qtyOK = ok && nOK; // 数量は使える
        if (!rates[le]) { err('number', le); ok = false; }
        var rec = { key: key, e: le, src: L, ok: ok && nOK, qtyOK: qtyOK, r: rates[le] ? rates[le].r : NaN, f: rates[le] ? rates[le].f : NaN };
        lineMap[key] = rec;
        lineList.push(rec);
      }
    }
    function lineOf(e, c, item) {
      var a = idStr(e), b = idStr(c), d = idStr(item);
      if (a === null || b === null || d === null) return null;
      return lineMap[a + '|' + b + '|' + d] || null;
    }

    // ---------- 製品ごとの状態（2） ----------
    function calcLine(rec) {
      var f = rec.f, plan = rec.src.plan, act = rec.src.act, p;
      var unit = [], v = [], m = [], qa = [], qb = [];
      for (p = 1; p <= 12; p++) {
        var q0 = plan[p - 1][0];
        if (isZero(q0)) { unit[p] = null; v[p] = null; m[p] = null; }
        else {
          unit[p] = plan[p - 1][1] / q0;
          v[p] = (plan[p - 1][2] * s + plan[p - 1][1] * f) / q0;
          m[p] = plan[p - 1][2] * s / q0;
        }
      }
      for (p = 1; p <= n; p++) { qa.push(act[p - 1][0]); qb.push(plan[p - 1][0]); }
      var Qa = fsum(qa), Qb = fsum(qb), mult = 1, u = 0;
      if (!isZero(Qb)) {
        mult = isZero(Qa) ? 1 - K : 1 + K * (Qa / Qb - 1);
        if (!isZero(Qa)) {
          var uNum = [], uDen = [];
          for (p = 1; p <= n; p++) {
            if (isZero(plan[p - 1][0]) || isZero(act[p - 1][0])) continue;
            uNum.push(act[p - 1][0] * unit[p] - act[p - 1][1]);
            uDen.push(act[p - 1][0]);
          }
          var den = fsum(uDen);
          u = (uDen.length === 0 || isZero(den)) ? 0 : fsum(uNum) / den;
        }
      }
      var months = {};
      for (p = n + 1; p <= 12; p++) {
        if (isZero(plan[p - 1][0])) continue;
        months[p] = { Q: plan[p - 1][0] * mult * (1 + volume), P: unit[p] - u * K + m[p] * material * 0.225 * g, V: v[p] + m[p] * material };
      }
      return { u: u, months: months };
    }

    var st = null; // 誤りがここまでになければ、製品ごとの状態
    if (errors.length === 0) {
      st = Object.create(null);
      for (var i4 = 0; i4 < lineList.length; i4++) st[lineList[i4].key] = calcLine(lineList[i4]);
    }

    // ---------- 打ち手 ----------
    var deals = listOf(input.deals, 'deals');
    var dealIds = Object.create(null), dealById = Object.create(null), dealList = [];
    var dupSeen = Object.create(null);
    for (var i6 = 0; i6 < deals.length; i6++) {
      var D = deals[i6];
      if (!isObj(D)) { err('unknown', null); continue; }
      var did = outId(D.id);
      var dids = idStr(D.id);
      if (dids === null) err('unknown', did);
      else {
        if (dealIds[dids]) err('unknown', did);
        dealIds[dids] = true;
      }
      var statusOK = STATUSES.indexOf(D.status) >= 0;
      if (!statusOK) err('unknown', did);
      var cancelled = D.status === '中止';
      if (!(isNum(D.recover) && D.recover >= 0 && D.recover <= 1)) err('recover', did);
      if (cancelled && !(typeof D.reason === 'string' && D.reason.trim() !== '')) err('reason', did);
      var rows = [];
      var needStart = false;
      if (!Array.isArray(D.items)) {
        if (D.items !== undefined && D.items !== null) err('unknown', did);
      } else {
        for (var j6 = 0; j6 < D.items.length; j6++) {
          var it = D.items[j6];
          if (!isObj(it)) { err('unknown', did); continue; }
          var iok = true;
          var il = lineOf(D.e, D.c, it.item);
          if (!il) { err('unknown', did); iok = false; }
          var agreedRow = !!it.agreed;
          var hasRev = it.revoked !== undefined && it.revoked !== null;
          var periodsOK = true;
          if (!isPeriod(it.from) || !isPeriod(it.to) || it.from > it.to) { err('range', did); iok = false; periodsOK = false; }
          if (hasRev && !agreedRow) { err('revoked', did); iok = false; periodsOK = false; }
          else if (hasRev && !(isNum(it.revoked) && Math.floor(it.revoked) === it.revoked && it.revoked >= 1 && it.revoked <= 13)) { err('range', did); iok = false; periodsOK = false; }
          var hasSince = it.since !== undefined && it.since !== null;
          if (hasSince && !(agreedRow && isPeriod(it.since) && it.since < it.from && (!nOK || it.since <= n))) { err('range', did); iok = false; periodsOK = false; }
          var lim = Array.isArray(input.price_range) ? input.price_range : null;
          if (agreedRow && !(isNum(it.price) && it.price > 0 && (!lim || (it.price >= lim[0] * (1 - 1e-9) && it.price <= lim[1] * (1 + 1e-9))))) { err('price', did); iok = false; }
          if (!agreedRow && !cancelled) needStart = true;
          var k1 = idStr(D.e), k2 = idStr(D.c), k3 = idStr(it.item);
          if (periodsOK && k1 !== null && k2 !== null && k3 !== null && (agreedRow || !cancelled)) { // 重なりを見る
            /* 価格が効く期間と、締めた月と比べるだけの期間（since〜from の前）は別もの。効く期間どうし、比べる期間どうしの重なりだけを誤りにする */
            var compares = hasSince && !(hasRev && it.revoked <= it.from); // 始まりの月から取り消した行の since は、記録として残すだけ
            for (var pp = compares ? it.since : it.from; pp <= it.to; pp++) {
              if (hasRev && pp >= it.revoked) break;
              if (pp > n && pp < it.from) continue; // since で比べるのは、締めた月だけ
              var dk = k1 + '|' + k2 + '|' + k3 + (pp < it.from ? '#比' : '#') + pp;
              if (dupSeen[dk]) err('dup', did);
              dupSeen[dk] = true;
            }
          }
          if (!iok) continue;
          rows.push({ src: it, line: il, agreed: agreedRow, from: it.from, to: it.to, revoked: hasRev ? it.revoked : null, price: it.price });
        }
      }
      var de = idStr(D.e);
      if (needStart && de !== null && !(de in start)) err('number', de);
      var drec = { src: D, id: dids, cancelled: cancelled, e: de, rows: rows };
      dealList.push(drec);
      if (dids !== null && !dealById[dids]) dealById[dids] = drec;
    }

    // ---------- 費用 ----------
    function dealHas(dl, item) { // その打ち手に、その製品の行があるか
      return Array.isArray(dl.src.items) && dl.src.items.some(function (x) { return isObj(x) && idStr(x.item) === item; });
    }
    var costs = listOf(input.costs, 'costs');
    var costIds = Object.create(null), costList = [];
    for (var i7 = 0; i7 < costs.length; i7++) {
      var C = costs[i7];
      if (!isObj(C)) { err('unknown', null); continue; }
      var cid = outId(C.id);
      var cids = idStr(C.id);
      if (cids === null) err('unknown', cid);
      else {
        if (costIds[cids]) err('unknown', cid);
        costIds[cids] = true;
      }
      if (WHENS.indexOf(C.when) < 0) err('unknown', cid);
      var link = Array.isArray(C.deals) && C.deals.length === 1 ? idStr(C.deals[0]) : null; // 付く打ち手は1つだけ
      var owner = link !== null && dealById[link] ? dealById[link] : null;
      if (!owner) err('unknown', cid);
      if (C.when === 'decided' && owner && !owner.cancelled && !owner.src.decided && owner.e !== null && !(owner.e in start)) err('number', owner.e); // これから決裁できるかを見る会社には、基準日が要る
      var targets = null;
      if (C.items !== undefined && C.items !== null) {
        if (!Array.isArray(C.items)) err('unknown', cid);
        else {
          targets = Object.create(null);
          for (var k7 = 0; k7 < C.items.length; k7++) {
            var ti = idStr(C.items[k7]);
            if (ti !== null) targets[ti] = true;
            if (ti === null || !owner || !dealHas(owner, ti)) err('unknown', cid);
          }
          if (C.items.length === 0) err('unknown', cid);
        }
      }
      var amtOK = true, amtNeg = false, amtKey = true;
      var names = ['latest', 'budget', 'actual'];
      for (var q7 = 0; q7 < names.length; q7++) {
        var mo = C[names[q7]];
        if (mo === undefined || mo === null) continue;
        if (!isObj(mo)) { amtOK = false; continue; }
        var mes = periodEntries(mo);
        for (var r7 = 0; r7 < mes.length; r7++) {
          if (!isNum(mes[r7].v)) amtOK = false;
          else if (mes[r7].v < 0) amtNeg = true;
          if (!mes[r7].ok) amtKey = false;
        }
      }
      if (!amtOK) err('number', cid);
      if (!amtKey) err('range', cid);
      if (amtNeg) err('negative', cid);
      costList.push({ src: C, id: cids, deal: owner, targets: targets });
    }

    if (errors.length > 0 || !st) return fail();

    // ========== 計算 ==========
    var p;
    var none = base; // 対策なしの着地

    // 価格の効果（3）
    var monthTerms = [];
    for (p = 0; p <= 12; p++) monthTerms.push([]);
    var agreedTerms = [], trialTerms = [];
    for (var d1 = 0; d1 < dealList.length; d1++) {
      var dl = dealList[d1];
      var st0 = dl.e !== null && (dl.e in start) ? start[dl.e] : null;
      var groups = Object.create(null), groupKeys = [];
      dl.stale = false;
      dl.agreedSum = [];
      for (var r1 = 0; r1 < dl.rows.length; r1++) {
        var rw = dl.rows[r1];
        var ms = st[rw.line.key].months;
        rw.effect = 0; rw.uplift = rw.agreed ? null : 0; rw.valid = 0; rw.open = 0; rw.q = 0;
        if (rw.agreed) {
          var et = [];
          for (p = Math.max(rw.from, n + 1); p <= rw.to; p++) {
            if (rw.revoked !== null && p >= rw.revoked) break;
            if (!ms[p]) continue;
            if (st0 === null || p >= st0) rw.open++; // これから決裁できる月は、基準日以後だけ
            var ev = ms[p].Q * (rw.price - ms[p].P) * (1 - rw.line.r);
            et.push(ev); monthTerms[p].push(ev); agreedTerms.push(ev);
          }
          rw.effect = fsum(et);
          dl.agreedSum.push(rw.effect);
        } else if (!dl.cancelled) {
          if (st0 !== null && rw.from < st0) dl.stale = true;
          var qs = [];
          for (p = Math.max(rw.from, n + 1); p <= rw.to; p++) {
            if (st0 === null || p < st0) continue;
            if (!ms[p]) continue; // Q・Pが出ていない月は有効な月に数えない
            qs.push(ms[p].Q);
            rw.valid++; rw.open++;
          }
          rw.q = fsum(qs);
          var gk = rw.line.key;
          if (!groups[gk]) { groups[gk] = { line: rw.line, rows: [], qs: [] }; groupKeys.push(gk); }
          groups[gk].rows.push(rw);
          groups[gk].qs.push(rw.q);
        }
      }
      // 未合意：製品ごとの不足 a と配分
      var aAll = [], aPos = [];
      for (var g1 = 0; g1 < groupKeys.length; g1++) {
        var gr = groups[groupKeys[g1]];
        gr.Q = fsum(gr.qs);
        gr.a = gr.Q * st[gr.line.key].u * K;
        aAll.push(gr.a);
        if (gr.a > 0) aPos.push(gr.a);
      }
      var pool = Math.max(0, fsum(aAll)) * dl.src.recover;
      var posSum = fsum(aPos);
      dl.trialSum = [];
      for (var g2 = 0; g2 < groupKeys.length; g2++) {
        var gr2 = groups[groupKeys[g2]];
        var alloc = (gr2.a > 0 && posSum > 0) ? pool * (gr2.a / posSum) : 0;
        var up = (alloc !== 0 && gr2.Q !== 0) ? alloc / gr2.Q : 0;
        for (var h2 = 0; h2 < gr2.rows.length; h2++) {
          var r2 = gr2.rows[h2];
          var part = gr2.rows.length === 1 ? 1 : (gr2.Q !== 0 ? r2.q / gr2.Q : 0);
          r2.effect = alloc * (1 - gr2.line.r) * part;
          r2.uplift = up;
          dl.trialSum.push(r2.effect);
          trialTerms.push(r2.effect);
        }
      }
    }

    // 費用（4）
    function hasAgreed(dl, targets) {
      for (var i = 0; i < dl.rows.length; i++) {
        var rw = dl.rows[i];
        if (rw.agreed && (targets === null || targets[idStr(rw.src.item)])) return true;
      }
      return false;
    }
    function hasOpen(dl, targets) { // 有効な月のある未合意の行
      for (var i = 0; i < dl.rows.length; i++) {
        var rw = dl.rows[i];
        if (!rw.agreed && rw.valid > 0 && (targets === null || targets[idStr(rw.src.item)])) return true;
      }
      return false;
    }
    function canDecide(dl) { // これから決裁できる：まだ締めていない適用の月がある行を持つ
      for (var i = 0; i < dl.rows.length; i++) if (dl.rows[i].open > 0) return true;
      return false;
    }
    var provisional = [];
    var costOut = [], costTerms = [], trialCostTerms = [];
    var dealCost = Object.create(null), dealTrialCost = Object.create(null);
    for (var c1 = 0; c1 < costList.length; c1++) {
      var co = costList[c1], cs = co.src;
      var lat = periodNums(cs.latest), bud = periodNums(cs.budget), actl = periodNums(cs.actual);
      var rr = 0;
      if (!cs.once) {
        var dt = [];
        for (p = 1; p <= n; p++) { dt.push(actl[p]); dt.push(-bud[p]); }
        rr = fsum(dt) / n * K;
      }
      var dd = co.deal, met = cs.when === 'decided' ? !!dd.src.decided : hasAgreed(dd, cs.when === 'item_agreed' ? co.targets : null);
      var can = !met && !dd.cancelled && (cs.when === 'decided' ? canDecide(dd) : hasOpen(dd, cs.when === 'item_agreed' ? co.targets : null));
      var state = met ? '発生' : (can ? '試算' : '不発生');
      var adjTerms = [];
      for (p = n + 1; p <= 12; p++) {
        var inc = bud[p] + rr;
        var mAmt = -((state === '不発生' ? 0 : lat[p]) - inc);
        adjTerms.push(mAmt);
        if (state !== '試算') monthTerms[p].push(mAmt);
      }
      var adjust = fsum(adjTerms);
      if (state !== '不発生') { // 不発生で戻す額は、打ち手に置かない
        var bucket = state === '発生' ? dealCost : dealTrialCost;
        (bucket[dd.id] = bucket[dd.id] || []).push(adjust);
      }
      if (state === '試算') trialCostTerms.push(adjust); else costTerms.push(adjust);
      var cOut = { id: cs.id, deal: cs.deals && cs.deals.length ? cs.deals[0] : null, state: state, adjust: adjust };          // deal：付け先の打ち手（照合で、打ち手ごとに比べるため）
      if (cs.unconfirmed) { cOut.unconfirmed = true; provisional.push(cs.id); }
      costOut.push(cOut);
    }

    // 出力（5）
    var agreed = fsum(agreedTerms);
    var cost = fsum(costTerms);
    var after = fsum([none, agreed, cost]);
    var trial = fsum(trialTerms.concat(trialCostTerms));
    var afterTrial = fsum([after, trial]);
    var byMonth = {};
    for (p = n + 1; p <= 12; p++) byMonth[p] = fsum(monthTerms[p]);
    var dealsOut = [];
    for (var o1 = 0; o1 < dealList.length; o1++) {
      var od = dealList[o1];
      var itemsOut = [];
      for (var o2 = 0; o2 < od.rows.length; o2++) {
        var orw = od.rows[o2];
        itemsOut.push({ item: orw.src.item, from: orw.from, to: orw.to, agreed: orw.agreed, effect: orw.effect, uplift: orw.uplift });
      }
      dealsOut.push({
        id: od.src.id, agreed: fsum(od.agreedSum), trial_price: fsum(od.trialSum),
        cost: fsum(dealCost[od.id] || []), trial_cost: fsum(dealTrialCost[od.id] || []),
        stale: od.stale, items: itemsOut
      });
    }
    var stateOut = {};
    for (var o3 = 0; o3 < lineList.length; o3++) {
      var sm = st[lineList[o3].key].months, so = {};
      for (p = n + 1; p <= 12; p++) if (sm[p]) so[p] = { Q: sm[p].Q, P: sm[p].P, V: sm[p].V };
      stateOut[lineList[o3].key] = so;
    }
    var result = {
      errors: [], none: none,
      agreed: agreed, cost: cost, after: after, trial: trial, after_trial: afterTrial,
      by_month: byMonth, deals: dealsOut, costs: costOut, state: stateOut
    };
    if (provisional.length) result.provisional = provisional;
    if (!allFinite(result)) { err('number', null); return fail(); } // 桁あふれなど
    return noNegZero(result);
  }
  function noNegZero(o) { // −0 を 0 に
    if (o !== null && typeof o === 'object') {
      var ks = Object.keys(o);
      for (var i = 0; i < ks.length; i++) {
        if (typeof o[ks[i]] === 'number') o[ks[i]] = o[ks[i]] + 0;
        else noNegZero(o[ks[i]]);
      }
    }
    return o;
  }
  function allFinite(o) {
    if (typeof o === 'number') return isFinite(o);
    if (o !== null && typeof o === 'object') {
      var ks = Object.keys(o);
      for (var i = 0; i < ks.length; i++) if (!allFinite(o[ks[i]])) return false;
    }
    return true;
  }

  try {
    return main();
  } catch (e) {
    return fail(); // 思わぬ型でも例外を外に出さない
  }
}

// ===== inspect（入口の検査）=====
// 決まり：計算に渡す値の形は、ここ1か所で調べる。run（gaps・surplus も run を通る）の最初に呼ぶ。形が違えば直さず、似た値とみなさず、誤りにして計算を止める。
//   [{code, id, at}]。at は項目の名前。問題がなければ []。
//   type  … 真偽の項目（agreed・decided・once・unconfirmed）が論理値でない（"false" や 0・1 も誤り）。agreed と decided は必ず要る。once と unconfirmed は、なければ false と同じ
//   field … 知らない項目名がある（書き間違いを、黙って「ない」とみなさない）
//   number … 数が、有限の数でない・ありえない範囲（K は 0〜1、数量の変化は −100% より上、s は0以上、g は 0〜1、r は 0以上1未満、f は0以上1未満、予算の数量・売上・原価と、締めた月の実績の数量の合計は0以上）。未合意の行の単価も、書くなら有限の数
//   unknown … 番号が空の文字
//   range … 会社の始まりの期が 1以上の整数でない。費用の月の鍵が "1"〜"12" の形でない（"07" や " 7" も誤り）
// 月の実績1つずつの数量は、返品でマイナスになることがあるので止めない。1つの製品の締めた月の合計がマイナスなら止める。
// 製品・打ち手・費用があるか、期間が重ならないかなど、ほかの行と見比べる検査は run の中にある。
// 合意した単価の下限と上限（円）。画面の検査も、この値を使う。run は、入力の price_range（[下限, 上限]。価格と同じ単位）で受け取って調べる。
//   run の価格の単位は入力しだい（画面は百万円、付録B9の例は円）なので、部品の中で単位を決めつけない
const PRICE = { least: 0.001, most: 1e6 };
const _KEYS = {
  input: ['price_range', 'n', 'base', 'cas', 's', 'g', 'rates', 'start', 'lines', 'deals', 'costs', 'forwards', 'fw', 'approvals', 'ap'],
  cas: ['K', 'volume', 'material'], rate: ['r', 'f'], line: ['e', 'c', 'item', 'plan', 'act'],
  deal: ['id', 'e', 'c', 'status', 'reason', 'decided', 'recover', 'items'], item: ['item', 'from', 'to', 'agreed', 'price', 'revoked', 'since'],
  cost: ['id', 'deals', 'items', 'when', 'once', 'latest', 'budget', 'actual', 'unconfirmed', 'share']
};
function inspect(input) {
  const out = [], plain = function (x) { return x !== null && typeof x === 'object' && !Array.isArray(x); }, num = function (x) { return typeof x === 'number' && Number.isFinite(x); };
  const add = function (code, id, at) { out.push({ code: code, id: id === undefined ? null : id, at: at }); };
  const names = function (o, kind, id) { Object.keys(o).forEach(function (k) { if (_KEYS[kind].indexOf(k) < 0) add('field', id, k); }); };
  const flag = function (o, k, id, must) { if (typeof o[k] !== 'boolean' && (must || o[k] !== undefined)) add('type', id, k); };
  const within = function (v, ok, id, at) { if (num(v) && !ok(v)) add('number', id, at); };                 // 数でないものは、run が number にする
  const each = function (x, f) { if (Array.isArray(x)) x.forEach(function (y) { if (plain(y)) f(y); }); };
  if (!plain(input)) return [{ code: 'number', id: null, at: null }];
  names(input, 'input', null);
  const pr = input.price_range;
  if (pr !== undefined && !(Array.isArray(pr) && pr.length === 2 && num(pr[0]) && num(pr[1]) && pr[0] > 0 && pr[0] <= pr[1])) add('number', 'price_range', 'price_range');
  if (plain(input.cas)) {
    names(input.cas, 'cas', 'cas');
    within(input.cas.K, function (v) { return v >= 0 && v <= 1; }, 'K', 'K');
    within(input.cas.volume, function (v) { return v > -1; }, 'volume', 'volume');
  }
  within(input.s, function (v) { return v >= 0; }, 's', 's');
  within(input.g, function (v) { return v >= 0 && v <= 1; }, 'g', 'g');
  if (plain(input.rates)) Object.keys(input.rates).forEach(function (e) {
    const x = input.rates[e];
    if (!plain(x)) return;
    names(x, 'rate', e);
    ['r', 'f'].forEach(function (k) { within(x[k], function (v) { return v >= 0 && v < 1; }, e, k); });
  });
  if (plain(input.start)) Object.keys(input.start).forEach(function (e) { const v = input.start[e]; if (num(v) && !(Math.floor(v) === v && v >= 1)) add('range', e, 'start'); });
  each(input.lines, function (l) {
    const id = [l.e, l.c, l.item].join('|');
    names(l, 'line', id);
    if (Array.isArray(l.plan)) l.plan.slice(0, 12).forEach(function (r) { if (Array.isArray(r)) r.slice(0, 3).forEach(function (x) { within(x, function (v) { return v >= 0; }, id, 'plan'); }); });
    if (Array.isArray(l.act)) { const q = l.act.slice(0, num(input.n) ? input.n : 0).map(function (r) { return Array.isArray(r) && num(r[0]) ? r[0] : 0; }); if (_msSum(q) < -1e-9) add('number', id, 'act'); }
  });
  each(input.deals, function (d) {
    names(d, 'deal', d.id);
    if (d.id === '') add('unknown', d.id, 'id');
    flag(d, 'decided', d.id, true);
    if (d.reason !== undefined && d.reason !== null && typeof d.reason !== 'string') add('type', d.id, 'reason');
    each(d.items, function (t) { names(t, 'item', d.id); flag(t, 'agreed', d.id, true); if (t.agreed === false && t.price !== undefined && t.price !== null && !num(t.price)) add('number', d.id, 'price'); });
  });
  each(input.costs, function (c) {
    names(c, 'cost', c.id);
    if (c.id === '') add('unknown', c.id, 'id');
    flag(c, 'once', c.id); flag(c, 'unconfirmed', c.id);
    ['latest', 'budget', 'actual'].forEach(function (k) { if (plain(c[k])) Object.keys(c[k]).forEach(function (p) { if (!/^([1-9]|1[0-2])$/.test(p)) add('range', c.id, k); }); });
  });
  return out;
}

// ===== oldForm（付録 BS の7）=====
// 前の形の記録を探す。[{kind, id, name, reason}]。kind は 'cost'・'forward'・'approval'。name は件名（名前がなければ id や製品）。なければ []。
// 1つでもあれば run は計算しない。黙って捨てたり、額を変えたりしないため。
function oldForm(input) {
  const I = _msObj(input) || {};
  const out = [];
  const idOf = function (x) { return _msObj(x) !== null && x.id !== undefined ? x.id : null; };
  const nameOf = function (x, word) {
    const o = _msObj(x) || {};
    if (o.name) return String(o.name);
    const line = [o.e, o.c, o.item].filter(function (v) { return v !== undefined && v !== null; }).join('・');
    return word + (idOf(x) === null ? '' : ' ' + idOf(x)) + (line ? '（' + line + '）' : '');
  };
  const list = function (x) { return x === undefined || x === null ? [] : Array.isArray(x) ? x : [x]; };
  list(I.costs).forEach(function (c) {
    if (_msObj(c) === null) return;
    const ids = Array.isArray(c.deals) ? c.deals : [];
    const rates = _msObj(c.share) === null ? [] : Object.keys(c.share);
    if (c.share !== undefined && c.share !== null && (typeof c.share !== 'object' || Array.isArray(c.share))) out.push({ kind: 'cost', id: idOf(c), name: nameOf(c, '費用'), reason: '配分率の書き方が違う。いまは配分率を扱わない' });
    else if (ids.length > 1) out.push({ kind: 'cost', id: idOf(c), name: nameOf(c, '費用'), reason: '1つの費用に、打ち手が' + ids.length + '件付いている（' + ids.join('、') + '）。いまは1件だけ' });
    else if (rates.length > 0 && (rates.length !== 1 || String(ids[0]) !== rates[0] || c.share[rates[0]] !== 1)) out.push({ kind: 'cost', id: idOf(c), name: nameOf(c, '費用'), reason: '配分率が100%でない。いまは配分率を扱わない' });
  });
  list(I.forwards).concat(list(I.fw)).forEach(function (x) { out.push({ kind: 'forward', id: idOf(x), name: nameOf(x, '前倒しの出荷'), reason: '前倒しの出荷は、いまは扱わない' }); });
  list(I.approvals).concat(list(I.ap)).forEach(function (x) { out.push({ kind: 'approval', id: idOf(x), name: nameOf(x, '予算にない製品の承認'), reason: '予算にない製品の登録と承認は、いまは扱わない' }); });
  return out;
}

// 合意した単価と実績の単価の差（実績 ÷ 合意 − 1）。0.5%を超えなければ null（ちょうど0.5%と、計算の誤差は超えたとみなさない）
function priceGap(agreed, actual) {
  if (!(agreed > 0) || typeof actual !== 'number' || !isFinite(actual)) return null;
  return Math.abs(actual - agreed) <= 0.005 * agreed + _MS_TOL * (Math.abs(actual) + agreed) ? null : actual / agreed - 1;
}

// ===== gaps（付録B3「合意どおりになっていない」）=====
// 入力は run と同じ。締めた月（1〜n）のうち、合意済みの行の期間（from〜to。since があれば since から。revoked の期からは除く）に入り、
// 販売（数量がプラス）がある月について、実績の単価（売上 ÷ 数量。前倒しは除かない）と合意した単価を比べる。
// |実績 − 合意| が合意の 0.5% を「超えた」月だけを返す（ちょうど0.5%は返さない。計算の誤差は除く）。中止・完了の打ち手でも、合意は残るので見る。
// 出力：{errors, gaps: [{deal, e, c, item, p, agreed_price, actual_price, gap}]}。gap ＝ 実績 ÷ 合意 − 1。run に誤りがあれば errors に入れ、gaps は null。
function gaps(input) {
  const errors = run(input).errors;
  if (errors.length) return { errors: errors, gaps: null };
  const out = [];
  const covered = function (d, t, p) {
    return (input.deals || []).some(function (y) { return String(y.e) === String(d.e) && String(y.c) === String(d.c) && (y.items || []).some(function (x) { return x !== t && x.agreed && String(x.item) === String(t.item) && x.from <= p && p <= x.to && !(x.revoked !== null && x.revoked !== undefined && p >= x.revoked); }); });
  };
  (input.deals || []).forEach(function (d) {
    (d.items || []).forEach(function (t) {
      if (!t.agreed) return;
      const line = input.lines.filter(function (l) { return String(l.e) === String(d.e) && String(l.c) === String(d.c) && String(l.item) === String(t.item); })[0];
      const cut = t.revoked === null || t.revoked === undefined ? 13 : t.revoked;
      const from = t.since === null || t.since === undefined || cut <= t.from ? t.from : t.since;           // 始まりの月から取り消した行は、比べない（since は記録だけ）
      for (let p = from; p <= Math.min(t.to, input.n, cut - 1); p++) {
        if (p < t.from && covered(d, t, p)) continue;        // 比べるだけの月に、別の合意が効いていれば、その合意と比べる（そちらの行で出す）
        const q = line.act[p - 1][0];
        if (!(q > 1e-9)) continue;
        const actual = line.act[p - 1][1] / q;
        const gap = priceGap(t.price, actual);
        if (gap === null) continue;
        out.push({ deal: d.id, e: d.e, c: d.c, item: t.item, p: p, agreed_price: t.price, actual_price: actual, gap: gap });
      }
    });
  });
  return { errors: [], gaps: out };
}

// ===== dealRow・official・measure・notes（仕様の6・7）=====
// 共通
// 決まり：数であるべき値が、ない・null・有限の数でないときは、0とみなさず「確かめられない」と返す（下のそれぞれの決まり）。数の形の文字列（"6"）も数とみなさない（run と同じ）。
// あいまい：足し算は、誤差の出にくい足し方（math.fsum と同じ考え方）にした。
// あいまい：期の鍵は、文字列でも数でも同じ期とみなす（"4" と 4）。
// あいまい：結果の −0 は 0 にそろえる。
//
// dealRow
// 決まり：by_month がない（errors で null）、または1か月でも額が欠けているときは、closed・rest とも null（欠けた月を飛ばさない）。
//         前回の by_month は、前回締めた月の次から12までが全部要る。prev.n（前回締めた月）を渡せば、最初の月の欠けも分かる。
// 決まり：前回と今回で締めた月が同じ（前回の最初の期が n＋1）なら、closed は0で、残りの月の差だけになる。
// 決まり：closed は、前回の by_month のうち n までの期を全部足して符号を反対にする（一度に2か月以上締めたときも、締めたすべての月の分を戻す）。
// あいまい：rest は p＝n＋1〜12 を、(cur − prev) を月ごとに出してから足す。
//
// official
// あいまい：null の判定は「null か、鍵がない（undefined）」。使わない行（agreed でない、closed）の null は見ない。
// あいまい：使う行の price がない・数でないときも、計算できないので「要確認」にする（0円とはみなさない）。
// あいまい：q・price0 が null でないが有限の数でないとき（NaN など）も「要確認」にする。
// 決まり：base がない、使う行の r がない（0以上1未満でない）、q がマイナス、price0・price が0以下、使う費用の latest・included がない・マイナスのときも「要確認」。agreed・closed が論理値でない（closed はなければ false）、費用の state が決まった語でないときも「要確認」。引数がなければ「要確認」。
// 決まり：同じ番号・同じ月（p）の行が2回あれば「要確認」。番号がない行は、重なりを見分けられないので、そのまま足す。
//
// measure
// あいまい：年間の目標 annual は、reg の months と plan にある期の鍵すべて（数に直せる鍵）を足す。締めた月かどうか、合意したかどうかによらない。
// 決まり：act.months は、1〜12 の整数だけを使い、重なりを除いて小さい順に並べ直す。p は数で返す。
// 決まり：reg.costs に同じ番号が2つある、番号がない、items が一覧でも null でもないときは、その費用の額が分からないとみなし、打ち手として判定しない（二重に引かない）。
// あいまい：months は、act.months のすべての月を返す（製品が1つも出ない月は judged＝false、items＝{}、pending＝[]）。
// 決まり：reg.months にその期がない（null も含む）製品は、合意の期間の外なら、その月の items にも pending にも出さない。合意の期間の中なら「確認待ち」。
// あいまい：act.items にあっても reg.items にない製品は使わない。
// あいまい：agreed の期間は from≦p≦to。from か to がない期間は、どの月も入らないものとする。agreed がなければ「未合意」。
// 決まり：「販売なし」は、実績の記録があり、q も売上も、ちょうど0と書いてあるときだけ。q が0でも、売上の記録がなければ確認待ち。
// 決まり：次のどれかなら「確認待ち」（effect・d・improve は null。成果に入れず、判定しない）。
//         act.items に製品がない・期がない・その期が null（記録がない）／q がない・数でない・マイナス／q が0なのに売上がある／売上がない・数でない・マイナス（実際の0円は、そのまま計算する）／
//         登録した値（r、P、Q、target、otherP、otherT）のどれかがない・範囲の外（r は0以上1未満、P・target は0より大きい、Q は0以上）。
// 決まり：登録した値が欠けた製品×月は goal も null にし、annual に入れない。
// 決まり：費用の計画・実績が、数でない・マイナスのとき（前の形の share が書いてあって1でないときも）は、どの製品の費用かによらず、その月は打ち手として判定しない（judged＝false、effect・goal は null）。
//         pending に {item: 費用の id, state: '費用の確認待ち'} を足し、その費用の額は other_cost に入れない。
//         計画が書いてある月（0円と書いた月も含む）に、実績の鍵そのものがなければ、同じく「費用の確認待ち」。計画も実績もない月は0円。
//         ただし act.erased[費用の id][期] が true（一度登録した実績を、あとで消した）なら、計画がなくても「費用の確認待ち」。
// 決まり：未達の判定（70%と、幅）は、計算の誤差（式に出る額の大きさの1兆分の1）を除いて比べる。目標も、誤差の範囲なら0とみなす。
// あいまい：「other が数」は、有限の number 型だけ。それ以外（null、鍵がない、NaN、文字列）は「確認待ち」。
// あいまい：d と improve は「判定」の製品だけ。未合意・確認待ち・販売なしは null。items の goal（目標の価格の分）は、登録した値がそろっていれば、どの様子でも数を返す。販売なしの effect は 0。
// 決まり：費用の items が空の配列、または reg.items にない製品を含むときは、対象が分からないので「費用の確認待ち」。items の鍵がない（undefined）ときは null と同じ（全製品）。
// 決まり：reg.costs が書いてあるのに一覧でない（null も）、中身が費用の形でない、act.costs の形が違う、act.costs にだけある番号の実績がある月は、判定しない。
// 決まり：plan に期がなければ計画は 0。計画が書いてない月に実績の鍵がなければ、実績は 0。
//
// notes（measure と同じ reg・act。画面に添える説明だけを返し、額は変えない）
// 決まり：[{p, item, kind, rise, diff}]。月、製品の名前の順。円（1個あたり）。rise は別の理由の増減を除いた差、diff は実際の単価の差（実績 − 登録したとき）。
//         diff は unattributed だけが持つ。別の理由がマイナスなら、diff がマイナスでも rise はプラスになる。unattributed 以外の rise は null。
//         kind：unattributed＝未合意なのに、登録したときの単価より高い（別の理由を記録済みなら、その増減を除いてなお高い）。帰属未確認。
//               other＝別の理由の記録がまだ、sales＝売上が確かめられない、quantity＝数量の記録がない、quantity_minus＝数量がマイナス、quantity_zero＝数量が0なのに売上がある、plan＝登録した値が足りない（どれも「確認待ち」の理由）。
// あいまい：other_cost は、含まない費用がなければ 0（null ではない）。
// あいまい：review の「判定した月」は judged＝true の月。warnings の「判定した月」は、製品ごとに、その製品が様子2か3だった月。
// あいまい：consecutive は、2つの期の差がちょうど1のとき true（間に判定しない月や締めていない月があれば false）。
// あいまい：製品の名前の順は、文字コードの順（Array.prototype.sort の既定の順）。items の鍵もこの順に入れる。
// 決まり：floor がなければ 0。書いてあるのに数でない・マイナスなら、どの月も判定しない。

// 数か null。文字列の数（"6"）は数とみなさない（run と同じ）
function _msVal(x) {
  return typeof x === 'number' && Number.isFinite(x) ? x : null;
}

// 期の鍵を数にする。オブジェクトの鍵は文字列なので、"1"〜"12" の形だけを認める
function _msKey(k) {
  return /^([1-9]|1[0-2])$/.test(String(k)) ? Number(k) : null;
}

// 数。なければ0
function _msNum(x) {
  const v = _msVal(x);
  return v === null ? 0 : v;
}

// オブジェクトか null
function _msObj(x) {
  return x !== null && typeof x === 'object' ? x : null;
}

// 自分の鍵を持つか
function _msOwn(o, k) {
  return o !== null && typeof o === 'object' && Object.prototype.hasOwnProperty.call(o, k);
}

// 期 p の値。なければ undefined
function _msAt(o, p) {
  if (_msObj(o) === null || p === null || p === undefined) return undefined;
  const key = String(p);
  if (_msOwn(o, key)) return o[key];
  const keys = Object.keys(o);
  for (let i = 0; i < keys.length; i++) {
    if (_msKey(keys[i]) === p) return o[keys[i]];
  }
  return undefined;
}

// 誤差の出にくい足し算
function _msSum(xs) {
  const parts = [];
  for (let a = 0; a < xs.length; a++) {
    let x = xs[a];
    let i = 0;
    for (let b = 0; b < parts.length; b++) {
      let y = parts[b];
      if (Math.abs(x) < Math.abs(y)) { const t = x; x = y; y = t; }
      const hi = x + y;
      const lo = y - (hi - x);
      if (lo !== 0) parts[i++] = lo;
      x = hi;
    }
    parts.length = i;
    parts.push(x);
  }
  let total = 0;
  for (let c = parts.length - 1; c >= 0; c--) total += parts[c];
  return total;
}

// −0 を 0 に
function _msZ(x) {
  return x + 0;
}

// 判定で見のがす計算の誤差（額の大きさに対する割合）
const _MS_TOL = 1e-12;

// 登録した値（製品×月）。欠けや範囲の外があれば null
function _msPlan(m, r) {
  const v = { r: _msVal(r), P: _msVal(m.P), Q: _msVal(m.Q), target: _msVal(m.target), otherP: _msVal(m.otherP), otherT: _msVal(m.otherT) };
  if (v.r === null || v.P === null || v.Q === null || v.target === null || v.otherP === null || v.otherT === null) return null;
  return v.r >= 0 && v.r < 1 && v.P > 0 && v.target > 0 && v.Q >= 0 ? v : null;
}

// 実績（製品×月）。{none: 販売なし, why: 確かめられない理由, q, price}
// マイナスかどうかは、入れた値そのもので見る（誤差の許容は、計算の結果の比べだけに使う）
function _msActual(a) {
  if (a === null) return { none: false, why: 'quantity' };   // 記録がない月を「売れなかった」とみなさない
  const q = _msVal(a.q);
  const sales = _msVal(a.sales);
  if (q === null) return { none: false, why: 'quantity' };
  if (q < 0) return { none: false, why: 'quantity_minus' };
  if (sales === null || (sales < 0 && q > 0)) return { none: false, why: 'sales' };
  if (q === 0) return sales !== 0 ? { none: false, why: 'quantity_zero' } : { none: true, why: null };
  return { none: false, why: null, q: q, sales: sales, price: sales / q };
}

// 合意の期間に入るか
function _msAgreed(list, p) {
  if (!Array.isArray(list)) return false;
  return list.some(function (x) {
    const a = _msObj(x);
    if (a === null) return false;
    const f = _msVal(a.from);
    const t = _msVal(a.to);
    return f !== null && t !== null && Math.floor(f) === f && Math.floor(t) === t && f >= 1 && t <= 12 && f <= p && p <= t;
  });
}

// 締めた月（重なりを除いて小さい順）
function _msMonths(list) {
  const ps = [];
  if (Array.isArray(list)) {
    for (let i = 0; i < list.length; i++) {
      const p = _msVal(list[i]);
      if (p !== null && Math.floor(p) === p && p >= 1 && p <= 12 && ps.indexOf(p) < 0) ps.push(p);
    }
  }
  return ps.sort(function (x, y) { return x - y; });
}

// 前回の by_month を {first: 最初の期, at: {期: 額}} にする。最初の期から12まで1か月でも欠けている・数でないなら null
// 最初の期 ＝ 前回締めた月の次。prev.n（前回締めた月）があれば、それと合うことも確かめる
function _msPrev(prev, n) {
  const months = _msObj(prev) !== null ? _msObj(prev.by_month) : null;
  if (months === null || n === null) return null;
  const at = {};
  let first = 13;
  const ks = Object.keys(months);
  for (let i = 0; i < ks.length; i++) {
    const k = _msKey(ks[i]);
    if (k === null) return null;                 // 読めない月があれば、黙って捨てずに確かめられないとする
    at[k] = _msVal(months[ks[i]]);
    first = Math.min(first, k);
  }
  const was = _msVal(prev.n);
  if (was !== null) first = was + 1;
  if (first > n + 1) return null;
  for (let p = first; p <= 12; p++) if (at[p] === undefined || at[p] === null) return null;
  return { first: first, at: at };
}

function dealRow(prev, cur, n) {
  const cm = _msObj(cur) !== null ? _msObj(cur.by_month) : null;
  const nn = _msVal(n);
  const lost = { closed: null, rest: null };
  const old = _msPrev(prev, nn);
  if (old === null || cm === null) return lost;
  const past = [];
  for (let p = old.first; p <= nn; p++) past.push(0 - old.at[p]);   // 前回と同じ締めなら、1つもない（0円）
  const closed = _msSum(past);
  const terms = [];
  for (let p = nn + 1; p <= 12; p++) {
    const x = _msVal(_msAt(cm, p));
    if (x === null) return lost;
    terms.push(x, 0 - old.at[p]);
  }
  return { closed: _msZ(closed), rest: _msZ(_msSum(terms)) };
}

// ===== balance・reconcile（付録B7・6.2の検算）=====
// returned(run の結果) … 「不発生で戻した費用」（百万円）。不発生が確定した費用の調整額の合計。どの打ち手にも置かない額。結果に誤りがあれば null。
//   全社の cost ＝ 打ち手ごとの cost の合計 ＋ returned。
function returned(res) {
  const r = _msObj(res);
  if (r === null || !Array.isArray(r.costs)) return null;
  return _msZ(_msSum(r.costs.filter(function (c) { return c.state === '不発生'; }).map(function (c) { return c.adjust; })));
}

// surplus(run と同じ入力) → [{deal, items, count}]。未合意の試算がプラスの打ち手ごとに、同じ会社・取引先で、同じ月に売価が予算を上回る製品のうち、
//   その打ち手の未合意の範囲に入っていないもの（どの打ち手にもない、または別の未合意の打ち手にある）を返す。合意済みの月は除く。
//   売価が予算を上回る ＝ 材料と数量の前提を除いた対策なしの単価が、その月の予算の単価より高い。計算の結果は変えない。誤りがあれば []。
function surplus(input) {
  const res = run(input);
  if (res.errors.length) return [];
  const flat = run(Object.assign({}, input, { cas: { K: input.cas.K, volume: 0, material: 0 } }));
  if (flat.errors.length) return [];
  const deals = input.deals || [];
  const live = function (t, p) { return t.from <= p && p <= t.to && !(t.revoked !== null && t.revoked !== undefined && p >= t.revoked); };
  const out = [];
  deals.forEach(function (d, i) {
    if (d.status === '中止' || !(res.deals[i].trial_price > 1e-9)) return;
    const mine = (d.items || []).filter(function (t) { return !t.agreed; });
    const names = [];
    input.lines.forEach(function (l) {
      if (String(l.e) !== String(d.e) || String(l.c) !== String(d.c)) return;
      const months = flat.state[l.e + '|' + l.c + '|' + l.item] || {};
      const hit = Object.keys(months).map(Number).some(function (p) {
        const q = l.plan[p - 1][0];
        if (p < input.start[d.e] || Math.abs(q) < 1e-9 || !(months[p].Q > 0)) return false;
        const unit = l.plan[p - 1][1] / q;
        if (!(months[p].P - unit > 1e-9 * Math.abs(unit))) return false;
        if (!mine.some(function (t) { return live(t, p); })) return false;
        if (mine.some(function (t) { return String(t.item) === String(l.item) && live(t, p); })) return false;
        return !deals.some(function (x) { return String(x.e) === String(d.e) && String(x.c) === String(d.c) && (x.items || []).some(function (t) { return t.agreed && String(t.item) === String(l.item) && live(t, p); }); });
      });
      if (hit) names.push(l.item);
    });
    if (names.length) out.push({ deal: d.id, items: names, count: names.length });
  });
  return out;
}

// balance(run の結果) → {ok, diff}。対策後 −（対策なし＋合意済み＋費用）、月ごとの額の合計、打ち手ごとの額の合計、費用ごとの額の合計を比べ、
//   いちばん大きい差を diff（百万円、絶対値）に入れる。0.01 以内なら ok。結果に誤りがあれば {ok: false, diff: null}。
function balance(res) {
  const r = _msObj(res);
  if (r === null || (Array.isArray(r.errors) && r.errors.length) || _msVal(r.after) === null) return { ok: false, diff: null };
  const add = r.agreed + r.cost;
  const months = Object.keys(r.by_month).map(function (p) { return r.by_month[p]; });
  const sum = function (list, k) { return _msSum(list.map(function (x) { return x[k]; })); };
  /* 費用は、合計だけでなく打ち手ごとにも比べる（打ち手の間で入れ替わっていても、合計は合ってしまうため）。不発生で戻した費用は、どの打ち手にも置かない */
  const apart = function (k, state) {
    return Math.max.apply(null, [0].concat(r.deals.map(function (d) { return Math.abs(d[k] - _msSum(r.costs.filter(function (c) { return c.deal === d.id && c.state === state; }).map(function (c) { return c.adjust; }))); })));
  };
  const some = function (states) { return _msSum(r.costs.filter(function (c) { return states.indexOf(c.state) >= 0; }).map(function (c) { return c.adjust; })); };
  const diff = Math.max(
    Math.abs(r.after - r.none - add), Math.abs(_msSum(months) - add),
    Math.abs(sum(r.deals, 'agreed') - r.agreed), Math.abs(sum(r.deals, 'cost') + returned(r) - r.cost), Math.abs(some(['発生', '不発生']) - r.cost),
    Math.abs(sum(r.deals, 'trial_price') + some(['試算']) - r.trial), Math.abs(sum(r.deals, 'trial_cost') - some(['試算'])), Math.abs(r.after + r.trial - r.after_trial),
    apart('cost', '発生'), apart('trial_cost', '試算')
  );
  return { ok: diff <= 0.01, diff: diff };
}

// reconcile(prev, cur, n) … 前回の版との差の照合。cur＝今回の run の結果（同じケース）。金額は百万円。
//   prev.common＝付録A6の差 {before, after, closed: {volume, price, rebate, varcost, other}, rest: {同じ}}（対策なしどうし）。なければ null。
//     為替を着地に入れた版では、closed と rest の両方に fx（為替）がある。どちらかにあれば fx の行も足し、片方だけなら未確認。どちらにもない古い形なら、fx の行は無い。
//   prev.by_month＝前回の版で、打ち手と費用が月ごとに足していた額 {前回締めた月の次〜12: 額}。なければ null（0円とはみなさない）。1か月でも欠ければ未確認。
//   prev.n＝前回締めた月（省いてよい）。今回の n と同じなら、締めた月の行は全部0円とし、common.closed は見ない。
//   出力 {state, why, before, after, total, closed, rest, diff}。state は「一致」「不一致」「未確認」。
//   closed・rest は、5つの行（為替があれば fx も）と deals（打ち手の行）。
//   total ＝ 今回の対策後 − 前回の対策後。行の合計との差 diff が 0.01 以内なら一致。足りない値があれば「未確認」で、why に理由（'common'・'by_month'・'current'）、出せない額は null。
function reconcile(prev, cur, n) {
  const p = _msObj(prev) || {};
  const c = _msObj(cur);
  const keys = ['volume', 'price', 'rebate', 'varcost', 'other'];
  const out = { state: '未確認', why: [], before: null, after: null, total: null, closed: null, rest: null, diff: null };
  const good = c !== null && !(Array.isArray(c.errors) && c.errors.length) && _msVal(c.after) !== null;
  if (!good) out.why.push('current'); else out.after = c.after;
  const cm = _msObj(p.common);
  const hasFx = cm !== null && [cm.closed, cm.rest].some(function (o) { const x = _msObj(o); return x !== null && x.fx !== undefined; });
  if (hasFx) keys.push('fx');
  const part = function (o) {
    const v = {};
    for (let i = 0; i < keys.length; i++) {
      v[keys[i]] = _msObj(o) === null ? null : _msVal(o[keys[i]]);
      if (v[keys[i]] === null) return null;
    }
    return v;
  };
  const old = _msPrev(p, _msVal(n));
  const same = old !== null && old.first === _msVal(n) + 1;            // 前回と同じ締め（同じ月の中での変更）
  const none = {};
  keys.forEach(function (k) { none[k] = 0; });
  const closed = cm === null ? null : (same ? none : part(cm.closed));
  const rest = cm === null ? null : part(cm.rest);
  const base = cm === null ? null : _msVal(cm.before);
  if (closed === null || rest === null || base === null) out.why.push('common');
  const row = dealRow(p, c, n);
  if (old === null || (row.closed === null && good)) out.why.push('by_month');
  if (closed !== null && rest !== null && good) {
    closed.deals = row.closed;
    rest.deals = row.rest;
    out.closed = closed;
    out.rest = rest;
  }
  if (out.why.length) return out;
  const add = [base];
  for (let k = old.first; k <= 12; k++) add.push(old.at[k]);
  out.before = _msSum(add);
  out.total = _msZ(c.after - out.before);
  const rows = [];
  [closed, rest].forEach(function (o) { Object.keys(o).forEach(function (k) { rows.push(o[k]); }); });
  out.diff = Math.abs(_msSum(rows) - out.total);
  out.state = out.diff <= 0.01 ? '一致' : '不一致';
  return out;
}

function official(arg) {
  const a = _msObj(arg) || {};
  const ask = { value: null, note: '要確認' };
  if ([a.items, a.costs].some(function (x) { return x !== undefined && x !== null && !Array.isArray(x); })) return ask;       // 一覧でないものを、空の一覧とみなさない
  const items = a.items || [];
  const costs = a.costs || [];
  const base = _msVal(a.base);
  if (base === null) return ask;
  const terms = [base];
  /* 月は、1〜12の整数（数）だけを読む。"07" のような文字や、13、空（null）など読めない月の行があれば、同じ月かどうかを決められないので、1行でも「要確認」 */
  const badMonth = function (x) { const o = _msObj(x); return o !== null && o.p !== undefined && !(typeof o.p === 'number' && Math.floor(o.p) === o.p && o.p >= 1 && o.p <= 12); };
  if (items.some(badMonth) || costs.some(badMonth)) return ask;
  /* 同じもの（番号、または製品の 会社・取引先・製品）が2行以上あるときは、どの行にも月があり、月が全部違うときだけ足す。
     月のない行が混じる、同じ月が2回ある、のどちらかなら、二重に足さず「要確認」にする。1行だけなら、月がなくても足す */
  const twice = function (rows, keyOf) {
    const seen = {};
    return rows.some(function (x) {
      const o = _msObj(x), key = o === null ? null : keyOf(o);
      if (key === null) return false;
      const months = seen[key] = seen[key] || [], none = o.p === undefined;
      const again = months.length > 0 && (none || months.indexOf(null) >= 0 || months.indexOf(o.p) >= 0);
      months.push(none ? null : o.p);
      return again;
    });
  };
  const byId = function (o) { return o.id === undefined || o.id === null ? null : 'k' + o.id; };
  const byItem = function (o) { return o.item === undefined ? null : 'k' + [o.e, o.c, o.item].map(function (v) { return v === undefined || v === null ? '' : String(v); }).join('|'); };      // 行の番号が違っても、同じ製品・同じ月なら二重
  if (twice(items, byId) || twice(items, byItem) || twice(costs, byId)) return ask;
  for (let i = 0; i < items.length; i++) {
    const it = _msObj(items[i]);
    if (it === null || typeof it.agreed !== 'boolean' || (it.closed !== undefined && typeof it.closed !== 'boolean')) return ask;
    if (!it.agreed || it.closed) continue;
    const q = _msVal(it.q);
    const p0 = _msVal(it.price0);
    const pr = _msVal(it.price);
    const r = _msVal(it.r);
    if (q === null || p0 === null || pr === null || r === null) return ask;
    if (q < 0 || p0 <= 0 || pr <= 0 || r < 0 || r >= 1) return ask;
    terms.push(q * (pr - p0) * (1 - r));
  }
  for (let i = 0; i < costs.length; i++) {
    const c = _msObj(costs[i]);
    if (c === null || ['発生', '試算', '不発生'].indexOf(c.state) < 0 || (c.closed !== undefined && typeof c.closed !== 'boolean')) return ask;
    if (c.state !== '発生' || c.closed) continue;
    const inc = _msVal(c.included);
    const lat = _msVal(c.latest);
    if (inc === null || lat === null || inc < 0 || lat < 0) return ask;
    terms.push(inc, 0 - lat);
  }
  return { value: _msZ(_msSum(terms)), note: null };
}

function measure(reg, act, floor) {
  const R = _msObj(reg) || {};
  const A = _msObj(act) || {};
  const regItems = _msObj(R.items) !== null && !Array.isArray(R.items) ? R.items : {};
  const regCosts = Array.isArray(R.costs) ? R.costs.filter(function (c) { return _msObj(c) !== null; }) : [];
  /* 費用の一覧の形が壊れていれば、費用なしとはみなさず、どの月も判定しない（書いていないときだけ、費用なし） */
  const shape = function (x) { return x !== null && typeof x === 'object' && !Array.isArray(x); };
  const broken = (R.costs !== undefined && !(Array.isArray(R.costs) && R.costs.every(shape))) || (A.costs !== undefined && !shape(A.costs));
  const actItems = _msObj(A.items) || {};
  const actCosts = _msObj(A.costs) || {};
  const names = Object.keys(regItems).filter(function (k) { return _msObj(regItems[k]) !== null; }).sort();

  // 目標の価格の分と、その計算に出る額の大きさ
  const targetPart = function (v) {
    return v.Q * (v.target - v.P - (v.otherT - v.otherP)) * (1 - v.r);
  };
  const targetSize = function (v) {
    return v.Q * (v.target + v.P + Math.abs(v.otherT) + Math.abs(v.otherP));
  };

  // 費用。確かめられない額は null（鍵がなければ0円）
  const amount = function (o, p) {
    const x = _msAt(o, p);
    if (x === undefined) return 0;
    const v = _msVal(x);
    return v === null || v < 0 ? null : v;
  };
  const times = {};
  regCosts.forEach(function (c) { const k = String(c.id); times[k] = (times[k] || 0) + 1; });
  const whole = function (c) { // 費用は、付いた打ち手が全額を負担する。前の形の配分率、同じ番号の重なり、番号がない、対象の製品が一覧でない・空・登録した製品にないときは、額が分からないとみなす（二重に引かず、黙って外さない）
    return (c.share === undefined || _msVal(c.share) === 1) && (typeof c.id === 'string' || typeof c.id === 'number') && times[String(c.id)] === 1 && (c.items === undefined || c.items === null || (Array.isArray(c.items) && c.items.length > 0 && c.items.every(function (k) { return names.indexOf(String(k)) >= 0; })));
  };

  // 年間の目標
  const annualTerms = [];
  for (let i = 0; i < names.length; i++) {
    const it = regItems[names[i]];
    const ms = _msObj(it.months) || {};
    const ks = Object.keys(ms);
    for (let j = 0; j < ks.length; j++) {
      const m = _msObj(ms[ks[j]]);
      if (_msKey(ks[j]) === null || m === null) continue;
      const v = _msPlan(m, it.r);
      if (v !== null) annualTerms.push(targetPart(v));
    }
  }
  for (let i = 0; i < regCosts.length; i++) {
    if (!whole(regCosts[i])) continue;
    const plan = _msObj(regCosts[i].plan) || {};
    const ks = Object.keys(plan);
    for (let j = 0; j < ks.length; j++) {
      const x = amount(plan, _msKey(ks[j]));
      if (_msKey(ks[j]) === null || x === null) continue;
      annualTerms.push(0 - x);
    }
  }
  const annual = _msZ(_msSum(annualTerms));
  const width = Math.max(0.05 * Math.abs(annual), _msNum(floor));
  // e＝効果、g＝目標、size＝計算に出る額の大きさ。誤差の範囲の差は、差とみなさない
  const isMiss = function (e, g, size) {
    const tol = _MS_TOL * size;
    return g > tol ? e < 0.7 * g - tol : e < g - width - tol;
  };

  const ps = _msMonths(A.months);
  const months = [];
  const dealJudged = [];   // 判定した月（打ち手）
  const itemJudged = {};   // 判定した月（製品ごと）
  for (let k = 0; k < ps.length; k++) {
    const p = ps[k];
    const items = {};
    const pending = [];
    const judgedNames = [];
    const eTerms = [];
    const gTerms = [];
    const sizes = [];
    for (let i = 0; i < names.length; i++) {
      const name = names[i];
      const it = regItems[name];
      const m = _msObj(_msAt(it.months, p));
      if (m === null) {                                   // 合意の月なのに、固定した情報が丸ごとない製品も、黙って外さず確認待ちにする
        if (_msAgreed(it.agreed, p)) { items[name] = { state: '確認待ち', d: null, improve: null, effect: null, goal: null }; pending.push({ item: name, state: '確認待ち' }); }
        continue;
      }
      const v = _msPlan(m, it.r);
      const goal = v === null ? null : _msZ(targetPart(v));
      let state;
      let d = null;
      let improve = null;
      let effect = null;
      let size = v === null ? 0 : targetSize(v);
      if (!_msAgreed(it.agreed, p)) {
        state = '未合意';
      } else {
        const a = _msOwn(actItems, name) ? _msObj(_msAt(actItems[name], p)) : null;
        const x = _msActual(a);
        if (v === null || x.why !== null) {
          state = '確認待ち';
        } else if (x.none) {
          state = '販売なし';
          effect = 0;
        } else if (typeof a.other === 'number' && Number.isFinite(a.other)) {
          state = '判定';
          d = _msZ(x.price - v.P - (a.other - v.otherP));
          effect = _msZ(x.q * d * (1 - v.r));
          improve = _msZ(d * v.Q);
          size += x.sales + x.q * (v.P + Math.abs(a.other) + Math.abs(v.otherP));
        } else {
          state = '確認待ち';
        }
      }
      if (effect !== null) {
        judgedNames.push(name);
        eTerms.push(effect);
        gTerms.push(goal);
        sizes.push(size);
        if (!_msOwn(itemJudged, name)) itemJudged[name] = [];
        itemJudged[name].push({ p: p, miss: isMiss(effect, goal, size) });
      } else {
        pending.push({ item: name, state: state });
      }
      items[name] = { state: state, d: d, improve: improve, effect: effect, goal: goal };
    }

    let judged = judgedNames.length > 0;
    const otherTerms = [];
    const hits = [];
    for (let i = 0; i < regCosts.length; i++) {
      const c = regCosts[i];
      const key = c.id === null || c.id === undefined ? null : String(c.id);
      const spent = amount(key !== null && _msOwn(actCosts, key) ? actCosts[key] : null, p);
      const plan = amount(c.plan, p);
      let hit = false;
      if (judgedNames.length > 0) {
        if (c.items === null || c.items === undefined) {
          hit = true;
        } else {
          const list = Array.isArray(c.items) ? c.items : [c.items];
          for (let j = 0; j < list.length && !hit; j++) {
            if (judgedNames.indexOf(String(list[j])) >= 0) hit = true;
          }
        }
      }
      const gone = _msAt(key !== null && _msObj(A.erased) !== null && _msOwn(A.erased, key) ? A.erased[key] : null, p) === true;      // 登録したあとで消した実績
      const blank = spent === 0 && (gone || _msAt(c.plan, p) !== undefined) && _msAt(key !== null && _msOwn(actCosts, key) ? actCosts[key] : null, p) === undefined; // 計画があるのに、実績の記録がない
      if (!whole(c) || spent === null || plan === null || blank) { // 額が分からない費用があれば、効果も目標も出さない
        pending.push({ item: key, state: '費用の確認待ち' });
        judged = false;                                    // どの製品の費用かによらない
      } else if (hit) {
        hits.push(spent);
        eTerms.push(0 - spent);
        gTerms.push(0 - plan);
        sizes.push(spent + plan);
      } else {
        otherTerms.push(spent);
      }
    }
    /* 登録した費用の一覧にない番号の実績がある月も、何の費用か分からないので判定しない */
    const strange = broken ? [] : Object.keys(actCosts).filter(function (k) { return !_msOwn(times, k) && _msObj(actCosts[k]) !== null && _msAt(actCosts[k], p) !== undefined; });
    if (broken || strange.length) { judged = false; (strange.length ? strange : [null]).forEach(function (k) { pending.push({ item: k, state: '費用の確認待ち' }); }); }
    if (!judged) otherTerms.push.apply(otherTerms, hits);

    let effect = null;
    let goal = null;
    let ratio = null;
    let miss = false;
    if (judged) {
      const size = _msSum(sizes);
      effect = _msZ(_msSum(eTerms));
      goal = _msZ(_msSum(gTerms));
      if (Math.abs(goal) <= _MS_TOL * size) goal = 0;
      ratio = goal > 0 ? effect / goal : null;
      miss = isMiss(effect, goal, size);
      dealJudged.push({ p: p, miss: miss });
    }
    months.push({
      p: p, judged: judged, effect: effect, goal: goal, ratio: ratio, miss: miss,
      other_cost: _msZ(_msSum(otherTerms)), pending: pending, items: items
    });
  }

  // 最後の2つがどちらも miss か
  const lastTwo = function (list) {
    if (list.length < 2) return null;
    const x = list[list.length - 2];
    const y = list[list.length - 1];
    if (!x.miss || !y.miss) return null;
    return { months: [x.p, y.p], consecutive: y.p - x.p === 1 };
  };

  const review = lastTwo(dealJudged);
  const warnings = [];
  for (let i = 0; i < names.length; i++) {
    if (!_msOwn(itemJudged, names[i])) continue;
    const w = lastTwo(itemJudged[names[i]]);
    if (w !== null) warnings.push({ item: names[i], months: w.months, consecutive: w.consecutive });
  }

  /* 幅（floor）が数でない・マイナスなら、未達かどうかを決められないので、どの月も判定しない（書いていなければ0） */
  if (floor !== undefined && (_msVal(floor) === null || floor < 0)) {
    return { annual: annual, months: months.map(function (m) { return Object.assign({}, m, { judged: false, effect: null, goal: null, ratio: null, miss: false }); }), review: null, warnings: [] };
  }
  return { annual: annual, months: months, review: review, warnings: warnings };
}

function notes(reg, act) {
  const R = _msObj(reg) || {};
  const A = _msObj(act) || {};
  const regItems = _msObj(R.items) !== null && !Array.isArray(R.items) ? R.items : {};
  const actItems = _msObj(A.items) || {};
  const names = Object.keys(regItems).filter(function (k) { return _msObj(regItems[k]) !== null; }).sort();
  const out = [];
  _msMonths(A.months).forEach(function (p) {
    names.forEach(function (name) {
      const it = regItems[name];
      const m = _msObj(_msAt(it.months, p));
      if (m === null) { if (_msAgreed(it.agreed, p)) out.push({ p: p, item: name, kind: 'plan', rise: null }); return; }
      const a = _msOwn(actItems, name) ? _msObj(_msAt(actItems[name], p)) : null;
      const x = _msActual(a);
      const known = a !== null && typeof a.other === 'number' && Number.isFinite(a.other);
      const put = function (kind, rise, diff) { const o = { p: p, item: name, kind: kind, rise: rise }; if (diff !== undefined) o.diff = diff; out.push(o); };
      if (_msAgreed(it.agreed, p)) {
        if (_msPlan(m, it.r) === null) put('plan', null);
        else if (x.why !== null) put(x.why, null);
        else if (!x.none && !known) put('other', null);
        return;
      }
      const P = _msVal(m.P);
      if (x.none || x.why !== null || P === null || P <= 0) return;
      const rise = x.price - P - (known ? a.other - _msNum(m.otherP) : 0);
      if (rise > _MS_TOL * (x.price + P)) put('unattributed', rise, x.price - P);
    });
  });
  return out;
}

const Deals = { PRICE, run, inspect, oldForm, gaps, priceGap, dealRow, returned, surplus, balance, reconcile, official, measure, notes };
if (typeof module !== 'undefined') module.exports = Deals;
