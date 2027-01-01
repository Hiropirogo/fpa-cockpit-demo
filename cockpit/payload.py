"""計算の部品をつなぎ、画面と事実カードに渡すデータを1つ作る。金額は百万円で、丸めない。"""
from __future__ import annotations

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
import math
import re

import calc
import metrics
import rebates
import shortfall
import status
import talks

LABELS = (("price", "売価・値引"), ("volume", "数量・ミックス"), ("fx", "為替"), ("material", "材料の購入価格"),
          ("plant", "工場の費用"), ("sga", "販管費・物流費"), ("other", "連結調整ほか"))
PL_NAMES, FORMULA = metrics.PL_NAMES, metrics.FORMULA
YEARS, CLOSES = (2023, 2024, 2025), range(3, 12)
percent = calc.percent
# 着地に足す2つの差（付録FのF1）：欄の名前、画面の言葉、calc.SETTINGS の切り替え
DEAL, STOCK = "リベートを契約どおりに計算し直した差", "グループ内の売買を在庫の表で計算し直した差"
ADDED = (("deal", DEAL, "rebate"), ("stock", STOCK, "cons"))
MISS_NOTE = "為替を入れる前と後の外れは、為替だけの効きめを見るため、リベートと在庫を計算し直す前の着地で比べている。今の着地の外れとは別のもの。"
INSIDE = "グループ内の調整"               # レートを動かしたときの、会社の分でない額（在庫に残る内部の利益の消去）
TWO_KINDS = "着地に入れた為替の額は、リベートと在庫を計算し直す前の計算で出す。レートを動かしたときの着地の変化は、両方を入れた着地どうしの差。2つは別のもの。"


def _op(data: dict, year: int, version: str, periods) -> float:
    return math.fsum(r[5] for r in data["pl"] if r[0] == "CONS" and r[1] == year and r[2] in periods and r[3] == version and r[4] in calc.OP)


def _complete(data: dict, submissions: dict, year: int) -> bool:
    """終わった年度の12か月の記録がそろっていて、元の仕訳と一致するか。そろわなければ False、金額が違えば止める。"""
    if year not in submissions:
        return False
    state = status.check(submissions[year], year, 11)
    if state["missing"] or state["mismatch"]:
        return False
    last = {r["entity"]: r["accounts"] for r in submissions[year]["records"] if r["version"] == "ACT" and r["period"] == 12}
    if any(k not in last.get(e, {}) for e in (*calc.ENTITIES, "CONS") for k in calc.OP):
        return False
    _match(data, submissions[year], year, 12, ("ACT", "PLN"))
    return True


def backtest(data: dict, years) -> dict:
    """years（終わった年度）の、締め月ごとの着地と実績の外れの平均（億円）。後日の実績は、この答え合わせだけに使う。"""
    return _averages(_misses(data, years))


def _averages(misses: dict) -> dict:
    return {"unit": "億円", **{y: {k: math.fsum(v) / len(v) / 100 for k, v in miss.items()} for y, miss in misses.items()}}


def _misses(data: dict, years, trials: dict | None = None, firms: dict | None = None, plain: dict | None = None) -> dict:
    """{年度: {式: 締め月ごとの外れの大きさ（百万円）}}。trials を渡すと、続く割合ごとの外れ {割合: {年度: [外れ]}} も入れる。
    firms を渡すと、為替を入れる前（before）と後（after）の、会社ごとの外れ {年度: {before・after: [{会社か group: 外れ（符号つき）}]}} も入れる。為替だけの前後なので、リベートと在庫はどちらも入れない（付録FのF1）。今の着地（リベートも在庫も入れたもの）の外れは、landing に入れる。
    plain を渡すと、リベートと在庫の2つの切り替えを切った着地の外れ {年度: [外れ]} も入れる。両方を入れた着地の外れは、trials の基本の割合。"""
    out, module = {}, calc._current()
    for year in years:
        actual, miss = _op(data, year, "ACT", range(1, 13)), defaultdict(list)
        for n in CLOSES:
            calc._check(data, year, n)
            ready, ground = calc._prep(calc._inspect(data, year, n)), module.basis(data, year, n)
            now, common = module.landing(ground, module.assumptions("基本", ground["gap"]))["total"], calc._landing(ready, calc.K_BASE)[0]
            if plain is not None:
                plain.setdefault(str(year), []).append(abs(common - math.fsum(v[0] for v in calc._added(ready, calc.K_BASE)[2:]) - actual))
            for rate in calc.KEEP_TRIALS if trials is not None else ():
                trials.setdefault(rate, {}).setdefault(str(year), []).append(abs(calc._landing(ready, rate)[0] - actual))
            if firms is not None and ready["settings"]["fx"]:
                real = {e: math.fsum(r[5] for r in data["pl"] if r[0] == e and r[1] == year and n < r[2] and r[3] == "ACT" and r[4] in calc.OP) for e in calc.ENTITIES}
                o = ready["settings"]
                for side, on, deal, stock in (("before", False, False, False), ("after", True, False, False), *([("landing", True, o["rebate"], o["cons"])] if o["rebate"] or o["cons"] else [])):
                    total, more = ready["fx"].landing(calc.K_BASE, fx=on, rebate=deal, cons=stock, detail=True)
                    off = {e: more["by"][e] - real[e] for e in calc.ENTITIES}
                    firms.setdefault(str(year), {}).setdefault(side, []).append({**off, "group": total - actual - math.fsum(off.values())})      # group＝連結だけの分
            as_budget = _op(data, year, "ACT", range(1, n + 1)) + _op(data, year, "PLN", range(n + 1, 13))
            for key, value in (("budget", as_budget), ("now", now), ("common", common)):
                miss[key].append(abs(value - actual))
        out[str(year)] = dict(miss)
    return out


def _offset(rows: list) -> dict:
    """会社ごとの外れから、全体の外れ、会社ごとの大きさの合計（億円）、打ち消し合って消えた割合（%）。"""
    whole, each = (math.fsum(f(r) for r in rows) / len(rows) / 100 for f in (lambda r: abs(math.fsum(r.values())), lambda r: math.fsum(map(abs, r.values()))))
    return {"whole": whole, "each": each, "offset": (each - whole) / each * 100 if each else 0.0}


def lost_rates(data: dict, year: int, n: int) -> list:
    """着地の計算に要る為替レートの、足りない所と合わない所（fx.missing_rates）。1つでもあれば、着地を出さずに保留にする。為替を入れない設定なら空。"""
    import fx
    find, o = getattr(fx, "missing_rates", None), calc.SETTINGS
    return find(data, year, n, table=o["table"], outlook=o["outlook"]) if find and o["fx"] else []


def fx_block(b: dict, year: int, n: int, common: dict, firms: dict) -> dict | None:
    """着地に入れた為替。中身は fx.page（為替の計算の部品）のまま。ここでは、ケースの中身・合計・言葉・過去の外れを足すだけ。為替を入れない設定なら None。"""
    import fx
    out = fx.page(b)
    if not out:
        return None
    first, ym = next(iter(out["rates"].values()), None), lambda x: f"{x['month'][0]}年{x['month'][1]}月"  # noqa: E731
    late = [c for c, x in out["rates"].items() if first and x["month"] != max(z["month"] for z in out["rates"].values())]      # 締めの月の市場のレートがまだない通貨
    newest = max(out["rates"].values(), key=lambda x: x["month"]) if first else None
    label = "各社の予算のレートのまま" if first is None else "CFOが決めた率" if first["source"] == "company" else f"{ym(newest)}の月平均（市場、架空。会社が決めた率ではない）" + ("" if not late else f"。{'・'.join(CURRENCY.get(c, c) for c in late)}は、{ym(out['rates'][late[0]])}の、ドルに対する率で推計（仮）")
    P = periods(n)["by"]
    return {**out, "after": {c: common[c]["landing"] for c in calc.CASES}, "shift": {c: common[c]["fx_shift"] for c in calc.CASES}, "mix": {c: common[c]["fx_mix"] for c in calc.CASES},
            "part_total": {k: math.fsum(v.values()) for k, v in out["parts"].items()}, "currency_total": {k: math.fsum(v.values()) for k, v in out["currency"].items()},
            "currency_names": {c: CURRENCY.get(c, c) for c in out["currency"]}, "label": label,
            "words": {e: {"past": P[e]["passed"] if out["periods"][e]["past"] else "なし", "ahead": P[e]["future"]} for e in calc.ENTITIES},
            "case_rates": {c: {"move": calc.SHIFT[c][2], "rates": {k: x["rate"] * (1 + calc.SHIFT[c][2]) for k, x in out["rates"].items()}} for c in calc.CASES},      # ケースを当てたあとの、見通しのレート
            "checked_text": _checked(out), "why": _peso(b, out), "two_kinds": TWO_KINDS if b["settings"]["rebate"] or b["settings"]["cons"] else None,
            "miss": {side: {**{y: _offset(v[side]) for y, v in firms.items()}, "all": _offset([r for v in firms.values() for r in v[side]])} for side in next(iter(firms.values()))} if firms else None,      # 外れは億円、打ち消しは%。before・after は為替だけの前後、landing は今の着地
            "miss_note": MISS_NOTE if firms and "landing" in next(iter(firms.values())) else None}


def _checked(F: dict) -> str:
    """過ぎた月のレートを、元データと照合できた通貨と、照合する元データがない通貨の文。"""
    def span(months):
        t = [(int(m[:4]), int(m[5:])) for m in sorted(months)]
        run = all(b[0] * 12 + b[1] - a[0] * 12 - a[1] == 1 for a, b in zip(t, t[1:]))
        if len(t) == 1 or not run:
            return "・".join(f"{y}年{m}月" for y, m in t)
        return f"{t[0][0]}年{t[0][1]}〜{t[-1][1]}月" if t[0][0] == t[-1][0] else f"{t[0][0]}年{t[0][1]}月〜{t[-1][0]}年{t[-1][1]}月"

    def group(rows):
        out = {}
        for x in sorted(rows, key=lambda x: [*CURRENCY].index(x["currency"]) if x["currency"] in CURRENCY else 9):
            if x["months"]:
                out.setdefault(tuple(sorted(x["months"])), []).append(CURRENCY.get(x["currency"], x["currency"]))
        return out
    yes, no = (group(F.get("checked", {}).get(k, [])) for k in ("confirmed", "unconfirmed"))
    done = "元データとの照合は、" + "、".join(f"{span(m)}の{'・'.join(c)}" for m, c in yes.items()) + "が完了。" if yes else ""
    lack = "".join(f"{'・'.join(c)}は、{'同じ期間' if list(yes) == [m] else span(m)}の照合元がない。" for m, c in no.items())
    return done + lack


def _peso(b: dict, F: dict) -> dict | None:
    """会社の通貨がドルより上がって、着地への影響がマイナスになる会社の理由。ドル建ての売上が、会社の通貨に直すと減るとき。額は fx.page の部品から。"""
    m = b["fx"]
    for own, x in F.get("per_usd", {}).items():
        e, cut = x["entity"], F["tx_split"][x["entity"]]
        if not (x["stronger"] > 0 and F["by"][e] < 0 and cut["sales"] < 0):
            continue
        sold = [(m.tx(e, z[4]), z[7]) for z in m.rows if z[0] == e and z[5] == "PLN" and z[2] > m.n]
        share = math.fsum(v for c, v in sold if c == "USD") / math.fsum(v for _, v in sold)
        if share:
            tr = F["parts"]["tr"][e]
            return {"entity": e, "currency": own, "usd_share": share, "stronger": x["stronger"], "per_usd": [x["budget"], x["rate"]], "usd_budget": F["rates"]["USD"]["budget"][e], "sales": cut["sales"], "purchases": cut["purchases"], "tr": tr, "rest": F["by"][e] - cut["sales"] - cut["purchases"] - tr}
    return None


CURRENCY = {"USD": "ドル", "CNY": "元", "MXN": "ペソ"}
FX_OPEN = "市場の為替レート（架空のデータ。会社が決めた率ではない）"      # meta.unchecked の項目
RULES_OPEN = "契約・計上・在庫の明細（架空のデータ。会計の決まりは、公認会計士が未確認）"


def _match(data: dict, record: dict, year: int, n: int, versions=("ACT", "PLN", "FCQ")) -> None:
    """計算に使うデータが、元の仕訳から作った記録と同じ金額かを確かめる。違えば止める。

    見るもの：損益の全勘定、売上明細の数量と円（取引先・製品ごと）、明細の合計と外部売上、連結の売掛金、標準原価の改定。
    見ていないもの：予算レートに直した売上、標準原価の明細、材料の使用額、ケースの為替の前提の表。"""
    have = defaultdict(float)
    for e, y, p, version, account, value in data["pl"]:
        if y == year:
            have[e, p, version, account] += value
    used = {"ACT": n, "PLN": 12, **({f"FCQ{n // 3}": 12} if n % 3 == 0 else {})}
    used = {k: v for k, v in used.items() if k[:3] in versions}
    if not {"items", "loose", "revision", "ar"} <= set(record) or str(n) not in record["ar"]:
        raise ValueError(f"{year}年度の記録に、売上明細・標準原価の改定か、第{n}期の売掛金の照合用の値がありません")
    lines, total = defaultdict(lambda: [0.0, 0.0]), defaultdict(float)
    for e, y, p, item, customer, version, quantity, yen, *_ in data["pvm"]:
        if y == year and not customer.startswith("9000"):
            lines[e, p, version, customer, item][0] += quantity
            lines[e, p, version, customer, item][1] += yen
            total[e, p, version] += yen
    proof = {tuple(row[:5]): row[5:] for row in record["items"]}
    for key in sorted(set(lines) | set(proof)):
        if key[1] <= used.get(key[2], 0):
            for name, have_it, want, limit in zip(("数量", "売上（円）"), lines[key], proof.get(key, (0.0, 0.0)), (0.11, 0.001)):
                if not abs(have_it - want) <= limit:
                    raise ValueError(f"元の仕訳と売上明細が違います：{key[0]} 第{key[1]}期 {key[2]} 取引先{key[3]} 製品{key[4]} {name}（差 {have_it - want:.4f}）")
    for e, p, version, amount in record["loose"]:       # 製品の付かない売上
        total[e, p, version] += amount
    for version, last in used.items():
        for e in calc.ENTITIES if version[:3] != "FCQ" else ():
            for p in range(1, last + 1):
                if not abs(total[e, p, version] - have[e, p, version, "REV_EXT"]) <= 0.05:
                    raise ValueError(f"売上明細の合計と外部売上が違います：{e} 第{p}期 {version}（差 {total[e, p, version] - have[e, p, version, 'REV_EXT']:.3f} 百万円）")
    if "ACT" in used:                                   # 標準原価の改定だけを、専用の勘定と比べる
        known = defaultdict(float)
        for e, p, amount in record["revision"]:
            known[e, p] += amount
        for e in calc.ENTITIES:
            for p in range(1, n + 1):
                cost = math.fsum(r[4] for r in data["costvar"] if r[:3] == [e, year, p] and r[3] == "標準原価改定")
                if not abs(cost - known[e, p]) <= 0.01:
                    raise ValueError(f"標準原価の改定が、元の仕訳と違います：{e} 第{p}期（差 {cost - known[e, p]:.3f} 百万円）")
    due = math.fsum(r[4] for r in data["bs"] if r[0] == "CONS" and r[1] == year and r[2] == n and r[3] == "A121")
    if not abs(due - record["ar"][str(n)]) <= 0.01:
        raise ValueError(f"元の連結の貸借対照表と売掛金が違います：{year}年度 第{n}期")
    for r in record["records"]:
        if r["period"] <= used.get(r["version"], 0):
            for account, a in r["accounts"].items():
                gap = have.get((r["entity"], r["period"], r["version"], account), 0.0) - a["value"]
                if not abs(gap) <= 0.01:
                    raise ValueError(f"元の仕訳と金額が違います：{r['entity']} 第{r['period']}期 {r['version']} {account}（差 {gap:.3f} 百万円）")


def build(data: dict, submissions: dict, year: int = 2025, n: int = 6) -> dict:
    """submissions は {年度: 提出の記録}。今年度の実績・予算が1つでも未提出なら、金額を作らない。"""
    state = status.check(submissions[year], year, n)
    lost = lost_rates(data, year, n)
    if lost:
        state = status.hold_rates(state, lost)
    month = (n + 2) % 12 + 1
    out = {"meta": {"year": year, "closed_months": n, "close_label": f"{year}年度 {month}月締め", "unit": "百万円",
                    "group": "サンプル自動車部品製造グループ（架空）", "entities": dict(data["meta"]["entities"])}, "status": state}
    trial = calc.trial() if hasattr(calc, "trial") else None      # 為替を入れていない試験用の版なら、その知らせ。画面と会議資料のいちばん上に出す
    if trial:
        out["meta"]["trial"] = trial
    if state["state"] == "hold":
        return {**out, "kpi": {}, "factors": [], "drill": {"customer": [], "product": []}, "landing": {}, "bridge": {}, "previous": {}, "talks": {}, "backtest": {}, "ro": None, "rules": None}
    _match(data, submissions[year], year, n)
    kpi = metrics.kpi(data, year, n)
    # 前年は、前年の記録がそろっているときだけ比べる
    before = status.check(submissions[year - 1], year - 1, n) if year - 1 in submissions else None
    if before is None or any(r["version"] == "ACT" for r in before["missing"] + before["mismatch"]):
        kpi = {k: {**v, "prior": None} for k, v in kpi.items()}
        out["meta"]["prior_note"] = "前年の記録がそろっていないため、前年とは比べていません"
    else:
        _match(data, submissions[year - 1], year - 1, n, ("ACT",))
    factors, drill = metrics.factors(data, year, n)
    whole_factors = {k: dict(v) for k, v in factors.items()}
    customers = defaultdict(list)
    for e, customer, _item, value in drill:
        customers[e, customer].append(value)
    common, now = calc.cases(data, year, n)
    bridge = calc.bridges(data, year, n)
    base = common["基本"]["landing"]
    gap = _op(data, year, "ACT", range(1, n + 1)) - _op(data, year, "PLN", range(1, n + 1))
    if not abs(math.fsum(f["total"] for f in factors.values()) - gap) <= 0.01:
        raise ValueError("7要因の合計が、営業利益の予算差と一致しません")
    for (e, by) in factors["price"]["by"].items():      # 会社と取引先の合計の差は、値引・リベートだけ
        cut = math.fsum(r[5] * (1 if r[3] == "ACT" else -1) for r in data["pl"] if r[0] == e and r[1] == year and r[2] <= n and r[3] in ("ACT", "PLN") and r[4] == "REV_DED")
        if e != "ADJ" and abs(by - math.fsum(row[3] for row in drill if row[0] == e) - cut) > 0.01:
            raise ValueError(f"売価の差の取引先の合計と会社の値が合いません：{e}")
    # 内訳が未提出の要因は金額を渡さず、残りの要因（内訳未確認の差）に入れる
    labels, unsent = dict(LABELS), {"material" if m["account"] == "D_PPV" else "plant" for m in state["detail_missing"]}
    if unsent:
        labels["other"] = "内訳未確認の差"
        for k in sorted(unsent):
            rest = factors["other"]["by"]
            factors["other"] = {"total": factors["other"]["total"] + factors[k]["total"], "by": {e: rest[e] + factors[k]["by"][e] for e in rest}}
            factors[k] = {"total": None, "by": None}
    detail = metrics.breakdown(data, year, n, {k: {**whole_factors[k], "total": factors[k]["total"]} for k in factors}, labels)
    # 公式フォーキャストに欠けがあれば、0で補わず、公式フォーキャストとの橋を作らない
    if any(m["version"].startswith("FCQ") for m in state["missing"]):
        bridge = {**bridge, "official": None, "to_common": None}
        out["meta"]["official_note"] = "公式フォーキャストが未提出のため、公式フォーキャストとは比べていません"
    # 一度だけの費用（標準原価の改定）。着地では続けない
    once = {e: -math.fsum(r[4] for r in data["costvar"] if r[0] == e and r[1] == year and r[2] <= n and r[3] == "標準原価改定") for e in calc.ENTITIES}
    budget = bridge["budget"]["基本"]["budget"]
    checked = calc._inspect(data, year, n)
    prepared, start = calc._prep(checked), (n + 3) % 12 + 1
    with_fx, on = prepared["settings"]["fx"], [k for k, _, s in ADDED if prepared["settings"][s]]
    deal = talks.effect(data, year, n, base, budget, model=prepared["fx"])
    deal["landing_outlook"] = None if deal.get("effect_outlook") is None else base + deal["effect_outlook"]      # 見通しのレートで見た、交渉後の着地（付録FのF7）
    late = talks.effect(data, year, n, base, budget, 3, prepared["fx"]) if n + 4 <= 12 else None
    deal.update(start_month=start, late_month=(start + 2) % 12 + 1, late=late and late["effect"], late_rows=late and late["by_customer"])
    if not with_fx:                                     # 見通しのレートがないので、参考の額も出さない
        for k in ("effect_outlook", "outlook_rows", "outlook_by_deal"):
            deal.pop(k, None)
    out["assumptions"] = {c: dict(zip(("carry", "volume", "material", "usd"), (calc._case_k(prepared, c), *calc.SHIFT[c]))) for c in calc.CASES}
    out["once"] = {"total": math.fsum(once.values()), "by": once}
    past = [y for y in YEARS if y < year]
    whole = [y for y in past if _complete(data, submissions, y) and not any(lost_rates(data, y, m) for m in (*CLOSES[1::2], CLOSES[-1]))]      # 1回の検査は、その締めと1つ前の締めを見るので、1つおきで第3〜11期の全部になる
    if whole != past:
        out["meta"]["backtest_note"] = "・".join(f"{y}年度" for y in past if y not in whole) + "は、記録か為替レートがそろっていないため、外れを出していません"
    out["meta"]["checked"] = ["損益", "売上明細の数量と円（取引先・製品ごと）", "売掛金", "標準原価の改定"]
    out["meta"]["unchecked"] = ["材料の使用額", "標準原価の明細", "予算レートへの換算", FX_OPEN if with_fx else "為替の前提", *([RULES_OPEN] if on else [])]
    out["meta"]["rebate_planned"] = any(r[1] == year and r[3] == "PLN" and r[4] == "REV_DED" and r[5] for r in data["pl"])      # 予算に値引・リベートが入っているか。入っていなければ、予算の漏れとして画面に出す
    if "deal" in on and out["meta"]["rebate_planned"]:      # 予算の側と二重に引かないように止める（付録FのF4・F8）
        raise ValueError("予算に値引・リベートが入っています。契約どおりに計算したリベートと二重に引くので、着地を計算できません")
    loose = [r for r in submissions[year]["loose"] if r[2] == "ACT" and r[1] <= n and abs(r[3]) > 0.05]
    out["meta"]["loose"] = [{"entity": e, "period": p, "value": x} for e, p, _, x in loose]
    trials: dict = {}
    firms: dict = {}
    plain: dict = {}
    misses = _misses(data, whole, trials, firms, plain)
    # 基本以外のケースの、残りの月の差を2つに分ける：続く割合で変わる分と、数量・材料・為替の前提を動かした分（設計書10.1）
    start_line = bridge["budget"]["基本"]
    halves = {c: {"continued": start_line["landing"] - start_line["budget"] - start_line["gap"] - math.fsum(start_line.get(k, 0.0) for k in ("fx", "deal", "stock", "more")) + common[c]["carry"],
                  "premise": math.fsum((common[c]["volume"], common[c]["material"], *(() if with_fx else (common[c]["fx"],)))), **({"fx": bridge["budget"][c]["fx"]} if with_fx else {}),
                  "deal": bridge["budget"][c]["deal"], "stock": bridge["budget"][c]["stock"]} for c in calc.CASES}      # 為替を入れるときは、為替を3つ目に分ける。リベートと在庫の差は、いつも別にする
    for c, half in halves.items():
        if not abs(half["continued"] + half["premise"] - bridge["budget"][c]["carry"]) <= 0.01:
            raise ValueError(f"残りの月の差の内訳が合いません：{c}")
    page = {**out, "kpi": kpi, "factors": [{"key": k, "label": labels[k], "unconfirmed": k == "other" and bool(unsent), **factors[k]} for k, _ in LABELS],
            "drill": {"customer": sorted(([e, c, math.fsum(v)] for (e, c), v in customers.items()), key=lambda r: (r[2], r[0], r[1])),
                      "product": sorted((list(r) for r in drill), key=lambda r: (r[3], r[0], r[1], r[2]))},
            "landing": {"common": common, "now": now}, "bridge": bridge, "previous": {**calc.previous(data, year, n), "n": n - 1} if n > 3 else {},      # n＝前回締めた月の期。登録画面が、前回の締め月に使う
            "talks": deal, "backtest": _averages(misses), "breakdown": detail, "case_bridge": halves, "periods": {**periods(n), "fx": fx_period(year, n)}, "fx_in": fx_block(prepared, year, n, common, firms), "special": special(prepared), "keep": keep(prepared, trials, budget), "unchecked_by": UNCHECKED if on else {k: [x for x in v if x != RULES_OPEN] for k, v in UNCHECKED.items()}}
    module = calc._current()                            # 参考の「今の式」が、ケースごとに実際に使った前提
    gap_now = module.basis(data, year, n)["gap"]
    page["now_assumptions"] = {c: {k: module.assumptions(c, gap_now)[k] for k in ("carry", "volume", "material", "usd")} for c in calc.CASES}
    # 製品の付かない売上：取引先・製品の計算に入らないので「そのほかの差」に入り、続く割合を掛けた分が、残りの月の着地も動かす
    earlier = [r for r in submissions[year - 1].get("loose", []) if r[2] == "ACT" and r[1] == 12] if year - 1 in submissions else []
    amount = math.fsum(r[3] for r in loose)
    page["loose"] = {"items": [{"entity": e, "period": p, "value": x, "reversal": p == 1 and any(r[0] == e and abs(r[3] + x) <= 0.05 for r in earlier)} for e, p, _, x in loose],      # reversal＝前年度の期末に、同じ会社の、符号が反対で同じ額の記録がある
                     "total": amount, "carried": {c: amount * page["assumptions"][c]["carry"] * (12 - n) / n for c in calc.CASES}} if loose else None
    check_sums(page)
    page["rules"], source = rules(data, checked, prepared, page, trials, plain)
    page["ro"], proofs = risks_and_chances(data, prepared, page, trials)
    page = tidy(page)
    page["derived"] = tidy(derived(page))
    page["breakdown"]["formulas"] = {"price": FORMULA["customer_price"], "volume": FORMULA["volume"], "fx": FORMULA["fx"]}
    for e, value in page["derived"]["rebate"].items():
        if not abs(value - next(r[3] for r in detail["price"]["rows"] if r[:2] == [e, "REV_DED"])) <= 0.01:
            raise ValueError(f"値引・リベートの差が、内訳と合いません：{e}")
    page["basis"] = basis(data, page, year, n, misses, trials, firms, proofs, plain, source)
    return page


def check_sums(page: dict) -> None:
    """着地の足し算の検査。1つでも0.01百万円を超えて合わなければ、画面を作らずに止まる。リベートと在庫の差（deal・stock）も、足す側に入れる。"""
    common, bridge, extra = page["landing"]["common"], page["bridge"], ("deal", "stock", "more")
    base, pairs = common["基本"]["landing"], []
    for c, r in common.items():
        line, half = bridge["budget"][c], page["case_bridge"][c]
        pairs += [(f"基本と{c}の差", [base, *(r.get(k, 0.0) for k in ("carry", "volume", "material", "fx", *extra))], r["landing"]),
                  (f"予算からの橋（{c}）", [line["budget"], line["gap"], line["carry"], *(line.get(k, 0.0) for k in ("fx", *extra))], line["landing"]),
                  (f"橋と着地（{c}）", [line["landing"]], r["landing"]),
                  (f"残りの月の差（{c}）", [line["budget"], line["gap"], *half.values(), line.get("more", 0.0)], r["landing"])]
        pairs += [(f"リベートと在庫の差（{c}・{k}）", [common["基本"][f"{k}_in"], r[k]], line[k]) for k in ("deal", "stock")]
        if page["fx_in"]:
            pairs.append((f"為替を入れる前から着地まで（{c}）", [page["fx_in"]["before"][c], page["fx_in"]["total"][c], *(line.get(k, 0.0) for k in extra)], r["landing"]))
    if bridge.get("to_common"):
        pairs.append(("公式フォーキャストからの橋", [v for k, v in bridge["to_common"].items() if k != "landing"], base))
    before = page["previous"].get("common") if page["previous"] else None
    if before:
        pairs += [("前回からの差", [before["before"], before["closed"]["total"], before["rest"]["total"]], before["after"]), ("前回からの差の終わり", [before["after"]], base)]
        pairs += [(f"前回からの差の内訳（{side}）", [v for k, v in before[side].items() if k != "total"], before[side]["total"]) for side in ("closed", "rest")]
    for name, parts, want in pairs:
        if not abs(math.fsum(parts) - want) <= 0.01:
            raise ValueError(f"足し算が合いません：{name}（足した額 {math.fsum(parts):.4f}、出ている額 {want:.4f}）")


# ---------------------------------------------------------------- リスクと機会
RO_MOVE = {"volume": abs(calc.SHIFT["下振れ"][0]), "material": abs(calc.SHIFT["下振れ"][1]), "yen": abs(calc.SHIFT["下振れ"][2]), "peso": 1.0}      # 1つずつ動かす幅。どれも仮
NOT_COUNTED = "当てにせず、利益の計画には使わない"


def _track(k: float, trials: dict, n: int) -> tuple:
    """続く割合 k と基本の割合を、終わった年度の締めごとの外れで比べる。(起こりやすさの言葉, 理由の文, 半分以上当たったか)。外れが同じ回は、どちらにも数えない。"""
    K, years = calc.K_BASE, sorted(next(iter(trials.values()), {}))
    if not years or k not in trials or K not in trials:
        return "未確認", "起こりやすさを示すデータはない。終わった年度の記録がないので、外れを比べられない", False
    side = lambda y, i: 0 if abs(trials[k][y][i] - trials[K][y][i]) <= 1e-6 else 1 if trials[k][y][i] < trials[K][y][i] else -1  # noqa: E731
    everything = [side(y, i) for y in years for i in range(len(CLOSES))]
    a, z, tie = (everything.count(v) for v in (1, -1, 0))
    mean = lambda rate: math.fsum(x for y in years for x in trials[rate][y]) / len(everything) / 100  # noqa: E731
    same = [side(y, list(CLOSES).index(n)) for y in years]
    x, w = same.count(1), same.count(-1)
    near = lambda v: f"{percent(k if v == 1 else K)}のほうが近い"  # noqa: E731
    if x and w:
        month = f"{percent(k)}が近いのは{x}回、{percent(K)}は{w}回"
    elif not x and not w:
        month = "外れは同じ"
    else:
        month = ("" if len(same) == 1 else f"{len(same)}回とも" if x + w == len(same) else f"{x + w}回は") + near(1 if x else -1)
    why = f"過去の締め{len(everything)}回で、{percent(k)}のほうが近かったのは{a}回、{percent(K)}{'も' if a == z else 'は'}{z}回{f'、同じが{tie}回' if tie else ''}。外れの平均は{mean(k):.1f}億円と{mean(K):.1f}億円。同じ{(n + 2) % 12 + 1}月締めでは、{month}"
    return "未確認", "起こりやすさを示すデータはない。" + why, a >= z      # 過去の比べは、どちらの割合が実績に近かったかで、起こりやすさではない


def risks_and_chances(data: dict, b: dict, page: dict, trials: dict) -> tuple:
    """リスクと機会（page["ro"]）と、その根拠の材料 {鍵: (名前, 額, 計算の言葉, 使った値, 期間, 出典, 注)}。着地がないとき、残りの月がないときは (None, {})。

    effect は、基本ケースからその1つだけを動かした着地 − 基本の着地（為替込み）。悪くなるものを risks、良くなるものを chances に入れる。
    符号が名前と逆になった行は、名前と id を変えずに、正しい側へ移す。行の id は ro の中で1つずつ違い、根拠の鍵は ro.<id>。
    included は、もう着地に入っている差（リベートと在庫）。行と二重に数えないための一覧で、増減の見込みではない。"""
    land = page["landing"].get("common")
    if not land or not b["rest"]:
        return None, {}
    K, n, left, P, names = calc.K_BASE, b["n"], len(b["rest"]), periods(b["n"]), {**page["meta"]["entities"], "ADJ": "連結調整"}
    base, rest, months = land["基本"]["landing"], P["group"]["rest"], f"残りの{len(b['rest'])}か月"
    rows, proofs = [], {}

    def by_firm(z, k=K, volume=0.0, material=0.0):
        """残りの月の、売上 − 値引・リベート（会社の平均の率）− 材料費 − 運賃・保証費。会社ごと。契約どおりに計算し直した分は、added に入る。"""
        out = defaultdict(list)
        for (key, _), (q, price, v, r, *_) in calc._lines(z, k, volume, material).items():
            out[key[0]].append(q * price * (1 - r) - q * v)
        return {e: math.fsum(out[e]) for e in calc.ENTITIES}

    shown = [(i, text) for i, text, on in ((0, "為替の額も変わる分", b["settings"]["fx"]), (1, "製品の付かない売上を続けない分", b["settings"]["loose_sale"] != "keep"), *((i, f"「{name}」が変わる分", b["settings"][s]) for i, (_, name, s) in enumerate(ADDED, 2))) if on]

    def added(z, *move):
        """着地に足したもの（為替・リベートの差・在庫の差）を、種類ごとに。"""
        got = calc._added(z, *move)
        return {text: got[i][0] for i, text in shown}
    lines0, added0 = by_firm(b), added(b, K)

    inside = lambda e: INSIDE if e == "ADJ" else names[e]  # noqa: E731

    # 根拠カードの期間。前提を実際に変えた月だけを書く。中国・メキシコの、もう過ぎた残りの月は、為替と再交渉では動かさない
    ours, theirs = P["by"]["1000"]["future"], P["by"]["3000"]
    gone = f"{theirs['passed']}は、もう過ぎたので変えない"
    ahead = f"日本・米国は{ours}、中国・メキシコは{theirs['future']}（中国・メキシコの{gone}）" if theirs["future"] != "なし" else f"日本・米国は{ours}（中国・メキシコの{gone}）"

    unclosed = f"{months}（まだ締めていない月。中国・メキシコは、過ぎた{theirs['passed']}を含む）"

    def add(key, name, when, effect, parts, how, source, own, odds, why, watch, todo, note=None, span=rest):
        if abs(effect) < 0.5:
            return
        rows.append({"id": key, "name": name, "when": when, "effect": effect, "landing": base + effect, "own": own, "odds": odds, "why": why, "watch": watch, "next": todo, "ref": f"ro.{key}"})
        proofs[f"ro.{key}"] = (f"{'リスク' if effect < 0 else '機会'}：{name}", effect, how, parts, span, source, note or "基本ケースから、これ1つだけを動かした差。ほかの行とは重なるので、足し算できない。")

    def moved(k=K, volume=0.0, material=0.0, usd=0.0):
        return calc._landing(b, k, volume, material, usd)[0] - base

    def parts_of(k=K, volume=0.0, material=0.0):
        """使った値：会社ごとの差と、為替・リベートの差・在庫の差が変わる分。"""
        after = by_firm(b, k, volume, material)
        return [(names[e], after[e] - lines0[e]) for e in calc.ENTITIES] + [(x, v - added0[x]) for x, v in added(b, k, volume, material).items()]

    # 続く割合。led は、過去の締めの半分以上で当たっているか（そのときだけ、リスクの先頭に置く）
    led = False
    over = b["gap"] - b["x"] > 0
    k = calc._case_k(b, "下振れ")
    if k != K:
        odds, why, led = _track(k, trials, n)
        steady = b["r0"] * left / n * (k - K)
        effect = moved(k)                               # 未達でも、数量・単価の続き方しだいで、全部続くほうが良くなる締めがある。そのときは「未達」と呼ばない
        add("keep", f"{'超過' if over else '今の差'}が、{percent(k)}しか続かない" if k < K else "未達が、このまま全部続く（一度だけの費用を除く）" if effect < 0 and not over else "今の差が、このまま全部続く（一度だけの費用を除く）", months, effect, parts_of(k) + [("そのほかの差が続く分の違い", steady)], f"続く割合を{percent(K)}から{percent(k)}に替えた着地 − 基本の着地", CALC_COMMON, False, odds, why,
            "毎月の締めの、予算との差", "来月の締めで、差が縮んだかを確かめる")

    # 材料・数量
    rate = percent(RO_MOVE["material"])
    for key, sign, word in (("material_up", 1, "値上がり"), ("material_down", -1, "値下がり")):
        x = sign * RO_MOVE["material"]
        add(key, f"材料が{rate}{word}する", unclosed, moved(material=x), parts_of(material=x), f"材料費を{rate}{'上げ' if sign > 0 else '下げ'}た着地 − 基本の着地。鋼材とアルミの分は、一部を売価に反映する", CALC_COMMON, False, "未確認",
            f"{rate}は仮の幅。鋼材・アルミは、{word}の{percent(calc.PASS_THROUGH)}を売価{'に反映できる' if sign > 0 else 'で返す'}と仮定（契約は未確認）", f"鋼材とアルミの相場、仕入れ先からの{'値上げ' if sign > 0 else '値下げ'}の連絡", "売価に反映できる契約かを確かめる" if sign > 0 else NOT_COUNTED)
    rate = percent(RO_MOVE["volume"])
    for key, sign, word in (("volume_down", -1, "減る"), ("volume_up", 1, "増える")):
        x = sign * RO_MOVE["volume"]
        add(key, f"売れる数量が{rate}{word}", unclosed, moved(volume=x), parts_of(volume=x), f"残りの月の数量を{rate}{'増やし' if sign > 0 else '減らし'}た着地 − 基本の着地。固定費は変えない", CALC_COMMON, False, "未確認",
            f"{rate}は仮の幅。受注残は、データにない", "取引先の生産計画と、内示の数量", "大口の取引先に、内示の数量を確かめる" if sign < 0 else NOT_COUNTED)

    # 為替
    rate = percent(RO_MOVE["yen"])
    for key, sign, word in (("yen_strong", -1, "円高"), ("yen_weak", 1, "円安")):
        x = sign * RO_MOVE["yen"]
        if b["fx"] and b["settings"]["fx"]:
            by = [b["fx"].landing(K, fx=True, rebate=b["settings"]["rebate"], cons=b["settings"]["cons"], usd=u, detail=True)[1]["by"] for u in (x, 0.0)]      # リベートも在庫も入れた着地どうしの差
            parts = [(inside(e), by[0][e] - by[1].get(e, 0.0)) for e in by[0]]
        else:
            parts = [("円／ドルの感応度", b["exposure"] * b["e"] * x * left)]
        add(key, f"{rate}の{word}になる（ドル・元・ペソ）", "これから来る月", moved(usd=x), parts, f"見通しのレートを、円に対して3通貨とも{rate}動かした着地 − 基本の着地。もう過ぎた月は動かさない。{TWO_KINDS}", SRC_FX, False, "未確認",
            f"{rate}は仮の幅。為替予約の有無は、データにない", "ドル・元・ペソの、円に対する相場", "為替予約があるかを確かめる" if sign < 0 else NOT_COUNTED, span=ahead)
    if b["fx"]:
        import fx
        peso = fx.peso_strong(b, K, RO_MOVE["peso"])
        if peso:
            a, z = peso["rates"]
            add("peso", f"1ドルが{RO_MOVE['peso']:g}ペソ下がるペソ高（{a:.1f}→{z:.1f}）", P["by"]["4000"]["future"], math.fsum(peso["by"].values()), [(inside(e), v) for e, v in peso["by"].items()], f"1ドルを{a:.1f}ペソから{z:.1f}ペソに替えた着地 − 基本の着地。円とドルは動かさない。{TWO_KINDS}", SRC_FX, False, "未確認",
                f"1ドルが1ペソ下がる（{a:.1f}→{z:.1f}ペソ）のは仮の幅", "ドルに対するペソの相場", "メキシコのドル建ての売上に、為替予約があるかを確かめる", span=f"メキシコの{theirs['future']}（{gone}）")

    # 価格の再交渉
    t = page["talks"]
    add("talks", "価格の再交渉で、売価の不足を取り戻す", f"現地{t['start_month']}月から", t["effect"], [("価格の再交渉の効果（未合意の試算）", t["effect"], 1, "talks.effect")], None, SRC_DEAL, True, "未合意",
        f"売価の不足の{percent(t['recover'])}を取り戻せた場合の試算。{percent(t['recover'])}は仮定。予算のレートの額", "取引先ごとの、交渉の進み具合", "交渉に入る取引先と、担当と期限を決める", "予算のレートで計算した試算。ほかの行とは重なるので、足し算できない。", span=ahead)

    # 会計の決まりで、着地の外にある額。リベートと在庫の差そのものは、もう着地に入っているので、行にしない（included に並べる）
    D = page["rules"]["deal"]
    if D:
        add("held", "判定の記録がなく、まだ戻していないリベートがある", "判定の記録ができたとき", D["held"], [("まだ戻していないリベート", D["held"], 1, "rules.deal.held")], None, SRC_RULE, False, "未確認",
            "あとで売上を大きく取り消すことにならない、と判定した記録がないので、着地に入れていない", "契約ごとの、判定の記録", "判定する人と期限を決める")
        add("rate_gap", "外貨のリベートの直しを、直した月のレートに替える", "締めていない最初の月", D["gap_past"] + D["gap_this"], [("前の年度の分", D["gap_past"], 1, "rules.deal.gap_past"), ("今年度の分", D["gap_this"], 1, "rules.deal.gap_this")], None, SRC_RULE, False, "未確認",
            "いまは、売ったときのレートで計算している。解釈で選んだ方法で、公認会計士は未確認", "公認会計士の判断", "使うレートを、公認会計士に確かめる", span=f"第{n + 1}期")

    risks = sorted((r for r in rows if r["effect"] < 0), key=lambda r: (not (led and r["id"] == "keep"), r["effect"], r["id"]))
    chances = sorted((r for r in rows if r["effect"] > 0), key=lambda r: (not r["own"], -r["effect"], r["id"]))

    # 大口の取引先。事実カードの1番目と同じく、売価の差がいちばん小さい（不足がいちばん大きい）取引先
    big, sellers = None, page["drill"]["customer"]
    if sellers:
        e, customer, _ = min(sellers, key=lambda r: r[2])
        coming = range(n + 1 if e in ("1000", "2000") else n + 4, 13)      # これから来る月。中国・メキシコの、もう過ぎた残りの月の注文は、なくなりようがない
        lost, sums = calc.without(b, e, customer, coming), defaultdict(list)
        for (key, p), (q, price, v, r, *_) in calc._lines(b, K).items():
            if key[:2] == (e, customer) and p in coming:
                stuff = b["items"][key]["c"][p]
                for word, x in (("売上", -q * price), ("値引・リベート", q * price * r), ("材料費", q * stuff), ("運賃・保証費", q * (v - stuff))):
                    sums[word].append(x)
        fixed = [f"「{name}」が変わる分" for _, name, _ in ADDED]      # リベートと在庫の動きは入れない
        moves = {x: v - added0[x] for x, v in added(lost, K).items()}
        effect = calc._landing(lost, K)[0] - base - math.fsum(moves.get(x, 0.0) for x in fixed)
        if coming and effect <= -0.5:
            sold = math.fsum(r[7] for r in data["pvm"] if r[0] == e and r[1] == page["meta"]["year"] and r[2] <= n and r[4] == customer and r[5] == "ACT")
            whole = b["total"]("CONS", "ACT", ("REV_EXT",), b["done"])
            big = {"entity": e, "customer": customer, "sales": sold, "share": sold / whole if whole else None, "months": len(coming), "when": P["by"][e]["future"], "effect": effect,
                   "name": f"{names[e]}の取引先{customer}の注文が、これから来る月（{P['by'][e]['future']}）に全部なくなる", "why": "失う兆しは、データにはない。固定費は減らないとした試算。予算にない製品の利益、グループ内の部品の売買が減る影響、リベートと在庫の計算し直しは入れていないので、上限ではない", "ref": "ro.big"}
            proofs["ro.big"] = (big["name"], effect, "これから来る月の、この取引先への（売上 − 値引・リベート − 材料費 − 運賃・保証費）がなくなる。固定費は残る", [({"売上": "なくなる売上", "値引・リベート": "かからなくなる値引・リベート（会社の平均の率）"}.get(w, f"かからなくなる{w}"), math.fsum(v)) for w, v in sums.items()] + [(x, v) for x, v in moves.items() if x not in fixed], f"{names[e]}の{P['by'][e]['future']}" + ("" if P["by"][e]["passed"] == "なし" else f"（{gone}）"), CALC_COMMON,
                                "失う兆しは、データにはない。予算にない製品の利益と、グループ内の部品の売買が減る影響は、含まない。" + ("リベートと在庫を計算し直した差の動きは、入れていない。" if page["rules"]["deal"] or page["rules"]["stock"] else ""))

    plant, baked = page["breakdown"]["plant"], None
    if plant:
        by = {r[0]: r[3] for r in plant["rows"] if r[1] == "D_MFLOW"}
        baked = {"total": math.fsum(by.values()), "by": by, "name": metrics.COST_NAMES["D_MFLOW"], "why": "すでに起きていて、基本の着地に入っているもの。" + metrics.RECOVERY_NOTE, "ref": "ro.baked"}
        proofs["ro.baked"] = (f"すでに着地に入っている、{baked['name']}", baked["total"], "会社ごとの額の合計", [(names[e], v, 1, None if e == "ADJ" else f"breakdown.plant.{e}.D_MFLOW") for e, v in by.items()], P["group"]["closed"], SRC_PL + "と、" + SRC_VAR, baked["why"])
    low = calc.KEEP["上振れ"]                             # 根拠が弱い割合。予算を超えている締めでは、下振れケースの側に入る
    weak = [c for c in calc.CASES if calc._case_k(b, c) == low != K]
    miss = {r["rate"]: r["miss"] for r in page["keep"]["rows"]}.get(low)
    notes = ["悪いほう・良いほうの着地は、複数の前提を同時に動かした額。リスクと機会の各行は、1つだけを動かした額。重なるので、足し算できない。", "起こる確率ではない。" + f"材料{percent(RO_MOVE['material'])}・数量{percent(RO_MOVE['volume'])}・為替{percent(RO_MOVE['yen'])}・1ペソは、仮の幅。", "担当と期限は未定。",
             *(f"{c}ケースの続く割合{percent(low)}は、根拠が弱い（" + ("過去の外れは未確認）。" if miss is None else f"過去の外れの平均{miss:.1f}億円）。") for c in weak), f"円安・材料の値下がりは、{NOT_COUNTED}。",
             *(["リベートと在庫を計算し直した差は、もう着地に入っているので、リスクと機会には数えない。"] if page["rules"]["deal"] or page["rules"]["stock"] else [])]
    line = page["bridge"]["budget"]["基本"]
    included = [{"id": k, "name": name, "value": line[k], "ref": f"bridge.budget.基本.{k}"} for k, name, s in ADDED if b["settings"][s]]
    return {"base": base, "budget": page["bridge"]["budget"]["基本"]["budget"], "down": land["下振れ"]["landing"], "up": land["上振れ"]["landing"], "risks": risks, "chances": chances, "big": big, "baked": baked, "included": included, "notes": notes}, proofs


# ---------------------------------------------------------------- 期間の言葉（設計書4.4）
def _month(entity: str, p: int) -> int:
    """グループの第p期にあたる、その会社の現地の月。"""
    return (p + 2) % 12 + 1 if entity in ("1000", "2000") else p


def _span(entity: str, a: int, b: int) -> str:
    """第a〜b期を、その会社の現地の月で書く。年をまたいだ月には「翌」を付ける。"""
    if a > b:
        return "なし"
    first, last = _month(entity, a), _month(entity, b)
    if a == b:
        return f"現地{first}月"
    return f"現地{first}〜{last}月" if first < last else f"現地{first}月〜翌{last}月"


def periods(n: int) -> dict:
    """画面に出す期間の言葉。会社ごとに、締めた月・過ぎたがまだ締めていない月・これからの月を分ける。"""
    def group(a, b):
        head = f"第{a}期" if a == b else f"第{a}〜{b}期"
        return f"{head}（日本・米国は{_span('1000', a, b)}、中国・メキシコは{_span('3000', a, b)}）"
    by = {}
    for e in calc.ENTITIES:
        ahead = n if e in ("1000", "2000") else min(n + 3, 12)      # 中国・メキシコは決算が3か月早いので、3か月分はもう過ぎている
        by[e] = {"closed": _span(e, 1, n), "passed": _span(e, n + 1, ahead), "future": _span(e, ahead + 1, 12)}
    return {"group": {"closed": group(1, n), "rest": group(n + 1, 12), "year": group(1, 12), "last": group(n, n)}, "by": by}


def fx_period(year: int, n: int) -> str:
    """基準の為替レートが、いつの何の平均か。為替レートの表の期は、日本の決算（4月始まり）と同じ。"""
    last = _month("1000", n)
    return (f"{year}年4〜{last}月" if last > 4 else f"{year}年4月〜{year + 1}年{last}月") + "の月平均レートの単純平均"


# ---------------------------------------------------------------- 数字の根拠（設計書4.6「数字を押すと根拠が出る」）
SRC_PL, SRC_DEAL = "損益の表（parts.json の pl）", "売上の明細（parts.json の pvm。会社×取引先×製品×月）"
SRC_VAR, SRC_PPV = "原価差異の明細（parts.json の costvar）", "材料の購入価格差異の明細（parts.json の ppv）"
WORDS = {"volume": "数量", "price": "単価", "rebate": "リベート"}
SRC_FX = "為替の表（fx_table.json。架空）と、売上の明細・損益の表"
CALC_COMMON = "共通の式（取引先・製品ごとの計算。設計書 付録A3・A4）"


# 計算式が、使った値の名前と記号だけで言い切れるもの。言葉の説明（how）は付けない
PLAIN = re.compile(r"calc:(?!.*(done|later)_|.*:(margin|cost|back)$|前回:carry|rest_budget|official_|deal)|derived\.(?!price_only|talks_rest)|bridge\.budget\.(budget|gap|.*\.short|[上下]振れ\.carry)|case_bridge\..*\.premise|landing\.common\..*\.(carry|volume|material|fx|deal|stock)$|bridge\.official|bridge\.to_common|previous\.common\.(after|.*\.(total|other))|previous\.now|talks\.(landing_after|short_after|late)|once\.total|backtest|fx_in")


def expression(kind: str, inputs: list) -> str:
    """使った値の名前と＋−×÷だけから作る計算式。式の文と使った値が食い違わないように、必ずここで作る。画面の expr() と同じ決まり。"""
    names = [f"〔{x['name']}〕" if re.search("[＋−×÷]", x["name"]) else x["name"] for x in inputs]
    if kind == "sum":
        if len(names) > 11 and all(x["sign"] == 1 for x in inputs):
            return f"下の{len(names)}個の値の合計"
        return "".join(("−" if x["sign"] == -1 else "") + t if i == 0 else (" − " if x["sign"] == -1 else " ＋ ") + t for i, (x, t) in enumerate(zip(inputs, names)))
    if kind == "product":
        return " × ".join(names)
    if kind == "ratio":
        return f"{names[0]} ÷ {names[1]} × 100"
    if kind == "days":
        return f"{names[0]} ÷ {names[1]} × 365 × {names[2]} ÷ 12"
    if len(names) > 11:
        return f"下の{len(names)}個の値の平均"
    return "（" + " ＋ ".join(names) + f"）÷ {len(names)}。100百万円を1億円に直す"


def _terms(b: dict) -> int:
    """計算式の文に、順番どおりに出てくる「使った値」の数。"""
    short = re.fullmatch(r"下の(\d+)個の値の(?:合計|平均)", b["formula"])
    if short:
        return int(short[1])
    count, rest = 0, b["formula"]
    for x in b["inputs"]:
        head, found, rest = rest.partition(x["name"])
        if not found or re.sub(r"[〔〕（）＋−×÷ ]|365|12|100", "", head):
            return -1
        count += 1
    return count


def _prove(key: str, b: dict) -> None:
    """使った値から計算し直して、画面の数字と同じになるかを確かめる。違えば止まる。kind が text のものは、式を言葉で書いただけなので確かめない。"""
    v, kind = [x["value"] for x in b["inputs"]], b["kind"]
    if kind != "text" and _terms(b) != len(v):
        raise ValueError(f"計算式の文と、使った値の数が合いません：{key}（{b['formula']}）")
    if kind == "sum":
        got = math.fsum(x["sign"] * x["value"] for x in b["inputs"] if x["sign"] is not None)
    elif kind == "product":
        got = math.prod(v)
    elif kind == "ratio":
        got = v[0] / v[1] * 100
    elif kind == "days":
        got = v[0] / v[1] * 365 * v[2] / 12
    elif kind == "mean":
        got = math.fsum(v) / len(v) / 100
    else:
        return
    if not abs(got - b["value"]) <= 0.01:
        raise ValueError(f"根拠の計算が、画面の数字と合いません：{key}（計算し直した値 {got:.4f}、画面の値 {b['value']:.4f}）")


def basis(data: dict, page: dict, year: int, n: int, miss: dict, trials: dict, firms: dict, proofs: dict | None = None, plain: dict | None = None, source: dict | None = None) -> dict:
    """{数字の場所: {"name", "value", "unit", "formula", "how", "kind", "inputs": [{"name", "value", "unit", "sign", "ref"}], "period", "source", "note"}}。

    kind：sum＝sign を付けて足す、product＝掛ける、ratio＝1つ目÷2つ目×100、days＝1つ目÷2つ目×365×月数÷12、mean＝平均（億円）、text＝式を言葉で書いたもの。
    formula は使った値の名前から作った計算式、how はその数字の意味（事実カードの計算方法と同じ文）。
    ref があれば、その値の根拠へさらに進める。足し算・掛け算は、作るときに全部計算し直して確かめる。"""
    out, P, names = {}, periods(n), page["meta"]["entities"]
    closed, rest, whole = P["group"]["closed"], P["group"]["rest"], P["group"]["year"]
    left = 12 - n

    def row(name, value, sign=1, ref=None, unit="百万円"):
        return {"name": name, "value": value, "unit": unit, "sign": sign, "ref": ref}

    def put(key, name, value, formula, inputs, period, source, kind="sum", unit="百万円", note=None):
        if value is None:
            return
        out[key] = {"name": name, "value": value, "unit": unit, "formula": formula if kind == "text" else expression(kind, inputs), "how": None if kind == "text" or PLAIN.match(key) else formula, "kind": kind, "inputs": inputs, "period": period, "source": source, "note": note}

    def account(y, version, accounts, months=range(1, n + 1), entity="CONS"):
        return {a: math.fsum(r[5] for r in data["pl"] if r[0] == entity and r[1] == y and r[2] in months and r[3] == version and r[4] == a) for a in accounts}

    # 指標
    kpi = page["kpi"]
    groups = (("sales", "売上高", metrics.SALES), ("gross", "売上総利益", metrics.GROSS), ("op", "営業利益", metrics.OP))
    for key, name, accounts in groups:
        for side, word, y, version in (("actual", "実績", year, "ACT"), ("budget", "予算", year, "PLN"), ("prior", "前年の実績", year - 1, "ACT")):
            if kpi[key][side] is not None:
                parts = account(y, version, accounts)
                put(f"kpi.{key}.{side}", f"{name}（連結、{word}）", kpi[key][side], FORMULA[key],
                    [row(PL_NAMES[a], v) for a, v in parts.items()], ("前年度の" if side == "prior" else "") + closed, f"{SRC_PL}。連結・{word}")
    for side, word, y in (("actual", "実績", year), ("prior", "前年の実績", year - 1)):
        before = "前年度の" if side == "prior" else ""
        if kpi["material_rate"][side] is not None:
            used = math.fsum(r[4] for r in data["scen_m"] if r[0] in calc.ENTITIES and r[1] == y and r[2] <= n and r[3] in calc.MATERIALS)
            put(f"kpi.material_rate.{side}", f"材料費率（{word}）", kpi["material_rate"][side], FORMULA["material_rate"],
                [row("材料7区分の使用額", used, None), row("連結の外部売上", account(y, "ACT", ("REV_EXT",))["REV_EXT"], None)], before + closed, "材料の使用額の表（parts.json の scen_m）と、" + SRC_PL, "ratio", "%",
                "材料の使用額は、元の仕訳とまだ照合していない。")
        if kpi["dso"][side] is not None:
            due = math.fsum(r[4] for r in data["bs"] if r[0] == "CONS" and r[1] == y and r[2] == n and r[3] == "A121")
            put(f"kpi.dso.{side}", f"売掛金の回転日数（{word}）", kpi["dso"][side], FORMULA["dso"],
                [row(f"第{n}期末の売掛金（貸倒引当金を引く前）", due, None), row("売上高の累計（値引・リベートを引いた後）", kpi["sales"][side], None, f"kpi.sales.{side}"), row("締めた月数", n, None, None, "か月")],
                before + closed, "貸借対照表（parts.json の bs。勘定A121）と、" + SRC_PL, "days", "日", "売上の季節の動きでも変わる。長いだけで、回収の遅れとは決めつけない。")

    for key, name in (("sales", "売上高"), ("gross", "売上総利益"), ("op", "営業利益"), ("material_rate", "材料費率"), ("dso", "売掛金の回転日数")):
        unit = {"material_rate": "ポイント", "dso": "日"}.get(key, "百万円")
        level = {"material_rate": "%"}.get(key, unit)
        for side, place, word in (("budget", "kpi_vs_budget", "予算"), ("prior", "kpi_vs_prior", "前年の実績")):
            if page["derived"][place][key] is not None:
                put(f"derived.{place}.{key}", f"{name}の、{word}との差", page["derived"][place][key], f"実績 − {word}", [row("実績", kpi[key]["actual"], 1, f"kpi.{key}.actual", level), row(word, kpi[key][side], -1, f"kpi.{key}.{side}", level)], closed + ("と、前年度の同じ期間" if side == "prior" else ""), out[f"kpi.{key}.actual"]["source"], unit=unit)

    # 差の7要因
    b, detail = calc._prep(calc._inspect(data, year, n)), page["breakdown"]
    adj = {**names, "ADJ": "連結調整"}
    deals = {r[0]: dict(zip(detail["deals"]["fields"], r[1:])) for r in detail["deals"]["company"]}
    for i, f in enumerate(page["factors"]):
        key, label = f["key"], f["label"]
        if f["total"] is None:
            continue
        put(f"factors[{i}].total", f"{label}（連結）", f["total"], metrics.factor_formula(f, "total"), [row(adj[e], v, 1, f"factors[{i}].by.{e}") for e, v in f["by"].items()], closed, "会社ごとの計算の合計", note="影響は、営業利益へのプラス・マイナスで書いている。差は、実績 − 予算。")
        rows = detail[key]["rows"] if detail[key] else []
        for e, value in f["by"].items():
            mine, period = [r for r in rows if r[0] == e], closed if e == "ADJ" else P["by"][e]["closed"] + f"（グループの第1〜{n}期）"
            formula = metrics.factor_formula(f, e)
            if key in ("price", "volume", "fx") and e != "ADJ":
                x = deals[e]
                inputs = {"price": [row("実績の売上（予算レート）", x["sales_plan_rate"]), row("予算単価で見た売上（実績の数量×その月の予算単価）", x["at_plan_price"], -1)] + [row("値引・リベートの差（実績−予算）", r[3]) for r in mine if r[1] == "REV_DED"],
                          "volume": [row("予算単価で見た売上（実績の数量×その月の予算単価）", x["at_plan_price"]), row("予算の1個あたり原価で見た原価", x["cost_at_plan"], -1), row("予算の売上", x["plan_sales"], -1), row("予算の標準原価", x["plan_cost"])],
                          "fx": [row("実績の売上（円）", x["sales"]), row("実績の売上（予算レート）", x["sales_plan_rate"], -1), row("実績の標準原価（円）", x["cost"], -1), row("実績の標準原価（予算レート）", x["cost_plan_rate"])]}[key]
                put(f"factors[{i}].by.{e}", f"{label}（{adj[e]}）", value, formula, inputs, period, SRC_DEAL + ("と、" + SRC_PL if key == "price" else ""), note="外部の取引だけ。予算レートへの換算と標準原価の明細は、元の仕訳とまだ照合していない。")
            elif mine and key != "price":
                leaves = {r[1] for r in detail[key]["products"] if r[0] == e}      # もう1段下がある費目（原価差異）は、下の段の行に分けて書く
                parts = [row(r[2], r[3], 1, f"breakdown.{key}.{e}.{r[1]}") for r in mine if r[1] not in leaves] + [row(detail[key]["names"].get(r[2], r[2]), r[3], 1, f"breakdown.{key}.{e}.{r[1]}.{r[2]}") for r in detail[key]["products"] if r[0] == e]
                if key == "plant" and e != "ADJ":       # 明細のない種類も、0として式に入れる
                    parts += [row(word, 0.0) for kind, word in metrics.VARIANCES.items() if not any(r[0] == e and r[2] == kind for r in detail[key]["products"])]
                put(f"factors[{i}].by.{e}", f"{label}（{adj[e]}）", value, formula, parts, period, {"material": SRC_PPV, "plant": SRC_PL + "と、" + SRC_VAR}.get(key, SRC_PL),
                    note="連結の額から、4社の合計を引いた残り。" if e == "ADJ" else None)
            elif key in ("volume", "fx"):
                outside = math.fsum(r[7] for r in data["pvm"] if r[0] not in calc.ENTITIES and r[1] == year and r[2] <= n)
                put(f"factors[{i}].by.{e}", f"{label}（{adj[e]}）", value, formula, [row("売上の明細にある、4社のほかの売上", outside)], period, SRC_DEAL, note="この要因は、4社の売上の明細だけから計算する。連結調整の明細はない。")
            elif key in ("price", "material"):
                parts = [(c, account(year, v, (code,), entity=c)[code] * (1 if v == "ACT" else -1)) for code in ("REV_DED" if key == "price" else "D_PPV",) for c in ("CONS", *calc.ENTITIES) for v in ("ACT", "PLN")]
                put(f"factors[{i}].by.{e}", f"{label}（{adj[e]}）", value, formula, [row("連結（実績−予算）", math.fsum(x for c, x in parts if c == "CONS")), row("4社の合計（実績−予算）", math.fsum(x for c, x in parts if c != "CONS"), -1)], period, SRC_PL)
            else:                                   # 内訳が未提出のときの残り
                gap = lambda c: math.fsum(account(year, "ACT", calc.OP, entity=c).values()) - math.fsum(account(year, "PLN", calc.OP, entity=c).values())  # noqa: E731
                gap_e = gap("CONS") - math.fsum(gap(c) for c in calc.ENTITIES) if e == "ADJ" else gap(e)
                inside = [r for r in detail["other_basis"] or [] if r[0] == e]
                put(f"factors[{i}].by.{e}", f"{label}（{adj[e]}）", value, formula, [row("営業利益の差（実績 − 予算）", gap_e)] + [row(x["label"], x["by"][e], -1, f"factors[{j}].by.{e}") for j, x in enumerate(page["factors"]) if x["total"] is not None and j != i], period, SRC_PL,
                    note="内訳が未提出の勘定があるため、これより細かくは分けられない。" if f["unconfirmed"] else "この額の中身：" + "、".join(f"{r[2]} {'−' if r[3] < 0 else '＋'}{abs(r[3]):.3f}百万円" for r in inside) + "。")
    only = page["derived"]["price_only"]
    for e, value in only.items():
        x = deals[e]
        put(f"derived.price_only.{e}", f"売価（値引・リベートを除く）：{names[e]}", value, FORMULA["customer_price"], [row("実績の売上（予算レート）", x["sales_plan_rate"]), row("予算単価で見た売上（実績の数量×その月の予算単価）", x["at_plan_price"], -1)], P["by"][e]["closed"] + f"（グループの第1〜{n}期）", SRC_DEAL)
    if only:
        put("derived.price_only_total", "売価（値引・リベートを除く）：連結", page["derived"]["price_only_total"], FORMULA["customer_price"] + "。会社ごとに計算して足す", [row(names[e], v, 1, f"derived.price_only.{e}") for e, v in only.items()], closed, SRC_DEAL)
    put("calc:op_gap", "営業利益の実績と予算の差", page["derived"]["kpi_vs_budget"]["op"], "営業利益の実績 − 予算", [row("実績", kpi["op"]["actual"], 1, "kpi.op.actual"), row("予算", kpi["op"]["budget"], -1, "kpi.op.budget")], closed, SRC_PL)
    def by_month(e, table, match, sign, name):
        """元の表の1行ずつ（月ごと）。sign は、利益への影響にするための向き。"""
        return [row(f"第{r[2]}期（{_span(e, r[2], r[2])}）の{name}", r[4], sign) for r in sorted(data.get(table, ()), key=lambda r: r[2]) if r[0] == e and r[1] == year and r[2] <= n and r[3] == match]

    firm = lambda e: P["by"][e]["closed"] + f"（グループの第1〜{n}期）"  # noqa: E731
    if detail["plant"]:
        for e, code, kind, value in detail["plant"]["products"]:
            inputs = by_month(e, "costvar", kind, -1, "元の額") or [row("予算の原価差異（元の額）", account(year, "PLN", (code,), entity=e)[code], -1)]
            put(f"breakdown.plant.{e}.{code}.{kind}", f"工場の費用：{names[e]}・{detail['plant']['names'].get(kind, kind)}", value, "−（月ごとの元の額の合計）。元の表は、費用が増えるとプラスで書いてあるので、利益への影響にするためにプラスとマイナスを反対にする", inputs, firm(e), SRC_VAR)
        for e, code, name, value, *_ in detail["plant"]["rows"]:      # 固定費の回収の差は、2つの元の額に分けて見せる
            if code == "D_MFLOW" and e != "ADJ":
                flow = account(year, "ACT", (code,), entity=e)[code] - account(year, "PLN", (code,), entity=e)[code]
                order = math.fsum(-r[4] for r in data["costvar"] if r[0] == e and r[1] == year and r[2] <= n and r[3] == metrics.RECOVERY)
                put(f"breakdown.plant.{e}.{code}", f"工場の費用：{names[e]}・{name}", value, "作った製品に割り当てた費用と指図の決済の、実績 − 予算に、製造差異（費用はマイナスの額）を足す", [row("作った製品に割り当てた費用と、指図の決済の差（実績 − 予算）", flow), row("製造差異", order)], firm(e), SRC_PL + "と、" + SRC_VAR, note=metrics.RECOVERY_NOTE)
            if code == "D_VAROTH" and e != "ADJ":           # 製造差異を移したあとの、そのほかの原価差異
                own, planned = (account(year, v, (code,), entity=e)[code] for v in ("ACT", "PLN"))
                order = math.fsum(-r[4] for r in data["costvar"] if r[0] == e and r[1] == year and r[2] <= n and r[3] == metrics.RECOVERY)
                put(f"calc:other_variance.{e}", f"{name}の、移したあとの実績：{names[e]}", own - order, "元の実績（材料の購入価格を除く原価差異）から、製造差異を固定費の回収の差へ移す", [row("元の実績", own), row("製造差異を、固定費の回収の差へ移す分", -order)], firm(e), SRC_PL + "と、" + SRC_VAR)
                put(f"breakdown.plant.{e}.{code}", f"工場の費用：{names[e]}・{name}", value, "製造差異を移したあとの実績 − 予算（費用はマイナスの額）", [row("移したあとの実績", own - order, 1, f"calc:other_variance.{e}"), row("予算", planned, -1)], firm(e), SRC_PL + "と、" + SRC_VAR, note="製造差異は、指図の決済と打ち消し合うので、固定費の回収の差に含めた。")
    if detail["material"]:
        for e, code, name, value, _, planned in detail["material"]["rows"]:
            inputs = by_month(e, "ppv", code, 1, "額") or [row("予算の購入価格差異", planned, -1)]
            put(f"breakdown.material.{e}.{code}", f"材料の購入価格：{names[e]}・{name}", value, "月ごとの額の合計。元の表は、高く買うとマイナスで書いてあるので、そのまま足す。予算では、購入価格の差は0", inputs, firm(e), SRC_PPV, note="購入価格差異のうち、この期間の費用に入った分だけ。")
    once = page["once"]
    put("once.total", "一度だけの費用（標準原価の改定）", once["total"], "会社ごとの額の合計", [row(names[e], v, 1, f"breakdown.plant.{e}.D_VAROTH.標準原価改定") for e, v in once["by"].items()], P["group"]["closed"], SRC_VAR, note="残りの月には続けない。")
    plant = next((i for i, f in enumerate(page["factors"]) if f["key"] == "plant"), None)
    if plant is not None and page["factors"][plant]["total"] is not None:
        put("calc:plant_rest", "工場の費用のうち、続くおそれのある分", page["factors"][plant]["total"] - once["total"], "工場の費用の差 − 一度だけの費用", [row("工場の費用の差", page["factors"][plant]["total"], 1, f"factors[{plant}].total"), row("一度だけの費用", once["total"], -1, "once.total")], closed, SRC_PL + "と、" + SRC_VAR)

    for e, value in page["derived"]["op_by"].items():
        put(f"derived.op_by.{e}", f"営業利益の、予算との差：{adj[e]}", value, None, [row(f["label"], f["by"][e], 1, f"factors[{i}].by.{e}") for i, f in enumerate(page["factors"]) if f["by"]], closed, SRC_PL)
    if page["derived"]["rebate_total"] is not None:
        put("derived.rebate_total", "値引・リベートの、予算との差（4社の合計）", page["derived"]["rebate_total"], None, [row(names[e], v) for e, v in page["derived"]["rebate"].items()], closed, SRC_PL + "。勘定 REV_DED", note=None if page["meta"]["rebate_planned"] else "予算には、値引・リベートが1件も入っていない。だから、実績の全額が差になる。")

    # 着地と橋。残りの月の計算は、calc と同じ行から足し直す
    common, K = page["landing"]["common"], calc.K_BASE
    base, budget = common["基本"]["landing"], page["bridge"]["budget"]
    rest_budget, spread = b["total"]("CONS", "PLN", calc.OP, b["rest"]), left / n * K

    more = [(k, name) for k, name, s in ADDED if b["settings"][s]]      # 着地に足す2つの差のうち、入れているもの
    more_rows = lambda c: [row(name, budget[c][k], 1, f"bridge.budget.{c}.{k}") for k, name in more]  # noqa: E731

    split = lambda values: {x: {e: math.fsum(values[x][e]) for e in calc.ENTITIES} for x in WORDS}  # noqa: E731

    def pieces(z, k):
        """共通の式の、締めた月と残りの月の差（数量・単価・リベート）。会社ごとに足す。"""
        done, later = ({x: defaultdict(list) for x in WORDS} for _ in range(2))
        def add(side, e, q, sales, bq, bs, v, r):
            side["volume"][e].append((q - bq) * (bs / bq - v))
            side["price"][e].append(sales - q * bs / bq)
            side["rebate"][e].append(-sales * r)
        for item in z["items"].values():
            if item["kind"] in ("both", "no_actual"):
                for p in z["done"]:
                    if p in item["v"]:
                        q, sales, _ = item["act"].get(p, (0.0, 0.0, 0.0))
                        add(done, item["entity"], q, sales, *item["bud"][p][:2], item["v"][p], z["r"][item["entity"]])
        for (key, p), (q, price, _, r, bq, bs, v) in calc._lines(z, k).items():
            add(later, key[0], q, q * price, bq, bs, v, r)
        return split(done), split(later)

    def carry(z, k, tag, when, ahead):
        """残りの月に続く分の行。z は締めの計算、k は続く割合、tag は根拠の場所の頭の文字。中身の根拠も、元の額まで足す。"""
        m, span, how = z["n"], 12 - z["n"], {"volume": "（数量 − 予算の数量）×（予算の単価 − 1個あたりの変動費）", "price": "数量 ×（単価 − 予算の単価）", "rebate": "−（売上 × 値引・リベートの割合。会社の平均の率）" + (f"。契約どおりとの差は、「{DEAL}」に分けて出す" if z["settings"]["rebate"] else "")}
        done, later = pieces(z, k)
        ratio = [row(f"月数の比（残り{span}か月 ÷ 締めた{m}か月）", span / m, None, None, "倍"), row("続く割合", k, None, None, "割合")]
        for x, word in WORDS.items():
            put(f"{tag}done_{x}", f"締めた月の差：{word}", math.fsum(done[x].values()), how[x] + "。取引先・製品・月ごとに計算して、会社ごとに足す", [row(names[e], v) for e, v in done[x].items()], when, SRC_DEAL)
            put(f"{tag}later_{x}", f"残りの月の差（共通の式）：{word}", math.fsum(later[x].values()), how[x] + "。取引先・製品・月ごとに計算して、会社ごとに足す", [row(names[e], v) for e, v in later[x].items()], ahead, SRC_DEAL + "から、" + CALC_COMMON)
        rest_input = [row("締めた月の営業利益の差", z["gap"])] + [row(f"{w}の差", math.fsum(done[x].values()), -1, f"{tag}done_{x}") for x, w in WORDS.items()] + [row("一度だけの費用", z["x"], -1)] + ([row("未計上の値引・リベート（締めた月の分で、まだ計上していない額）", z["u_total"], -1)] if z["u_total"] else []) + ([row("予定より早く売れた分", z["w"], -1)] if z["w"] else [])
        put(f"{tag}other", "そのほかの差（締めた月）", z["r0"], "営業利益の差 − 数量・単価・リベートの差 − 一度だけの費用", rest_input, when, CALC_COMMON, note="工場の固定費の回収の差など、過去の費用の差も、ここに含む。この先の生産量による変化は、個別に予測していない。" + (f"グループ内の売買の分も入っていて、「{STOCK}」の側で外す。" if z["settings"]["cons"] else ""))
        put(f"{tag}other_carry", "そのほかの差が続く分", z["r0"] * span / m * k, "そのほかの差 × 残りの月数 ÷ 締めた月数 × 続く割合", [row("そのほかの差（締めた月）", z["r0"], None, f"{tag}other"), *ratio], ahead, CALC_COMMON, "product")
        unbooked = [row("未計上の値引・リベート（締めた月の分で、まだ計上していない額）", -z["u_total"])] if z["u_total"] else []
        return [row(f"残りの月の差：{w}", math.fsum(later[x].values()), 1, f"{tag}later_{x}") for x, w in WORDS.items()] + [row("そのほかの差が続く分", z["r0"] * span / m * k, 1, f"{tag}other_carry"), *unbooked], ratio

    going, ratio = carry(b, K, "calc:", closed, rest)
    ahead = account(year, "PLN", calc.OP, b["rest"])
    put("calc:rest_budget", "残りの月の予算の営業利益", rest_budget, FORMULA["op"], [row(PL_NAMES[a], v) for a, v in ahead.items()], rest, f"{SRC_PL}。連結・予算")
    put("bridge.budget.budget", "年間予算の営業利益", b["budget"], "締めた月の予算 ＋ 残りの月の予算", [row("締めた月の予算", kpi["op"]["budget"], 1, "kpi.op.budget"), row("残りの月の予算", rest_budget, 1, "calc:rest_budget")], whole, f"{SRC_PL}。連結・予算")
    put("bridge.budget.gap", "既に出た差", b["gap"], "締めた月の営業利益の実績 − 予算", [row("実績", kpi["op"]["actual"], 1, "kpi.op.actual"), row("予算", kpi["op"]["budget"], -1, "kpi.op.budget")], closed, SRC_PL)
    put("calc:gap_carry", "締めた月の差が、そのまま続く分", b["gap"] * spread, "締めた月の差 × 残りの月数 ÷ 締めた月数 × 続く割合", [row("締めた月の差", b["gap"], None, "bridge.budget.gap"), *ratio], rest, SRC_PL, "product")
    put("calc:once_stop", "一度だけの費用を続けない", -b["x"] * spread, "一度だけの費用 × 残りの月数 ÷ 締めた月数 × 続く割合 × −1（続けないので、引いた分を戻す）", [row("一度だけの費用（標準原価の改定）", b["x"], None, "once.total"), *ratio, row("向きを反対にする", -1, None, None, "倍")], rest, SRC_VAR, "product")
    for x, word in WORDS.items():                       # 月平均で一律に続けるとした見込みから、共通の式への変更
        now_part = out[f"calc:done_{x}"]["value"]
        put(f"calc:spread_{x}", f"月平均で{percent(K)}続くとした分：{word}", now_part * spread, "締めた月の差 × 残りの月数 ÷ 締めた月数 × 続く割合", [row(f"締めた月の差：{word}", now_part, None, f"calc:done_{x}"), *ratio], rest, CALC_COMMON, "product")
        early = [row("予定より早く売れた分が続く分", b["w"] * spread, -1)] if x == "volume" and b["w"] else []
        put(f"calc:fit_{x}", f"計算方法の違い：{word}", out[f"calc:later_{x}"]["value"] - now_part * spread - math.fsum(r["value"] for r in early), None, [row("残りの月の差（共通の式）", out[f"calc:later_{x}"]["value"], 1, f"calc:later_{x}"), row(f"月平均で{percent(K)}続くとした分", now_part * spread, -1, f"calc:spread_{x}"), *early], rest, CALC_COMMON)
    put("bridge.budget.基本.carry", "このまま続く分（基本）", budget["基本"]["carry"], f"残りの{left}か月の、機械の試算 − 予算。売れ方・売価・リベートは取引先・製品ごとに、そのほかの差は月平均の{percent(K)}が続くとして計算する。一度だけの費用は続けない", going, rest, CALC_COMMON, note=f"{percent(K)}は仮定。過去の固定費の回収の差は「そのほかの差」に含めて続けるとみる。この先の生産量による変化は、個別に予測していない。")
    FX = page["fx_in"]
    if FX:
        _fx_basis(page, n, put, row, P, firms, out)
    fx_row = lambda ref, value, name="為替": [row(name, value, 1, ref)] if FX else []  # noqa: E731
    _rules_basis(data, page, year, n, b, trials, plain or {}, source, put, row, P)
    _added_basis(page, b, source, put, row, P, out)
    put("landing.common.基本.landing", "着地（基本ケース）", base, FORMULA["landing"],
        [row("締めた月の実績", b["actual"], 1, "kpi.op.actual"), row("残りの月の予算", rest_budget, 1, "calc:rest_budget"), row("このまま続く分", budget["基本"]["carry"], 1, "bridge.budget.基本.carry"), *fx_row("fx_in.total.基本", FX and FX["total"]["基本"]), *more_rows("基本")], whole, CALC_COMMON, note="機械の試算。公式フォーキャストではない。")
    for c in calc.CASES:
        r, a, two = common[c], page["assumptions"][c], page["case_bridge"][c]
        put(f"bridge.budget.{c}.short", f"{'予算に足りない額' if budget[c]['short'] >= 0 else '予算を上回る額（マイナスで表す）'}（{c}）", budget[c]["short"], "年間予算 − 着地（マイナスは、予算を上回る額）", [row("年間予算", b["budget"], 1, "bridge.budget.budget"), row("着地", r["landing"], -1, f"landing.common.{c}.landing")], whole, CALC_COMMON)
        if c == "基本":
            continue
        put(f"landing.common.{c}.landing", f"着地（{c}ケース）", r["landing"], FORMULA["landing_case"],
            [row("基本ケースの着地", base, 1, "landing.common.基本.landing")] + [row(w, r[k], 1, f"landing.common.{c}.{k}") for k, w in (("carry", "続く割合"), ("volume", "数量"), ("material", "材料"), ("fx", "為替"), *more)], whole, CALC_COMMON, note="重なる分は、後に替えた前提に入る。上限・下限や、起こりやすさを示すものではない。")
        put(f"landing.common.{c}.carry", f"続く割合を替えた差（{c}）", r["carry"], f"続く割合を{percent(a['carry'])}にしたときの続く分 − 基本（{percent(K)}）の続く分", [row(f"続く分（{percent(a['carry'])}）", two["continued"], 1, f"case_bridge.{c}.continued"), row(f"続く分（{percent(K)}）", budget["基本"]["carry"], -1, "bridge.budget.基本.carry")], rest, CALC_COMMON)
        parts, _ = carry(b, a["carry"], f"calc:{c}:", closed, rest)
        put(f"case_bridge.{c}.continued", f"続く分（{c}、{percent(a['carry'])}）", two["continued"], f"残りの{left}か月の、機械の試算（続く割合{percent(a['carry'])}。数量・材料・為替の前提は動かさない）− 予算", parts, rest, CALC_COMMON)
        moves = (("volume", "数量"), ("material", "材料")) if FX else (("volume", "数量"), ("material", "材料"), ("fx", "為替"))
        premise = "・".join(w for _, w in moves) + "の前提を動かした分"
        put(f"case_bridge.{c}.premise", f"{premise}（{c}）", two["premise"], None, [row(w, r[k], 1, f"landing.common.{c}.{k}") for k, w in moves], rest, CALC_COMMON)
        put(f"bridge.budget.{c}.carry", f"残りの月の差（{c}{'、為替を除く' if FX and not more else '、為替と、計算し直した差を除く' if FX else ''}）", budget[c]["carry"], None, [row("続く分", two["continued"], 1, f"case_bridge.{c}.continued"), row(premise, two["premise"], 1, f"case_bridge.{c}.premise")], rest, CALC_COMMON)
        margin, cost, back = (defaultdict(list) for _ in range(3))
        for (key, p), (q, price, v, rate, *_) in calc._lines(b, a["carry"]).items():
            margin[key[0]].append(q * (price * (1 - rate) - v))
            m = q * (1 + a["volume"]) * b["items"][key]["c"][p]
            cost[key[0]].append(m)
            back[key[0]].append(m * calc.PASS_THROUGH * b["g"] * (1 - rate))
        for name, table, key, how in (("残りの月の、売上−リベート−変動費", margin, "margin", "数量 ×（単価 ×（1 − 値引・リベートの割合）− 1個あたりの変動費）"), ("残りの月の材料費", cost, "cost", f"数量 × 1個あたりの材料費（予算の標準原価 × 材料の割合。材料の割合は、材料7区分の使用額 ÷ {MATERIAL_BASE['after' if b['settings']['material_base'] == 'same' else 'before'][1]}）"),
                                      ("材料費のうち、売価に反映できる分", back, "back", f"材料費 × 反映できる割合{calc.PASS_THROUGH:.1%} × 鋼材とアルミの割合 ×（1 − 値引・リベートの割合）")):
            put(f"calc:{c}:{key}", f"{name}（{c}）", math.fsum(math.fsum(x) for x in table.values()), how + "。取引先・製品・月ごとに計算して、会社ごとに足す", [row(names[e], math.fsum(x)) for e, x in table.items()], rest, SRC_DEAL + "から、" + CALC_COMMON)
        put(f"landing.common.{c}.volume", f"数量（{c}）", r["volume"], "残りの月の利益（固定の費用を引く前）× 数量を動かす割合", [row("残りの月の、売上−リベート−変動費", out[f"calc:{c}:margin"]["value"], None, f"calc:{c}:margin"), row("数量を動かす割合", a["volume"], None, None, "割合")], rest, CALC_COMMON, "product")
        put(f"calc:{c}:net_cost", f"材料費のうち、売価に反映できない分（{c}）", out[f"calc:{c}:cost"]["value"] - out[f"calc:{c}:back"]["value"], "残りの月の材料費 − 売価に反映できる分", [row("残りの月の材料費", out[f"calc:{c}:cost"]["value"], 1, f"calc:{c}:cost"), row("売価に反映できる分", out[f"calc:{c}:back"]["value"], -1, f"calc:{c}:back")], rest, CALC_COMMON)
        put(f"landing.common.{c}.material", f"材料（{c}）", r["material"], "売価に反映できない材料費 × 材料の値段を動かす割合 × −1（値上がりは利益を減らす）", [row("材料費のうち、売価に反映できない分", out[f"calc:{c}:net_cost"]["value"], None, f"calc:{c}:net_cost"), row("材料の値段を動かす割合", a["material"], None, None, "割合"), row("向きを反対にする", -1, None, None, "倍")], rest, CALC_COMMON, "product")
        if FX:
            put(f"landing.common.{c}.fx", f"為替を替えた差（{c}）", r["fx"], None, [row(f"このケースの為替（{c}）", FX["total"][c], 1, f"fx_in.total.{c}"), row("基本の為替", FX["total"]["基本"], -1, "fx_in.total.基本")], rest, SRC_FX,
                note=(out[f"fx_in.total.{c}"]["note"] or "") + "続く割合・数量・材料が変わって、為替の額が変わる分も入る。")
            still, monthly = calc._added(b, a["carry"], a["volume"], a["material"])[0]      # ほかの前提だけを替え、レートは動かさないときの為替
            put(f"calc:fx_still:{c}", f"着地に入れた為替（{c}。レートだけは基本のまま）", still, None, [row(f"第{p}期", v) for p, v in monthly.items()], rest, SRC_FX)
            middle = row("為替（続く割合・数量・材料だけを替え、レートは基本のまま）", still, 1, f"calc:fx_still:{c}")
            put(f"landing.common.{c}.fx_shift", f"為替を替えた差のうち、レートを{abs(a['usd']) * 100:g}%動かした分（{c}）", r["fx_shift"], None, [row(f"このケースの為替（{c}）", FX["total"][c], 1, f"fx_in.total.{c}"), {**middle, "sign": -1}], rest, SRC_FX, note=out[f"fx_in.total.{c}"]["note"])
            put(f"landing.common.{c}.fx_mix", f"為替を替えた差のうち、ほかの前提が変わる分（{c}）", r["fx_mix"], None, [middle, row("基本の為替", FX["total"]["基本"], -1, "fx_in.total.基本")], rest, SRC_FX, note="続く割合・数量・材料が変わると、外貨の額も変わるので、為替の額も変わる。レートは基本のまま。")
            continue
        put(f"landing.common.{c}.fx", f"為替（{c}）", r["fx"], "円／ドルで動く額の元（月平均）× 基準のレート × 動かす割合 × 残りの月数",
            [row("円／ドルで動く額の元（月平均）", b["exposure"], None, "calc:exposure", "百万ドル"), row(f"基準のレート（{fx_period(year, n)}）", b["e"], None, None, "円/ドル"), row("動かす割合", a["usd"], None, None, "割合"), row("残りの月数", left, None, None, "か月")], rest, "材料・ドル建て売上の表（parts.json の scen_m）と、為替レートの表（fx_m）", "product",
            note="中国、ドル建てのほかの取引、ドル建ての仕入れ、為替予約は含まない。数量と為替が重なる分も含まない。")
    if not FX:
        three = [math.fsum(b_ for b_ in (r[4] for r in data["scen_m"] if r[0] == e and r[1] == year and r[2] <= n and r[3] == item)) / n for e, item in (("1000", "usd_sales"), ("2000", "op_local"))]
        mexico = math.fsum(account(year, "ACT", calc.OP, entity="4000").values()) / b["e"] / n
        put("calc:exposure", "円／ドルで動く額の元（月平均）", b["exposure"], "3つの合計（締めた月の月平均）", [row("日本から米国・メキシコの子会社への、ドル建て売上", three[0], unit="百万ドル"), row("米国の子会社の営業利益", three[1], unit="百万ドル"), row("メキシコの子会社の営業利益（円）÷ 基準のレート", mexico, unit="百万ドル")], closed, "parts.json の scen_m・pl・fx_m", unit="百万ドル", note="メキシコの通貨は、ドルと一緒に動くと仮定。")
    now = calc._current()
    ground = now.basis(data, year, n)
    step_names = {"carry": "差の月平均が続く分", "volume": "数量", "price": "売価", "material": "材料", "usd": "為替", "wage": "賃金"}
    for c, a in page["now_assumptions"].items():
        put(f"calc:now_carry:{c}", f"差の月平均が続く分（今の式、{c}、{percent(a['carry'])}）", ground["gap"] * left / n * a["carry"], None,
            [row("締めた月の差", ground["gap"], None, "bridge.budget.gap"), row(f"月数の比（残り{left}か月 ÷ 締めた{n}か月）", left / n, None, None, "倍"), row(f"続く割合（今の式の{c}）", a["carry"], None, None, "割合")], rest, SRC_PL, "product")
    for c in calc.CASES:
        got = now.landing(ground, now.assumptions(c, ground["gap"]))
        put(f"landing.now.{c}", f"参考：今の式の着地（{c}。以前からの月次報告と同じ計算。続く割合{percent(page['now_assumptions'][c]['carry'])}）", page["landing"]["now"][c], FORMULA["landing_now"] + ("" if c == "基本" else "。さらに、数量・材料・為替の前提の影響を足す"),
            [row("年間予算", ground["budget"], 1, "bridge.budget.budget"), row("締めた月の差", ground["gap"], 1, "bridge.budget.gap")] + [row(step_names[k] + (f"（続く割合{percent(page['now_assumptions'][c]['carry'])}）" if k == "carry" else ""), v, 1, f"calc:now_carry:{c}" if k == "carry" else None) for k, v in got["steps"].items() if v or k == "carry"], whole, "今の式（current_landing.py）")

    # 公式フォーキャスト
    of, tc = page["bridge"].get("official"), page["bridge"].get("to_common")
    if of and tc:
        version = f"FCQ{n // 3}"
        name, forecast = f"公式フォーキャスト（第{n // 3}四半期の版）", (b["total"]("CONS", version, calc.OP, b["done"]), b["total"]("CONS", version, calc.OP, b["rest"]))
        src = f"{SRC_PL}。連結・{name}"
        for side, months, value, when in (("closed", b["done"], forecast[0], closed), ("rest", b["rest"], forecast[1], rest)):
            put(f"calc:official_{side}", f"{name}の、{'締めた月' if side == 'closed' else '残りの月'}の営業利益", value, FORMULA["op"], [row(PL_NAMES[a], v) for a, v in account(year, version, calc.OP, months).items()], when, src)
        put("bridge.official.official", name, of["official"], "締めた月 ＋ 残りの月（どちらも公式フォーキャストの版の数字）", [row("締めた月", forecast[0], 1, "calc:official_closed"), row("残りの月", forecast[1], 1, "calc:official_rest")], whole, src)
        put("bridge.official.closed", f"{name}：締めた月の、予算との差", of["closed"], "公式フォーキャストの版の締めた月 − 予算", [row("公式フォーキャストの版", forecast[0], 1, "calc:official_closed"), row("予算", kpi["op"]["budget"], -1, "kpi.op.budget")], closed, src)
        put("bridge.official.rest", f"{name}：残りの月の、予算との差", of["rest"], "公式フォーキャストの版の残りの月 − 予算", [row("公式フォーキャストの版", forecast[1], 1, "calc:official_rest"), row("予算", rest_budget, -1, "calc:rest_budget")], rest, src)
        put("bridge.to_common.actualize", "締めた月を実績に置き換える", tc["actualize"], "締めた月の実績 − 公式フォーキャストの版の同じ月", [row("実績", b["actual"], 1, "kpi.op.actual"), row("公式フォーキャストの版", forecast[0], -1, "calc:official_closed")], closed, src)
        put("bridge.to_common.carry", "未達の続き方の違い", tc["carry"], None, [row(f"締めた月の差が、月平均で{percent(K)}続くとした分", b["gap"] * spread, 1, "calc:gap_carry"), row("公式フォーキャストの版の、残りの月の差", of["rest"], -1, "bridge.official.rest")], rest, src)
        put("bridge.to_common.once", "一度だけの費用を続けない", tc["once"], out["calc:once_stop"]["formula"], out["calc:once_stop"]["inputs"], rest, SRC_VAR, "product")
        for x in ("volume", "price", "rebate"):
            put(f"bridge.to_common.{x}", out[f"calc:fit_{x}"]["name"], tc[x], out[f"calc:fit_{x}"]["formula"], out[f"calc:fit_{x}"]["inputs"], rest, out[f"calc:fit_{x}"]["source"])
        if FX:
            out["bridge.to_common.fx"] = out["fx_in.total.基本"]
        for c in calc.CASES:
            put(f"derived.landing_vs_official.{c}", f"着地と公式フォーキャストの差（{c}）", page["derived"]["landing_vs_official"][c], "着地 − 公式フォーキャスト", [row(f"着地（{c}ケース）", common[c]["landing"], 1, f"landing.common.{c}.landing"), row(name, of["official"], -1, "bridge.official.official")], whole, "2つの見通しの差")
        out["derived.official_gap"] = out["derived.landing_vs_official.基本"]
    for c in calc.CASES:
        put(f"derived.landing_vs_budget.{c}", f"着地と年間予算の差（{c}）", page["derived"]["landing_vs_budget"][c], "着地 − 年間予算", [row(f"着地（{c}ケース）", common[c]["landing"], 1, f"landing.common.{c}.landing"), row("年間予算", b["budget"], -1, "bridge.budget.budget")], whole, CALC_COMMON)
        put(f"derived.landing_vs_base.{c}", f"基本ケースとの差（{c}）", page["derived"]["landing_vs_base"][c], f"{c}の着地 − 基本の着地", [row(f"{c}の着地", common[c]["landing"], 1, f"landing.common.{c}.landing"), row("基本の着地", base, -1, "landing.common.基本.landing")], whole, CALC_COMMON)

    if page["previous"]:
        _previous_basis(data, page, year, n, b, put, row, P, carry, out)

    _talks_basis(page, n, b, put, row, P, out)

    # 製品の付かない売上が、残りの月に続くとみている分
    if page["loose"]:
        extra = page["loose"]
        put("loose.total", "製品の付かない売上（締めた月）", extra["total"], None, [row(f"{names[x['entity']]}の第{x['period']}期", x["value"]) for x in extra["items"]], closed, "提出の記録（record.json の loose）",
            note="前年度の期末（第12期）に、符号が反対で同じ額の記録があるもの：" + "、".join(f"{names[x['entity']]}の第{x['period']}期" for x in extra["items"] if x["reversal"]) + "。" if any(x["reversal"] for x in extra["items"]) else None)
        for c in calc.CASES:
            rate = page["assumptions"][c]["carry"]
            put(f"loose.carried.{c}", f"製品の付かない売上が、残りの月に続くとみている分（{c}）", extra["carried"][c], None,
                [row("製品の付かない売上（締めた月）", extra["total"], None, "loose.total"), row(f"続く割合（{c}）", rate, None, None, "割合"), row(f"月数の比（残り{left}か月 ÷ 締めた{n}か月）", left / n, None, None, "倍")], rest, CALC_COMMON, "product",
                note="「そのほかの差」に入っている額を、同じ割合で続けたもの。締めた月の額そのものは、これとは別に、すでに実績に入っている。値引・リベートへの、わずかな影響は含まない。")

    # 続く割合ごとの、今年の着地と過去の外れ
    study = page["keep"]
    for i, r in enumerate(study["rows"]):
        name, tag = percent(r["rate"]), f"calc:続く{percent(r['rate'])}:"
        parts, _ = carry(b, r["rate"], tag, closed, rest)
        put(f"{tag}carry", f"このまま続く分（続く割合{name}）", math.fsum(x["sign"] * x["value"] for x in parts), f"残りの{left}か月の、機械の試算 − 予算。基本ケースと同じ式で、続く割合だけを{name}にしたもの", parts, rest, CALC_COMMON)
        if FX:
            total, monthly = calc._added(b, r["rate"])[0]
            put(f"{tag}fx", f"着地に入れる為替（続く割合{name}）", total, None, [row(f"第{p}期", v) for p, v in monthly.items()], rest, SRC_FX)
        extra = dict(zip(("deal", "stock"), calc._added(b, r["rate"])[2:]))
        for k, word in more:
            put(f"{tag}{k}", f"{word}（続く割合{name}）", extra[k][0], None, [row(f"第{p}期", v) for p, v in extra[k][1].items()], rest, SRC_RULE if k == "deal" else SRC_STOCK)
        put(f"keep.rows[{i}].landing", f"着地（続く割合{name}）", r["landing"], FORMULA["landing"], [row("締めた月の実績", b["actual"], 1, "kpi.op.actual"), row("残りの月の予算", rest_budget, 1, "calc:rest_budget"), row(f"このまま続く分（続く割合{name}）", out[f"{tag}carry"]["value"], 1, f"{tag}carry"), *fx_row(f"{tag}fx", FX and total), *(row(word, extra[k][0], 1, f"{tag}{k}") for k, word in more)], whole, CALC_COMMON, note="続く割合だけを動かした着地。数量・材料・為替は動かさないので、上振れ・下振れとは別のもの。")
        put(f"keep.rows[{i}].vs_budget", f"着地と年間予算の差（続く割合{name}）", r["vs_budget"], None, [row("着地", r["landing"], 1, f"keep.rows[{i}].landing"), row("年間予算", b["budget"], -1, "bridge.budget.budget")], whole, CALC_COMMON)
        if r["miss"] is not None:
            put(f"keep.rows[{i}].miss", f"過去の外れの平均（続く割合{name}）", r["miss"], "終わった年度のそれぞれの締めで、その時点までの数字だけから着地を作り、年間の実績との差の大きさを平均したもの",
                [row(f"{y}年度の第{m}期締め", v, None) for y in study["years"] for m, v in zip(CLOSES, trials[r["rate"]][y])], "・".join(f"{y}年度" for y in study["years"]) + f"の、第3〜11期締めの{study['count']}回", SRC_PL, "mean", "億円")
        for end in ("low", "high"):
            if r["landing"] == study["band"][end]:
                out[f"keep.band.{end}"] = out[f"keep.rows[{i}].landing"]

    # 過去の外れ
    for y, r in miss.items():
        for key, name in (("budget", "予算どおり"), ("now", "今の式"), ("common", "共通の式")):
            put(f"backtest.{y}.{key}", f"{y}年度の外れの平均（{name}）", page["backtest"][y][key], "締め月ごとの、着地と年間実績の差の大きさの平均", [row(f"第{m}期締め", v, None) for m, v in zip(CLOSES, r[key])], f"{y}年度の第3〜11期締めの9回", SRC_PL, "mean", "億円")
    # リスクと機会
    for key, (name, value, how, parts, when, source, note) in (proofs or {}).items():
        put(key, name, value, how, [row(*x) for x in parts], when, source, note=note)
    for key, x in out.items():
        if x["kind"] == "text" or not x["inputs"]:      # 言葉だけで、計算し直せない根拠は作らない
            raise ValueError(f"使った値のない根拠があります：{key}")
        _prove(key, x)
    return out


# ---------------------------------------------------------------- 会計の決まり（付録F）
SRC_RULE = "契約と計上の表（fx_table.json の contracts・booked。架空）と、売上の明細（parts.json の pvm）"
SRC_STOCK = "グループ内の在庫の表（fx_table.json の inventory。架空）と、売上の明細（parts.json の pvm）"
SIDES = (("past", "前の年度の分の直し"), ("closed", "今年度の締めた分の直し"), ("unbooked", "締めたが、まだ計上していない分"), ("future", "これから売る分"))
STOCK_SIDES = (("seller", "売る会社の側"), ("buyer", "買う会社の側"), ("elimination", "消去"), ("removed", "続く差とグループ内の為替から外した分"))
MATERIAL_BASE = {"before": ("consol", "連結の標準原価の実績（グループ内の売買の分を含む。前の分母）"), "after": ("same", "外部の売上明細の標準原価の実績（実績の円）")}


NOT_YET = "これから始まる"               # まだ始まっていない契約の状態。「未確認」には数えない


def _if_added(value: float | None) -> str:
    """着地の外の差額を、入れたとしたときの向きの言葉。value はプラスが営業利益を増やす額。None は、計算できない額。"""
    if value is None:
        return "額が出ない"
    return "ほぼ同じ" if abs(value) < 0.0005 else f"入れれば利益が{'増える' if value > 0 else '減る'}"


def _near_cases(b: dict, rows: list, source: dict) -> list:
    """[{"case", "row", "no", "entity", "customer", "currency", "near", "to_next", "up", "down"}]。契約ごとに、上振れ・基本・下振れの順。"""
    import fx
    at, moves = {r["no"]: i for i, r in enumerate(rows)}, {c: rebates.steps(source[c]["deal"]) for c in calc.CASES}
    return sorted(({**x, "row": at[x["no"]], **moves[x["case"]][x["no"]]} for x in fx.near_tiers(b)), key=lambda x: (x["row"], calc.CASES.index(x["case"])))


def _waiting_list(rows: list) -> tuple:
    """判定待ちの一覧と、額が出る契約だけの合計。rows は rebates.py の形（プラスが費用、計算できない額は None）で、向きを「プラスは利益が増える」に替える。"""
    out = [{**x, "value": v, "word": _if_added(v)} for x in rows for v in [None if x["value"] is None else -x["value"]]]
    seen = [x["value"] for x in out if x["value"] is not None]
    whole, lost = math.fsum(seen) if seen or not out else None, len(out) - len(seen)
    return out, {"value": whole, "word": _if_added(whole) if out else "なし", "missing": lost, "text": f"額が出ない契約 {lost}本" if lost else ""}


def _parts_of_landing(b: dict, case: str) -> dict:
    """そのケースの着地に入る、契約リベート（deal）と在庫の表（stock）の元。為替の部品が返す内訳のまま。切っているものは入らない。"""
    o = b["settings"]
    if not (o["rebate"] or o["cons"]):
        return {}
    volume, material, usd = calc.SHIFT[case]
    info = b["fx"].landing(calc._case_k(b, case), fx=o["fx"], rebate=o["rebate"], cons=o["cons"], volume=volume, material=material, usd=usd, detail=True)[1]
    return {**{k: info[k] for k, _, s in ADDED if o[s]}, **({"lag_rows": info["lag_rows"]} if o["cons"] else {})}


def rules(data: dict, checked: dict, b: dict, page: dict, trials: dict, plain: dict) -> tuple:
    """会計の決まりの章（page["rules"]）と、根拠を作るための元。金額は百万円、過去の外れは億円。

    deal の year_total・booked・ahead・held は、リベートの額（プラスの額）。ほかは全部、プラスが営業利益を増やす。ahead ＝ −（past ＋ closed ＋ unbooked ＋ future）。
    near_cases は、どれかのケースで段階まで1%以内に近づく契約（rows の near は基本ケースだけ）。row は rows の番号、up・down は、そのケースで段階が1つ替わったときの着地の差。
    waiting（判定待ち）は、着地に入れていない差額。value は、入れたとしたときの営業利益の変化で、word はその向きの言葉。明細が欠けて計算できない契約は value が None で、why に理由がある。
    waiting_total は、額が出る契約だけの合計。missing は額が出ない契約の数、text はその文（なければ空）。1本も額が出なければ、合計も None。
    切り替えを切っている方は None。過去の年度がなければ misses は None。"""
    source, line = {c: _parts_of_landing(b, c) for c in calc.CASES}, page["bridge"]["budget"]["基本"]
    deal, stock = (source["基本"].get(k) for k in ("deal", "stock"))
    out = {"deal": None, "stock": None}
    if deal:
        turn = lambda x: {k: -x[k] for k, _ in SIDES}  # noqa: E731     部品はプラスが費用。画面は、プラスを「利益が増える」にそろえる
        moves, rows = rebates.steps(deal), []
        for r in deal["rows"]:
            r = {**r, **turn(r), **moves[r["no"]]}
            if r["status"] == "確定":                    # 期間の全部の月が締まった契約は、段階が変わらない
                r.update(near=None, to_next=None, up=None, down=None)
            elif tuple(r["start"]) > (page["meta"]["year"], b["n"]):
                r["status"] = NOT_YET
            rows.append(r)
        waiting, total = _waiting_list(deal["waiting"])
        out["deal"] = {"diff": line["deal"], **{k: v for k, v in deal.items() if k not in ("inputs", "rows")}, **turn(deal), "rows": rows, "next_year": rebates.next_year(deal), "waiting": waiting,
                       "waiting_total": total, "near_cases": _near_cases(b, rows, source), "unjudged": sum(not r["by"] and r["status"] != NOT_YET for r in rows)}
        if not abs(math.fsum(deal[k] for k, _ in SIDES) - deal["ahead"]) <= 0.01 or not abs(deal["booked"] + deal["ahead"] - deal["year_total"]) <= 0.01:
            raise ValueError("今年度のリベートの総額が、内訳と合いません")
    if stock:
        out["stock"] = {**stock, "diff": line["stock"]}
        if not abs(math.fsum(stock[k] for k, _ in STOCK_SIDES) - line["stock"]) <= 0.01:
            raise ValueError("在庫の表で計算し直した差が、内訳と合いません")
    out["shortfall"] = shortfall.two_rates(data, page["meta"]["year"], b["n"], b["fx"]) if b["settings"]["fx"] else None
    out["material"] = {k: checked["material"] / checked["base"][base] if checked["base"][base] else 0.0 for k, (base, _) in MATERIAL_BASE.items()}
    out["misses"] = None
    if plain:
        average = lambda v: math.fsum(v) / len(v) / 100  # noqa: E731
        both = trials[calc.K_BASE]
        sides = {k: {**{y: average(v[y]) for y in plain}, "all": average([x for y in plain for x in v[y]])} for k, v in (("before", plain), ("after", both))}
        out["misses"] = {**sides, "count": sum(map(len, plain.values())), "closer": sum(_closer(plain[y], both[y]) for y in plain)}
    miss = out["misses"]
    out["weak"] = [*(("stock_guess", "no_transit", "fifo") if stock else ()), *(("miss_up",) if miss and miss["after"]["all"] - miss["before"]["all"] > 1e-9 else ()), *(("cpa",) if deal or stock else ()),
                   *(("loose_sale",) if page["loose"] and b["settings"]["loose_sale"] == "keep" else ())]
    out["order"] = calc.order(b)
    return out, source


def _closer(before: list, after: list) -> int:
    """2つの差を入れて、外れが小さくなった締めの数。"""
    return sum(x - z > 1e-6 for x, z in zip(before, after))


def after_year(data: dict, year: int) -> dict:
    """全部の月が締まった年度の、着地の外に並べる額（付録FのF4の最後）。{"total", "rows": [{"no", "value", "guess"}], "waiting", "waiting_total", "failed", "text"}。

    着地は実績なので、ここの額は足さない。value は百万円で、プラスは入れれば利益が増える。円は、第12期の実績のレートで直した参考の額。出すものがなければ、空の一覧と0。
    guess は、判定期間が翌年度まで続くので、率に翌年度の見込みを含む（まだ変わりうる）契約か。明細の検査に落ちたら、額は1つも出さず（合計は None）、failed に理由、text にその文を入れる。"""
    import fx
    o = calc.SETTINGS
    info = fx.Model(data, fx.TABLE if o["table"] is None else o["table"], year, 12, o["outlook"]).landing(calc.K_BASE, rebate=o["rebate"], cons=o["cons"], detail=True)[1]
    failed = [r["why"] for r in info["failed"]]
    if failed:
        return {"total": None, "rows": [], "waiting": [], "waiting_total": {"value": None, "word": _if_added(None), "missing": 0, "text": ""}, "failed": failed, "text": "検査に落ちたので出さない：" + "／".join(failed)}
    rows = [{"no": no, "value": -v, "guess": no in info["estimated"]} for no, v in info["after_close"] or []]
    waiting, total = _waiting_list(info["waiting"] or [])
    return tidy({"total": math.fsum(r["value"] for r in rows), "rows": rows, "waiting": waiting, "waiting_total": total, "failed": [], "text": ""})


def _band(x: float, tiers: list) -> float:
    """超えた分だけの方式で、累計 x にかかるリベートの額。"""
    return math.fsum(r * (min(x, tiers[i + 1][0] if i + 1 < len(tiers) else math.inf) - a) for i, (a, r) in enumerate(tiers) if x > a)


def _contract(x: dict, used: float, own: str) -> dict:
    """契約1本を、根拠のために、rebates.py とは別にもう一度計算する。x は rebates.charge の引数、used は計上に使った率、own は会社の通貨。

    {"months": [(年度, 期, 行, 売上, リベートの円)], "paid": {行: 計上済みの円}, "whole": 判定期間の売上, "annual": そのリベート, "sold": 計上の対象の売上, "booked": 計上済み}。円は百万円、ほかは契約の通貨の実額。"""
    c, y, n, rate = x["contract"], x["y"], x["n"], x["rate"]
    t, flat, head, tail, quarter = c["ccy"], c["method"] == "all", tuple(c["start"]), tuple(c["end"]), n // 3 * 3
    sales = sorted([(a, p, v) for a, p, v in x["past"] if a < y and head <= (a, p) <= tail] + [(y, p, x["this_year"].get(p, 0.0)) for p in range(1, 13) if head <= (y, p) <= tail])
    later = math.fsum(x["this_year"].get(p, 0.0) for p in range(1, 13) if head <= (y + 1, p) <= tail) if flat else 0.0
    months, total, new = [], 0.0, rate(y, n + 1, own)
    for a, p, v in sales:
        side = "past" if a < y else "closed" if p <= quarter else "unbooked" if p <= n else "future"
        cc = v * used if flat else _band(total + v, c["tiers"]) - _band(total, c["tiers"])
        total += v
        months.append((a, p, side, v, cc * rate(a, p, t) * (new / rate(a, p, own) if side in ("past", "closed") else 1.0) / 1e6))
    booked = [r for r in x["booked"] if head <= (r[0], r[1]) <= (y, n)]
    paid = {side: math.fsum(r[5] / rate(r[0], r[1], own) * new for r in booked if ("past" if tail[0] < y or r[0] < y else "closed") == side) / 1e6 for side in ("past", "closed")}
    whole = total + later
    return {"months": months, "paid": paid, "whole": whole, "annual": whole * used if flat else _band(whole, c["tiers"]), "sold": math.fsum(m[3] for m in months if m[2] in ("past", "closed")), "booked": math.fsum(r[6] for r in booked)}


def _added_basis(page: dict, b: dict, source: dict, put, row, P: dict, out: dict) -> None:
    """着地に足す2つの差（deal・stock）の根拠。3つのケースと、橋の同じ行。"""
    rest, common, K = P["group"]["rest"], page["landing"]["common"], calc.K_BASE
    for c in ("基本", *(c for c in calc.CASES if c != "基本")):
        info, line = source[c], page["bridge"]["budget"][c]
        if "deal" in info:
            posts = defaultdict(list)
            for x in info["deal"]["inputs"]:
                for p, v in rebates.charge(**x)["posts"].items():
                    posts[p].append(v / 1e6)
            old = [row(f"第{p}期", v + math.fsum(posts[p])) for p, v in calc._added(b, calc._case_k(b, c), *calc.SHIFT[c])[2][1].items()]
            put(f"calc:deal_old.{c}", f"会社の平均の率で、残りの月に引いていたリベート（{c}）", math.fsum(x["value"] for x in old), "契約で計算し直す前に、残りの月に引いていた額。これから売る分と、締めたがまだ計上していない分に、会社の平均の率を掛けたもの。率と実績の差が、続く差に入っていた分も含む", old, rest, CALC_COMMON)
            ahead = "rules.deal.ahead" if c == "基本" else f"calc:deal_ahead.{c}"
            if c != "基本":
                put(ahead, f"契約どおりに、これから入れるリベート（{c}）", info["deal"]["ahead"], "契約ごとに、このケースの売上で率を決め直した額の合計", [row(name, info["deal"][k]) for k, name in SIDES], rest, SRC_RULE)
            put(f"bridge.budget.{c}.deal", f"{DEAL}（{c}）", line["deal"], "今までの計算（会社の平均の率）で引いていたリベート − 契約どおりに計算したリベート。プラスでも、リベートを払わないという意味ではない", [row("会社の平均の率で、残りの月に引いていたリベート", math.fsum(x["value"] for x in old), 1, f"calc:deal_old.{c}"), row("契約どおりに、これから入れるリベート", info["deal"]["ahead"], -1, ahead)], rest, SRC_RULE, note="リベートの総額ではなく、計算のしかたを替えた差。公認会計士は未確認。")
        if "stock" in info:
            put(f"bridge.budget.{c}.stock", f"{STOCK}（{c}）", line["stock"], "売る会社の側・買う会社の側・消去を、同じ在庫の表から出し、今までの計算に入っていたグループ内の分を外した額", [row(name, info["stock"][k], 1, f"rules.stock.{k}" if c == "基本" else None) for k, name in STOCK_SIDES], rest, SRC_STOCK, note="在庫の増減の額ではない。ほとんどは、為替が効く時期と、会社ごとの予算のレートの違い。在庫の数量は仮。公認会計士は未確認。")
        for k, name, _ in ADDED:
            if k not in info:
                continue
            same = out[f"bridge.budget.{c}.{k}"]
            out[f"case_bridge.{c}.{k}"] = same
            if c != "基本":
                put(f"landing.common.{c}.{k}", f"{name}が、ケースで変わる分（{c}）", common[c][k], None, [row(f"このケースの差（{c}）", line[k], 1, f"bridge.budget.{c}.{k}"), row("基本の差", page["bridge"]["budget"]["基本"][k], -1, f"bridge.budget.基本.{k}")], rest, SRC_RULE if k == "deal" else SRC_STOCK, note=f"続く割合は{percent(calc._case_k(b, c))}（基本は{percent(K)}）。")
                continue
            out[f"rules.{k}.diff"] = same
            if page["bridge"].get("to_common"):
                out[f"bridge.to_common.{k}"] = same


def _rules_basis(data: dict, page: dict, year: int, n: int, b: dict, trials: dict, plain: dict, source: dict, put, row, P: dict) -> None:
    """会計の決まりの章の、全部の数字の根拠。契約は、月ごとの売上から、部品とは別に計算し直して確かめる。"""
    group, names = P["group"], {**page["meta"]["entities"], "ADJ": "連結だけ"}
    if page["rules"]["deal"]:
        _deal_basis(page["rules"]["deal"], data["meta"]["gfys"], b["fx"].det["booked"], page["meta"]["rebate_planned"], year, n, source["基本"]["deal"]["inputs"], put, row, group, names)
        _near_basis(page["rules"]["deal"]["near_cases"], source, put, row, names)
    if page["rules"]["stock"]:
        _stock_basis(page["rules"]["stock"], source["基本"]["lag_rows"], year, n, b, put, row, group, names)
    if page["rules"]["shortfall"]:
        _shortfall_basis(data, page["rules"]["shortfall"], year, n, b, put, row, P, names)
    used = math.fsum(r[4] for r in data["scen_m"] if r[0] in calc.ENTITIES and r[1] == year and r[2] <= n and r[3] in calc.MATERIALS)
    cost = {"before": -math.fsum(r[5] for r in data["pl"] if r[0] == "CONS" and r[1] == year and r[2] <= n and r[3] == "ACT" and r[4] == "C_STD"),
            "after": math.fsum(r[9] for r in data["pvm"] if r[0] in calc.ENTITIES and r[1] == year and r[2] <= n and r[5] == "ACT" and r[4][0] == r[0][0])}
    for key, word in (("before", "前の分母"), ("after", "今の分母")):
        put(f"rules.material.{key}", f"材料の割合（{word}）", page["rules"]["material"][key] * 100, "標準原価のうち、材料が占める割合。残りの月の材料費は、予算の標準原価にこの割合を掛けて出す" + ("" if b["settings"]["material_base"] == MATERIAL_BASE[key][0] else "。この割合は、今の計算には使っていない"),
            [row("材料7区分の使用額", used, None), row(MATERIAL_BASE[key][1], cost[key], None)] if cost[key] else [row("標準原価の実績がない", 0.0, 1, None, "%")], group["closed"], "材料の使用額の表（parts.json の scen_m）と、" + (SRC_DEAL if key == "after" else SRC_PL), "ratio" if cost[key] else "sum", "%", "材料の使用額は、元の仕訳とまだ照合していない。")
    M = page["rules"]["misses"]
    if M:
        span = lambda ys: "・".join(f"{y}年度" for y in ys) + f"の、第3〜11期締めの{len(ys) * len(CLOSES)}回"  # noqa: E731
        both = trials[calc.K_BASE]
        for side, table, word in (("before", plain, "2つの差を入れる前"), ("after", both, "2つの差を入れた後")):
            for y in (*plain, "all"):
                years = list(plain) if y == "all" else [y]
                put(f"rules.misses.{side}.{y}", f"過去の外れの平均（{word}{'' if y == 'all' else f'、{y}年度'}）", M[side][y], "終わった年度のそれぞれの締めで、その時点までの数字だけから着地を作り、年間の実績との差の大きさを平均したもの", [row(f"{z}年度の第{q}期締め", v, None) for z in years for q, v in zip(CLOSES, table[z])], span(years), SRC_PL + "と、fx_table.json", "mean", "億円")
        put("rules.misses.count", "比べた締めの数", M["count"], None, [row(f"{y}年度", len(plain[y]), 1, None, "回") for y in plain], span(list(plain)), SRC_PL, unit="回")
        put("rules.misses.closer", "2つの差を入れて、実績に近づいた締めの数", M["closer"], None, [row(f"{y}年度", _closer(plain[y], both[y]), 1, None, "回") for y in plain], span(list(plain)), SRC_PL, unit="回")


def _deal_basis(D, data_first, booked, planned, year, n, inputs, put, row, group, names) -> None:
    """契約リベートの根拠。契約ごと → 行ごと → 月ごとに下りる。"""
    import fx
    seen = {x["contract"]["no"]: x for x in inputs}
    got, money = {no: rebates.charge(**x) for no, x in seen.items()}, {"JPY": "円", **CURRENCY}
    none = lambda text, unit="百万円", zero=0.0: [row(text, zero, 1, None, unit)]  # noqa: E731
    for i, r in enumerate(D["rows"]):
        no, x, at, unit, flat = r["no"], seen[r["no"]], f"rules.deal.rows[{i}]", money.get(r["currency"], r["currency"]), r["method"] == "all"
        z, who, back = _contract(x, r["used_rate"], fx.CCY[r["entity"]]), f"{names[r['entity']]}・取引先 {r['customer']}（契約 {no}）", got[no]["held_yen"] != 0      # back＝判定の記録がないので、戻さなかった契約
        term = f"{r['start'][0]}年度第{r['start'][1]}期〜{r['end'][0]}年度第{r['end'][1]}期"
        steps = "段階の表は、" + "、".join(f"{a:,}{unit}以上が{v * 100:.3f}%" for a, v in x["contract"]["tiers"]) + ("。届いた段階の率を、全部の売上に掛ける。" if flat else "。段階を超えた分だけに、上の率を掛ける。")
        kept = z["booked"] if flat else z["booked"] + math.fsum(got[no]["lines"][k]["cc"] for k in ("unbooked", "ahead"))      # 戻さなかった契約の、計上に使った額
        for key, name, top, base, words in (("rate", "見込みどおりの率", z["whole"] * r["rate"] if flat else z["annual"], z["whole"], ("判定期間のリベート", "判定期間の売上の見込み")),
                                            ("used_rate", "計上に使った率", *((kept, z["sold"] if flat else z["whole"], ("計上済みのリベート" if flat else "計上済みと、これから入れるリベート", "計上の対象の売上" if flat else "判定期間の売上の見込み")) if back else (z["annual"], z["whole"], ("判定期間のリベート", "判定期間の売上の見込み"))))):
            put(f"{at}.{key}", f"{name}：{who}", r[key] * 100, "判定期間の全体の売上の見込みを、契約の段階の表に当てて決める。翌年度の売上は、今年度の同じ期と同じとみなす" + ("。判定の記録がないので、計上済みの率のままにした" if back and key == "used_rate" else ""),
                [row(words[0], top / 1e6, None, None, "百万" + unit), row(words[1], base / 1e6, None, None, "百万" + unit)] if base else none("売上がないので、いちばん下の段階の率", "%", r[key] * 100), term, SRC_RULE, "ratio" if base else "sum", "%", steps)
        for key, name in SIDES:
            months = [row(f"{a}年度第{p}期の売上にかかるリベート", yen, 1 if key in ("past", "closed") else -1) for a, p, side, _, yen in z["months"] if side == key]
            if key in ("past", "closed"):
                due = math.fsum(q["value"] for q in months)
                if months and not back:
                    put(f"calc:deal.{no}.{key}", f"契約どおりのリベート（{name}）：{who}", due, "月ごとの売上 × 率。売ったときのレートで会社の通貨にし、締めていない最初の月のレートで円にする", months, term, SRC_RULE, note=steps)
                lines = none("判定の記録がないので、直しは着地に入れない") if back else [*([row("契約どおりのリベート", due, -1, f"calc:deal.{no}.{key}")] if months else []), *([row("計上済みのリベート（" + ("帳簿がない年度を、予算の売上から推計した額" if key == "past" and r["start"][0] < min(data_first) else "帳簿の額") + "）", z["paid"][key])] if months or z["paid"][key] else [])]
                put(f"{at}.{key}", f"{name}：{who}", r[key], "計上済みのリベート − 契約どおりのリベート。プラスは、計上しすぎの戻しで、利益が増える。締めていない最初の月に、まとめて入れる", lines or none("当てはまる月の売上がない"), term, SRC_RULE)
            else:
                put(f"{at}.{key}", f"{name}：{who}", r[key], "月ごとの売上 × 率。リベートは利益を減らすので、マイナスで書く。売った月のレートで円にし、四半期の末に入れる", months or none("当てはまる月の売上がない"), term, SRC_RULE, note=steps)
        for j, a in enumerate(r["near"] or []):
            put(f"{at}.near[{j}]", f"売上の見込みが1%以内に近づいている段階：{who}", a, None, [row("契約の段階の金額", a, 1, None, unit)], term, SRC_RULE, unit=unit)
        if r["to_next"] is not None:
            put(f"{at}.to_next", f"次の段階までの残りの売上：{who}", r["to_next"], None, [row("次の段階の金額", next(a for a, _ in x["contract"]["tiers"] if a > z["whole"] + 1e-3), 1, None, unit), row("判定期間の売上の見込み", z["whole"], -1, None, unit)], term, SRC_RULE, unit=unit)
        now = -math.fsum(r[k] for k, _ in SIDES)
        for key, word in (("up", "1段上"), ("down", "1段下")):
            if r[key] is not None:
                put(f"{at}.{key}", f"率が{word}に変わったときの、着地の差：{who}", r[key], "いまの段階でのリベート − 率を替えて全部を計算し直したリベート。プラスは、営業利益が増える", [row("いまの段階での、これから入れるリベート", now), row(f"{word}の率で計算し直したリベート", now - r[key], -1)], term, SRC_RULE, note=steps)
    for key, name in SIDES:
        put(f"rules.deal.{key}", f"リベート：{name}", D[key], "契約ごとの額の合計。プラスは、利益が増える", [row(f"{names[r['entity']]}・取引先 {r['customer']}（{r['no']}）", r[key], 1, f"rules.deal.rows[{i}].{key}") for i, r in enumerate(D["rows"])] or none("計算する契約がない"), group["rest"], SRC_RULE)
    put("rules.deal.ahead", "これから入れるリベート（契約どおり）", D["ahead"], "4つの行の合計の、プラスとマイナスを反対にした額（リベートの額なので、プラスで書く）", [row(name, D[k], -1, f"rules.deal.{k}") for k, name in SIDES], group["rest"], SRC_RULE)
    put("rules.deal.booked", "計上済みのリベート（今年度の締めた月）", D["booked"], "計上の明細の、値引・リベートの額（プラスの額）。会社ごと。損益の実績とは、会社と月ごとに1,000円以内で合うことを確かめている", [row(names[e], math.fsum(r[5] for r in booked if r[2] == e and r[0] == year and r[1] <= n) / 1e6) for e in calc.ENTITIES], group["closed"], SRC_RULE)
    put("rules.deal.year_total", "今年度のリベートの総額", D["year_total"], "計上済み ＋ これから入れる分", [row("計上済み", D["booked"], 1, "rules.deal.booked"), row("これから入れる分", D["ahead"], 1, "rules.deal.ahead")], group["year"], SRC_RULE, note=None if planned else "予算にリベートは入っていない。")
    put("rules.deal.held", "まだ戻していないリベート（未確認。着地に入れていない）", D["held"], "判定の記録がないので戻さなかった額。記録があるとした場合との、着地の差", [row(f"契約 {no}", v["held_yen"] / 1e6) for no, v in got.items() if v["held_yen"]] or none("当てはまる契約がない"), group["rest"], SRC_RULE)
    for key, side, word in (("gap_past", "past", "前の年度の分"), ("gap_this", "closed", "今年度の分")):
        parts = []
        for no, x in seen.items():
            c, mine = x["contract"], got[no]["lines"][side]
            if c["ccy"] != fx.CCY[c["entity"]] and (mine["cc"] or mine["yen"]):
                parts += [row(f"契約 {no}：売ったときのレート", mine["yen"] / 1e6), row(f"契約 {no}：直した月のレート", mine["cc"] * x["rate"](year, n + 1, c["ccy"]) / 1e6, -1)]
        put(f"rules.deal.{key}", f"外貨のリベートの直しの、2つの方法の差（{word}）", D[key], "売ったときのレートで計算した額 − 直した月のレートで計算した額。プラスは、直した月のレートの方が営業利益が大きい。着地には入れていない", parts or none("当てはまる契約がない"), group["rest"], SRC_RULE, note="会計の基準に直接の定めは見つかっておらず、解釈で選んだ方法。公認会計士は未確認。")
    total, once = D["waiting_total"], "前の年度まで"
    for i, x in enumerate(D["waiting"]):                # 額が出ない契約（None）は、put が何も作らない
        put(f"rules.deal.waiting[{i}].value", f"判定待ちの差額：契約 {x['no']}（着地には入れていない）", x["value"], "計上済みのリベートから、契約どおりのリベートを引いた残り。プラスは、入れれば利益が増える", [row("計上済みの額と、契約どおりの額の差", x["value"])], once, SRC_RULE, note=f"{x['word']}。{x['why']}。")
    put("rules.deal.waiting_total.value", "判定待ちの差額の合計（着地には入れていない）", total["value"], "契約ごとの額の合計。プラスは、入れれば利益が増える" + (f"。{total['text']}は、足していない" if total["missing"] else ""), [row(f"契約 {x['no']}", x["value"], 1, f"rules.deal.waiting[{i}].value") for i, x in enumerate(D["waiting"]) if x["value"] is not None] or none("判定待ちの契約がない"), once, SRC_RULE, note=total["word"] + "。")
    put("rules.deal.waiting_total.missing", "判定待ちのうち、額が出ない契約の数（合計に足していない）", total["missing"], None, [row(f"契約 {x['no']}", 1, 1, None, "本") for x in D["waiting"] if x["value"] is None] or none("当てはまる契約がない", "本", 0), once, SRC_RULE, unit="本")
    for key, word in (("low", "0.9倍"), ("high", "1.1倍")):
        put(f"rules.deal.next_year.{key}", f"翌年度の売上の見込みを{word}にしたときの、着地の差", D["next_year"][key], "いまの見込みでのリベート − 見込みを替えて計算し直したリベート。プラスは、営業利益が増える", [row("いまの見込みでの、これから入れるリベート", D["ahead"], 1, "rules.deal.ahead"), row(f"翌年度の見込みを{word}にして計算し直したリベート", D["ahead"] - D["next_year"][key], -1)], group["rest"], SRC_RULE)
    put("rules.deal.unjudged", "判定の記録がない契約の数", D["unjudged"], None, [row(f"契約 {r['no']}", 1, 1, None, "本") for r in D["rows"] if not r["by"] and r["status"] != NOT_YET] or none("当てはまる契約がない", "本", 0), group["rest"], SRC_RULE, unit="本")


def _near_basis(rows, source, put, row, names) -> None:
    """どれかのケースで段階に近づく契約の根拠。売上の見込みは、そのケースのもの。"""
    import fx
    money = {"JPY": "円", **CURRENCY}
    for i, r in enumerate(rows):
        deal = source[r["case"]]["deal"]
        x, mine = next(x for x in deal["inputs"] if x["contract"]["no"] == r["no"]), next(x for x in deal["rows"] if x["no"] == r["no"])
        c, unit, at = x["contract"], money.get(r["currency"], r["currency"]), f"rules.deal.near_cases[{i}]"
        who, whole = f"{names[r['entity']]}・取引先 {r['customer']}（契約 {r['no']}、{r['case']}ケース）", _contract(x, mine["used_rate"], fx.CCY[r["entity"]])["whole"]
        term, now = f"{c['start'][0]}年度第{c['start'][1]}期〜{c['end'][0]}年度第{c['end'][1]}期", math.fsum(mine[k] for k, _ in SIDES)
        for j, a in enumerate(r["near"]):
            put(f"{at}.near[{j}]", f"売上の見込みが1%以内に近づいている段階：{who}", a, None, [row("契約の段階の金額", a, 1, None, unit)], term, SRC_RULE, unit=unit, note=f"このケースの、判定期間の売上の見込みは{whole:,.0f}{unit}。")
        if r["to_next"] is not None:
            put(f"{at}.to_next", f"次の段階までの残りの売上：{who}", r["to_next"], None, [row("次の段階の金額", next(a for a, _ in c["tiers"] if a > whole + 1e-3), 1, None, unit), row("判定期間の売上の見込み", whole, -1, None, unit)], term, SRC_RULE, unit=unit)
        for key, word in (("up", "1段上"), ("down", "1段下")):
            if r[key] is not None:
                put(f"{at}.{key}", f"率が{word}に変わったときの、着地の差：{who}", r[key], "いまの段階でのリベート − 率を替えて全部を計算し直したリベート。プラスは、営業利益が増える", [row("いまの段階での、これから入れるリベート", now), row(f"{word}の率で計算し直したリベート", now - r[key], -1)], term, SRC_RULE)


def _stock_basis(T, lag, year, n, b, put, row, group, names) -> None:
    """在庫の表の根拠。月ごとの、受け入れ・払い出し・残る利益まで下りる。"""
    import fx
    m, o, own, K = b["fx"], b["settings"], fx.CCY, calc.K_BASE
    F, buyers, plan, before = lambda e, c, p: m.F(e, c, o["fx"], 0.0, p), m.det["buyers"], defaultdict(list), T["opening"]  # noqa: E731
    inside = [z for z in m.rows if m.traded(z) and z[5] == "PLN" and z[2] > n]
    for z in inside:
        e, w, p = z[0], buyers[z[4]], z[2]
        plan["seller", p].append((z[7] - z[9]) / m.B(e, own[e]) * F(e, own[e], p))
        plan["buyer", p].append((m.bought(z) - z[9] / m.B(w, own[w])) * F(w, own[w], p))
    for i, x in enumerate(T["by_month"]):
        p, at = x["period"], f"rules.stock.by_month[{i}]"
        sell, buy, start = math.fsum(plan["seller", p]), math.fsum(plan["buyer", p]), row("月初に残る内部の利益", before, 1, "rules.stock.opening" if i == 0 else f"rules.stock.by_month[{i - 1}].balance")
        taken = x["seller"] + sell                      # 受け入れた分の内部の利益
        put(f"{at}.seller", f"売る会社の側：第{p}期", x["seller"], "受け入れた部品の（内部の売価 − 原価）− 予算の内部の利益。円の額は、受け入れた月のレートで固定する", [row("受け入れた部品の、内部の利益", taken), row("予算の内部の利益（見通しのレート）", sell, -1)], f"第{p}期", SRC_STOCK)
        put(f"{at}.buyer", f"買う会社の側：第{p}期", x["buyer"], "予算の分 −（払い出した部品の、内部の売価と原価の差）。買う会社の通貨で計算して円にする", [row("予算の、内部の売価と原価の差", buy), row("払い出した部品の、内部の売価と原価の差", buy - x["buyer"], -1)], f"第{p}期", SRC_STOCK)
        put(f"{at}.elimination", f"消去：第{p}期", x["elimination"], "月初に残る内部の利益 − 月末に残る内部の利益", [start, row("月末に残る内部の利益", x["balance"], -1, f"{at}.balance")], f"第{p}期", SRC_STOCK)
        put(f"{at}.balance", f"月末に残る内部の利益：第{p}期", x["balance"], "月初に残る利益 ＋ 受け入れた分 − 払い出した分。部品・仕掛品・製品の3段階を、平均で移す", [start, row("受け入れた分の内部の利益", taken), row("払い出した分の内部の利益", taken + x["elimination"], -1)], f"第{p}期末", SRC_STOCK, note="在庫の数量は仮。輸送中の在庫は含まない。")
        before = x["balance"]
    held = defaultdict(list)
    for q in m.det["inventory"]:
        if (q["year"], q["period"]) == (year, n):
            for key, s in q["series"].items():
                e, customer, _ = key.split("|")
                held[e, buyers[customer]] += [(v[1] - v[2]) / 1e6 for v in s["end"].values()]
    put("rules.stock.opening", "はじめに残る内部の利益（締めた月の末）", T["opening"], "在庫に残っている部品の（内部の売価 − 原価）。売る会社と買う会社の組ごと", [row(f"{names[e]}→{names[w]}", math.fsum(v)) for (e, w), v in sorted(held.items())] or [row("グループ内の在庫がない", 0.0)], f"第{n}期末", SRC_STOCK)
    put("rules.stock.closing", "終わりに残る内部の利益（年度の末）", T["closing"], "はじめに残る内部の利益 − 残りの月の消去", [row("はじめに残る内部の利益", T["opening"], 1, "rules.stock.opening"), row("残りの月の消去", T["elimination"], -1, "rules.stock.elimination")], "第12期末", SRC_STOCK)
    for key, name in STOCK_SIDES[:3]:
        put(f"rules.stock.{key}", f"グループ内の在庫：{name}", T[key], "残りの月の合計", [row(f"第{x['period']}期", x[key], 1, f"rules.stock.by_month[{i}].{key}") for i, x in enumerate(T["by_month"])], group["rest"], SRC_STOCK)
    (off, off_), (on, on_) = (m.other(o["fx"], o["rebate"], cons) for cons in (False, True))
    gone = [row(f"続く差から外した分：{names[e]}", (on[e] - off[e]) / n * K * math.fsum(F(e, own[e], p) for p in m.rest)) for e in calc.ENTITIES] + [row("続く差から外した分：連結だけ", (on_ - off_) / n * K * len(m.rest))]
    moved = []
    for z in inside if o["fx"] else ():                 # 今までの計算に入っていた、残りの月のグループ内の売買の為替
        e, w, p = z[0], buyers[z[4]], z[2]
        t = m.tx(e, z[4])
        moved += [z[7] / m.B(e, t) * F(e, t, p), -z[7] / m.B(e, own[e]) * F(e, own[e], p), -z[7] / m.B(e, t) * F(w, t, p), m.bought(z) * F(w, own[w], p)]
    put("rules.stock.removed", "続く差とグループ内の為替から外した分", T["removed"], "在庫の表で計算し直すので、今までの計算に入っていたグループ内の売買の分を、二重にならないように外す", [*gone, row("残りの月の、グループ内の売買の為替", math.fsum(moved), -1)], group["rest"], SRC_STOCK)
    put("rules.stock.lag", "決算の月のずれの差（上の額に、もう入っている）", T["lag"], "受け入れの数量 × 内部の売価 ×（売る会社のレート − 買う会社のレート）を、残りの月で足した額。説明のための内訳で、着地にもう一度足さない", [row(f"第{x['period']}期　{names[x['entity']]}→{names[x['partner']]}・製品{x['product']}（{x['quantity']:,.1f}個 × {x['price']:,.2f}{x['currency']} ×（{x['seller_rate']:.4f} − {x['buyer_rate']:.4f}））", x["quantity"] * x["price"] * (x["seller_rate"] - x["buyer_rate"]) / 1e6) for x in lag if abs(x["value"]) > 1e-12] or [row("レートの差が出る受け入れがない", 0.0)], group["rest"], SRC_STOCK, note="中国・メキシコは、決算が3か月早い。")


def _shortfall_basis(data, S, year, n, b, put, row, P, names) -> None:
    """売価の不足額の根拠。2通りのレートで、月ごとに下りる。"""
    months = shortfall.by_month(data, year, n, b["fx"])
    sides = (("budget", "予算のレート"), ("outlook", "見通しのレート"))
    for i, r in enumerate(S["rows"]):
        e, c = r["entity"], r["customer"]
        lines = months.get((e, c)) or []
        several = len({x["currency"] for x in lines}) > 1      # 製品で通貨が違う取引先だけ、行に通貨を書く
        for key, word in sides:
            put(f"rules.shortfall.rows[{i}].{key}", f"売価の不足（{word}）：{names[e]}・取引先 {c}", r[key], "これから交渉できる月の、不足している額 − もらいすぎの額。マイナスは、不足がない" + ("。予算のレートの額を取引の通貨に直し、見通しのレートで円にする" if key == "outlook" else ""),
                [row(f"第{x['period']}期" + (f"（{x['currency']}）" if several else ""), x[key]) for x in lines] or [row("これから交渉できる月がない", 0.0)], P["by"][e]["future"], SRC_DEAL + ("と、" + SRC_FX if key == "outlook" else ""))
    for key, word in sides:
        put(f"rules.shortfall.{key}", f"売価の不足の合計（{word}）", S[key], "不足がある取引先だけの合計。もらいすぎの取引先とは、差し引かない", [row(f"{names[r['entity']]}・取引先 {r['customer']}", r[key], 1, f"rules.shortfall.rows[{i}].{key}") for i, r in enumerate(S["rows"]) if r[key] > 0] or [row("不足がある取引先がない", 0.0)], P["group"]["rest"], SRC_DEAL)
    put("rules.shortfall.differs", "レートで結論が変わる取引先の数", S["differs"], None, [row(f"{names[r['entity']]}・取引先 {r['customer']}", 1, 1, None, "社") for r in S["rows"] if r["differs"]] or [row("当てはまる取引先がない", 0, 1, None, "社")], P["group"]["rest"], SRC_DEAL, unit="社")


def _fx_basis(page, n, put, row, P, firms, out) -> None:
    """着地に入れた為替の根拠。基本ケースは会社ごと → 要因ごとに下り、上振れ・下振れは、基本との差に分ける。"""
    F, names, rest = page["fx_in"], {**page["meta"]["entities"], "ADJ": "連結だけ"}, P["group"]["rest"]
    order = lambda x: [*CURRENCY].index(x[0]) if x[0] in CURRENCY else 9  # noqa: E731     ドル、元、ペソの順
    yen2 = lambda v: Decimal(f"{v:.12g}").quantize(Decimal("0.01"), ROUND_HALF_UP)  # noqa: E731     画面と同じ丸め方：掛け算で残る小数のごみを落とし、ちょうど半分は切り上げる
    used = "、".join(f"1{F['currency_names'].get(c, c)}＝{yen2(x['rate'])}円{'（仮）' if x['estimated'] else ''}" for c, x in sorted(F["rates"].items(), key=order))
    more = [(k, name) for k, name, _ in ADDED if page["rules"][k]]
    how = f"使ったレート：{used}。{F['label']}。{F['checked_text']}" if used else f"見通しのレートは、{F['label']}。"
    past = sorted({w["past"] for w in F["words"].values()} - {"なし"})
    keep_past = f"過ぎた月（中国・メキシコの{past[0]}）は実際のレートのままで、ケースでも変わらない。" if past else ""

    def case_how(c):
        """基準のレートと、ケースを当てたあとのレートを並べる。"""
        x = F["case_rates"][c]
        if not x["move"]:
            return how
        if not used:
            return f"{how}{c}は、これを{abs(x['move']) * 100:g}%の{'円安' if x['move'] > 0 else '円高'}にする。{keep_past}"
        after = "、".join(f"1{F['currency_names'].get(k, k)}＝{yen2(v)}円" for k, v in sorted(x["rates"].items(), key=order))
        return f"基準のレート（基本ケース）：{used}。{F['label']}。{c}は、これを{abs(x['move']) * 100:g}%の{'円安' if x['move'] > 0 else '円高'}にしたレート：{after}。{keep_past}{F['checked_text']}"
    for e, value in F["by"].items():
        put(f"fx_in.by.{e}", f"着地に入れた為替：{names[e]}", value, None, [row(F["part_names"][k], v[e], 1, f"fx_in.part.{k}.{e}") for k, v in F["parts"].items()], rest, SRC_FX, note=None if e == "ADJ" else "費用は会社の通貨とみなしている。材料の元の通貨は未確認。為替予約は含まない。")
    for c, x in F["rates"].items():                     # 為替レートの事実カードを押したときの根拠
        when = "会社が決めた率" if x["source"] == "company" else f"市場の{x['month'][0]}年{x['month'][1]}月の月平均{'（仮）' if x['estimated'] else ''}"
        put(f"fx_in.rates.{c}.rate", f"着地に使ったレート：1{F['currency_names'].get(c, c)}", x["rate"], None, [row(when, x["rate"], 1, None, "円")], rest, "為替の表（fx_table.json。架空）", unit="円", note=F["label"] + "。")
    # 会社×要因の1ますずつ。ますの額＝使った値の行の合計、1行＝通貨の額 ×（後のレート − 前のレート）× 円に直すレート × 倍率
    titles = {**F["part_names"], **{f"tx_{k}": v for k, v in F["tx_split_names"].items()}}
    for k, firms_ in F["evidence"].items():
        for e, x in firms_.items():
            lines = []
            for i, q in enumerate(x["pieces"]):
                unit, tag = {**CURRENCY, "JPY": "円"}.get(q["currency"], q["currency"]), f"calc:fx:{k}.{e}.{i}"
                put(tag, f"{names[e]}・{titles[k]}：{q['name']}", q["value"], None, [row(f"対象の額（{unit}）", q["amount"], None, None, "百万" + unit), row(f"レートの差（{q['before']:.6g} → {q['after']:.6g}。{q['per']}）", q["after"] - q["before"], None, None, ""),
                    row("円に直すレート", q["yen"], None, None, "円"), row("倍率（続けない分は −残りの月数÷締めた月数×続く割合）", q["times"], None, None, "倍")], q["month"] or rest, SRC_FX, "product")
                lines.append(row(q["name"] + (f"（{q['month']}）" if q["month"] else ""), q["value"], 1, tag))
            put(f"fx_in.part.{k}.{e}", f"{names[e]}：{titles[k]}", x["value"], x["formula"], lines or [row("この要因に当たる額", 0.0)], rest, x["source"])
    W = F["why"]
    if W:
        put("fx_in.why.rest", f"{names[W['entity']]}：そのほかの分", W["rest"], None, [row(F["part_names"][k], v[W["entity"]], 1, f"fx_in.part.{k}.{W['entity']}") for k, v in F["parts"].items() if k not in ("tx", "tr")], rest, SRC_FX)
    for part, total, words, word in (("parts", "part_total", F["part_names"], "要因"), ("currency", "currency_total", F["currency_names"], "通貨")):
        for k, x in F[part].items():
            put(f"fx_in.{total}.{k}", f"着地に入れた為替（{word}）：{words[k]}", F[total][k], None, [row(names[e], v, 1, f"fx_in.part.{k}.{e}" if part == "parts" else None) for e, v in x.items()], rest, SRC_FX)
    for c in ("基本", *(c for c in calc.CASES if c != "基本")):
        inputs = [row(names[e], v, 1, f"fx_in.by.{e}") for e, v in F["by"].items()] if c == "基本" else [row("基本の為替", F["total"]["基本"], 1, "fx_in.total.基本"), row("レートを動かした分", F["shift"][c]), row("続く割合・数量・材料が変わって、為替も変わる分", F["mix"][c])]
        put(f"fx_in.total.{c}", f"着地に入れた為替（{c}）", F["total"][c], None, inputs, rest, SRC_FX, note=case_how(c) + ("" if not more else TWO_KINDS))
        out[f"bridge.budget.{c}.fx"] = out[f"fx_in.total.{c}"]
        put(f"fx_in.before.{c}", f"為替を入れる前の着地（{c}）", F["before"][c], None, [row("着地", F["after"][c], 1, f"landing.common.{c}.landing"), row("着地に入れた為替", F["total"][c], -1, f"fx_in.total.{c}"), *(row(name, page["bridge"]["budget"][c][k], -1, f"bridge.budget.{c}.{k}") for k, name in more)], P["group"]["year"], CALC_COMMON,
            note="予算のレートのまま計算した着地。" + (f"{'と'.join(f'「{name}」' for _, name in more)}も入れていない。入れる前 ＋ 為替 ＋ {len(more)}つの差 ＝ 着地。" if more else ""))
    for key, value in F["sensitivity"].items():
        put(f"fx_in.sensitivity.{key}", {"yen": "1ドルが1円の円安になり、元・ペソも円に対して同じ割合で動くときの、着地の変化", "peso": "1ドルが1ペソのペソ安になったときの、着地の変化"}[key], value, None, [row(INSIDE if e == "ADJ" else names[e], v) for e, v in F["sensitivity_by"][key].items()], rest, SRC_FX,
            note={"yen": "元・ペソの、ドルに対する率はそのまま。", "peso": "円とドルの率はそのまま。"}[key] + "過ぎた月は動かさない。" + (TWO_KINDS if more else ""))
    for key, x in out.items():                          # 会社・要因・通貨ごとの中身は、どのケースを選んでも基本ケースの額
        if key.startswith(("fx_in.by.", "fx_in.part", "fx_in.currency_total.", "fx_in.sensitivity.", "fx_in.why.", "calc:fx:")):
            x["name"] += "（基本ケース）"
    if F["miss"]:
        apart = "。リベートと在庫の計算し直しは、入れていない" if more else ""
        for side, word in (("before", "為替を入れる前" + apart), ("after", "為替を入れた後" + apart), *([("landing", "今の着地")] if "landing" in F["miss"] else [])):
            for y, x in F["miss"][side].items():
                rows = [(z, m, r) for z, v in firms.items() if y in (z, "all") for m, r in zip(CLOSES, v[side])]
                tag, span = f"fx_in.miss.{side}.{y}.", f"{'・'.join(firms) if y == 'all' else y}年度の、第3〜11期締めの{len(rows)}回"
                put(tag + "whole", f"過去の外れ：連結全体（{word}）", x["whole"], None, [row(f"{z}年度の第{m}期締め", abs(math.fsum(r.values())), None) for z, m, r in rows], span, SRC_PL + "と、" + SRC_FX, "mean", "億円")
                put(tag + "each", f"過去の外れ：会社ごとの大きさの合計（{word}）", x["each"], None, [row(f"{z}年度の第{m}期締め", math.fsum(map(abs, r.values())), None) for z, m, r in rows], span, SRC_PL + "と、" + SRC_FX, "mean", "億円", note="4社と、連結だけの分。プラスとマイナスを打ち消さずに足した。")
                put(tag + "offset", f"会社どうしの打ち消しで消えた割合（{word}）", x["offset"], None, [row("打ち消し合って消えた額", x["each"] - x["whole"], None, None, "億円"), row("会社ごとの大きさの合計", x["each"], None, tag + "each", "億円")], span, SRC_FX, "ratio", "%")


def _talks_basis(page, n, b, put, row, P, out) -> None:
    """価格の再交渉の根拠。値上げで増える売上から、契約で計算し直したリベートの差を引く（付録FのF7）。"""
    t, names, whole = page["talks"], page["meta"]["entities"], P["group"]["year"]
    source, late = f"{SRC_DEAL}と、{SRC_RULE.split('と、')[0]}", t["late_rows"]
    deals = {(e, c): (gross, cost) for e, c, gross, cost, *_ in t["by_deal"]}
    at = {(e, c): i for i, (e, c, *_) in enumerate(t["by_deal"])}
    paid, contract = {(e, c): (old, new) for e, c, old, new in t["rebates"]}, t["rebate_method"] == "contract"
    who = lambda e, c: f"{names[e]}・取引先 {c}"  # noqa: E731
    recover = percent(t["recover"])
    for i, ((e, c, value), (_, _, short, _)) in enumerate(zip(t["by_customer"], t["parts"])):
        (gross, cost), have = deals[e, c], P["by"].get(e, {}).get("future") != "なし"
        when = f"現地{t['start_month']}月から（{P['by'][e]['future']}）" if have else f"対象の月がない（残りの{P['by'][e]['passed']}は、もう過ぎた）"
        put(f"calc:talks.{c}.back", f"値上げで増える売上：{who(e, c)}（未合意）", gross, None, [row("これから交渉できる期間の売価不足（0より小さければ0）", max(0.0, short), None), row("取り戻す割合（仮定）", t["recover"], None, None, "割合")], when, SRC_DEAL, "product",
            note="売価の不足は、基本ケースで残る分。予算より高く売れている製品があれば、同じ取引先の中で差し引く。" + ("差し引くと不足がないため、効果は0。" if short <= 0 else ""))
        old, new = paid.get((e, c), (0.0, cost))
        put(f"calc:talks.{c}.cut", f"値上げで増えるリベート：{who(e, c)}", cost, ("値上げ後の売上で、契約の段階から計算し直したリベート − 値上げ前のリベート。どちらも、着地に入る分。契約の通貨で計算し、予算のレートで円にする" if contract else "（値上げ後 − 値上げ前）の売上 × 会社の平均の率。リベートを契約で計算しない設定のため"), [row("値上げ後の、着地に入るリベート", new), row("値上げ前の、着地に入るリベート", old, -1)], when, source,
            note="" if not contract else "売上が増えて段階が変わると、率は、契約の期間の全部の売上に効く。" + ("この取引先は、段階が変わる。" if t["by_deal"][at[e, c]][5] else ""))
        put(f"talks.by_customer[{i}][2]", f"価格の再交渉の効果：{who(e, c)}（未合意）", value, "値上げで増える売上 −（値上げ後の、着地に入るリベート − 値上げ前の、着地に入るリベート）", [row("値上げで増える売上", gross, 1, f"calc:talks.{c}.back"), row("値上げで増えるリベート（契約で計算し直した差）", cost, -1, f"calc:talks.{c}.cut")], when, source,
            note="段階を超えてリベートが増え、効果がマイナスになる。" if value < 0 else None)
        for k, key in ((2, f"calc:talks.{c}.back"), (3, f"calc:talks.{c}.cut"), (4, f"talks.by_customer[{i}][2]")):
            out[f"talks.by_deal[{at[e, c]}][{k}]"] = out[key]
    first = f"これから交渉できる期間の売価不足は、残りの月のうち現地{t['start_month']}月より前（中国・メキシコの{P['by']['3000']['passed']}）を除く、基本ケースで残る分。"
    firms = [e for e in calc.ENTITIES if any(r[0] == e for r in t["by_customer"])]
    open_ = [e for e in calc.ENTITIES if P["by"][e]["future"] != "なし"]      # これから交渉できる月が残っている会社。第9期より後の締めでは、中国・メキシコは入らない
    start = f"{'4社とも' if len(open_) == len(calc.ENTITIES) else '・'.join(names[e] for e in open_) + 'は'}現地{t['start_month']}月から、年度の終わりまで" + ("" if len(open_) == len(calc.ENTITIES) else f"（{'・'.join(names[e] for e in calc.ENTITIES if e not in open_)}は、残りの月がもう過ぎたので、対象の月がない）")
    only = (page["rules"]["shortfall"] or {}).get("outlook_only") or []
    put("talks.effect", "価格の再交渉の効果（未合意の試算）", t["effect"], f"取引先ごとの「値上げで増える売上（これから交渉できる期間の売価不足の{recover}。中国・メキシコは{P['by']['3000']['passed']}を除く）− 値上げで増えるリベート」の合計。不足がない取引先は0", [row(who(*r[:2]), r[2], 1, f"talks.by_customer[{i}][2]") for i, r in enumerate(t["by_customer"])], start, source,
        note="全取引先と合意した場合の仮定。金額は、予算のレートの円。リベートは、取引先ごとの契約（架空）で計算し直した。交渉にかかる費用は0としている。着地には足していない。" + (f"見通しのレートだけで不足になる取引先（{'、'.join(who(e, c) for e, c in only)}）は、入っていない。" if only else ""))
    put("talks.deal_cost", "値上げで増えるリベートの合計", t["deal_cost"], "契約で計算し直した、値上げ後 − 値上げ前のリベート。プラスは費用", [row(who(e, c), cost, 1, f"calc:talks.{c}.cut") for (e, c), (_, cost) in deals.items()], start, source)
    held = page["derived"]["talks_base"]
    put("derived.talks_base.short", "これから交渉できる期間の売価不足（取引先ごとの正味の合計）", held["short"], None, [row(who(e, c), max(0.0, short)) for e, c, short, _ in t["parts"]], start, SRC_DEAL, note=first + "同じ取引先の中では、予算より高く売れている製品の分を差し引く。")
    out["derived.talks_base.cut"] = out["talks.deal_cost"]
    if "effect_outlook" in t:
        put("talks.effect_outlook", "参考：見通しのレートで測ったときの、価格の再交渉の効果（未合意の試算）", t["effect_outlook"], "予算のレートで不足がある取引先の、同じ値上げを、月ごとの見通しのレートで円に直した額 − リベートの差。リベートの差は、着地と同じ円の決まりで直す", [row(who(e, c), v) for e, c, v in t["outlook_rows"]], start, SRC_DEAL + "と、" + SRC_FX, note="画面の効果は、予算のレートのまま。不足があるかどうかは、予算のレートで決めている。")
    if t.get("landing_outlook") is not None:
        put("talks.landing_outlook", "見通しのレートで見た、交渉後の着地（未合意）", t["landing_outlook"], "着地 ＋ 見通しのレートで測った効果", [row("着地（基本ケース）", t["landing_before"], 1, "landing.common.基本.landing"), row("見通しのレートで測った、価格の再交渉の効果", t["effect_outlook"], 1, "talks.effect_outlook")], whole, CALC_COMMON)
    put("talks.landing_before", "着地（対策なし、基本ケース）", t["landing_before"], out["landing.common.基本.landing"]["formula"], out["landing.common.基本.landing"]["inputs"], whole, CALC_COMMON)
    put("talks.landing_after", "予算のレートで見た、交渉後の参考の着地（未合意）", t["landing_after"], "着地 ＋ 効果", [row("着地（基本ケース）", t["landing_before"], 1, "landing.common.基本.landing"), row("価格の再交渉の効果（未合意）", t["effect"], 1, "talks.effect")], whole, CALC_COMMON, note="効果は予算のレートの円なので、見通しのレートで計算し直した着地とは一致しない。")
    out["talks.reference_after"] = out["talks.landing_after"]
    put("talks.short_after", "試算どおりに進んでも、予算に足りない額", t["short_after"], "年間予算 − 交渉後の参考の着地", [row("年間予算", b["budget"], 1, "bridge.budget.budget"), row("予算のレートで見た、交渉後の参考の着地（未合意）", t["landing_after"], -1, "talks.landing_after")], whole, CALC_COMMON)
    gross = math.fsum(max(0.0, short) for _, _, short, _ in t["parts"])
    put("talks.full", "これから交渉できる期間の売価不足を100%取り戻した場合の効果", t["full"], "売価不足の全部 − そのときに増えるリベート。契約の段階から計算し直すので、効果 ÷ 取り戻す割合 とは違う", [row("これから交渉できる期間の売価不足", gross, 1, "derived.talks_base.short"), row("全部を取り戻したときに増えるリベート", gross - t["full"], -1)], start, source, note=first)
    short = page["derived"]["official_short"]
    if short:
        goal = row("公式フォーキャスト", page["bridge"]["official"]["official"], 1, "bridge.official.official")
        put("derived.official_short.effect", "試算どおりに進んでも、公式フォーキャストに足りない額", short["effect"], None, [goal, row("予算のレートで見た、交渉後の参考の着地（未合意）", t["landing_after"], -1, "talks.landing_after")], whole, CALC_COMMON)
        put("derived.official_short.full", "売価不足を全部取り戻しても、公式フォーキャストに足りない額", short["full"], None, [goal, row("着地（対策なし、基本ケース）", t["landing_before"], -1, "landing.common.基本.landing"), row("売価不足を100%取り戻した場合の効果", t["full"], -1, "talks.full")], whole, CALC_COMMON)
    top = page["derived"]["talks_top"]
    put("derived.talks_rest.effect", f"効果の大きい{len(top)}件のほかの、{page['derived']['talks_rest']['count']}件の合計（未合意）", page["derived"]["talks_rest"]["effect"], "取引先ごとの効果の合計", [row(who(*r[:2]), r[2], 1, f"talks.by_customer[{i}][2]") for i, r in enumerate(t["by_customer"]) if i not in top], start, SRC_DEAL)
    if t["late"] is not None:
        put("talks.late", f"日本・米国の開始が{t['late_month']}月に遅れた場合の効果", t["late"], "会社ごとの効果の合計", [row(names[e], math.fsum(r[2] for r in late if r[0] == e)) for e in firms], f"日本・米国は現地{t['late_month']}月から、中国・メキシコは現地{t['start_month']}月から", SRC_DEAL)


def _previous_basis(data, page, year, n, b1, put, row, P, carry, out) -> None:
    """前回からの差の根拠。会社ごとに足し直して、calc の値と合うことを確かめる（付録A6）。"""
    now, common = page["previous"]["now"], page["previous"]["common"]
    b0, K, names = calc._prep(calc._inspect(data, year, n - 1, official=False)), calc.K_BASE, page["meta"]["entities"]
    (before, months0), (_, months1) = calc._landing(b0, K), calc._landing(b1, K)
    lines0, lines1 = calc._lines(b0, K), calc._lines(b1, K)
    plan = lambda months: b1["total"]("CONS", "PLN", calc.OP, months)  # noqa: E731
    actual, whole, last, later = b1["total"]("CONS", "ACT", calc.OP, [n]), P["group"]["year"], P["group"]["last"], P["group"]["rest"]
    rest0 = plan(range(n, 13))
    ahead0 = periods(n - 1)["group"]
    going, _ = carry(b0, K, "calc:前回:", ahead0["closed"], ahead0["rest"])
    put("calc:前回:carry", "このまま続く分（前回の計算）", math.fsum(x["sign"] * x["value"] for x in going), f"残りの{13 - n}か月の、前回の機械の試算 − 予算。中身は、今回の「このまま続く分」と同じ式", going, ahead0["rest"], CALC_COMMON)
    fx, added0, added1 = "fx" in common["rest"], calc._added(b0, K), calc._added(b1, K)
    more = [(k, name, added0[i], added1[i]) for i, (k, name, s) in enumerate(ADDED, 2) if b1["settings"][s]]
    for k, name, (total, monthly), _ in more:
        put(f"calc:前回:{k}", f"{name}（前回の計算）", total, None, [row(f"第{p}期", v) for p, v in monthly.items()], ahead0["rest"], SRC_RULE if k == "deal" else SRC_STOCK)
    if fx:
        (total0, in0), (_, in1) = added0[0], added1[0]
        put("calc:前回:fx", "着地に入れた為替（前回の計算）", total0, None, [row(f"第{p}期", v) for p, v in in0.items()], ahead0["rest"], SRC_FX)
    put("previous.common.before", "前回の見込み（共通の式、基本ケース）", common["before"], FORMULA["landing"], [row(f"第1〜{n - 1}期の実績", b0["actual"]), row("残りの月の予算", rest0), row("このまま続く分（前回の計算）", out["calc:前回:carry"]["value"], 1, "calc:前回:carry")] + ([row("為替（前回の計算）", total0, 1, "calc:前回:fx")] if fx else []) + [row(f"{name}（前回の計算）", before0[0], 1, f"calc:前回:{k}") for k, name, before0, _ in more], whole, CALC_COMMON)
    put("previous.common.after", "今回の見込み（共通の式、基本ケース）", common["after"], "前回の見込み ＋ 新しく締めた月 ＋ 残りの月", [row("前回の見込み", common["before"], 1, "previous.common.before"), row("新しく締めた月", common["closed"]["total"], 1, "previous.common.closed.total"), row("残りの月", common["rest"]["total"], 1, "previous.common.rest.total")], whole, CALC_COMMON)
    put("derived.landing_vs_previous", "前回からの差（共通の式）", page["derived"]["landing_vs_previous"], "今回の見込み − 前回の見込み", [row("今回", common["after"], 1, "previous.common.after"), row("前回", common["before"], -1, "previous.common.before")], whole, CALC_COMMON)
    put("previous.common.closed.total", "新しく締めた月の差", common["closed"]["total"], "今回の実績 − 前回の版の、同じ月の見込み", [row("今回の実績", actual), row("前回の見込み", months0[n], -1)], last, CALC_COMMON)
    put("previous.common.rest.total", "残りの月の差", common["rest"]["total"], "今回の見込み − 前回の見込み（同じ月どうし）", [x for p in months1 for x in (row(f"第{p}期の今回の見込み", months1[p]), row(f"第{p}期の前回の見込み", months0[p], -1))], later, CALC_COMMON)
    formula = {"volume": "（今回の数量 − 前回の数量）×（前回の単価 − 前回の1個あたり変動費）", "price": "今回の数量 ×（今回の単価 − 前回の単価）", "rebate": "前回見込んだ値引・リベート − 今回の値引・リベート（見込みは、会社の平均の率）", "varcost": "−（今回の数量 − 予算の数量）×（1個あたり変動費の今回 − 前回）"}
    words = {"volume": "数量", "price": "売価", "rebate": "値引・リベート", "varcost": "変動費", "fx": "為替", "other": "その他・未説明"}
    for side, months, period, title in (("closed", (n,), last, "新しく締めた月"), ("rest", tuple(months1), later, "残りの月")):
        by = {k: defaultdict(list) for k in formula}
        for (key, p), (q0, p0, v0, r0, bq, _, _) in lines0.items():
            e, item = key[0], b1["items"][key]
            if p not in months:
                continue
            if side == "closed":
                if item["kind"] == "out":
                    continue
                q1, sales, _ = item["act"].get(n, (0.0, 0.0, 0.0))
                p1, v1, cut = sales / q1 if q1 else p0, item["v"][n], 0.0
            elif (key, p) in lines1:
                q1, p1, v1, r1 = lines1[key, p][:4]
                cut = q1 * p1 * r1
            else:
                continue
            for k, x in (("volume", (q1 - q0) * (p0 - v0)), ("price", q1 * (p1 - p0)), ("rebate", q0 * p0 * r0 - cut), ("varcost", -(q1 - bq) * (v1 - v0))):
                by[k][e].append(x)
        extra = []
        if side == "closed":
            extra = [row("連結の値引・リベートの実額（今回）", b1["total"]("CONS", "ACT", ("REV_DED",), [n]))] + ([row("前回、まだ計上していなかった分", b0["u_total"])] if b0["u_month"] == n and b0["u_total"] else [])
        else:
            extra = ([row("前回、まだ計上していなかった分", b0["u_total"])] if b0["u_month"] > n and b0["u_total"] else []) + ([row("今回、まだ計上していない分", -b1["u_total"])] if b1["u_month"] <= 12 and b1["u_total"] else [])
        for k, text in formula.items():
            put(f"previous.common.{side}.{k}", f"{title}：{words[k]}", common[side][k], text + "。取引先・製品・月ごとに計算して足す", [row(names[e], math.fsum(by[k][e])) for e in calc.ENTITIES] + (extra if k == "rebate" else []), period, SRC_DEAL)
        if fx:
            import fx as part
            if side == "rest":
                put("derived.previous_fx", "前回からの差のうち、為替", page["derived"]["previous_fx"], None, [row("新しく締めた月の為替", common["closed"]["fx"], 1, "previous.common.closed.fx"), row("残りの月の為替", common["rest"]["fx"], 1, "previous.common.rest.fx")], whole, SRC_FX)
            seen = [math.fsum(part.past(x["fx"]).values()) for x in (b1, b0)] if side == "closed" else []
            put(f"previous.common.{side}.fx", f"{title}：為替", common[side]["fx"], "新しく締めた月は、実績に入った為替 − 前回見込んだ為替。残りの月は、月ごとの 今回の為替 − 前回の為替",
                [row(f"第1〜{n}期の実績に入った為替", seen[0]), row(f"第1〜{n - 1}期の実績に入った為替", seen[1], -1), row(f"前回見込んだ、第{n}期の為替", in0[n], -1)] if side == "closed" else [x for p in months1 for x in (row(f"第{p}期の今回の為替", in1[p]), row(f"第{p}期の前回の為替", in0[p], -1))], period, SRC_FX)
        for k, name, (_, old), (_, new) in more:        # 締めた月は、前回見込んだ額が実績に替わって消える。残りの月は、同じ月どうしの差
            put(f"previous.common.{side}.{k}", f"{title}：{name}", common[side][k], "前回見込んだ額が、実績に替わって消える分" if side == "closed" else "同じ月どうしの、今回の額 − 前回の額",
                [row(f"前回見込んだ、第{n}期の額", old[n], -1)] if side == "closed" else [x for p in months1 for x in (row(f"第{p}期の今回の額", new[p]), row(f"第{p}期の前回の額", old[p], -1))], period, SRC_RULE if k == "deal" else SRC_STOCK)
        put(f"previous.common.{side}.other", f"{title}：その他・未説明", common[side]["other"], None, [row("合計", common[side]["total"], 1, f"previous.common.{side}.total")] + [row(words[k], common[side][k], -1, f"previous.common.{side}.{k}") for k in [*formula, *(["fx"] if fx else [])]] + [row(name, common[side][k], -1, f"previous.common.{side}.{k}") for k, name, *_ in more], period, CALC_COMMON, note=f"固定費・原価{'' if fx else '・為替'}・連結調整を分けずに入れたもの。")
    K = calc._current().CARRY_BASE                 # ここから下の「今の式」は、以前からの月次報告の割合
    grow = lambda b, m: b["gap"] / m * (12 - m) * K  # noqa: E731
    for key, title, b, m in (("before", "前回の見込み（今の式）", b0, n - 1), ("after", "今回の見込み（今の式）", b1, n)):
        put(f"previous.now.{key}", title, now[key], f"年間予算 ＋ 締めた月の差 ＋ 差の月平均 × 残りの月数 × {percent(K)}", [row("年間予算", b["budget"], 1, "bridge.budget.budget"), row(f"第1〜{m}期の差", b["gap"]), row(f"差の月平均 × 残り{12 - m}か月 × {percent(K)}", grow(b, m))], whole, "今の式（以前からの月次報告と同じ計算。current_landing.py）")
    put("calc:previous_now_gap", "前回からの差（今の式）", now["after"] - now["before"], "今回の見込み − 前回の見込み", [row("今回", now["after"], 1, "previous.now.after"), row("前回", now["before"], -1, "previous.now.before")], whole, "今の式")
    put("previous.now.closed", "新しく締めた月の差（今の式）", now["closed"], f"今回の実績 −（その月の予算 ＋ 前回の差の月平均 × {percent(K)}）", [row("今回の実績", actual), row("その月の予算", plan([n]), -1), row(f"前回の差の月平均 × {percent(K)}", b0["gap"] / (n - 1) * K, -1)], last, "今の式")
    put("previous.now.rest", "残りの月の差（今の式）", now["rest"], "今回の見込み − 前回の見込み − 新しく締めた月の差", [row("今回", now["after"], 1, "previous.now.after"), row("前回", now["before"], -1, "previous.now.before"), row("新しく締めた月の差", now["closed"], -1, "previous.now.closed")], later, "今の式")


def tidy(value):
    """小数の計算で残るごみ（10億分の1百万円＝1円の1000分の1に満たない値）を0にする。元のデータは小数3〜4桁なので、本当の差は消えない。"""
    if isinstance(value, float):
        return 0.0 if abs(value) < 1e-9 else value
    if isinstance(value, dict):
        return {k: tidy(v) for k, v in value.items()}
    return type(value)(tidy(v) for v in value) if isinstance(value, (list, tuple)) else value


# 事実カードの指標ごとの、元の仕訳とまだ照合していない材料（meta.unchecked の項目）。ない指標は、照合済みの数字だけで計算している
UNCHECKED = {"material_rate": ["材料の使用額"], "price": ["予算レートへの換算"], "customer_price": ["予算レートへの換算"], "volume": ["標準原価の明細"], "fx": ["標準原価の明細", "予算レートへの換算"], "other": ["標準原価の明細"], "unknown": ["標準原価の明細"],
             **{k: ["材料の使用額", "標準原価の明細", "予算レートへの換算", FX_OPEN, RULES_OPEN] for k in ("landing", "landing_up", "landing_down", "fx_yen", "fx_peso")},
             "carry": ["材料の使用額", "標準原価の明細", "予算レートへの換算"], "deal": [RULES_OPEN], "stock": [RULES_OPEN], "talks": ["材料の使用額", "標準原価の明細", "予算レートへの換算", RULES_OPEN], "landing_fx": ["材料の使用額", "標準原価の明細", "予算レートへの換算", FX_OPEN], **{k: [FX_OPEN] for k in ("rate_usd", "rate_cny", "rate_mxn")}}
TOP = 8                                 # 効果の大きい取引先として、名前を出す数


def _minus(a, b):
    """a − b。10進のまま引く（四捨五入の境目で、題と本文が食い違わないように）。どちらかがなければ None。"""
    return None if a is None or b is None else float(Decimal(repr(a)) - Decimal(repr(b)))


def _total(values) -> float:
    return float(sum((Decimal(repr(v)) for v in values), Decimal(0)))


def _top_factors(page: dict) -> list:
    """予算差と同じ向きで、いちばん大きい要因の番号。1位との差が0.5百万円未満のものは同じ順位とし、全部を返す。"""
    diff = _minus(page["kpi"]["op"]["actual"], page["kpi"]["op"]["budget"])
    rows = sorted(((abs(f["total"]), i) for i, f in enumerate(page["factors"]) if f["total"] is not None and f["label"] != "内訳未確認の差" and abs(f["total"]) >= 0.5 and (f["total"] < 0) == (diff < 0)), key=lambda r: (-r[0], r[1]))
    return [i for size, i in rows if rows[0][0] - size < 0.5]


def _first(page: dict, top: list) -> str:
    """今月決めることの、最初に決めるものと理由。画面にある金額から言えることだけを書く（設計書 6.1の、効果を計算できるものとできないものの区別）。"""
    todo = [x["title"] for x in decisions(page)]
    if not todo:
        return ""
    if todo[0] != "価格の再交渉":
        return "効果を試算できているものはない。"
    lead = "最大の要因（売価・値引）への手で、" if len(top) == 1 and page["factors"][top[0]]["key"] == "price" and not any(f["total"] is None for f in page["factors"]) else ""
    others = "②③"[:len(todo) - 1]
    return f"先に決めるのは①。{lead}効果を試算できているのは①だけ（{others}の効果は未算定）。" if others else f"決めるのは①だけ。{lead}効果は未合意の試算。"


def derived(page: dict) -> dict:
    """画面と会議資料の両方が使う、差・合計・割合。会議資料の側では計算しない（設計書 付録D0）。page のほかの値だけから作る。"""
    land, line, bridge, talk, before = page["landing"]["common"], page["bridge"]["budget"], page["bridge"], page["talks"], (page.get("previous") or {}).get("common")
    official = (bridge.get("official") or {}).get("official") if bridge.get("to_common") else None
    factors = [(f"factors[{i}].total", f["total"]) for i, f in enumerate(page["factors"]) if f["total"] is not None and f["label"] != "内訳未確認の差"]
    steps = [(f"bridge.to_common.{k}", v) for k, v in (bridge.get("to_common") or {}).items() if k not in ("official", "landing")]
    sides = {name: {"minus": _total(v for _, v in rows if v < 0), "plus": _total(v for _, v in rows if v > 0)} for name, rows in (("factors", factors), ("to_common", steps))}
    share = {place: float(Decimal(repr(v)) / Decimal(repr(sides["factors"]["minus" if v < 0 else "plus"])) * 100) for place, v in factors if v}
    order = sorted(range(len(talk["by_customer"])), key=lambda i: (-talk["by_customer"][i][2], i))
    price = next(f for f in page["factors"] if f["key"] == "price")
    customer = lambda e: [r[2] for r in page["drill"]["customer"] if r[0] == e]  # noqa: E731
    halves, top = page["case_bridge"], _top_factors(page)
    return {
        "top_factors": top, "first": _first(page, top),
        "landing_vs_budget": {c: -line[c]["short"] for c in calc.CASES},
        "landing_vs_base": {c: _minus(land[c]["landing"], land["基本"]["landing"]) for c in calc.CASES},
        "landing_vs_official": {c: _minus(land[c]["landing"], official) for c in calc.CASES},
        "official_gap": _minus(bridge["to_common"]["landing"], bridge["to_common"]["official"]) if bridge.get("to_common") else None,
        "landing_vs_previous": _minus(before["after"], before["before"]) if before else None,
        "previous_fx": _total((before["closed"]["fx"], before["rest"]["fx"])) if before and "fx" in before["rest"] else None,      # 前回からの差のうち、為替
        "kpi_vs_budget": {k: _minus(v["actual"], v.get("budget")) for k, v in page["kpi"].items()},
        "kpi_vs_prior": {k: _minus(v["actual"], v.get("prior")) for k, v in page["kpi"].items()},
        "side_total": sides, "share": share,
        "talks_top": order[:TOP], "talks_count": len(order), "talks_rest": {"count": len(order[TOP:]), "effect": _total(talk["by_customer"][i][2] for i in order[TOP:])},
        "talks_base": {"short": _total(max(0.0, x[2]) for x in talk["parts"]), "cut": _total(talk["recover"] * max(0.0, x[2]) * x[3] for x in talk["parts"])},      # これから交渉できる期間の売価不足と、効果から引く値引・リベート
        "rebate": {e: _total([price["by"][e], *(-v for v in customer(e))]) for e in calc.ENTITIES} if price["by"] else {},
        "price_only": {e: _total(customer(e)) for e in calc.ENTITIES} if price["by"] else {},      # 売価の差のうち、値引・リベートを除いた分
        "price_only_total": _total(r[2] for r in page["drill"]["customer"]) if price["by"] else None,
        "rebate_total": _total(price["by"][e] - v for e in calc.ENTITIES for v in [math.fsum(customer(e))]) if price["by"] else None,      # 値引・リベートの、予算との差（4社の合計）
        "op_by": {e: _total(f["by"][e] for f in page["factors"] if f["by"]) for e in (*calc.ENTITIES, "ADJ")},      # 会社ごとの、営業利益の予算との差
        "official_short": {"effect": _minus(official, talk["landing_after"]), "full": _minus(official, talk["landing_before"] + talk["full"])} if official is not None else None,      # 再交渉のあと、公式フォーキャストに足りない額
        "unexplained": {c: _total((line[c]["landing"], -line[c]["budget"], -line[c]["gap"], *(-v for v in halves[c].values()), -line[c].get("more", 0.0))) for c in calc.CASES},      # 着地 − 予算 − 既に出た差 − 残りの月の内訳（為替・リベートの差・在庫の差を含む）。いつも0
    }


def keep(b: dict, trials: dict, budget: float) -> dict:
    """基本ケースの「続く割合」の決め方。過去の締めの外れ（億円）と、今年の着地（百万円）を、割合ごとに並べる。

    {"rate", "now_rate", "years", "count", "trials": 比べた割合の数, "rows": [{"rate", "miss", "by_year", "landing", "vs_budget"}], "best", "second": {"rate", "more"}, "by_close": {"min", "max"},
     "band": {"rates", "low", "high", "all"}}。過去の年度がなければ、外れは None。band の all は、幅のどこでも予算に届かないなら short、どこでも上回るなら over、分かれるなら mixed。"""
    rate, average = calc.K_BASE, lambda v: math.fsum(v) / len(v) / 100  # noqa: E731
    years = sorted(next(iter(trials.values()), {}))
    rows = []
    for k in sorted({*calc.KEEP_TRIALS, *calc.KEEP_BAND, rate}):
        past, landing = trials.get(k), calc._landing(b, k)[0]
        rows.append({"rate": k, "miss": average([x for y in years for x in past[y]]) if past else None, "by_year": {y: average(past[y]) for y in years} if past else {}, "landing": landing, "vs_budget": _minus(landing, budget)})
    ranked = sorted((r for r in rows if r["miss"] is not None), key=lambda r: (r["miss"], abs(r["rate"] - rate)))
    best = ranked[0]["rate"] if ranked else None
    other = next((r for r in ranked if r["rate"] != rate), None) if best == rate else next((r for r in ranked if r["rate"] == best), None)
    mine = next((r["miss"] for r in rows if r["rate"] == rate), None)
    fits = [min(trials, key=lambda k: (trials[k][y][i], abs(k - rate))) for y in years for i in range(len(CLOSES))]
    inside = [r for r in rows if min(*calc.KEEP_BAND, rate) <= r["rate"] <= max(*calc.KEEP_BAND, rate)]
    ends = sorted(r["landing"] for r in inside)
    return {"rate": rate, "now_rate": calc._current().CARRY_BASE, "years": years, "count": len(fits), "trials": len(calc.KEEP_TRIALS), "rows": rows, "best": best, "second": None if other is None or mine is None else {"rate": other["rate"], "more": abs(other["miss"] - mine)},
            "by_close": {"min": min(fits), "max": max(fits)} if fits else None,
            "band": {"rates": list(calc.KEEP_BAND), "low": ends[0], "high": ends[-1], "all": "short" if _side(ends[-1] - budget) == "short" else "over" if _side(ends[0] - budget) == "over" else "mixed"}}


def _side(gap: float) -> str:
    """予算との差（着地 − 予算、百万円）の言い方：near（ほぼ同じ）、short（届かない）、over（上回る）。決まりは、AIの文・会議資料と同じ narrative.budget_gap。
    要点の部品が読めないときも、業績の画面は作る（kit.py）ので、そのときだけ同じ幅で決める。"""
    try:
        import narrative
        return narrative.budget_gap(gap)["side"]
    except Exception:  # noqa: BLE001
        return "near" if abs(gap) < 0.5 else "over" if gap > 0 else "short"


BAND_WORDS = {"short": "どれでも予算には届かない", "over": "どれでも予算を上回る", "mixed": "割合しだいで、予算に届くかどうかが変わる"}


SPECIAL = {"later": "予算・実績なし（これから売る予定）。残りの月は予算どおり", "no_actual": "実績なし。残りの月は、予算の数量の一部だけを見込む",
           "early": "予定より早く売れた。残りの月は予算どおり。前倒しなら、二重に数えている可能性がある", "out": "予算にない取引。残りの月は、締めた月の利益の一部が続くとみている"}


def special(b: dict) -> list:
    """締めた月の予算か実績の数量が0の製品（付録A3の表）。{"entity", "customer", "item", "kind", "text", "profit"}。profit は締めた月の利益（実績がなければ None）。"""
    out = []
    for (e, customer, item), x in b["items"].items():
        sold = [x["act"][p] for p in b["done"] if p in x["act"]]
        if x["kind"] == "both" or (x["kind"] == "out" and not math.fsum(v[0] for v in sold)):
            continue
        profit = math.fsum(v[1] * (1 - b["r"][e] - b["f"][e]) - v[2] * b["s"] for v in sold) if any(v[0] for v in sold) else None
        out.append({"entity": e, "customer": customer, "item": item, "kind": x["kind"], "text": SPECIAL[x["kind"]], "profit": profit})
    return out


def _sum_words(line: dict, number) -> list:
    """要約の足し算の文：届かない額 ＝ 既に出た不足 ＋ このまま続く不足 ± 為替 ± リベートの差 ± 在庫の差。丸める前の額で足し算が合わなければ、画面を作らずに止まる。

    億円の小数1桁に丸めた額どうしの足し算が0.1ずれるときだけ「四捨五入で0.1ずれる」と書く。それより大きくずれて見えるときは、足し算の形にせず、額だけを並べる。"""
    rows = [("既に出た不足", None, "gap", "bridge.budget.gap"), ("このまま続く不足", None, "carry", "bridge.budget.基本.carry"), *((f"{name}で減る分", f"{name}で増える分", k, f"bridge.budget.基本.{k}") for k, name in (("fx", "為替"), ("deal", "リベートの計算し直し"), ("stock", "在庫の計算し直し")))]
    if not abs(line["short"] + math.fsum(line.get(k, 0.0) for *_, k, _ in rows) + line.get("more", 0.0)) <= 0.01:
        raise ValueError(f"要約の足し算が合いません：届かない額 {line['short']:.4f}、内訳の合計 {-math.fsum(line.get(k, 0.0) for *_, k, _ in rows):.4f}")
    oku = lambda v: Decimal(repr(v)).scaleb(-2).quantize(Decimal("0.1"), ROUND_HALF_UP)  # noqa: E731
    size = lambda v: oku(abs(v)) * (1 if v > 0 else -1)  # noqa: E731
    shown = [(down if line[k] < 0 else up, -line[k], key) for down, up, k, key in rows if k in ("gap", "carry") or (oku(abs(line.get(k, 0.0))) if k in ("deal", "stock") else abs(line.get(k, 0.0)) >= 0.5)]
    off = abs(size(line["short"]) - sum(size(v) for _, v, _ in shown))
    if off > Decimal("0.1"):
        return ["中身は、", *(x for i, (name, v, key) in enumerate(shown) for x in (("、" if i else "") + name + " ", number(abs(v), key))), "。"]
    return [*(x for i, (name, v, key) in enumerate(shown) for x in (("＝ " if not i else " ＋ " if v > 0 else " − ") + name + " ", number(abs(v), key))), "。" if not off else "（四捨五入で0.1ずれる）。"]


def summary(page: dict, todo: list) -> list:
    """最初の画面の短い要約。今ある数字を、決まった型に入れるだけで、AIは使わない。いつも基本ケース。

    [{"key", "title", "big": 大きく出す部分, "parts": [文字か {"value", "signed", "basis"}]}]。value は百万円。"""
    if page["status"]["state"] == "hold":
        return []
    number = lambda value, key, signed=False: {"value": value, "signed": signed, "basis": key}  # noqa: E731
    line, talk, factors = page["bridge"]["budget"]["基本"], page["talks"], page["factors"]
    short, gap, carry, band = line["short"], line["gap"], line["carry"], page["keep"]["band"]
    whole = number(abs(short), "bridge.budget.基本.short")
    side = _side(-short)
    title, big = {"near": ("予算とほぼ同じ", ["予算とほぼ同じ"]), "short": ("届かない額", [whole]), "over": ("上回る額", [whole])}[side]
    parts = []
    if side == "short" and gap < 0 and carry < 0:
        parts += _sum_words(line, number)
    parts += ["着地見込み ", number(line["landing"], "landing.common.基本.landing"), "（機械の試算）。"]
    for i, rate in enumerate(band["rates"]):            # 割合と着地を、1組ずつ並べる
        j, trial = next((j, r) for j, r in enumerate(page["keep"]["rows"]) if r["rate"] == rate)
        parts += [("、" if i else "続く割合が") + f"{percent(rate)}なら ", number(trial["landing"], f"keep.rows[{j}].landing")]
    parts += ["。" + BAND_WORDS[band["all"]] + "。"]
    out = [{"key": "short", "title": title, "big": big, "parts": parts}]

    diff, top = page["derived"]["kpi_vs_budget"]["op"], page["derived"]["top_factors"]
    unsent = any(f["total"] is None for f in factors)
    side = "悪化" if diff < 0 else "改善"
    if not top:
        big, parts = ["大きな要因はない"], ["既に出た差 ", number(diff, "calc:op_gap", True), "。"]
    else:
        big = []
        for j, i in enumerate(top[:3]):
            big += ["、" if j else "", factors[i]["label"] + " ", number(factors[i]["total"], f"factors[{i}].total", True)]
        parts = ["既に出た差 ", number(diff, "calc:op_gap", True), " の中で、" + ("確認済みの" if unsent else "") + (f"{side}側の最大。" if len(top) == 1 else f"{side}側の最大（ほぼ同じ大きさの{len(top)}つ）。")]
        key, inner = factors[top[0]]["key"], page["breakdown"].get(factors[top[0]]["key"])
        only, sellers, names = page["derived"]["price_only_total"], page["drill"]["customer"], page["meta"]["entities"]
        if len(top) == 1 and key == "price" and sellers and abs(only) >= 0.5 and (only < 0) == (diff < 0):       # 売価・値引は、取引先ごとの額に値引・リベートが入らない。範囲を言葉で分ける
            parts += ["うち売価だけで ", number(only, "derived.price_only_total", True), "。"]
            e, customer, value = min(sellers, key=lambda r: r[2]) if diff < 0 else max(sellers, key=lambda r: r[2])
            if abs(value) >= 0.5 and (value < 0) == (diff < 0):
                parts += [f"売価の{side}が最大の取引先は、{names[e]}の{customer}で ", number(value, f"breakdown.price.{e}.{customer}", True), "。"]
        places = sorted((r for r in inner["rows"] if r[0] != "ADJ" and r[1] != "ROUND" and (r[3] < 0) == (diff < 0)), key=lambda r: (-abs(r[3]), r[0], r[1])) if inner and len(top) == 1 and key not in ("other", "price") else []
        if places and abs(places[0][3]) >= 0.5 and (len(places) == 1 or abs(places[0][3]) - abs(places[1][3]) >= 0.5):
            r = places[0]
            parts += [f"中でも、{names[r[0]]}の{r[2]} ", number(r[3], f"breakdown.{key}.{r[0]}.{r[1]}", True), "。"]
    if unsent:
        parts.append("内訳が未提出の要因があり、順位は未確定。")
    out.append({"key": "cause", "title": "最大の要因", "big": [x for x in big if x], "parts": parts})

    if not todo:
        big, parts = ["新しく決める案件はない"], ["今月、新しく決める案件はありません。"]
    elif todo[0]["title"] == "価格の再交渉":
        after = talk["short_after"]
        big = ["価格の再交渉に入るか"]
        parts = ["これから交渉できる期間の売価不足 ", number(page["derived"]["talks_base"]["short"], "derived.talks_base.short"), f" の{percent(talk['recover'])}を取り戻す試算で ", number(talk["effect"], "talks.effect", True), "（未合意）。"]
        parts += [] if _side(-short) != "short" else {"short": ["残る ", number(after, "talks.short_after"), " への打ち手は、まだない。"], "near": ["実現すれば、予算とほぼ同じになる計算。"], "over": ["実現すれば、予算に届く計算。"]}[_side(-after)]
    else:
        big, parts = [todo[0]["title"] + "に手を打つか"], ["効果の額は未算定。"]
    if len(todo) > 1:
        parts.append("ほかに、" + "、".join(x["title"] for x in todo[1:]) + "。")
    out.append({"key": "next", "title": "次に決めること", "big": big, "parts": parts})
    return out


def deals_block(data: dict, page: dict, year: int, n: int) -> dict:
    """打ち手の画面に渡すデータ。金額は百万円。計算の式は deals.js にある。"""
    if page["status"]["state"] == "hold":
        return {}
    b = calc._prep(calc._inspect(data, year, n))
    zero, plan, act = [0.0, 0.0, 0.0], defaultdict(lambda: [0.0, 0.0, 0.0]), defaultdict(lambda: [0.0, 0.0, 0.0])
    for e, y, p, item, customer, version, q, yen, at_budget, cost, cost_at_budget in data["pvm"]:
        if y == year and customer[0] == e[0] and (version == "PLN" or version == "ACT" and p <= n):
            row = (plan if version == "PLN" else act)[(e, customer, item), p]
            for i, x in enumerate((q, yen, cost) if version == "PLN" else (q, at_budget, cost_at_budget)):
                row[i] += x
    keys = sorted({k for k, _ in plan} | {k for k, _ in act})
    lines = [{"e": k[0], "c": k[1], "item": k[2], "plan": [plan.get((k, p), zero) for p in range(1, 13)], "act": [act.get((k, p), zero) for p in range(1, n + 1)]} for k in keys]
    start = {e: n + (1 if e in ("1000", "2000") else 4) for e in calc.ENTITIES}
    local = {e: [(p + (2 if e in ("1000", "2000") else -1)) % 12 + 1 for p in range(1, 13)] for e in calc.ENTITIES}
    common, a = page["landing"]["common"], page["assumptions"]
    return {"deals_input": {"n": n, "start": start, "s": b["s"], "g": b["g"], "rates": {e: {"r": b["r"][e], "f": b["f"][e]} for e in calc.ENTITIES},
                            "lines": lines, "forwards": [], "approvals": [], "deals": [], "costs": []},
            "deals_cases": {c: {"base": common[c]["landing"], "cas": {"K": a[c]["carry"], "volume": a[c]["volume"], "material": a[c]["material"]}} for c in calc.CASES},
            "deals_meta": {"entities": page["meta"]["entities"], "months": local, "closed_label": page["meta"]["close_label"], "budget": page["bridge"]["budget"]["基本"]["budget"],
                           "official_note": "公式フォーキャストに製品別の明細がないため、反映案は出していません"}}


def deals_example() -> dict:
    """成果の測り方の作った例（円）。実際の打ち手の結果ではない。"""
    months = range(7, 11)
    def goal(price, quantity, target, other_p=0.0, other_t=0.0):
        return {str(p): {"P": price, "Q": quantity, "target": target, "otherP": other_p, "otherT": other_t} for p in months}
    def actual(*rows):
        return {str(p): {"q": q, "sales": q * price, "other": other} for p, (q, price, other) in zip(months, rows)}
    return {"title": "成果の測り方の例（日本の取引先、10月から値上げ）",
            "note": "作った例です。実際の打ち手の結果ではありません",
            "deal": {"entity": "1000", "customer": "例の取引先", "owner": "例：営業部長", "agreed_label": "製品Aと製品Bは10月から合意、製品Cは未合意"},
            "item_names": {"A": "製品A", "B": "製品B", "C": "製品C"}, "floor": 100000,
            "reg": {"items": {"A": {"r": 0.004, "agreed": [{"from": 7, "to": 12}], "months": goal(1000, 20000, 1050)},
                              "B": {"r": 0.004, "agreed": [{"from": 7, "to": 12}], "months": goal(800, 10000, 850, 0.0, 10.0)},
                              "C": {"r": 0.004, "agreed": [], "months": goal(500, 5000, 520)}},
                    "costs": [{"id": "試験費", "items": None, "share": 1, "plan": {"7": 300000}}]},
            "act": {"months": list(months), "costs": {"試験費": {"7": 350000}},
                    "items": {"A": actual((20000, 1048, 0), (19000, 1050, 0), (21000, 1050, 0), (20000, 1049, 0)),
                              "B": actual((10000, 850, 10), (10000, 822, 10), (0, 0, 0), (9000, 815, None)),
                              "C": actual((5000, 500, 0), (5000, 500, 0), (5000, 503, 0), (5000, 500, 0))}}}


def decisions(page: dict) -> list:
    """今月決めること。画面と会議資料で同じ一覧を使う。担当と期限は、決まるまで「未定」。"""
    if page["status"]["state"] == "hold":
        return []
    out, factors, t = [], {f["key"]: f for f in page["factors"]}, page["talks"]
    common = {"owner": "未定", "due": "未定", "state": "案"}
    if t["effect"] >= 0.5:
        out.append({"title": "価格の再交渉", "amount": t["effect"], "notes": ["売価が予算より低い取引先と、再交渉に入るかどうかを決める", "額は未合意の試算"], **common})
    plant, once = factors["plant"]["total"], page["once"]["total"]
    if plant is not None and plant - once <= -0.5:
        out.append({"title": "工場の費用", "amount": plant, "notes": ["差の大きい会社に、原因の調べと改善の案を出すよう求めるかを決める", "一度だけの費用（標準原価の改定）を分けて見る", "効果の額は未算定"], "once": once, "rest": plant - once, **common})
    material = factors["material"]["total"]
    if material is not None and material <= -0.5:
        out.append({"title": "材料の値上がり", "amount": material, "notes": ["材料の値上がり分を、売価に反映する話を始めるかどうかを決める", "効果の額は未算定"], **common})
    return out
