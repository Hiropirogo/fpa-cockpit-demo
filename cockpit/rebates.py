# -*- coding: utf-8 -*-
"""着地に入れる契約リベートの計算。決まりの正本は付録F（会計の決まり）のF2〜F4。

■ 単位と符号（この部品の全部に共通）
・charge に渡す売上と、charge が返す額は、実額（円・ドルなど）。百万円ではない。
・landing・after_close・waiting・steps・next_year が返す額は、百万円。
・リベートの額は、プラスが費用（営業利益を減らす）。マイナスは、計上しすぎの戻し。
・プラスが「営業利益を増やす」のは、steps（up・down）と next_year の、着地の差だけ。
・2つの方法の差（gap_yen・gap_past・gap_this）は、プラスなら、直した月のレートで計算した方が営業利益が大きい。
・期 n+1 は、締めていない最初の月。全部締まった年度（n＝12）では13になり、レートを聞くだけに使う。

明細が欠けた・おかしいときは、別の値で代えずに止める（fx_check.Hold）。ここで止めるのは、続けると黙って違う額になるものだけ。
表そのものの検査（段階の並び、番号の重なり、計上の行と損益の照合など。付録FのF8）は、ここではしない。
"""
import math
import weakref
from collections import defaultdict

import fx_check

_TABLE = fx_check.load()[0]
OWN = {e: v["currency"] for e, v in fx_check.companies(_TABLE).items()}      # 会社の通貨
M = 1e6
FIRST = 2023                     # 売上明細が始まる年度
EPS = 1e-3                       # 計算の端数の幅（契約の通貨の実額）。段階の金額に届いたか、額が0かを見るときに使う。talks も同じ値を使う
_READ, _OFF = weakref.WeakKeyDictionary(), weakref.WeakKeyDictionary()      # {Model: 読んだ売上明細}、{Model: fx_check.waiting_lost の答え}。着地は同じ Model で何度も計算するので、読むのは1回だけ
LINES = ("past", "closed", "unbooked", "ahead")      # 付録FのF4の①②③④


def _hold(contract, why, months=()):
    raise fx_check.Hold([{"entity": contract["entity"], "currency": contract["ccy"], "kind": "契約リベート", "months": list(months),
                          "why": f"契約 {contract['no']}（会社{contract['entity']}・取引先{contract['customer']}）：{why}"}])


def judged(contract, y, n):
    """今の締め（y, n）で使える判定の記録。なければ None。"""
    j = contract.get("judged")
    if not isinstance(j, dict) or not fx_check._period(j.get("from")) or tuple(j["from"]) > (y, n):      # 形のおかしい判定日は、記録なしと同じ
        return None
    return j if all(isinstance(j.get(k), str) and j[k].strip() for k in ("by", "why")) else None


def _band(x, tiers):
    """excess の E(x)。累計 x を段階の帯に分け、帯ごとに率を掛けて足した額（x と同じ通貨の実額）。0以下なら0。"""
    top = [a for a, _ in tiers[1:]] + [math.inf]
    return math.fsum(r * (min(x, b) - a) for (a, r), b in zip(tiers, top) if x > a)


def charge(contract, this_year, past, booked, y, n, rate):
    """契約1本の、着地に入れるリベート（付録FのF4）。純粋な計算で、Model も表も読まない。

    contract    契約の表の1行
    this_year   {期: 売上}。契約の通貨の実額。今年度の第1〜12期（締めた月は実績、残りは見込み）。取引先の12か月をそのまま渡す（契約の期間で切るのは中で行う）
    past        [(年度, 期, 売上)]。契約の通貨の実額。前の年度までの月
    booked      この契約の番号の計上の行。締めた月（y, n）より後の行と、契約が始まる前の行は使わない
    rate        rate(年度, 期, 通貨) ＝ 1通貨あたりの円。締めた月は実績、残りは見通し
    返す値      額はどれも実額。リベートはプラスが費用（営業利益を減らす）。
      rate 見込みどおりの率 ／ used_rate 計上に使った率（excess はどちらも、判定期間の額 ÷ 売上の平均）／ whole 判定期間の売上 W（契約の通貨）
      lines {"past" ①, "closed" ②, "unbooked" ③, "ahead" ④} の {"cc" 契約の通貨, "lc" 会社の通貨, "yen" 円}
      posts {入れる期: 円}
      held_yen まだ戻していない額（円。記録があるとした場合より、費用が多い分をプラス）
      gap_yen 2つの方法の差（円。①と②だけ。プラスは、直した月のレートの方が営業利益が大きい）
      status "確認済み"（記録あり）／"未確認"（記録なし）／"確定"（判定期間の全部の月が締まった）
      near 1%以内の段階の金額 ／ to_next 次の段階までの残りの売上（契約の通貨。上がなければ None）"""
    return _charge(contract, this_year, past, booked, y, n, rate)


def _charge(contract, this_year, past, booked, y, n, rate, step=0, later=1.0):
    """charge の中身。step は all の率を何段ずらすか（その段がなければ None を返す）、later は翌年度の見込み（S後）の倍率。"""
    t, own, tiers, whole_rate = contract["ccy"], OWN.get(contract["entity"]), contract["tiers"], contract["method"] == "all"
    if own is None:
        _hold(contract, "会社が、会社の表にない")
    head, tail, q = tuple(contract["start"]), tuple(contract["end"]), n // 3 * 3
    if contract["method"] not in ("all", "excess"):
        _hold(contract, f"方式が分からない（{contract['method']!r}）")
    if not whole_rate and contract.get("right") is not False:
        _hold(contract, "将来の値引きが「重要な権利」に当たらないという判定の記録がない")
    if tail[0] > y + 1:
        _hold(contract, "判定期間の終わりが翌年度より後")
    # 判定期間の月ごとの売上（契約の通貨）。引き渡した順
    sales = defaultdict(float)
    for a, p, v in past:
        if a < y and head <= (a, p) <= tail:
            sales[a, p] += v
    for p in range(1, 13):
        if head <= (y, p) <= tail:
            sales[y, p] += this_year.get(p, 0.0)
    sales = dict(sorted(sales.items()))
    after = later * math.fsum(this_year.get(p, 0.0) for p in range(1, 13) if head <= (y + 1, p) <= tail) if whole_rate else 0.0
    whole = math.fsum([*sales.values(), after])
    _minus(contract, {}, whole)
    line_of = {k: "past" if k[0] < y else "closed" if k[1] <= q else "unbooked" if k[1] <= n else "ahead" for k in sales}
    at = max(i for i, (a, _) in enumerate(tiers) if i == 0 or whole >= a - EPS)      # いま当てはまる段
    if not 0 <= at + step < len(tiers):
        return None
    # 計上済み。前の年度までの行は①、今年度の行は②から引く。前の年度に終わった契約は、全部を①から引く
    ended = tail[0] < y
    paid = {k: {"cc": [], "lc": []} for k in ("past", "closed")}
    for b in booked:
        if head <= (b[0], b[1]) <= (y, n):
            side = paid["past" if ended or b[0] < y else "closed"]
            side["cc"].append(b[6])
            side["lc"].append(b[5] / rate(b[0], b[1], own))
    paid = {k: {c: math.fsum(v) for c, v in x.items()} for k, x in paid.items()}
    paid_all, base = paid["past"]["cc"] + paid["closed"]["cc"], math.fsum(v for k, v in sales.items() if line_of[k] in ("past", "closed"))
    if abs(base) < EPS <= abs(paid_all):
        _hold(contract, "計上の対象になる月の売上がないのに、計上がある")
    paid_rate = paid_all / base if abs(base) >= EPS else None      # 計上済みの率

    changed = rate(y, n + 1, own)                        # 直した額を円にする、締めていない最初の月のレート

    def work(r, fixed=False):
        """率 r での①〜④。fixed なら、①・②（見積りの直し）を両方の通貨とも0にする。"""
        got, posts, total = {k: {"cc": [], "lc": [], "yen": []} for k in LINES}, defaultdict(list), 0.0
        for (a, p), v in sales.items():
            line = line_of[a, p]
            cc = v * r if whole_rate else _band(total + v, tiers) - _band(total, tiers)
            total += v
            lc = cc if t == own else cc * rate(a, p, t) / rate(a, p, own)      # 売ったときのレート
            got[line]["cc"].append(cc)
            got[line]["lc"].append(lc)
            if line in ("unbooked", "ahead"):            # 売った月のレートで円にし、四半期末の期に入れる
                yen = lc * rate(a, p, own)
                got[line]["yen"].append(yen)
                posts[3 * math.ceil(p / 3)].append(yen)
        for k in ("past", "closed"):
            for c in ("cc", "lc"):
                got[k][c] = [] if fixed else [*got[k][c], -paid[k][c]]
            got[k]["yen"] = [math.fsum(got[k]["lc"]) * changed]
            posts[n + 1] += got[k]["yen"]
        return {k: {c: math.fsum(v) for c, v in x.items()} for k, x in got.items()}, {p: math.fsum(v) for p, v in sorted(posts.items())}

    r = tiers[at + step][1]
    full = work(r)                                       # 判定の記録があるとした場合
    record, final = judged(contract, y, n), tail <= (y, n)
    if final or record or paid_rate is None:
        back = False
    elif whole_rate:
        back = r < paid_rate and not math.isclose(r, paid_rate, rel_tol=1e-12)
    else:
        back = full[0]["past"]["cc"] + full[0]["closed"]["cc"] < -EPS
    used = paid_rate if back and whole_rate else r
    lines, posts = work(used, fixed=True) if back else full
    yen = lambda x: math.fsum(v["yen"] for v in x.values())
    if not whole_rate:                                   # excess の率は1つに決まらないので、判定期間の平均で示す
        r = _band(whole, tiers) / whole if whole >= EPS else tiers[0][1]
        used = (paid_all + math.fsum(v["cc"] for v in lines.values())) / whole if back else r
    return {"rate": r, "used_rate": used, "whole": whole, "lines": lines, "posts": posts,
            "held_yen": yen(lines) - yen(full[0]) if back else 0.0,
            "gap_yen": 0.0 if t == own else math.fsum(_gap(lines[k], rate(y, n + 1, t)) for k in ("past", "closed")),
            "status": "確定" if final else "確認済み" if record else "未確認",
            "near": [a for a, _ in tiers if a and abs(whole - a) <= a * 0.01 + EPS],
            "to_next": tiers[at + 1][0] - whole if at + 1 < len(tiers) else None}


def _gap(line, changed):
    """2つの方法の差（円）＝ 売ったときのレートでの額 − 契約の通貨の額 × 直した月のレート。"""
    return line["yen"] - line["cc"] * changed


def _minus(contract, months, whole=None):
    """売上がマイナスなら止める。許す差と文は、明細の検査（fx_check.minus_sales）と同じものを使う。months は {(年度, 期): 円の実額}（検査と同じ単位）、whole は判定期間の合計。"""
    if min([0.0 if whole is None else whole, *months.values()], default=0.0) < 0:
        lost = fx_check.minus_sales(_TABLE, contract, months, whole)
        if lost:
            raise fx_check.Hold(lost)


# --- 明細から charge の引数を作る -------------------------------------------
def _buyers(detail):
    return detail["buyers"] if isinstance(detail.get("buyers"), dict) else _TABLE.get("buyers") or {}


def contracts(detail):
    """契約の表のうち、外部の取引先との契約。グループ内の会社（表の buyers）は対象にしない（付録FのF2）。"""
    inside = _buyers(detail)
    return [c for c in detail.get("contracts") or [] if c["customer"] not in inside]


def _sold(data, detail, y, n):
    """外部の売上明細を1回だけ読む。(実績, FIRST年度の予算, 実績の明細がある (会社, 年度))。初めの2つは {(年度, 期, 会社, 取引先): 円の実額}。締めた月（y, n）より後の実績は読まない。"""
    act, plan, seen, inside = defaultdict(list), defaultdict(list), set(), _buyers(detail)
    for r in data["pvm"]:
        if r[5] == "ACT" and (r[1], r[2]) <= (y, n):
            seen.add((r[0], r[1]))
        if r[4] in inside:
            continue
        if r[5] == "ACT" and (r[1], r[2]) <= (y, n):
            act[r[1], r[2], r[0], r[4]].append(r[7])
        elif r[5] == "PLN" and r[1] == FIRST:
            plan[r[1], r[2], r[0], r[4]].append(r[7])
    return *({k: math.fsum(v) * M for k, v in x.items()} for x in (act, plan)), seen


def _history(contract, sold, detail, y, n, ahead):
    """契約1本の、charge の past・booked・rate。ahead(会社, 通貨, 期) ＝ 残りの月のレート。"""
    (act, plan, seen), e, who, t, no = sold, contract["entity"], contract["customer"], contract["ccy"], contract["no"]
    (sy, sp), (ey, ep) = contract["start"], contract["end"]

    def rate(a, p, c):
        if c == "JPY":
            return 1.0
        try:                                             # 明細のない年度の月は、FIRST年度の予算のレート
            if (a, p) > (y, n):
                return ahead(e, c, p)
            row = detail["rates"][str(max(a, FIRST))][e][c]
            v = row["B"] if a < FIRST else row["A"][p - 1]
        except (KeyError, IndexError, TypeError):
            v = None
        if not fx_check._num(v) or v <= 0:
            _hold(contract, f"{a}年度第{p}期の{c}のレートがない、またはおかしい", [p])
        return v

    past, months = [], {}
    for a in range(sy, min(ey, y - 1) + 1):
        # 明細より前の年度は、決まった1本（fx_check.UNSEEN）の2022年度の月だけ、FIRST年度の予算で推計する（付録FのF2・F3）。ほかは、会社の年度の明細が丸ごとないときだけ止める。取引先の行だけがなければ、売上0
        if (a, no, ey) != (FIRST - 1, fx_check.UNSEEN, FIRST) if a < FIRST else (e, a) not in seen:
            _hold(contract, f"{a}年度の売上明細がない")
        for p in range(sp if a == sy else 1, (ep if a == ey else 12) + 1):
            months[a, p] = plan.get((FIRST, p, e, who), 0.0) if a < FIRST else act.get((a, p, e, who), 0.0)
            past.append((a, p, months[a, p] / rate(a, p, t)))
    _minus(contract, months)
    booked = [b for b in fx_check.until(detail.get("booked") or [], y, n) if b[8] == no]
    if any(v for a, _, v in past if a >= FIRST) and not any(b[0] < y for b in booked):
        _hold(contract, "前の年度の売上明細があるのに、計上がない")
    guess = math.fsum(v for a, _, v in past if a < FIRST)
    if sy < FIRST:                                       # 計上済み前の推計。all は段階の表の2つ目の率、excess は E(S前)
        cc = guess * contract["tiers"][min(1, len(contract["tiers"]) - 1)][1] if contract["method"] == "all" else _band(guess, contract["tiers"])
        b = rate(FIRST - 1, 12, t)
        booked = [[FIRST - 1, 12, e, who, t, cc * b, cc, b, no], *booked]
    return past, booked, rate


def _entry(contract, sold, detail, y, n, future, ahead):
    """契約1本の、charge の引数。future(取引先の契約, 期) ＝ 残りの月の売上（契約の通貨の実額）、ahead(会社, 通貨, 期) ＝ 残りの月のレート。"""
    past, booked, rate = _history(contract, sold, detail, y, n, ahead)
    t, sales = contract["ccy"], {p: sold[0].get((y, p, contract["entity"], contract["customer"]), 0.0) for p in range(1, n + 1)}
    this_year = {p: sales[p] / rate(y, p, t) if p <= n else future(contract, p) for p in range(1, 13)}
    if contract["end"][0] >= y:                          # 前の年度までに終わった契約に、今年度の売上は関係ない
        _minus(contract, {(y, p): sales[p] if p <= n else this_year[p] * rate(y, p, t) for p in this_year})
    return {"contract": contract, "this_year": this_year, "past": past, "booked": booked, "y": y, "n": n, "rate": rate}


def _sort(rows, y):
    """契約を3つに分ける：今年度に計算する／着地の外に出す（判定待ち）／まだ始まらない（捨てる）。選び方は、明細の検査（fx_check._contracts）と同じ。"""
    count, wait = [], []
    for c in rows:
        if c["start"][0] > y:
            continue
        if c["end"][0] >= y - 1 and not (c["no"] == fx_check.UNSEEN and c["end"][0] < y):
            count.append(c)
        else:
            wait.append(c)
    return count, wait


def _read(model):
    if model not in _READ:
        _READ[model] = _sold(model.d, model.det, model.y, model.n)
    return _READ[model]


def history(model, contract, mv=0.0):
    """契約1本の、charge に渡す (past, booked, rate)。model は fx.Model。値上げ交渉の計算（talks）も、これを使う。"""
    return _history(contract, _read(model), model.det, model.y, model.n, lambda e, c, p: model.F(e, c, True, mv, p))


def _from_model(model, sales, mv):
    own = defaultdict(float)
    for (key, p), v in sales.items():                    # 取引の通貨の実額。契約の通貨と同じことを、下で確かめる
        own[key[0], key[1], p] += v
    F = lambda e, c, p: model.F(e, c, True, mv, p)
    return _read(model), lambda c, p: own.get((c["entity"], c["customer"], p), 0.0), F


def inputs(model, sales, mv):
    """今年度に計算する契約ごとの、charge の引数の一覧（charge(**x) で使える）。売上は契約の通貨の実額。"""
    y, n = model.y, model.n
    sold, future, F = _from_model(model, sales, mv)
    mine = _sort(contracts(model.det), y)[0]
    for c in mine:
        if c["end"][0] >= y and (model.det.get("tx") or {}).get(f"{c['entity']}|{c['customer']}") != c["ccy"]:
            _hold(c, "契約の通貨が、取引の通貨と違う")
    for c in contracts(model.det):                       # 契約に1度でも出る取引先は、今年度の12か月に、契約がちょうど1本ずつ
        same = [x for x in mine if (x["entity"], x["customer"]) == (c["entity"], c["customer"])]
        bad = [p for p in range(1, 13) if sum(tuple(x["start"]) <= (y, p) <= tuple(x["end"]) for x in same) != 1]
        if bad:
            _hold(c, "今年度に、この取引先の契約がない月か、重なる月がある（" + "、".join(f"第{p}期" for p in bad) + "）", bad)
    return [_entry(c, sold, model.det, y, n, future, F) for c in mine]


def _waiting(rows, sold, wrong, detail, y, n, ahead):
    """着地の外に出す契約の一覧。計算できない契約と、使う年度（判定期間と、計上のある年度）の計上が損益と合わない契約があっても、着地は止めず、その契約だけ額を None にして理由を書く。
    wrong は fx_check.waiting_lost の答え（{契約の番号: [理由]}）。"""
    out = []
    for c in rows:
        value, lost = None, None
        try:
            value = charge(**_entry(c, sold, detail, y, n, lambda *_: 0.0, ahead))["lines"]["past"]["yen"]
        except fx_check.Hold as error:
            lost = "／".join(r["why"] for r in error.reasons)
        except (TypeError, LookupError, ArithmeticError):
            lost = "明細の形がおかしい"
        if wrong.get(c["no"]):
            lost = "／".join(dict.fromkeys([*wrong[c["no"]], *([lost] if lost else [])]))
        if not lost and abs(value) < EPS:
            continue
        why = ["前々年度までに終わった契約に差額が残っている。見積りの直しではなく、計上漏れの疑い"] if c["end"][0] < y - 1 else []
        if c["start"][0] < FIRST:
            why.append(f"{c['start'][0]}年度の売上明細がなく、{FIRST}年度の予算で推計した差")
        if not why:
            why = ["前の年度に終わった契約で、精算がまだ計上されていない"]
        if lost:
            why = [*(why if c["start"][0] < FIRST or c["end"][0] < y - 1 else []), f"額は計算できない（{lost}）"]
        out.append({"no": c["no"], "why": "。".join(why), "value": None if lost else value / M})
    return out


def landing(model, sales, mv):
    """着地に入れる契約リベート。引数は、今までの contract_rebates と同じ。
    model  fx.Model ／ sales  {(製品の鍵, 期): 取引の通貨の実額}（残りの月の見込み。鍵の先頭2つは会社と取引先）／ mv  為替のケースの動き
    返す値：(posts, info)。posts ＝ {期: 百万円。プラスは費用なので、着地からは引く}。
    info は受け渡しの表の rules.deal の元。金額は百万円で、プラスが費用（リベートの額）。gap_past・gap_this だけは、プラスなら直した月のレートの方が営業利益が大きい。
      year_total ＝ booked ＋ ahead、ahead ＝ past ＋ closed ＋ unbooked ＋ future。held（まだ戻していない額）と waiting（判定待ち）は、着地にも year_total にも入れない。
      waiting の value は、明細が欠けて計算できない契約では None（why に理由）。
      diff（橋の行）・up・down・next_year は入っていない。あとの3つは steps(info)・next_year(info) で出す。
      inputs は、そのための charge の引数（関数を含むので、JSON には書けない。画面のデータには渡さない）。"""
    y, n, items = model.y, model.n, inputs(model, sales, mv)
    posts, sums, rows = defaultdict(list), defaultdict(list), []
    for x in items:
        c, got = x["contract"], charge(**x)
        record = judged(c, y, n) or {}
        for p, v in got["posts"].items():
            posts[p].append(v / M)
        yen = {k: got["lines"][k]["yen"] / M for k in LINES}
        for k, v in yen.items():
            sums[k].append(v)
        sums["held"].append(got["held_yen"] / M)
        if c["ccy"] != OWN[c["entity"]]:
            for k in ("past", "closed"):
                sums["gap", k].append(_gap(got["lines"][k], x["rate"](y, n + 1, c["ccy"])) / M)
        rows.append({"no": c["no"], "entity": c["entity"], "customer": c["customer"], "currency": c["ccy"], "start": c["start"], "end": c["end"], "method": c["method"],
                     "rate": got["rate"], "used_rate": got["used_rate"], "status": got["status"], "by": record.get("by"), "why": record.get("why"),
                     "past": yen["past"], "closed": yen["closed"], "unbooked": yen["unbooked"], "future": yen["ahead"], "near": got["near"], "to_next": got["to_next"]})
    add = lambda k: math.fsum(sums[k])
    booked = math.fsum(b[5] for b in fx_check.until(model.det.get("booked") or [], y, n) if b[0] == y) / M
    ahead = math.fsum(add(k) for k in LINES)
    sold, _, F = _from_model(model, {}, mv)
    if model not in _OFF:
        _OFF[model] = fx_check.waiting_lost(model.d, model.det, y, n)
    info = {"year_total": booked + ahead, "booked": booked, "ahead": ahead, "past": add("past"), "closed": add("closed"), "unbooked": add("unbooked"), "future": add("ahead"),
            "held": add("held"), "gap_past": add(("gap", "past")), "gap_this": add(("gap", "closed")),
            "waiting": _waiting(_sort(contracts(model.det), y)[1], sold, _OFF[model], model.det, y, n, F),
            "rows": rows, "unjudged": sum(r["by"] is None for r in rows), "inputs": items}
    return {p: math.fsum(v) for p, v in sorted(posts.items())}, info


# --- 呼ぶ側が使う、替えて計算し直したときの差 ----------------------------------
def _total(x, **change):
    got = _charge(**x, **change)
    return None if got is None else math.fsum(v["yen"] for v in got["lines"].values()) / M


def steps(info):
    """{契約の番号: {"up", "down"}}。いま当てはまる段の、1段上と1段下の率に替えて計算し直した、着地の差（百万円。プラスは営業利益を増やす）。
    その段がなければ None（次の段階なし）。excess は、率を1つに決めないので、どちらも None。判定の記録がなくて戻さない扱いも含む。"""
    out = {}
    for x in info["inputs"]:
        now, got = _total(x), {"up": None, "down": None}
        if x["contract"]["method"] == "all":
            for name, step in (("up", 1), ("down", -1)):
                new = _total(x, step=step)
                got[name] = None if new is None else now - new
        out[x["contract"]["no"]] = got
    return out


def next_year(info):
    """{"low", "high"}。翌年度の見込み（S後）を0.9倍・1.1倍にしたときの、着地の差（百万円。プラスは営業利益を増やす）。"""
    now = math.fsum(_total(x) for x in info["inputs"])
    return {k: now - math.fsum(_total(x, later=v) for x in info["inputs"]) for k, v in (("low", 0.9), ("high", 1.1))}


# --- 全部の月が締まった年度（n＝12） -------------------------------------------
def _closed_rate(detail, y):
    """締めた後に円へ直すレート（会社の、第12期の実績）。"""
    return lambda e, c, p: detail["rates"][str(y)][e][c]["A"][11]


def after_close(data, detail, y):
    """締めた後に分かった差額（未計上）。今年度の月がある契約と、前の年度に終わった契約（まだ計上していない分）ごとの (番号, 百万円)。選び方は、ふだんの締めと同じ（_sort）。プラスは費用がまだ足りない額。円は第12期の実績のレートで直した参考の額。
    翌年度まで続く契約は、今年度までに引き渡した分だけを出す。その率は翌年度の見込みで決まるので、まだ変わりうる：番号は estimated で分かる。
    着地（実績）には入れず、並べて出す。翌年度の締めでは、landing が①として第n+1期に計算し直す。"""
    sold = _sold(data, detail, y, 12)
    return [(c["no"], math.fsum(v["yen"] for v in charge(**_entry(c, sold, detail, y, 12, lambda *_: 0.0, _closed_rate(detail, y)))["lines"].values()) / M)
            for c in _sort(contracts(detail), y)[0]]


def estimated(detail, y):
    """after_close の行のうち、「翌年度の見込みを含む」と印を付ける契約の番号。判定期間が翌年度まで続き、率を期間全体の見込みで決める（all）もの。"""
    return {c["no"] for c in contracts(detail) if c["start"][0] <= y < c["end"][0] and c["method"] == "all"}


def waiting(data, detail, y):
    """全部の月が締まった年度の「判定待ち」（着地の外）。前々年度までに終わって差額が残っている契約と、明細より前に始まる1本。選び方・形・符号は landing の info["waiting"] と同じ。"""
    return _waiting(_sort(contracts(detail), y)[1], _sold(data, detail, y, 12), fx_check.waiting_lost(data, detail, y, 12), detail, y, 12, _closed_rate(detail, y))
