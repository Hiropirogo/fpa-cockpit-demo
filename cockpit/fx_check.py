# -*- coding: utf-8 -*-
"""着地に使うレートと通貨の検査。1つでも欠けた・読めない・知らない・おかしいものがあれば、その締めの着地は出さない（保留）。

別の値で代えて計算を続けることはしない。理由には、どの会社の・どの通貨の・どの月かを全部書く。着地に使っていない明細（契約リベート・在庫の表）の欠けは、見ない。
fx_table.json の、着地に使う部分には指紋を付けてある（fx_fingerprint.json）。1文字でも変われば保留になる。
レートを新しくしたとき：
  python cockpit/fx_check.py demo/snapshots/parts.json              前に確かめた表との違いと、着地の変化を並べて出す（書かない）
  python cockpit/fx_check.py demo/snapshots/parts.json --確かめた   元の資料と1つずつ照らした後で、指紋を作り直す
締めを選ぶときは --締め 2025-6（ふだんは2025年度の第6期）。"""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import sys

import intake

HERE = Path(__file__).resolve().parent
FILE, MARKS = HERE / "fx_table.json", HERE / "fx_fingerprint.json"
MARKED = ("companies", "buyers", "tx", "rates", "market")       # 着地に使う部分
WORD = {"JPY": "円", "USD": "ドル", "CNY": "元", "MXN": "ペソ"}
LAND = {"JP": "JPY", "US": "USD", "CN": "CNY", "MX": "MXN"}      # 元データの取引先の国（custland）と通貨
RANGE = (0.5, 2.0)              # 予算のレートの、この倍の範囲を外れたらおかしい。3年分の実際は、大きい側でも1.25倍まで
# 前の月から動いてよい幅。2023〜2025年の実際の最大（ドル7.1%、元5.7%、ペソ12.5%。どれも2024年）の約1.4倍。
# 狭くすると本当に大きく動いた月まで止まり、広くすると誤りを見逃す。止まったときは、元の数字を確かめてから幅か指紋を直す
JUMP = {"USD": 0.10, "CNY": 0.08, "MXN": 0.175}
SAME = 1e-6                     # 同じ月の同じレートどうしの、許す差（円）
MATCH = 1e-4                    # 売上明細から逆算したレートの比との、許す差（実際のずれは最大0.0000014）


class Hold(ValueError):
    """レートか通貨の情報が足りないので、着地を出せない。reasons に全部の理由が入る。"""

    def __init__(self, reasons):
        self.reasons = list(reasons)
        super().__init__("着地を計算していません。" + "／".join(r["why"] for r in self.reasons))


def month_of(y: int, n: int, lead: int = 0) -> str:
    """グループの年度と期 → 暦の月。lead は、決算が早い月数（中国・メキシコは3）。"""
    m = 4 + n - 1 - lead
    return f"{y + (m - 1) // 12}-{(m - 1) % 12 + 1:02d}"


def load():
    """(表, 読めなかった理由)。読めなくても例外にしない。"""
    try:
        table = json.loads(FILE.read_text(encoding="utf-8-sig"))
        if isinstance(table, dict):
            return table, None
        return {}, "レートの表（fx_table.json）の形が違う"
    except (OSError, ValueError, RecursionError):
        return {}, "レートの表（fx_table.json）が読めない"


def companies(table) -> dict:
    """会社の番号・名前・通貨・決算の早さ。表が壊れていても、番号だけは返す（保留の画面を出すため）。"""
    q = table.get("companies") if isinstance(table, dict) else None
    q = q if isinstance(q, dict) else {}
    out = {}
    for e in intake.COMPANIES:
        v = q.get(e) if isinstance(q.get(e), dict) else {}
        lead = v.get("lead")
        out[e] = {"name": v["name"] if isinstance(v.get("name"), str) and v["name"] else e, "currency": v.get("currency") if v.get("currency") in WORD else None, "lead": lead if type(lead) is int and 0 <= lead <= 11 else 0}
    return out


def marks(table) -> dict:
    return {k: hashlib.sha256(json.dumps(table.get(k), ensure_ascii=False, sort_keys=True).encode("utf-8", "backslashreplace")).hexdigest() for k in MARKED}


def _part(x, *keys):
    """場所をたどる。形が違えば None。"""
    for k in keys:
        if isinstance(x, dict):
            x = x.get(k)
        elif isinstance(x, list) and type(k) is int and 0 <= k < len(x):
            x = x[k]
        else:
            return None
    return x


def _good(v) -> bool:
    return type(v) in (int, float) and math.isfinite(v) and v > 0


SOURCE = {"USD": "1000", "CNY": "3000"}                    # 元データの為替の表の通貨と、その期がどの会社の期か


def _source(data, lead):
    """元データの為替の表を、暦の月に直す。(通貨, 月, レート)"""
    return [(r[0], month_of(r[1], r[2], lead[SOURCE[r[0]]]), r[3]) for r in data["fx_m"] if r[0] in SOURCE]


def _wanted(need, lead, y, n, outlook):
    """着地に使う市場のレート。({通貨: 月の集まり}, 残りの月に見通しのレートを使う通貨)"""
    here, want, ahead = month_of(y, n), defaultdict(set), set()
    for e, cs in need.items():
        for c in cs - {"JPY"}:
            for p in range(n + 1, 13):
                m = month_of(y, p, lead[e])
                if m <= here:
                    want[c].add(m)
                else:
                    ahead.add(c)
    if isinstance(outlook, str) and outlook in ("calendar", "company", "avg"):
        for c in ahead:
            if outlook == "calendar" or c == "USD":
                want[c].add(here)
            if outlook == "avg":
                want[c] |= {month_of(y, p) for p in range(1, n + 1)}
        if outlook == "company":
            want["USD"].add(here)
    return want, ahead


def checked(data, table, y: int, n: int, outlook="calendar") -> dict:
    """着地に使った市場のレートを、元データと照合できた月と、できない月に分ける。検査を通った表に使う。
    {"confirmed": [{"currency", "months", "how"}], "unconfirmed": [{"currency", "months", "why"}]}。照合の相手は、元データの為替の表か、締めた月の売上明細（円と予算レートの円の比）。"""
    info = companies(table if "companies" in table else load()[0])
    lead, tx = {e: v["lead"] for e, v in info.items()}, table["tx"]
    buyers = table.get("buyers") or load()[0].get("buyers") or {}
    need, sold = {e: {v["currency"]} for e, v in info.items()}, set()
    for r in data["pvm"]:
        if r[1] == y and (r[5] == "PLN" or r[2] <= n):
            t = tx[f"{r[0]}|{r[4]}"]
            need[r[0]].add(t)
            if r[4] in buyers:
                need[buyers[r[4]]].add(t)
            if r[5] == "ACT":
                sold.add((t, month_of(y, r[2], lead[r[0]])))
    want, _ = _wanted(need, lead, y, n, outlook)
    source, out = {(c, m) for c, m, _ in _source(data, lead)}, {"confirmed": [], "unconfirmed": []}
    for c in sorted(want):
        yes, no = [], []
        for m in sorted(want[c]):
            (yes if (c, m) in source or (c, m) in sold else no).append(m)
        if yes:
            out["confirmed"].append({"currency": c, "months": yes, "how": "元データの為替の表" if all((c, m) in source for m in yes) else "元データの為替の表と売上明細"})
        if no:
            out["unconfirmed"].append({"currency": c, "months": no, "why": f"{WORD[c]}の{'・'.join(f'{int(m[:4])}年{int(m[5:])}月' for m in no)}のレートは、照合する元データがない"})
    return out


def problems(data: dict, table, y: int, n: int, outlook="calendar", pinned: bool = False, broken: str | None = None) -> list:
    """締め（y年度の第n期）の着地に要る情報の、足りない所とおかしい所。[{"entity", "currency", "kind", "months", "why"}]。なければ []。"""
    out, info = [], companies(table if isinstance(table, dict) and "companies" in table else load()[0])
    who = {e: v["name"] for e, v in info.items()}

    def tell(kind, why, e="", c="", months=()):
        out.append({"entity": e, "currency": c, "kind": kind, "months": list(months), "why": why})

    def periods(e, ps):
        return "、".join(f"第{p}期（{int(m[:4])}年{int(m[5:])}月）" for p in ps for m in (month_of(y, p, info[e]["lead"]),))

    if broken or not isinstance(table, dict):
        tell("表", broken or "レートの表の形が違う")
        return out
    if pinned:
        try:
            known = json.loads(MARKS.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            known = None
        if not isinstance(known, dict):
            tell("指紋", "レートの表の指紋（fx_fingerprint.json）が読めないので、確かめた時の表と同じか分からない")
        else:
            words = {"companies": "会社の通貨", "buyers": "グループ内の買う会社", "tx": "取引先の通貨", "rates": "会社のレート", "market": "市場のレート"}
            for k, v in marks(table).items():
                if known.get(k) != v:
                    tell("指紋", f"レートの表の「{words[k]}」が、確かめた時の中身と違う")

    # 会社の通貨と、グループ内の買う会社
    meta = _part(data, "meta", "currency") or {}
    real = "companies" in table                          # 本物の表の形。小さな試験用の表には、会社の欄がない
    if real:
        for e in intake.COMPANIES:
            c = _part(table, "companies", e, "currency")
            if c not in WORD:
                tell("会社の通貨", f"{who[e]}の通貨が{'ない' if c is None else f'分からない（{c!r}）'}", e)
            elif meta.get(e) != c:
                tell("会社の通貨", f"{who[e]}の通貨が、元データ（{meta.get(e)}）と違う（{c}）", e, c)
            lead = _part(table, "companies", e, "lead")
            if type(lead) is not int or not 0 <= lead <= 11:
                tell("会社の通貨", f"{who[e]}の決算が早い月数が{'ない' if lead is None else f'おかしい（{lead!r}）'}", e)
        extra = sorted(set(table["companies"]) - set(intake.COMPANIES)) if isinstance(table["companies"], dict) else []
        if extra:
            tell("会社の通貨", f"知らない会社が表にある：{'、'.join(extra)}")
        inner = sorted({r[4] for r in data["pvm"] if str(r[4])[:1] == "9"})
        for c in inner:
            w = _part(table, "buyers", c)
            if w not in intake.COMPANIES:
                tell("会社の通貨", f"グループ内の取引先{c}が、どの会社か{'ない' if w is None else f'分からない（{w!r}）'}")
            elif LAND.get(_part(data, "custland", c)) != info[w]["currency"]:
                tell("つじつま", f"グループ内の取引先{c}の会社（{who[w]}）が、元データの国と合わない", w)
    ccy = {e: (info[e]["currency"] if real else meta.get(e)) for e in intake.COMPANIES}
    lead = {e: info[e]["lead"] for e in ccy}
    if None in ccy.values():
        return out                                       # 会社の通貨が分からなければ、この先は調べられない
    buyers = table["buyers"] if isinstance(table.get("buyers"), dict) else (load()[0].get("buyers") or {})

    # 要る通貨：会社の通貨、取引の通貨、グループ内で買う分の通貨
    need = {e: {c} for e, c in ccy.items()}
    rows = [r for r in data["pvm"] if r[1] == y and (r[5] == "PLN" or r[2] <= n) and r[0] in ccy]
    code = {}
    for e, c in sorted({(r[0], r[4]) for r in rows}):
        t = _part(table, "tx", f"{e}|{c}")
        if t not in WORD:
            tell("取引の通貨", f"{who[e]}の取引先{c}の、取引の通貨が{'ない' if t is None else f'分からない（{t!r}）'}", e)
            continue
        code[e, c] = t
        need[e].add(t)
        if buyers.get(c) in need:
            need[buyers[c]].add(t)

    # 会社のレート（予算と、締めた月の実績）
    rate = {}
    for e in ccy:
        for c in sorted(need[e] - {"JPY"}):
            b, a = _part(table, "rates", str(y), e, c, "B"), _part(table, "rates", str(y), e, c, "A")
            if not _good(b):
                tell("予算", f"{who[e]}の{WORD[c]}の予算のレートが{'ない' if b is None else f'おかしい（{b!r}）'}", e, c)
            lost = [p for p in range(1, n + 1) if _part(a, p - 1) is None]
            odd = [p for p in range(1, n + 1) if p not in lost and (not _good(a[p - 1]) or _good(b) and not RANGE[0] <= a[p - 1] / b <= RANGE[1])]
            for ps, word in ((lost, "ない"), (odd, "おかしい")):
                if ps:
                    tell("実績", f"{who[e]}の{WORD[c]}の実績のレートが{word}：{periods(e, ps)}", e, c, [month_of(y, p, lead[e]) for p in ps])
            if _good(b) and not lost and not odd:
                rate[e, c] = (b, a)
    have = {(r[0], r[2]) for r in data["scen_m"] if r[1] == y and r[3] == "op_local"}
    for e in ccy:
        lost = [p for p in range(1, n + 1) if (e, p) not in have]
        if lost:
            tell("会社の通貨の利益", f"{who[e]}の、会社の通貨での営業利益がない：{periods(e, lost)}", e, ccy[e], [month_of(y, p, lead[e]) for p in lost])

    # 市場のレート：もう過ぎた残りの月と、見通しに使う月
    here, market = month_of(y, n), table.get("market")
    want, ahead = _wanted(need, lead, y, n, outlook)     # ahead は、残りの月に見通しのレートを使う通貨
    base = {c: b for (e, c), (b, _) in rate.items()}
    if isinstance(outlook, dict):
        for c in sorted(ahead):
            v = outlook.get(c)
            if not _good(v) or c in base and not RANGE[0] <= v / base[c] <= RANGE[1]:
                tell("見通し", f"会社が決めた{WORD[c]}のレートが{'ない' if v is None else f'おかしい（{v!r}）'}", "", c)
    for c in sorted(want):
        lost = [m for m in sorted(want[c]) if _part(market, m, c) is None]
        odd = [m for m in sorted(want[c]) if m not in lost and (not _good(market[m][c]) or c in base and not RANGE[0] <= market[m][c] / base[c] <= RANGE[1])]
        for ms, word in ((lost, "ない"), (odd, "おかしい")):
            if ms:
                tell("市場", f"市場の{WORD[c]}のレートが{word}：{'、'.join(f'{int(m[:4])}年{int(m[5:])}月' for m in ms)}", "", c, ms)

    # つじつま
    if real:
        bad = defaultdict(list)                          # 元データの為替の表と、市場のレート。締めの暦の月まで（中国の、もう過ぎた残りの月を含む）
        for c, m, v in _source(data, lead):
            if m <= here and _good(_part(market, m, c)) and abs(market[m][c] - v) > SAME:
                bad[c].append(m)
        for c, ms in bad.items():
            tell("つじつま", f"市場の{WORD[c]}のレートが、元データの為替の表と違う：{'、'.join(f'{int(m[:4])}年{int(m[5:])}月' for m in sorted(ms))}", "", c, sorted(ms))
        for r in data["fx_m"]:                           # 元データの為替の表。元は、中国の期で入っている
            e = SOURCE.get(r[0])
            if r[1] == y and r[2] <= n and (e, r[0]) in rate and abs(rate[e, r[0]][1][r[2] - 1] - r[3]) > SAME:
                tell("つじつま", f"{who[e]}の{WORD[r[0]]}の実績のレートが、元データの為替の表と違う：{periods(e, [r[2]])}", e, r[0], [month_of(y, r[2], lead[e])])
        for (e, c), (b, a) in rate.items():
            for (e2, c2), (_, a2) in rate.items():       # 同じ暦の月の、同じ通貨
                if c2 == c and e < e2:
                    bad = [(p, q) for p in range(1, n + 1) for q in range(1, n + 1) if month_of(y, p, lead[e]) == month_of(y, q, lead[e2]) and abs(a[p - 1] - a2[q - 1]) > SAME]
                    if bad:
                        ms = [month_of(y, p, lead[e]) for p, _ in bad]
                        tell("つじつま", f"同じ月の{WORD[c]}のレートが、{who[e]}と{who[e2]}で違う：{'、'.join(ms)}", e, c, ms)
            bad = [p for p in range(1, n + 1) if _good(_part(market, month_of(y, p, lead[e]), c)) and abs(a[p - 1] - market[month_of(y, p, lead[e])][c]) > SAME]
            if bad:
                tell("つじつま", f"{who[e]}の{WORD[c]}の実績のレートが、市場のレートの表と違う：{periods(e, bad)}", e, c, [month_of(y, p, lead[e]) for p in bad])
            bad = [p for p in range(2, n + 1) if abs(a[p - 1] / a[p - 2] - 1) > JUMP[c]]
            if bad:
                tell("つじつま", f"{who[e]}の{WORD[c]}の実績のレートが、前の月から{JUMP[c]:.1%}を超えて動いた：{periods(e, bad)}", e, c, [month_of(y, p, lead[e]) for p in bad])
        ms = sorted(m for m in market if isinstance(m, str) and m <= here) if isinstance(market, dict) else []
        for c in sorted(want):
            line = [(m, market[m][c]) for m in ms if _good(_part(market, m, c))]
            bad = [m for (_, v), (m, w) in zip(line, line[1:]) if abs(w / v - 1) > JUMP[c]]
            if bad:
                tell("つじつま", f"市場の{WORD[c]}のレートが、前の月から{JUMP[c]:.1%}を超えて動いた：{'、'.join(bad)}", "", c, bad)
        # 売上明細の「円」と「予算レートの円」の比は、取引の通貨の実績÷予算のレートと同じになる。取引先の通貨と、予算のレートの両方を確かめられる
        total = defaultdict(lambda: [0.0, 0.0])
        for r in rows:
            if r[5] == "ACT":
                total[r[0], r[4], r[2]][0] += r[7]
                total[r[0], r[4], r[2]][1] += r[8]
        bad = defaultdict(list)
        for (e, c, p), (yen, plan) in sorted(total.items()):
            t = code.get((e, c))
            if plan and t and (t == "JPY" or (e, t) in rate):
                b, a = rate.get((e, t), (1.0, [1.0] * n))
                if abs(yen / plan / (a[p - 1] / b) - 1) > MATCH:
                    bad[e, c, t].append(p)
        for (e, c, t), ps in bad.items():
            tell("つじつま", f"{who[e]}の取引先{c}の、取引の通貨（{WORD[t]}）・レート・売上明細の円のどれかが合わない：{periods(e, ps)}", e, t, [month_of(y, p, lead[e]) for p in ps])
    return out


def _leaves(x, at=()):
    if isinstance(x, (dict, list)):
        for k in (x if isinstance(x, dict) else range(len(x))):
            yield from _leaves(x[k], (*at, k))
    else:
        yield at, x


def _place(at, info) -> str:
    """表の場所を、会社・通貨・月の言葉にする。"""
    name = lambda e: info[e]["name"] if e in info else str(e)  # noqa: E731
    if at[0] == "rates" and len(at) >= 5:
        _, y, e, c, side, *p = at
        when = f"{month_of(int(y), p[0] + 1, info[e]['lead'])}（{y}年度の第{p[0] + 1}期）" if p and e in info else f"{y}年度の予算"
        return f"会社のレート　{name(e)}　{WORD.get(c, c)}　{when}"
    if at[0] == "market" and len(at) == 3:
        return f"市場のレート　{WORD.get(at[2], at[2])}　{at[1]}"
    if at[0] == "tx":
        e, _, c = str(at[1]).partition("|")
        return f"取引先の通貨　{name(e)}　取引先{c}"
    return "　".join(map(str, at))


def changes(old, new) -> list:
    """前に確かめた表との違い。[(場所の言葉, 前, 後, 何%か None)]"""
    info, a, b = companies(new), dict(_leaves({k: (old or {}).get(k) for k in MARKED})), dict(_leaves({k: new.get(k) for k in MARKED}))
    out = []
    for at in sorted(set(a) | set(b), key=lambda q: tuple(map(str, q))):
        x, z = a.get(at), b.get(at)
        if type(x) is not type(z) or x != z:
            both = _good(x) and _good(z)
            out.append((_place(at, info), x, z, (z / x - 1) if both else None))
    return out


def main(args) -> int:
    path, sure, close = args[0], "--確かめた" in args, "2025-6"
    if "--締め" in args:
        close = args[args.index("--締め") + 1]
    y, n = map(int, close.split("-"))
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    intake.check(data)
    table, broken = load()
    last = max((r[1], r[2]) for r in data["pl"] if r[0] == "CONS" and r[3] == "ACT")
    found = [r for q in sorted({r[1] for r in data["pl"]}) for p in range(3, 12) if (q, p) <= last for r in problems(data, table, q, p, broken=broken)]
    if found:
        raise SystemExit("指紋を作っていません。" + "／".join(dict.fromkeys(r["why"] for r in found)))
    try:
        old = json.loads(MARKS.read_text(encoding="utf-8-sig")).get("table")
    except (OSError, ValueError, AttributeError):
        old = None
    if not isinstance(old, dict):
        print("前に確かめた表の記録がないので、違いを出せません。表の全部の値を、元の資料と照らしてください。")
        moved = None
    else:
        moved = changes(old, table)
        print(f"前に確かめた表との違い：{len(moved)}か所")
        for where, x, z, rate in moved:
            print(f"  {where}　{'なし' if x is None else x} → {'なし' if z is None else z}" + ("" if rate is None else f"（{rate:+.2%}）"))
    import calc                                          # 着地の計算は、ここでだけ使う
    calc.SETTINGS["table"] = None
    after = {c: v["landing"] / 100 for c, v in calc.cases(data, y, n, {"table": dict(table)})[0].items()}
    before = None
    if isinstance(old, dict):
        try:
            before = {c: v["landing"] / 100 for c, v in calc.cases(data, y, n, {"table": {**table, **old}})[0].items()}
        except ValueError:
            print("前の表では、着地を計算できません。")
    print(f"着地（{y}年度の第{n}期締め、億円）：" + "　".join(f"{c} " + (f"{before[c]:.2f} → {after[c]:.2f}（{after[c] - before[c]:+.2f}）" if before else f"{after[c]:.2f}") for c in after))
    for r in checked(data, table, y, n)["unconfirmed"]:
        print(f"特に注意：{r['why']}。元の資料と、目で照らしてください。")
    if not sure:
        print("指紋は書いていません。上の全部を元の資料と照らしてから、--確かめた を付けて、もう一度動かしてください。")
        return 1
    MARKS.write_text(json.dumps({**marks(table), "table": {k: table[k] for k in MARKED}}, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"指紋を作りました：{MARKS}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    if len(sys.argv) < 2:
        raise SystemExit("元データのファイル（parts.json）を指定してください。")
    sys.exit(main(sys.argv[1:]))
