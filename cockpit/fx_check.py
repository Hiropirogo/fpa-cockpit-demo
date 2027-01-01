# -*- coding: utf-8 -*-
"""着地に使うレートと通貨の検査。1つでも欠けた・読めない・知らない・おかしいものがあれば、その締めの着地は出さない（保留）。

別の値で代えて計算を続けることはしない。理由には、どの会社の・どの通貨の・どの月かを全部書く。
契約リベート・在庫の明細は、着地に入れる設定のときだけ調べる（problems の rebate と cons。決まりは付録FのF8）。入れない設定なら、欠けていても見ない。
fx_table.json の、着地に使う部分には指紋を付けてある（fx_fingerprint.json）。1文字でも変われば保留になる。
レートを新しくしたとき：
  python cockpit/fx_check.py demo/snapshots/parts.json              前に確かめた表との違いと、着地の変化を並べて出す（書かない）
  python cockpit/fx_check.py demo/snapshots/parts.json --確かめた   元の資料と1つずつ照らした後で、指紋を作り直す
締めを選ぶときは --締め 2025-6（ふだんは2025年度の第6期）。"""
from __future__ import annotations

from collections import defaultdict, namedtuple
import hashlib
import json
import math
from pathlib import Path
import sys

import intake

HERE = Path(__file__).resolve().parent
FILE, MARKS = HERE / "fx_table.json", HERE / "fx_fingerprint.json"
MARKED = ("companies", "buyers", "tx", "rates", "market")       # 着地に使う部分
DETAIL = {"rebate": ("contracts", "booked"), "cons": ("inventory",)}      # 着地に入れる設定のときだけ使う明細
EVERY = (*MARKED, *DETAIL["rebate"], *DETAIL["cons"])
PARTS = {"companies": "会社の通貨", "buyers": "グループ内の買う会社", "tx": "取引先の通貨", "rates": "会社のレート", "market": "市場のレート", "contracts": "契約リベートの契約", "booked": "契約リベートの計上", "inventory": "グループ内の在庫"}
WORD = {"JPY": "円", "USD": "ドル", "CNY": "元", "MXN": "ペソ"}
LAND = {"JP": "JPY", "US": "USD", "CN": "CNY", "MX": "MXN"}      # 元データの取引先の国（custland）と通貨
RANGE = (0.5, 2.0)              # 予算のレートの、この倍の範囲を外れたらおかしい。3年分の実際は、大きい側でも1.25倍まで
# 前の月から動いてよい幅。2023〜2025年の実際の最大（ドル7.1%、元5.7%、ペソ12.5%。どれも2024年）の約1.4倍。
# 狭くすると本当に大きく動いた月まで止まり、広くすると誤りを見逃す。止まったときは、元の数字を確かめてから幅か指紋を直す
JUMP = {"USD": 0.10, "CNY": 0.08, "MXN": 0.175}
SAME = 1e-6                     # 同じ月の同じレートどうしの、許す差（円）
MATCH = 1e-4                    # 売上明細から逆算したレートの比との、許す差（実際のずれは最大0.0000014）
# 契約リベートと在庫の明細の検査の線（付録FのF8）。どれも、ちょうど同じ差なら合格
BOOK_YEN = 1000                 # 計上の合計と、損益の値引・リベートの、許す差（円）
BOOK_RATE = 0.001               # 計上の円÷契約の通貨の額と、その期の実績のレートの、許す差（レートに対する割合）
STOCK_QTY = 0.1                 # 在庫の数量の、許す差（個）
STOCK_YEN = 1000                # 在庫の金額の、許す差（円。買う会社の通貨の額は、その月の実績のレートで円に直して比べる）
STOCK_ZERO = 1e-6               # この数量まで（個）は、在庫が残っていないとみなす（小数の計算の誤差）
CLOSES = (3, 6, 9, 12)          # 四半期末の期。計上の行を書いてよい期で、契約が替わってよい期
STAGES = ("parts", "wip", "fg")  # 期末の在庫の段階（部品・仕掛品・製品）。ほかの名前があれば止める
UNSEEN = "KAKU-R-2022-100003"   # 元データより前の年度に始まり、前の年度の明細がなくても止めない、ただ1本の契約（付録FのF2）
AHEAD = 1                       # 判定期間の終わりは、今年度の何年後の年度までよいか（翌年度まで）
METHODS = ("all", "excess")     # 契約リベートの方式。all＝届いた段階の率を全額に ／ excess＝段階ごとの帯に、その段階の率
SLACK = 1e-7                    # 小数の計算の誤差のゆとり（許す差に対する割合）。ちょうどの差を、誤差で落とさないため
M = 1e6                         # 元データの金額は百万円、明細は円

# --- 計算が読む表の一覧。着地・リベート・在庫・不足額・判定待ちが新しい表や勘定を読むときは、ここに足す（detail_check.py が、足し忘れを見つける）---
# 元データ（parts.json）。鍵の列（同じ行とみなす列）と数の列は、入口の検査の一覧（intake.TABLES）と同じものを使う
#   say 画面の言葉 ／ version・item 版と項目の列（なければ None）／ use 計算に使う項目 {番号: 言葉}。ほかの項目の行は見ない
#   need あるはずの行 [(版, 項目, 会社, 期)]。今年度の、実績は締めた月まで、予算は12か月。項目の None は「外部の取引先の行が1つ以上」
#   together 片方だけが0になってはいけない列の組（pvm は、数量、円、予算レートの円、原価の円、予算レートの原価）。検査は intake._row にある
_OP = {"REV_EXT": "外部売上", "REV_IC": "グループ内売上", "REV_DED": "値引・リベート", "C_STD": "標準原価", "C_VAR": "原価差異", "C_MFG": "工場の費用", "S_PERS": "販管の人件費", "S_DEP": "販管の償却費", "S_FRT": "運賃", "S_WAR": "保証費", "S_OTH": "そのほかの販管費"}      # metrics.PL_NAMES と同じ言葉
_USED = {"op_local": "会社の通貨の営業利益", "usd_sales": "ドル建ての売上", "mat_STEEL": "鋼材", "mat_ALUMINUM": "アルミ", "mat_COPPER": "銅", "mat_RESIN": "樹脂", "mat_SEMICON": "半導体", "mat_RUBBER": "ゴム", "mat_CPI": "物価に連動する材料"}
_ALL, _FOUR, _FIVE, _SELL = tuple(range(1, 13)), intake.COMPANIES, intake.WITH_GROUP, ("1000", "3000", "CONS")      # _SELL は、グループ内へ売る会社と連結
Read = namedtuple("Read", "say version item use need together")
READS = {
    "pl": Read("損益", 3, 4, _OP, [(v, a, _SELL if a == "REV_IC" else _FIVE, CLOSES if a == "REV_DED" else _ALL) for v in ("ACT", "PLN") for a in _OP if v == "ACT" or a not in ("REV_DED", "C_VAR")], ()),      # 値引・リベートの実績は四半期末だけ。予算には、値引・リベートと原価差異がない
    "scen_m": Read("会社の通貨の利益と材料の使用額", None, 3, _USED, [("ACT", "op_local", _FOUR, _ALL), ("ACT", "usd_sales", ("1000",), _ALL), *(("ACT", a, _FOUR, _ALL) for a in _USED if a[:4] == "mat_")], ()),
    "pvm": Read("売上明細", 5, None, None, [(v, None, _FOUR, _ALL) for v in ("ACT", "PLN")], (6, 7, 8, 9, 10)),
    "costvar": Read("原価差異", None, 3, {"標準原価改定": "標準原価の改定"}, [("ACT", "標準原価改定", _FOUR, (1,))], ()),
    "fx_m": Read("元データの為替の表", None, None, None, [("ACT", None, ("USD", "CNY"), _ALL)], ()),
}
# 上の「あるはず」の例外。(表, 会社, 項目): 始まる［年度, 期］。None は、はじめからない。買うのを始めた・やめたときは、元の資料と照らしてからここを直す
SINCE = {("scen_m", "2000", "mat_COPPER"): (2024, 4), ("scen_m", "2000", "mat_SEMICON"): (2024, 4), ("costvar", "3000", "標準原価改定"): (2024, 1), ("costvar", "4000", "標準原価改定"): (2024, 1),
         **{("scen_m", e, "mat_" + a): None for e, a in (("3000", "ALUMINUM"), ("3000", "SEMICON"), ("3000", "RUBBER"), ("4000", "COPPER"), ("4000", "SEMICON"))}}
# 会計の表（fx_table.json）。形が表ごとに違うので、検査は by の関数にある。key 1行を決める鍵 ／ need あるはずのもの ／ together 片方だけが0になってはいけない欄
Sheet = namedtuple("Sheet", "say key need together by")
SHEETS = {
    "companies": Sheet("会社の通貨", "会社", "4社", (), "problems"),
    "buyers": Sheet("グループ内の買う会社", "取引先", "売上明細に出る、9で始まる取引先", (), "problems"),
    "tx": Sheet("取引先の通貨", "会社と取引先", "今年度の売上明細に出る組", (), "problems"),
    "rates": Sheet("会社のレート", "年度・会社・通貨・期", "使う通貨の、今年度の予算と締めた月の実績。リベートを入れるときは、契約の判定期間の前の年度も", (), "problems・_past"),
    "market": Sheet("市場のレート", "月と通貨", "過ぎた残りの月と、見通しに使う月", (), "problems"),
    "contracts": Sheet("契約リベートの契約", ("no",), "契約の表に出る取引先の、今年度の12か月", (), "_contracts"),
    "booked": Sheet("契約リベートの計上", (8, 0, 1), "損益の値引・リベートと、会社・期ごとに合うだけの行", (5, 6), "_booked・_totals"),
    "inventory": Sheet("グループ内の在庫", ("year", "period"), "売買か、前の月の残りがある組の系列", (0, 1, 2, 3), "_inventory"),
}
# 読むが、着地・リベート・在庫・不足額・判定待ちの額には使わない表
ASIDE = {"bs": "売掛金。画面の別の数字と、提出の記録との照合だけ", "meta": "会社の名前と年度の一覧"}


class Hold(ValueError):
    """レートか通貨の情報が足りないので、着地を出せない。reasons に全部の理由が入る。"""

    def __init__(self, reasons):
        self.reasons = list(reasons)
        super().__init__("着地を計算していません。" + "／".join(r["why"] for r in self.reasons))


def _coin(c) -> bool:
    """知っている通貨か。並びなど、文字でないものが来ても例外にしない。"""
    return isinstance(c, str) and c in WORD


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
        out[e] = {"name": v["name"] if isinstance(v.get("name"), str) and v["name"] else e, "currency": v.get("currency") if _coin(v.get("currency")) else None, "lead": lead if type(lead) is int and 0 <= lead <= 11 else 0}
    return out


def _buyers(table) -> dict:
    """グループ内の取引先の番号と、買う会社。会社が分からないものは入れない（problems が知らせる）。表に欄がない小さな試験では、本物の表の欄。"""
    q = table.get("buyers")
    return {c: w for c, w in (q if isinstance(q, dict) else load()[0].get("buyers") or {}).items() if isinstance(w, str) and w in intake.COMPANIES}


def marks(table, parts=MARKED) -> dict:
    return {k: hashlib.sha256(json.dumps(table.get(k), ensure_ascii=False, sort_keys=True).encode("utf-8", "backslashreplace")).hexdigest() for k in parts}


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


def problems(data: dict, table, y: int, n: int, outlook="calendar", pinned: bool = False, broken: str | None = None, rebate: bool = False, cons: bool = False) -> list:
    """締め（y年度の第n期）の着地に要る情報の、足りない所とおかしい所。[{"entity", "currency", "kind", "months", "why"}]。なければ []。
    rebate・cons は、契約リベート・在庫の表による連結調整を着地に入れるか（calc.SETTINGS と同じ名前）。入れるときだけ、その明細も調べる。"""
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
            for k, v in marks(table, (*MARKED, *(DETAIL["rebate"] if rebate else ()), *(DETAIL["cons"] if cons else ()))).items():
                if known.get(k) != v:
                    tell("指紋", f"レートの表の「{PARTS[k]}」が、確かめた時の中身と違う")

    # 会社の通貨と、グループ内の買う会社
    meta = _part(data, "meta", "currency") or {}
    real = "companies" in table                          # 本物の表の形。小さな試験用の表には、会社の欄がない
    if real:
        for e in intake.COMPANIES:
            c = _part(table, "companies", e, "currency")
            if not _coin(c):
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
    buyers = _buyers(table)
    if real:
        lost = sources(data, table, y, n)
        if lost:                                         # 行が重なる・欠ける・数でないと、下の検査の答えも当てにならない
            return out + lost
        notes = _Notes(table)
        _untied(notes, untied(data, buyers, lambda e, v, kind, yy, p: yy == y and (v == "PLN" or v == "ACT" and p <= n)))
        if notes.list():
            return out + notes.list()

    # 要る通貨：会社の通貨、取引の通貨、グループ内で買う分の通貨
    need = {e: {c} for e, c in ccy.items()}
    rows = [r for r in data["pvm"] if r[1] == y and (r[5] == "PLN" or r[2] <= n) and r[0] in ccy]
    if real:                                             # 計算は、外部の取引先を番号の先頭（会社と同じ）で見分ける。違う番号の行は、黙って計算から落ちる。9で始まる番号は、上で買う会社を調べてある
        odd = defaultdict(set)
        for r in rows:
            if r[4] not in buyers and str(r[4])[:1] not in (r[0][:1], "9"):
                odd[r[0], r[4]].add(r[2])
        for (e, c), ps in sorted(odd.items()):
            tell("取引先の番号", f"{who[e]}の外部の取引先{c}の、番号の先頭が会社（{e}）と違う：{periods(e, sorted(ps))}", e, "", [month_of(y, p, lead[e]) for p in sorted(ps)])
    code = {}
    for e, c in sorted({(r[0], r[4]) for r in rows}):
        t = _part(table, "tx", f"{e}|{c}")
        if not _coin(t):
            tell("取引の通貨", f"{who[e]}の取引先{c}の、取引の通貨が{'ない' if t is None else f'分からない（{t!r}）'}", e)
            continue
        code[e, c] = t
        need[e].add(t)
        if buyers.get(c) in need:
            need[buyers[c]].add(t)

    for key, t in sorted((table.get("tx") or {}).items()):      # 「会社|取引先|製品」の指定があれば、その通貨のレートも要る
        e, *rest = str(key).split("|")
        if len(rest) == 2 and e in need:
            if _coin(t):
                need[e].add(t)
            else:
                tell("取引の通貨", f"{who[e]}の取引先{rest[0]}・製品{rest[1]}の、取引の通貨が分からない（{t!r}）", e)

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
    for e in ccy if not real else ():                    # 本物の表では、sources が調べてある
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
        total = defaultdict(lambda: [0.0, 0.0, 0])
        for r in rows:
            if r[5] == "ACT":
                total[r[0], r[4], r[2]][0] += r[7]
                total[r[0], r[4], r[2]][1] += r[8]
                total[r[0], r[4], r[2]][2] += 1
        bad = defaultdict(list)
        for (e, c, p), (yen, plan, lines) in sorted(total.items()):
            t = code.get((e, c))
            if plan and t and (t == "JPY" or (e, t) in rate):
                b, a = rate.get((e, t), (1.0, [1.0] * n))
                turn = a[p - 1] / b                      # 少額の売上や返品では、行ごとの丸め（小数4桁）だけで率がずれるので、金額の幅でも許す
                if abs(yen / plan / turn - 1) > MATCH and abs(yen - plan * turn) > 0.00005 * lines * (1 + turn) * 1.01:
                    bad[e, c, t].append(p)
        for (e, c, t), ps in bad.items():
            tell("つじつま", f"{who[e]}の取引先{c}の、取引の通貨（{WORD[t]}）・レート・売上明細の円のどれかが合わない：{periods(e, ps)}", e, t, [month_of(y, p, lead[e]) for p in ps])
    if rebate or cons:
        out += details(data, table, y, n, rebate, cons, {(r["entity"], r["currency"]) for r in out if r["kind"] == "実績"}, True)
    return out


# --- 理由の入れ物と、元データの表の共通の検査 ---------------------------------
class _Notes:
    """理由の入れ物。会社・通貨・文が同じ理由は1つにまとめ、期（暦の月）を全部書く。"""

    def __init__(self, table):
        self.info, self.found = companies(table if isinstance(table, dict) and "companies" in table else load()[0]), {}

    def name(self, e):
        return self.info[e]["name"] if e in self.info else "連結" if e == "CONS" else f"知らない会社（{e}）"

    def month(self, e, at):
        return month_of(*at, self.info[e]["lead"] if e in self.info else 0)

    def add(self, kind, why, e="", c="", periods=()):
        self.found.setdefault((kind, why, e if e in self.info else "", c if isinstance(c, str) else ""), set()).update(periods)

    def span(self, e, periods):
        """[(年度, 期)] → 2025年度第1期（2025年4月）、… 。3つ以上続く期は「〜」でつなぐ。"""
        say = lambda at: f"{at[0]}年度第{at[1]}期（{int(m[:4])}年{int(m[5:])}月）" if (m := self.month(e, at)) else ""  # noqa: E731
        runs = []
        for at in sorted(periods):
            if runs and at[0] * 12 + at[1] - runs[-1][-1][0] * 12 - runs[-1][-1][1] == 1:
                runs[-1].append(at)
            else:
                runs.append([at])
        return "、".join(f"{say(r[0])}〜{say(r[-1])}" if len(r) > 2 else "、".join(map(say, r)) for r in runs)

    def list(self):
        return [{"entity": e, "currency": c, "kind": kind, "months": [self.month(e, at) for at in sorted(ps)], "why": why + (f"：{self.span(e, ps)}" if ps else "")} for (kind, why, e, c), ps in self.found.items()]


def _read(data, name, years, wanted) -> tuple:
    """元データの表を1回読み、wanted(会社, 版, 年度, 期) が真の行だけを調べる。({(会社, 版, 項目, (年度, 期))}, [おかしい行の (会社, 中身の言葉, 取引先, (年度, 期) か None, 理由)])。
    おかしいのは、鍵が同じ行が2つある、知らない番号や項目、数でない値、片方だけの0。年度が読めない行は、どの年度か分からないので、いつでもおかしいとする。"""
    spec, (size, _, fixed, same, _) = READS[name], intake.TABLES[name]
    have, bad, seen, known = set(), [], set(), set(data["meta"]["gfys"])
    use = None if spec.use is None else tuple(spec.use)
    for i, r in enumerate(data[name]):
        r = r if isinstance(r, list) else []
        item, v = r[spec.item] if use and len(r) == size else None, r[spec.version] if spec.version and len(r) == size else "ACT"
        if len(r) > 2 and type(r[1]) is int and r[1] in known:
            if r[1] not in years or isinstance(v, str) and v[:3] == "FCQ" or use and item not in use and item in fixed[spec.item]:
                continue                                 # 使わない年度・公式見通し・使わない項目
            if type(r[2]) is int and 1 <= r[2] <= 12 and not wanted(r[0], v, r[1], r[2]):
                continue
        why = intake._row(name, r, known, data)
        if why is None:
            key = tuple(r[:same])
            why = "同じ行が2つ以上ある" if key in seen else None
            seen.add(key)
            have.add((r[0], v, item if name != "pvm" else r[4], (r[1], r[2])))
        if why:
            at = (r[1], r[2]) if len(r) > 2 and _period(r[1:3]) else None
            e = r[0] if r and isinstance(r[0], str) else ""
            word = "、".join([*(["予算" if v == "PLN" else "実績"] if spec.version else []), *([f"取引先{r[4]}"] if name == "pvm" and len(r) == size else []), *([spec.use.get(item, str(item)) if isinstance(item, str) else str(item)] if use else []), *([] if at else [f"{i + 1}行目"])])
            bad.append((e, word, r[4] if name == "pvm" and len(r) == size else None, at, why))
    return have, bad


def _tell(notes, name, bad):
    for e, word, _, at, why in bad:
        who = WORD[e] if name == "fx_m" and e in WORD else notes.name(e)
        notes.add("元データ", f"{who}の{READS[name].say}（{word or '月の平均'}）に、おかしい行がある（{why}）", e, "", [at] if at else [])


def sources(data, table, y: int, n: int) -> list:
    """計算が読む元データの表（READS）の、今年度の行の、重なり・欠け・数でない値・片方だけの0。problems と同じ形。
    取引先の売上がない月は、行がなくてよい。会社の月が丸ごとないときと、あるはずの項目がないときに止める。"""
    notes, buyers = _Notes(table), _buyers(table)
    for name, spec in READS.items():
        have, bad = _read(data, name, {y}, lambda e, v, yy, p: v != "ACT" or p <= n)
        _tell(notes, name, bad)
        if name == "pvm":                                # 会社の月に、外部の取引先の行が1つ以上あるか
            have = {(e, v, None, at) for e, v, c, at in have if c not in buyers}
        lost = defaultdict(lambda: ([], []))             # {(会社, 版, 期): (ない項目, あるはずの項目)}
        for v, item, who, periods in spec.need:
            for e in who:
                start = SINCE.get((name, e, item), (0, 0))
                for p in periods if start else ():
                    if (y, p) >= start and (v != "ACT" or p <= n):
                        lost[e, v, p][1].append(item)
                        if (e, v, item, (y, p)) not in have:
                            lost[e, v, p][0].append(item)
        told = {(e, at) for e, _, _, at, _ in bad}       # おかしい行がある月は、上で知らせてある
        for (e, v, p), (gone, due) in sorted(lost.items()):
            if gone and (e, (y, p)) not in told:
                side = ("の予算" if v == "PLN" else "の実績") if spec.version else ""
                what = "" if gone == due else f"（{'・'.join(spec.use[a] for a in gone)}）"
                notes.add("元データ", f"{WORD[e] if name == 'fx_m' else notes.name(e)}の{spec.say}{side}{what}の行が、{'丸ごと' if gone == due else ''}ない", e, "", [(y, p)])
    return notes.list()


# --- 契約リベートと在庫の明細（付録FのF8）-----------------------------------
def _num(v) -> bool:
    return type(v) in (int, float) and math.isfinite(v)


def _period(at) -> bool:
    """[年度, 期] か。"""
    return isinstance(at, (list, tuple)) and len(at) == 2 and all(type(v) is int for v in at) and 2000 <= at[0] <= 2100 and 1 <= at[1] <= 12


def _apart(gap, limit) -> bool:
    """差が、許す差より大きいか。ちょうど同じなら大きくない。"""
    return abs(gap) > limit * (1 + SLACK)


def _between(start, end) -> list:
    """判定期間の [(年度, 期)]。"""
    return [(k // 12, k % 12 + 1) for k in range(start[0] * 12 + start[1] - 1, end[0] * 12 + end[1])]


def _actual(table, y, e, c, p):
    """会社のレートの実績。円は1。ない・おかしいときは None。"""
    v = 1.0 if c == "JPY" else _part(table, "rates", str(y), e, c, "A", p - 1)
    return v if _good(v) else None


def _label(notes, c) -> str:
    return f"{notes.name(c['entity'])}の取引先{c['customer']}の契約（{c['no']}）"


def stale(table, rebate: bool = True, cons: bool = True) -> list:
    """レートと契約の表が、確かめた時の中身（指紋）と違う所。problems と同じ形。年度末の参考の額の前に使う。"""
    try:
        known = json.loads(MARKS.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        known = {}
    now = marks(table, (*MARKED, *(DETAIL["rebate"] if rebate else ()), *(DETAIL["cons"] if cons else ())))
    return [{"entity": "", "currency": "", "kind": "指紋", "months": [], "why": f"レートの表の「{PARTS[k]}」が、確かめた時の中身と違う"} for k, v in now.items() if known.get(k) != v]


def details(data, table, y: int, n: int, rebate: bool = True, cons: bool = True, told=frozenset(), checked: bool = False) -> list:
    """契約リベートと在庫の明細の、足りない所とおかしい所。problems と同じ形。told は、今年度の実績のレートの欠けを、もう知らせた（会社, 通貨）。checked は、今年度の元データの表を、もう調べたか。"""
    notes = _Notes(table)
    if not checked and "companies" in table:
        lost = sources(data, table, y, n)
        if lost:
            return lost
    first = min(_part(data, "meta", "gfys") or {r[1] for r in data["pvm"]} or {y})      # 元データの最初の年度。これより前の明細はない
    if rebate:
        known, used = _contracts(notes, table, y)
        rows = _booked(notes, table, y, n, known)
        _totals(notes, data, y, n, first, used, rows)
        _past(notes, data, table, y, n, first, used, rows, told)
        _budget(notes, data, y)
    if cons:
        _inventory(notes, data, table, y, n, first)
    return notes.list()


def _contracts(notes, table, y):
    """契約の表。({表にある番号: [形の正しい契約]}, [着地に計算する契約])。"""
    rows, good, numbers = table.get("contracts"), [], defaultdict(int)
    if not isinstance(rows, list) or not rows:
        notes.add("契約", "契約リベートの契約の表がない、または形が違う")
        rows = []
    for i, c in enumerate(rows):
        c = c if isinstance(c, dict) else {}
        lost = [w for k, w in (("no", "番号"), ("entity", "会社"), ("customer", "取引先"), ("ccy", "契約の通貨")) if not isinstance(c.get(k), str) or not c[k]]
        ends = [tuple(c[k]) for k in ("start", "end") if _period(c.get(k))]
        if len(ends) < 2 or ends[0] > ends[1]:
            lost.append("判定期間")
        if isinstance(c.get("no"), str):
            numbers[c["no"]] += 1
        if lost:
            notes.add("契約", f"契約の表の{i + 1}行目（{notes.name(c.get('entity')) if isinstance(c.get('entity'), str) else '会社なし'}の取引先{c.get('customer')}、番号{c.get('no')}）の、{'・'.join(lost)}がない、または読めない", c.get("entity") if isinstance(c.get("entity"), str) else "", c.get("ccy"), ends)
        elif c["entity"] not in intake.COMPANIES:
            notes.add("契約", f"契約の表の{i + 1}行目（取引先{c['customer']}、番号{c['no']}）の会社（{c['entity']}）が、会社の表にない", "", c["ccy"], _between(*ends))
        else:
            good.append(c)
    whole = {id(c): _between(c["start"], c["end"]) for c in good}
    # 中身は、今年度までに始まった契約の全部を調べる。それより前に終わった契約も、「判定待ち」の額の計算に使うため。明細・レート・計上との突き合わせは、下の used だけ
    begun, inner = [c for c in good if c["start"][0] <= y], _buyers(table)
    for c in begun:
        e, ccy, say, when = c["entity"], c["ccy"], _label(notes, c), whole[id(c)]
        tell = lambda why: notes.add("契約", f"{say}{why}", e, ccy, when)  # noqa: B023, E731
        if numbers[c["no"]] > 1:
            tell("と同じ番号が、契約の表にほかにもある")
        if c["customer"] in inner:
            tell(f"は、グループ内の取引先（{notes.name(inner[c['customer']])}）との契約で、契約リベートの対象ではない")
        j = c.get("judged")                              # 記録がないことは、止める理由ではない（戻さない扱いで計算する）。あるのに判定日が読めないときだけ止める
        if j is not None and not (isinstance(j, dict) and _period(j.get("from"))):
            tell(f"の判定の記録の、判定日が［年度, 期］の形でない（{j.get('from') if isinstance(j, dict) else j!r}）")
        if c["end"][0] > y + AHEAD:
            tell("の判定期間の終わりが、翌年度より後")
        if c["end"][1] not in CLOSES or c["start"][1] % 3 != 1:      # 計上は四半期ごとなので、途中で替わると、どちらの契約の分か分からない
            tell("の替わり目（初めか終わり）が、四半期の区切りでない")
        if c.get("method") not in METHODS:
            tell(f"の方式が{'ない' if c.get('method') is None else '分からない（' + repr(c['method']) + '）'}")
        if c.get("method") == "excess" and c.get("right") is not False:
            tell(f"は、超えた分だけ率が変わる方式なのに、追加購入の「重要な権利」に当たらないという判定の記録（right が偽）が{'ない' if c.get('right') is None else 'ついていない（' + repr(c['right']) + '）'}")
        tiers = c.get("tiers")
        if not isinstance(tiers, list) or not tiers or not all(isinstance(t, list) and len(t) == 2 and _num(t[0]) and _num(t[1]) for t in tiers):
            tell("の段階の表がない、または数でない値がある")
        else:
            if tiers[0][0] != 0:
                tell(f"の段階の初めが0でない（{tiers[0][0]:,}）")
            if any(a[0] >= b[0] for a, b in zip(tiers, tiers[1:])):
                tell(f"の段階の金額が、小さい順でない（{'、'.join(f'{t[0]:,}' for t in tiers)}）")
            if any(not 0 <= t[1] < 1 for t in tiers):
                tell(f"の率が、0以上1未満でない（{'、'.join(f'{t[1]:g}' for t in tiers)}）")
        t = _part(table, "tx", f"{e}|{c['customer']}")
        if ccy != t:
            tell(f"の通貨（{WORD.get(ccy, ccy)}）が、その取引先の取引の通貨（{'ない' if t is None else WORD.get(t, t) if isinstance(t, str) else repr(t)}）と違う")
        for other in good:                               # 同じ取引先の、別の契約との重なり。2本とも計算するときは、1回だけ書く
            if other is not c and (other["entity"], other["customer"]) == (e, c["customer"]) and not (any(other is q for q in begun) and (tuple(other["start"]), good.index(other)) < (tuple(c["start"]), good.index(c))):
                both = sorted(set(when) & set(whole[id(other)]))
                if both:
                    notes.add("契約", f"{say}の判定期間が、別の契約（{other['no']}）と重なる", e, ccy, both)
    blind = {(c.get("entity"), c.get("customer")) for c in rows if isinstance(c, dict) and not any(c is q for q in good) and isinstance(c.get("entity"), str) and isinstance(c.get("customer"), str)}
    cover = defaultdict(set)
    for c in good:
        cover[c["entity"], c["customer"]].update(whole[id(c)])
    for (e, customer), months in sorted(cover.items()):
        gap = [(y, p) for p in range(1, 13) if (y, p) not in months]
        if gap and (e, customer) not in blind:           # 期間が読めない契約がある取引先は、上で知らせてある
            notes.add("契約", f"{notes.name(e)}の取引先{customer}の契約がない月がある", e, "", gap)
    # 着地に計算するのは、判定期間に今年度の月が入る契約と、前の年度に終わった契約（精算がまだなら差額が残る）。UNSEEN の1本だけは、前の年度に終わったあと、明細がないので外れる（付録FのF2）
    return {no: [c for c in good if c["no"] == no] for no in numbers}, [c for c in begun if c["end"][0] >= y - 1 and not (c["no"] == UNSEEN and c["end"][0] < y)]


def until(booked, y: int, n: int) -> list:
    """計上の行のうち、締めた月（y年度の第n期）まで。後の行は、番号も中身も見ずに落とす。年度と期が読めない行は残す（problems が止める）。検査も計算も、この関数で選ぶ。"""
    return [b for b in booked if not (isinstance(b, list) and _period(b[:2]) and tuple(b[:2]) > (y, n))]


def _booked(notes, table, y, n, known) -> list:
    """計上の表。締めまでの行を返す。番号が誤っていると、どの契約の計上か分からなくなるので、前の年度の行も調べる。"""
    rows, out, times = table.get("booked"), [], defaultdict(int)
    if not isinstance(rows, list):
        notes.add("計上", "契約リベートの計上の表がない、または形が違う")
        return out
    for i, b in enumerate(rows):
        if not until([b], y, n):
            continue
        b = b if isinstance(b, list) else []
        when = [tuple(b[:2])] if _period(b[:2]) else []
        cell = lambda k: b[k] if len(b) > k else None  # noqa: B023, E731
        lost = [w for k, w in ((2, "会社"), (3, "取引先"), (4, "通貨"), (8, "契約の番号")) if not isinstance(cell(k), str) or not cell(k)] + [w for k, w in ((5, "円"), (6, "契約の通貨の額")) if not _num(cell(k))]
        if not when or lost:
            notes.add("計上", f"計上の表の{i + 1}行目（{notes.name(cell(2)) if isinstance(cell(2), str) else '会社なし'}の取引先{cell(3)}、契約{cell(8)}）の、{'・'.join([*([] if when else ['年度と期']), *lost])}がない、または読めない", cell(2) if isinstance(cell(2), str) else "", cell(4), when)
            continue
        yy, p, e, customer, ccy, yen, amount, _, no = b[:9]      # 8列目の「円のレート」は、着地に使わない
        out.append(b)
        say, add = f"{notes.name(e)}の取引先{customer}の計上（契約{no}）", lambda why: notes.add("計上", why, e, ccy, when)  # noqa: B023
        times[no, yy, p] += 1
        if times[no, yy, p] == 2:
            add(f"{say}の行が、同じ期に2つ以上ある")
        if p not in CLOSES:
            add(f"{say}が、四半期末でない期にある")
        if no not in known:
            add(f"{say}の契約の番号が、契約の表にない")
        elif known[no]:                                  # 形の正しい契約がなければ、契約の側で知らせてある
            c = min(known[no], key=lambda c: sum(a != q for a, q in zip((c["entity"], c["customer"], c["ccy"]), (e, customer, ccy))))  # noqa: B023
            off = [f"{w}（契約は{q}）" for w, a, q in (("会社", e, notes.name(c["entity"])), ("取引先", customer, c["customer"]), ("通貨", ccy, WORD.get(c["ccy"], c["ccy"]))) if a != {"会社": c["entity"], "取引先": c["customer"], "通貨": c["ccy"]}[w]]
            if off:
                add(f"{say}の{'・'.join(off)}が、その番号の契約と違う")
                continue
            if (yy, p) < tuple(c["start"]):              # 終わったあとの計上は、精算なので認める
                add(f"{say}が、契約の判定期間が始まる前の期にある")
            a = _actual(table, yy, e, ccy, p)            # ないときは _past が知らせる
            if a and _apart(yen - amount * a, BOOK_RATE * abs(amount * a)):
                add(f"{say}の、円と契約の通貨の額の比が、その期の実績のレートと{BOOK_RATE:.1%}を超えて違う")
    return out


def _gaps(data, rows) -> dict:
    """計上の会社・期ごとの合計と、損益の値引・リベートの差。{(会社, 年度, 期): (差, {計上の行がある取引先})}。許す差を超えたものだけ。締めまでに絞るのは、呼ぶ側。"""
    paid, booked = defaultdict(float), defaultdict(list)
    for r in data["pl"]:
        if r[3] == "ACT" and r[4] == "REV_DED" and r[0] in intake.COMPANIES:
            paid[r[0], r[1], r[2]] -= r[5] * M
    for b in rows:
        booked[b[2], b[0], b[1]].append(b)
    out = {}
    for at in set(paid) | set(booked):
        gap = math.fsum(b[5] for b in booked.get(at, ())) - paid.get(at, 0.0)
        if _apart(gap, BOOK_YEN):
            out[at] = gap, {b[3] for b in booked.get(at, ())}
    return out


def _mismatch(notes, e, gap, here, lack=()) -> str:
    return f"{notes.name(e)}の計上の合計が、損益の値引・リベートと{gap:+,.0f}円違う（計上の行がある取引先：{'、'.join(sorted(here)) or 'なし'}" + (f"。契約があるのに行がない取引先：{'、'.join(sorted(lack))}" if lack else "") + "）"


TIE = 0.01                                               # 百万円。売上明細の行ごとの丸め（小数4桁）が、会社の1か月分たまった幅より大きく取る
LOOSE = {("1000", 2024, 12): -150.0, ("1000", 2025, 1): 150.0}      # 製品の付かない売上（損益だけにある外部売上）があると確かめた月と、その額（明細 − 損益、百万円）。新しく見つかったら、入れ忘れでないと確かめてから、ここに足す


def untied(data, buyers, wanted) -> dict:
    """売上明細の合計が、損益の売上と合わない所。{(会社, 版, "グループ内"か"外部", (年度, 期)): 差（明細 − 損益、百万円）}。wanted(会社, 版, 種類, 年度, 期) が真の所だけを見る。
    会社の1か月のうち、取引先や製品の行の一部だけが抜けても、ここで分かる。確かめずみの「製品の付かない売上」の月は、その額を引いてから比べる。"""
    gap = defaultdict(list)
    for r in data["pvm"]:
        kind = "グループ内" if r[4] in buyers else "外部"
        if wanted(r[0], r[5], kind, r[1], r[2]):
            gap[r[0], r[5], kind, (r[1], r[2])].append(r[7])
    for r in data["pl"]:
        kind = {"REV_IC": "グループ内", "REV_EXT": "外部"}.get(r[4])
        if kind and r[0] in intake.COMPANIES and wanted(r[0], r[3], kind, r[1], r[2]):
            gap[r[0], r[3], kind, (r[1], r[2])].append(-r[5])
    sums = {k: math.fsum([*v, -LOOSE.get((k[0], *k[3]), 0.0) if k[1:3] == ("ACT", "外部") else 0.0]) for k, v in gap.items()}
    return {k: v for k, v in sorted(sums.items()) if not abs(v) <= TIE}


def _untied(notes, found):
    for (e, v, kind, at), gap in found.items():
        notes.add("売上明細", f"{notes.name(e)}の{kind}の売上明細（{'実績' if v == 'ACT' else '予算'}）の合計が、損益の売上と{gap:+,.3f}百万円違う。行の入れ忘れか重なりの疑い", e, "", [at])


def _totals(notes, data, y, n, first, used, rows):
    """計上の会社・期ごとの合計と、損益の値引・リベート。今年度と、計算する契約の判定期間に入る前の年度。それより前の年度は、waiting_lost が契約ごとに調べる。"""
    years, spans = defaultdict(lambda: {y}), {id(c): set(_between(c["start"], c["end"])) for c in used}
    for c in used:
        years[c["entity"]] |= {yy for yy, _ in spans[id(c)] if first <= yy < y}
    for (e, yy, p), (gap, here) in sorted(_gaps(data, rows).items()):
        if e in intake.COMPANIES and yy in years[e] and (yy, p) <= (y, n):
            lack = {c["customer"] for c in used if c["entity"] == e and p in CLOSES and (yy, p) in spans[id(c)]} - here
            notes.add("計上", _mismatch(notes, e, gap, here, lack), e, "", [(yy, p)])


def _past(notes, data, table, y, n, first, used, rows, told):
    """計算する契約の、前の年度の明細・レート・計上と、マイナスの売上。"""
    sales, due = defaultdict(float), defaultdict(set)    # due は、前の年度の明細が要る {(会社, (年度, 期)): {取引先}}。最初の年度の締めの、1つ前の年度だけは、予算で推計するので要らない
    for c in used:
        for at in _between(c["start"], c["end"]):
            if at[0] < y and not (y == first and at[0] == first - 1):
                due[c["entity"], at].add(c["customer"])
    if "companies" in table:
        have, bad = _read(data, "pvm", {at[0] for _, at in due}, lambda e, v, yy, p: v == "ACT" and (e, (yy, p)) in due)
        if bad:
            _tell(notes, "pvm", bad)
            return
        inner = _buyers(table)
        seen = {(e, at) for e, _, c, at in have if c not in inner}      # 会社の月があるかは、外部の取引先の行で見る
    else:
        seen = {(r[0], (r[1], r[2])) for r in data["pvm"] if r[5] == "ACT"}
    for (e, at), who in sorted(due.items()):
        if (e, at) not in seen:
            notes.add("契約", f"{notes.name(e)}の、前の年度の売上明細が丸ごとない月がある（契約のある取引先：{'、'.join(sorted(who))}）", e, "", [at])
    if "companies" in table:                              # 契約のある会社の、前の年度の月は、明細の合計を損益と照らす（取引先1つの抜けは、行の有無では分からない）
        _untied(notes, untied(data, _buyers(table), lambda e, v, kind, yy, p: v == "ACT" and kind == "外部" and (e, (yy, p)) in due))
    for r in data["pvm"]:
        if r[5] == "ACT" and (r[1], r[2]) <= (y, n):
            sales[r[0], r[4], r[1], r[2]] += r[7] * M
        elif r[5] == "PLN" and r[1] == y == first:       # 元データより前の月の売上は、今年度の予算の同じ期で代える（推計。付録FのF3）
            sales[r[0], r[4], y - 1, r[2]] += r[7] * M
    for c in used:
        e, customer, ccy, say = c["entity"], c["customer"], c["ccy"], _label(notes, c)
        when = [at for at in _between(c["start"], c["end"]) if at <= (y, n)]
        mine = [b for b in rows if b[8] == c["no"] and b[0] >= first]
        for yy in sorted({q for q, _ in when if first <= q < y}):
            months = [at for at in when if at[0] == yy]
            if any(sales.get((e, customer, *at)) for at in months) and not any(b[0] == yy for b in mine):
                notes.add("計上", f"{say}の対象の売上があるのに、前の年度の計上がない", e, ccy, months)
        need = {at for at in when if at[0] == y or (e, at) in seen} | {(b[0], b[1]) for b in mine}
        for t in sorted({ccy, notes.info[e]["currency"]} if e in notes.info else {ccy}, key=str):
            lost = [at for at in need if _actual(table, at[0], e, t, at[1]) is None and not (at[0] == y and (e, t) in told)]
            if lost:
                notes.add("契約", f"{say}の計算に使う、{notes.name(e)}の{WORD.get(t, t)}の実績のレートがない、またはおかしい", e, t, lost)
        known = {at: sales.get((e, customer, *at), 0.0) for at in when}
        _minus(notes, c, known, math.fsum(known.values()) if tuple(c["end"]) <= (y, n) else None)


def waiting_lost(data, table, y: int, n: int) -> dict:
    """判定待ち（着地の外）に出す契約のうち、額を計算できないもの。{契約の番号: [理由の文]}。なければ {}。着地は止めない。
    着地に計算しない、前に終わった契約だけを見る。明細の月の欠け・重なり・片方だけの0、計上の合計と損益の値引・リベートの違い、レートの欠け。形のおかしい契約や計上の行は、problems が着地ごと止める。"""
    quiet = _Notes(table)                                # ここで出る理由は使わない（problems が知らせる）
    first, (known, used) = min(data["meta"]["gfys"]), _contracts(quiet, table, y)
    rows = _booked(quiet, table, y, n, known)
    mine = [c for q in known.values() for c in q if c["start"][0] <= y and not any(c is u for u in used)]
    if not mine:
        return {}
    months = {id(c): [at for at in _between(c["start"], c["end"]) if first <= at[0] and at <= (y, n)] for c in mine}
    guess = {id(c): [(first, p) for yy, p in _between(c["start"], c["end"]) if yy == first - 1] for c in mine}      # 元データより前の月は、最初の年度の予算の、同じ期で推計する（付録FのF3）
    due = {(c["entity"], v, at) for c in mine for v, q in (("ACT", months), ("PLN", guess)) for at in q[id(c)]}
    have, bad = _read(data, "pvm", {at[0] for *_, at in due}, lambda e, v, yy, p: (e, v, (yy, p)) in due)
    inner = _buyers(table)
    seen, gaps, out = {(e, v, at) for e, v, c, at in have if c not in inner}, _gaps(data, rows), {}
    for c in mine:
        notes, e, say = _Notes(table), c["entity"], _label(_Notes(table), c)
        for v, word, q in (("ACT", "", months[id(c)]), ("PLN", "の予算", guess[id(c)])):
            lost = [at for at in q if (e, v, at) not in seen]
            if lost:
                notes.add("判定待ち", f"{say}の計算に使う、{notes.name(e)}の売上明細{word}が丸ごとない", e, "", lost)
        _tell(notes, "pvm", [x for x in bad if x[0] == e and x[2] in (c["customer"], None) and (x[3] is None or x[3] in {*months[id(c)], *guess[id(c)]})])
        closes = {at for at in months[id(c)] if at[1] in CLOSES} | {(b[0], b[1]) for b in rows if b[8] == c["no"]}      # 終わったあとの精算の期も
        for at in sorted(closes):
            if (e, *at) in gaps:
                notes.add("判定待ち", _mismatch(notes, e, *gaps[(e, *at)]), e, "", [at])
        for t in sorted({c["ccy"], notes.info[e]["currency"]} - {None}):
            lost = [at for at in {*months[id(c)], *closes} if _actual(table, at[0], e, t, at[1]) is None]
            if lost:
                notes.add("判定待ち", f"{say}の計算に使う、{notes.name(e)}の{WORD.get(t, t)}の実績のレートがない、またはおかしい", e, t, lost)
            if guess[id(c)] and t != "JPY" and not _good(_part(table, "rates", str(first), e, t, "B")):
                notes.add("判定待ち", f"{say}の推計に使う、{notes.name(e)}の{WORD.get(t, t)}の{first}年度の予算のレートがない、またはおかしい", e, t)
        if notes.found:
            out[c["no"]] = [r["why"] for r in notes.list()]
    return out


def minus_sales(table, contract, sales: dict, whole=None) -> list:
    """契約の対象の売上のマイナス。sales は {(年度, 期): 額}（円でも契約の通貨でもよい）、whole は判定期間全体の売上 W（分からなければ None）。
    problems は、締めた月の実績で調べる。残りの月の見込みと W は、契約リベートの計算が、出した後にこの関数で調べて Hold にする。"""
    notes = _Notes(table)
    _minus(notes, contract, sales, whole)
    return notes.list()


def _minus(notes, contract, sales, whole):
    e, ccy, say = contract["entity"], contract["ccy"], _label(notes, contract)
    lost = [at for at, v in sales.items() if v < -SLACK]
    if lost:
        notes.add("契約", f"{say}の対象の売上が、マイナスの月がある", e, ccy, lost)
    if whole is not None and whole < -SLACK:
        notes.add("契約", f"{say}の、判定期間全体の対象の売上がマイナス", e, ccy, _between(contract["start"], contract["end"]))


def _budget(notes, data, y):
    """予算の値引・リベート。予算に入っていると、契約から計算した額と二重に引くことになる。"""
    for r in data["pl"]:
        if r[1] == y and r[3] == "PLN" and r[4] == "REV_DED" and r[5] != 0:
            notes.add("予算のリベート", f"{notes.name(r[0])}の予算に、値引・リベートの額が入っている（取引先ごとの内訳はない）", r[0], "", [(y, r[2])])


STOCK_NAMES = ("数量", "内部の売価の円", "原価の円", "買う会社の通貨の額")
STOCK_CELLS = {"受け入れ": ("recv",), "払い出し": ("out",), "期末の部品": ("end", "parts"), "期末の仕掛品": ("end", "wip"), "期末の製品": ("end", "fg")}


def _inventory(notes, data, table, y, n, first):
    """グループ内の在庫の表。今年度の第1〜n期と、前の年度の最後の期の期末。"""
    buyers, rows, by = _buyers(table), table.get("inventory"), {}
    if not isinstance(rows, list) or not rows:
        notes.add("在庫", "グループ内の在庫の表がない、または形が違う")
        return
    span = [*([(y - 1, 12)] if y > first else []), *((y, p) for p in range(1, n + 1))]
    for m in rows:                                       # 年度・期・中身が読めない月は、ないのと同じ。下で「系列がない」になる
        at = (_part(m, "year"), _part(m, "period"))
        if at in span and isinstance(m.get("series"), dict):
            if at in by:
                notes.add("在庫", "在庫の表に、同じ月が2つある", periods=[at])
            by[at] = m["series"]
    trade = defaultdict(lambda: [0.0, 0.0, 0.0])         # 売上明細の内部売上：数量、円、原価の円
    for r in data["pvm"]:
        if r[1] == y and r[2] <= n and r[5] == "ACT" and r[4] in buyers:
            for i, v in enumerate((r[6], r[7] * M, r[9] * M)):
                trade[r[2], f"{r[0]}|{r[4]}|{r[3]}"][i] += v

    def label(key):
        e, c, item = key.split("|")
        return f"{notes.name(e)}→{notes.name(buyers.get(c))}（取引先{c}）の製品{item}"

    def differ(got, want, yen):
        """合わない値の名前。yen は、買う会社の通貨を円に直すレート（ないときは、会社のレートの検査で止まっている）。"""
        return [w for i, w in enumerate(STOCK_NAMES) if want[i] is not None and (i < 3 or yen) and _apart((got[i] - want[i]) * (yen if i == 3 else 1), STOCK_YEN if i else STOCK_QTY)]

    def left(old):
        """期末に残りがあるか。読めない系列は、もう知らせてあるので数えない。"""
        return old is not None and (abs(old[0]) > STOCK_ZERO or any(_apart(v, STOCK_YEN) for v in old[1:3]))

    before = {}                                          # 前の月の期末（3段階の合計）。系列がなければ0とみなす。None は、読めない系列
    for at in span:
        last, p = at[0] < y, at[1]
        series, now = by.get(at) or {}, {}               # 月の行がなくても、要る組だけを「系列がない」とする
        dealt = set() if last else {key for (q, key), v in trade.items() if q == p and any(v)}
        for key in sorted((dealt | {k for k, v in before.items() if left(v)}) - set(series)):
            notes.add("在庫", f"{label(key)}の在庫の系列がない", key.split("|")[0], "", [at])
            now[key] = None
        for key, s in series.items():
            e, c, item = key.split("|") if key.count("|") == 2 else ("", "", "")
            if e not in notes.info or c not in buyers or item not in data.get("matname", {item: 0}):
                notes.add("在庫", f"在庫の系列「{key}」の、会社・取引先・製品のどれかが分からない", e, "", [at])
                continue
            extra = sorted(set(s["end"]) - set(STAGES)) if isinstance(_part(s, "end"), dict) else []
            if extra:
                notes.add("在庫", f"{label(key)}の期末に、知らない段階がある（{'、'.join(extra)}）", e, "", [at])
            bad = False
            for word, place in STOCK_CELLS.items():
                if last and place[0] != "end":           # 前の年度は、期末だけを使う
                    continue
                cells = [_part(s, *place, i) for i in range(4)]
                for names, why in (([w for w, v in zip(STOCK_NAMES, cells) if not _num(v)], "数でない"), ([w for i, (w, v) in enumerate(zip(STOCK_NAMES, cells)) if i in (0, 2) and _num(v) and v < 0], "マイナス")):
                    if names:
                        notes.add("在庫", f"{label(key)}の、{word}の{'・'.join(names)}が{why}", e, "", [at])
                        bad = True
                if all(map(_num, cells)):                # 数量があるのに額が0、または数量が0なのに額が残る。前の月と比べられない、データの最初の月でも分かる
                    names = [w for w, v in zip(STOCK_NAMES[1:], cells[1:]) if v == 0] if abs(cells[0]) > STOCK_ZERO else ["数量"] if any(_apart(v, STOCK_YEN) for v in cells[1:3]) else []
                    if names:
                        notes.add("在庫", f"{label(key)}の、{word}の{'・'.join(names)}だけが0", e, "", [at])
            now[key] = None if bad else [math.fsum(s["end"][k][i] for k in STAGES) for i in range(4)]
            if bad or last:
                continue
            w, t = buyers[c], _part(table, "tx", f"{e}|{c}")
            own = notes.info[w]["currency"]
            yen, sold, want = _actual(table, y, w, own, p), trade.get((p, key), [0.0, 0.0, 0.0]), None
            rates = [_actual(table, y, q, t, p) if isinstance(t, str) else None for q in (e, w)]
            if not sold[1]:
                want = 0.0
            elif yen and all(rates):
                want = sold[1] / rates[0] * rates[1] / yen
            off = differ(s["recv"], [*sold, want], yen)
            if off:
                notes.add("在庫", f"{label(key)}の、受け入れの{'・'.join(off)}が、売上明細の内部売上と合わない", e, "", [at])
            old = before.get(key, [0.0] * 4)
            if old is None or at == (first, 1):          # データの最初の月は、前の月の期末が分からない
                continue
            off = differ(now[key], [old[i] + s["recv"][i] - s["out"][i] for i in range(4)], yen)
            if off and key in before:
                notes.add("在庫", f"{label(key)}の、期末の{'・'.join(off)}が、前の月の期末＋受け入れ−払い出しと合わない", e, "", [at])
            elif off:                                    # 月の初めに在庫があるのに、前の月に系列がない
                notes.add("在庫", f"{label(key)}の在庫の系列がない", e, "", [(y, p - 1) if p > 1 else (y - 1, 12)])
        before = now


def _leaves(x, at=()):
    if isinstance(x, (dict, list)):
        for k in (x if isinstance(x, dict) else range(len(x))):
            yield from _leaves(x[k], (*at, k))
    else:
        yield at, x


def _keyed(part, rows):
    """明細の並びに、番号や月の名前を付ける。行が増えても、後ろの行が全部「違う」とならないように。"""
    if not isinstance(rows, list):
        return rows
    out, seen = {}, defaultdict(int)
    for i, r in enumerate(rows):
        if part == "contracts" and isinstance(r, dict):
            name, r = str(r.get("no")), r
        elif part == "booked" and isinstance(r, list) and len(r) == 9:
            name, r = f"{r[0]}年度第{r[1]}期　会社{r[2]}　取引先{r[3]}　契約{r[8]}", dict(zip(("年度", "期", "会社", "取引先", "通貨", "円", "契約の通貨の額", "円のレート", "契約の番号"), r))
        elif part == "inventory" and isinstance(r, dict):
            name = f"{r.get('year')}年度第{r.get('period')}期"
        else:
            name = f"{i + 1}行目"
        seen[name] += 1
        out[name if seen[name] == 1 else f"{name}（{seen[name]}つ目）"] = r
    return out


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
    if at[0] in ("contracts", "booked", "inventory"):
        return "　".join(map(str, (PARTS[at[0]], *(k for k in at[1:] if k != "series"))))
    return "　".join(map(str, at))


def changes(old, new) -> list:
    """前に確かめた表との違い。[(場所の言葉, 前, 後, 何%か None)]"""
    old, info, out = old or {}, companies(new), []
    fresh = [k for k in EVERY if k not in MARKED and k not in old]       # 初めて指紋を付ける明細は、値を1つずつ並べず、行の数だけを書く
    a, b = (dict(_leaves({k: _keyed(k, t.get(k)) if k not in MARKED else t.get(k) for k in EVERY if k not in fresh})) for t in (old, new))
    for k in fresh:
        out.append((f"{PARTS[k]}（初めて確かめる表。全部の値を、元の資料と照らしてください）", None, f"{len(new[k])}行" if isinstance(new.get(k), list) else None, None))
    for at in sorted(set(a) | set(b), key=lambda q: tuple(map(str, q))):
        x, z = a.get(at), b.get(at)
        if type(x) is not type(z) or x != z:
            both = _good(x) and _good(z)
            out.append((_place(at, info), x, z, (z / x - 1) if both else None))
    return out


def write_marks(table):
    """指紋と、確かめた表の控えを書く。main が、検査に通り、--確かめた が付いたときだけに使う。"""
    MARKS.write_text(json.dumps({**marks(table, EVERY), "table": {k: table[k] for k in EVERY}}, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


def main(args) -> int:
    path, sure, close = args[0], "--確かめた" in args, "2025-6"
    if "--締め" in args:
        close = args[args.index("--締め") + 1]
    y, n = map(int, close.split("-"))
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    intake.check(data)
    table, broken = load()
    last = max((r[1], r[2]) for r in data["pl"] if r[0] == "CONS" and r[3] == "ACT")
    found = [r for q in sorted({r[1] for r in data["pl"]}) for p in range(3, 13) if (q, p) <= last for r in (problems(data, table, q, p, broken=broken, rebate=True, cons=True) if p < 12 else details(data, table, q, p))]      # 第12期は締めの対象ではないが、明細は翌年度に使う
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
    write_marks(table)
    print(f"指紋を作りました：{MARKS}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    if len(sys.argv) < 2:
        raise SystemExit("元データのファイル（parts.json）を指定してください。")
    sys.exit(main(sys.argv[1:]))
