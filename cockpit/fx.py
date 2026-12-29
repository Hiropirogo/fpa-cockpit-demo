# -*- coding: utf-8 -*-
"""着地に入れる為替の計算。calc.py が、残りの月の利益をこの部品で計算し直し、予算レートの円で計算した額との差を「為替」として1本だけ足す。

式は、設計書の「A3-F 着地の為替」。金額は百万円。会社・通貨・レートの表は fx_table.json だけに置く。
契約リベート・在庫の表による連結調整・製品の付かない売上は、切り替えだけを持つ（calc.SETTINGS。既定は切）。
必要なレートか通貨が1つでも欠けた・おかしいときは、着地を計算しない（fx_check.Hold）。別の値で代えない。検査は fx_check.py にある。
"""
import math, os, warnings
from collections import defaultdict

import calc
import fx_check

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE, BROKEN = fx_check.load()                          # 読めなければ空。missing_rates が理由を返す
_WHO = fx_check.companies(TABLE)
CCY = {e: v["currency"] for e, v in _WHO.items()}
LEAD = {e: v["lead"] for e, v in _WHO.items()}
HOME = next((e for e, v in _WHO.items() if v["currency"] == "JPY"), None)
BUYER = TABLE["buyers"] if isinstance(TABLE.get("buyers"), dict) else {}
STAGE = {"parts": 0.5, "wip": 0.2, "fg": 0.3}            # 在庫の3段階の割合（仮定）。在庫の表を使うときだけ
NOTE = "仮の決まり。会計の専門家は未確認"
RULES = {
    "over_month": "first",       # 1 計上しすぎたリベートを戻す月： first＝締めていない最初の月（企業会計基準第29号 第74項） ／ last＝契約の最後の月
    "over_rate": "posting",      # 2 過不足を直すときのレート： posting＝見積りが変わった月のレート ／ booked＝当初に計上したときのレート（差は営業外）。どちらでも、営業利益の差額を並べて出す
    "cross_year": "split",       # 3 年度をまたぐ契約： split＝今年度の売上の分だけ ／ all＝契約の残り全部を今年度に
    "profit_rate": "receipt",    # 4 グループ内の利益を円に固定するレート： receipt＝受け入れた月 ／ forecast＝見通しのレートで評価し直す
    "rebate": "contract",        # 契約リベートを入れるとき（calc.SETTINGS の rebate）だけに使う
    "loose_sale": "keep",        # 製品の付かない売上（2025年度第1期の日本 −1.5億円）： keep＝続く差に入れる（今のまま） ／ once＝一度きりとして外す（本人が決める）
    # ここから下は、反例の点検で足した決まり（2026-12-28）。後ろの値にすると、直す前の計算に戻る
    "fixed_months": "known",     # 中国・メキシコの残りの月のうち、もう過ぎた暦の月： known＝その月の実際のレート ／ flat＝見通しのレート（反例13）
    "material_base": "consol",     # 材料の割合の分母： same＝割合を掛ける相手（外部の売上明細の標準原価） ／ consol＝連結の標準原価（反例15）
    "case_sign": "group",        # 続く割合の向き： company＝会社×（数量・単価・そのほか）ごとの、続く額の符号 ／ item＝取引先×製品ごと ／ group＝連結の差1つ（反例04）
    "fx_side": "weak_yen",       # 為替のケースの向き： better＝利益が増える方を上振れに ／ weak_yen＝いつも円安を上振れに（反例11）
}
# 見通しのレート（全社で1つ。市場のレートで、会社の決算の月とは別）
#   calendar＝締めの暦の月（基本） ／ company＝元・ペソだけ、会社が最後に締めた月（9月締めなら6月）のドルに対する率 × 直近のドル
#   avg＝年度の初めから締めの月までの平均 ／ budget＝会社ごとの予算のレート ／ {"USD":…, "CNY":…, "MXN":…}＝CFOが決めた率
OUTLOOK = "calendar"
LOOSE = 1.0                      # 製品の付かない売上とみなす差（百万円）
ES = calc.ENTITIES
M = 1e6


month_of = fx_check.month_of


def missing_rates(data, year, n, table=None, outlook=None):
    """この締めの着地（と、前回との差）に要るのに、欠けている・おかしいレートと通貨。[{"entity", "currency", "kind", "months", "why"}]。なければ []。例外にしない。
    為替を入れない設定（試験用）なら []。1つでもあれば、着地を出さずに保留にする。"""
    if not calc.SETTINGS["fx"]:
        return []
    t = (calc.SETTINGS["table"] if calc.SETTINGS["table"] is not None else TABLE) if table is None else table
    how, seen, out = calc.SETTINGS["outlook"] if outlook is None else outlook, set(), []
    for m in (n, *((n - 1,) if n > 3 else ())):
        try:
            found = fx_check.problems(data, t, year, m, how, t is TABLE, BROKEN if t is TABLE else None)
        except Exception as error:  # noqa: BLE001  形の壊れ方が思いがけなくても、着地は出さない
            found = [{"entity": "", "currency": "", "kind": "表", "months": [], "why": f"レートの表を調べられない（{type(error).__name__}）"}]
        for r in found:
            if r["why"] not in seen:
                seen.add(r["why"])
                out.append(r)
    return out


def check_detail(data, detail, y, n):
    """着地に使う切り替え（契約リベート・在庫の表）の明細の検査。(リベートを簡易にする会社, 在庫の表がそろったグループ内の組, 知らせ)。レートの検査は fx_check。"""
    notices, no_rebate = [], set()

    def tell(e, kind, why):
        notices.append({"entity": e, "name": calc.NAMES[e], "kind": kind, "why": why, "treat": "簡易（今の共通の式）"})

    here, planned = defaultdict(float), defaultdict(float)
    for e, fy, p, v, l, a in data["pl"]:
        if fy == y and p <= n and e in ES and l in calc.OP:
            if v == "ACT":
                here[e, p] += abs(a)
            elif v == "PLN":
                planned[e, p] += abs(a)
    late = [(e, p) for (e, p), v in sorted(planned.items()) if v and not here[e, p]]
    if late:                                             # 締めが遅れている会社があれば、その月は締めた月に数えない（反例13）
        raise ValueError("実績が届いていない会社があります：" + "、".join(f"{calc.NAMES[e]}の第{p}期" for e, p in late) + f"。全社がそろった第{min(p for _, p in late) - 1}期までで計算してください")
    ded = defaultdict(float)
    for e, fy, p, v, l, a in data["pl"]:
        if fy == y and p <= n and v == "ACT" and l == "REV_DED" and e in ES:
            ded[e] -= a * M
    for e in ES:
        live = {c["customer"] for c in detail.get("contracts") or [] if c["entity"] == e and c["start"][0] <= y <= c["end"][0]}
        books = [b for b in detail.get("booked") or [] if b[0] == y and b[1] <= n and b[2] == e]
        why = ["契約が1本もない"] if not live else []
        if abs(sum(b[5] for b in books) - ded[e]) > 1000:
            why.append(f"計上の明細の合計が、損益と合わない（差{sum(b[5] for b in books) - ded[e]:,.0f}円）")
        numbers = {c["no"] for c in detail.get("contracts") or []}
        lost = sorted({b[3] for b in books if len(b) < 9 or b[8] not in numbers})
        if live and lost:
            why.append(f"計上の契約の番号が、契約の表にない取引先：{'、'.join(lost)}")
        for cust in sorted(live):                        # 年度の途中で終わる契約の、次の契約（反例07）
            span = [c for c in detail["contracts"] if c["entity"] == e and c["customer"] == cust]
            open_ = [p for p in range(1, 13) if not any(tuple(c["start"]) <= (y, p) <= tuple(c["end"]) for c in span)]
            if open_:
                why.append(f"{cust}の第{open_[0]}期からの契約がない")
            for c in span:
                if c["start"][0] < y <= c["end"][0] and c["ccy"] != "JPY" and any(r[1] == y - 1 for r in data["pvm"]) and c["ccy"] not in ((detail.get("rates") or {}).get(str(y - 1)) or {}).get(e, {}):
                    why.append(f"{cust}の前の年度の{c['ccy']}のレートがない")
        if why:
            no_rebate.add(e)
            tell(e, "契約リベート", " ／ ".join(why))
    pairs, months = set(), {m["period"]: m["series"] for m in detail.get("inventory") or [] if m["year"] == y and m["period"] <= n}
    for c, w in BUYER.items():
        for e in sorted({x[0] for x in data["pvm"] if x[1] == y and x[4] == c}):
            need = {(x[2], f"{e}|{c}|{x[3]}") for x in data["pvm"] if x[1] == y and x[0] == e and x[4] == c and x[5] == "ACT" and x[2] <= n}
            lost = [k for k in need if k[1] not in months.get(k[0], {})] + [p for p in range(1, n + 1) if p not in months]
            why = [f"在庫の表が{len(lost)}か所足りない"] if lost else []
            if why:
                for x in (e, w):
                    tell(x, f"連結調整（{calc.NAMES[e]}→{calc.NAMES[w]}）", " ／ ".join(why))
            else:
                pairs.add(f"{e}|{c}")
    return no_rebate, pairs, notices


class Model:
    def __init__(self, data, detail, y, n, outlook=OUTLOOK, rules=None):
        unknown = set(rules or {}) - set(RULES)
        if unknown:
            raise ValueError(f"知らない決まりです：{unknown}")
        self.d, self.y, self.n = data, y, n
        self.rule = {**RULES, **(rules or {})}
        self.notices, self.closed_year = [], n == 12
        if n == 12:                                      # 全部締まった年度：見込む月がないので、実績だけを返す
            self.final = actual_year(data, y)
            self.after_close = late_rebates(data, detail, y)
            if self.after_close:                         # 反例18：着地（実績）には入れず、並べて出す
                self.notices.append({"entity": "", "name": "グループ", "kind": "契約リベート", "treat": "着地には入れない（締めた後に分かった差額。翌年度の最初の月にも同じ額を予定する）",
                                     "why": f"契約どおりの額と計上の差 {math.fsum(v for _, v in self.after_close):,.1f}百万円"})
            return
        calc._check(data, y, n)                          # 本体と同じ締め月数の検査（3〜11）
        self.done, self.rest = range(1, n + 1), range(n + 1, 13)
        lost = fx_check.problems(data, detail, y, n, outlook, detail is TABLE, BROKEN if detail is TABLE else None)
        if lost:
            raise fx_check.Hold(lost)
        self.no_rebate, self.pairs, self.notices = check_detail(data, detail, y, n)
        checked = calc._inspect(data, y, n, official=False)
        self.b0 = self.b = calc._prep_body(checked)           # b0 は本体のまま。b は、材料の割合の分母をそろえたもの
        self.det, self.rt, self.table = detail, (detail.get("rates") or {}).get(str(y)) or {}, detail.get("tx") or {}
        self.pl = defaultdict(float)
        for e, fy, p, v, l, a in data["pl"]:
            if fy == y and (v == "PLN" or (v == "ACT" and p <= n)):   # 締めた月より後の実績は読まない
                self.pl[e, p, v, l] += a
        self.local = {(r[0], r[2]): r[4] for r in data["scen_m"] if r[1] == y and r[3] == "op_local" and r[2] <= n}
        self.rows = [r for r in data["pvm"] if r[1] == y and (r[5] == "PLN" or r[2] <= n)]
        base = math.fsum(r[9] for r in self.rows if r[5] == "ACT" and r[4] not in BUYER)
        if self.rule["material_base"] == "same" and base:
            self.b = calc._prep_body({**checked, "s": checked["s"] * -math.fsum(self.pl["CONS", p, "ACT", "C_STD"] for p in self.done) / base})
        self.x = {e: -math.fsum(r[4] for r in data["costvar"] if r[0] == e and r[1] == y and r[2] == 1 and r[3] == "標準原価改定") for e in ES}
        self.months = [{**m, "series": {k: v for k, v in m["series"].items() if k.rsplit("|", 1)[0] in self.pairs}} for m in detail.get("inventory") or [] if m["year"] == y and m["period"] <= n]
        # 製品の付かない売上（損益の外部売上 − 売上明細）。大きいものだけ
        self.loose = {}
        for e in ES:
            for p in self.done:
                v = self.pl[e, p, "ACT", "REV_EXT"] - math.fsum(r[7] for r in self.rows if r[0] == e and r[2] == p and r[5] == "ACT" and r[4] not in BUYER)
                if abs(v) >= LOOSE:
                    self.loose[e, p] = v
        self.live = None                                 # None＝全部の通貨。集合を入れると、その通貨だけを動かす（内訳用）
        self.f0 = self._outlook(outlook)
        for x in self.notices:
            warnings.warn(f"{x['name']}の{x['kind']}は{x['treat']}：{x['why']}", stacklevel=2)

    def tx(self, e, c):
        return self.table[f"{e}|{c}"]

    def traded(self, z):
        """為替を計算するグループ内の売買の行か。売る会社と買う会社の、レートと取引の通貨だけで決める（在庫の表は見ない）。"""
        return z[4] in BUYER

    def inside(self, z):
        """在庫の表と為替がそろった、グループ内の売買の行か。連結調整を在庫の表で動かすときだけに使う。"""
        return z[4] in BUYER and f"{z[0]}|{z[4]}" in self.pairs

    # --- レート -----------------------------------------------------------
    def _outlook(self, how):
        """見通しのレート（全社で1つ）。"""
        n, rt, mk = self.n, self.rt, self.det.get("market") or {}
        need = {CCY[e] for e in ES} | {self.tx(z[0], z[4]) for z in self.rows}
        need.discard("JPY")
        if how == "budget" or not need:
            return {"JPY": 1.0, "own": True}
        if isinstance(how, dict):
            return {"JPY": 1.0, **{c: float(how[c]) for c in need if c in how}}
        if how not in ("calendar", "company", "avg"):
            raise ValueError(f"見通しのレートの決め方が分かりません：{how!r}")
        out = {"JPY": 1.0}
        usd = mk[month_of(self.y, n)]["USD"]
        for c in sorted(need):
            seen = [fx_check._part(mk, month_of(self.y, p), c) for p in (self.done if how == "avg" else [n])]      # 使う月だけを見る
            if c == "USD" and how != "avg":
                v = usd
            elif how == "company" or seen[-1] is None or (how == "avg" and None in seen):
                e = {v: k for k, v in CCY.items()}[c]
                v = rt[e][c]["A"][n - 1] / rt[e]["USD"]["A"][n - 1] * usd
                if how != "company":
                    known = [q for k_, q in sorted(mk.items()) if k_ <= month_of(self.y, n) and fx_check._part(q, c) and fx_check._part(q, "USD")]
                    if known:
                        v = known[-1][c] / known[-1]["USD"] * usd
                    self.notices.append({"entity": e, "name": calc.NAMES[e], "kind": "見通しのレート", "why": f"{c}の締めの暦の月（{month_of(self.y, n)}）の市場のレートがない",
                                         "treat": "市場で最後に分かる月の、ドルに対する率で代えた（内訳だけに使う。残りの月は全部過ぎているので、着地には使っていない）"})
            else:
                v = math.fsum(seen) / n if how == "avg" else seen[-1]
            out[c] = v
        return out

    def B(self, e, c):
        return 1.0 if c == "JPY" else self.rt[e][c]["B"]

    def A(self, e, c, p, fx=True):
        return 1.0 if c == "JPY" else self.rt[e][c]["A"][p - 1] if fx and self.moves(c) else self.B(e, c)

    def moves(self, c):
        return self.live is None or c in self.live

    def F(self, e, c, fx, move_, p=None):
        """残りの月 p のレート。中国・メキシコの、もう過ぎた暦の月は、市場の実際のレート（ケースでも動かさない）。"""
        if c == "JPY":
            return 1.0
        if not self.moves(c):
            return self.B(e, c)
        if fx and p and LEAD[e] and self.rule["fixed_months"] == "known" and month_of(self.y, p, LEAD[e]) <= month_of(self.y, self.n):
            return self.det["market"][month_of(self.y, p, LEAD[e])][c]
        if not fx or self.f0.get("own"):
            return self.B(e, c) * (1 + move_ if fx else 1)
        return self.f0[c] * (1 + move_)

    def earned(self, e, p, fx):
        """締めた月の利益（会社の通貨）。"""
        return self.local[e, p] if fx and self.moves(CCY[e]) else self.op(e, "ACT", p) / self.B(e, CCY[e])

    def r(self, e, rebate):
        """連動割合。契約で計算する会社は0。"""
        return 0.0 if rebate and e not in self.no_rebate else self.b["r"][e]

    def units(self, z):
        """グループ内の売買の、取引の通貨の額（実績）。"""
        t = self.tx(z[0], z[4])
        return z[7] / (1.0 if t == "JPY" else self.rt[z[0]][t]["A"][z[2] - 1])

    def bought(self, z):
        """グループ内の仕入れの額（買う会社の通貨）。取引の通貨の額を、買う会社のレートで直す。"""
        e, w, p = z[0], BUYER[z[4]], z[2]
        t = self.tx(e, z[4])
        if z[5] == "ACT":
            return self.units(z) * self.A(w, t, p) / self.A(w, CCY[w], p)
        return z[7] / self.B(e, t) * self.B(w, t) / self.B(w, CCY[w])

    def op(self, e, v, p):
        return math.fsum(self.pl[e, p, v, l] for l in calc.OP)

    # --- 締めた月：そのほかの差 --------------------------------------------
    def other(self, fx, rebate, cons):
        """そのほかの差。会社の分は会社の通貨、連結だけの分は円。{会社: 額}, 円の額。"""
        b, out = self.b if fx or rebate or cons else self.b0, {}
        for e in ES:
            c0, bc = CCY[e], self.B(e, CCY[e])
            act = math.fsum(self.earned(e, p, fx) for p in self.done)
            parts = [act, -math.fsum(self.op(e, "PLN", p) for p in self.done) / bc, -self.x[e] / self.A(e, c0, 1, fx)]
            r = self.r(e, rebate)
            if self.rule["loose_sale"] == "once":        # 製品の付かない売上を、一度きりとして続く差から外す
                parts += [-v / self.A(e, c0, p, fx) for (who, p), v in self.loose.items() if who == e]
            for p in self.done:
                a0 = self.A(e, c0, p, fx)
                if rebate and e not in self.no_rebate:                               # 計上済みの控除は、契約の側で1回だけ扱う
                    parts.append(-self.pl[e, p, "ACT", "REV_DED"] / a0)
                elif p > b["q"]:                         # 未計上の控除
                    parts.append(-b["r"][e] * self.pl[e, p, "ACT", "REV_EXT"] / a0)
            for key, item in b["items"].items():
                if key[0] != e:
                    continue
                t = self.tx(e, key[1])
                if item["kind"] in ("both", "no_actual"):
                    for p in self.done:
                        if p in item["v"]:
                            q, s, _ = item["act"].get(p, (0.0, 0.0, 0.0))
                            bq, bs, _ = item["bud"][p]
                            sale = s / self.B(e, t) * self.A(e, t, p, fx) / self.A(e, c0, p, fx)
                            parts.append(-(sale * (1 - r) - (q * item["v"][p] + bs - bq * item["v"][p]) / bc))
                if item["kind"] == "early":
                    for p, (q, s, k) in item["act"].items():
                        sale = s / self.B(e, t) * self.A(e, t, p, fx) / self.A(e, c0, p, fx)
                        parts.append(-(sale * (1 - r - b["f"][e]) - k * b["s"] / bc))
            if fx:                                       # グループ内の売買の為替（売る会社と買う会社の両方）
                for z in self.rows:
                    if z[5] == "ACT" and self.traded(z) and not (cons and self.inside(z)):
                        t = self.tx(z[0], z[4])
                        if z[0] == e:
                            parts.append(-(self.units(z) * self.A(e, t, z[2]) / self.A(e, c0, z[2]) - z[8] / bc))
                        if BUYER[z[4]] == e:
                            parts.append(self.bought(z) - z[8] / self.B(z[0], t) * self.B(e, t) / bc)
            out[e] = parts
        # 連結の実績は、会社の通貨の利益 × その月のレートの合計から作られている。円の損益（pl）との差は換算の仕方の差なので、続く分に入れない
        yen_ = lambda e, p: self.earned(e, p, fx) * self.A(e, CCY[e], p, fx)
        gap = math.fsum((self.op("CONS", "ACT", p) - self.op("CONS", "PLN", p)) - math.fsum(yen_(e, p) - self.op(e, "PLN", p) for e in ES) for p in self.done)
        if cons:
            for e, v in self.inside_closed().items():    # 在庫の表で説明できる分を、各社の側と消去の側の両方から除く
                out[e].append(-v)
            gap -= self.eliminated()
            hand = [self.pl["CONS", p, "ACT", "S_OTH"] - math.fsum(self.pl[e, p, "ACT", "S_OTH"] for e in ES) for p in self.done]
            gap -= math.fsum(v for v in hand if abs(v) >= 1)                   # 手動の消去（2025年度第9期の30百万円）は一度だけとみなす
        return {e: math.fsum(v) for e, v in out.items()}, gap

    def eliminated(self):
        """締めた月の消去（百万円）。在庫の表がそろった組の、期首の残る利益 − 期末の残る利益 ＝ 払い出した利益 − 受け入れた利益。"""
        return math.fsum((s["out"][1] - s["out"][2]) - (s["recv"][1] - s["recv"][2]) for m in self.months for s in m["series"].values()) / M

    def inside_closed(self):
        """締めた月のグループ内の売買が、各社の利益の予算差に入っている分（会社の通貨）。"""
        out = defaultdict(list)
        for z in self.rows:
            if self.inside(z) and z[2] <= self.n:
                e, w, p = z[0], BUYER[z[4]], z[2]
                if z[5] == "ACT":
                    out[e].append((z[7] - z[9]) / self.A(e, CCY[e], p))
                else:
                    out[e].append(-(z[7] - z[9]) / self.B(e, CCY[e]))
                    out[w].append(self.bought(z) - z[9] / self.B(w, CCY[w]))
        for m in self.months:
            for k, s in m["series"].items():
                w = BUYER[k.split("|")[1]]
                out[w].append(-(s["out"][3] - s["out"][2] / self.B(w, CCY[w])) / M)
        return {e: math.fsum(v) for e, v in out.items()}

    # --- 残りの月：グループ内の在庫の表 --------------------------------------
    def inside_rest(self, k, volume, mv):
        """残りの月の在庫の表。{月: 円の合計}と、画面に出す内訳。各社の側と消去の側を同じ表から出す。"""
        if not self.pairs:                               # 使える組がない：連結調整は今の式のまま
            return {p: (0.0, 0.0) for p in self.rest}, {"start": 0.0, "rows": []}
        n, last = self.n, self.months[-1]["series"]
        sold, future = defaultdict(float), defaultdict(float)
        for key, item in self.b["items"].items():
            sold[key[0]] += math.fsum(v[0] for v in item["act"].values())
        for (key, p), row in self.lines(self.b, k, volume).items():
            future[key[0], p] += row[0]
        state, unit, use, cover = {}, {}, {}, {}
        for key, s in last.items():
            e, c, m_ = key.split("|")
            hist = [m["series"][key] for m in self.months]
            state[key] = {g: list(v) for g, v in s["end"].items()}
            rows = [z for z in self.rows if z[5] == "ACT" and z[0] == e and z[4] == c and z[3] == m_]
            q = math.fsum(z[6] for z in rows)
            use[key] = math.fsum(h["out"][0] for h in hist) / n
            held = math.fsum(sum(v[0] for v in h["end"].values()) for h in hist) / n
            cover[key] = held / use[key] if use[key] else 0.0
            t = self.tx(e, c)
            # 1個あたり：取引の通貨の内部の売価と、売る会社の通貨の原価（締めた月の平均）
            unit[key] = (math.fsum(z[8] for z in rows) * M / self.B(e, t) / q, math.fsum(z[10] for z in rows) * M / self.B(e, CCY[e]) / q) if q else (0.0, 0.0)
        if self.rule["profit_rate"] == "forecast":       # 期首の在庫を、見通しのレートで評価し直す（差は営業利益の外）
            for key, s in state.items():
                e, c, _ = key.split("|")
                w = BUYER[c]
                for v in s.values():
                    v[1] = v[3] * self.F(w, CCY[w], True, mv, n + 1)
        start = math.fsum(profit(s) for s in state.values())
        total, show, before = {}, [], start
        budget = defaultdict(float)
        for z in self.rows:
            if z[5] == "PLN" and self.inside(z) and z[2] > n:
                w = BUYER[z[4]]
                budget[z[2], z[0], "sell"] += (z[7] - z[9]) / self.B(z[0], CCY[z[0]])
                budget[z[2], w, "buy"] += self.bought(z) - z[9] / self.B(w, CCY[w])
        for p in self.rest:
            side = []
            for key in state:
                e, c, _ = key.split("|")
                w = BUYER[c]
                fs, fb, ft = self.F(e, CCY[e], True, mv, p), self.F(w, CCY[w], True, mv, p), self.F(e, self.tx(e, c), True, mv, p)
                out_q = use[key] * future[w, p] / (sold[w] / n)
                now = sum(v[0] for v in state[key].values())
                recv_q = max(0.0, cover[key] * out_q - now + out_q)
                sale, cost = unit[key][0] * ft, unit[key][1] * fs
                recv = [recv_q, recv_q * sale, recv_q * cost, recv_q * unit[key][0] * self.F(w, self.tx(e, c), True, mv, p) / fb]
                try:
                    new, out, _ = move(state[key], recv, now + recv_q - out_q)
                except ValueError:                       # 段階の割合を保てないほど減る月は、受け入れ0・割合どおりに出す
                    share = out_q / (now + recv_q)
                    pool = [sum(v[i] for v in state[key].values()) + recv[i] for i in range(4)]
                    out = [x * share for x in pool]
                    new = {g: [(x - o) * r for x, o in zip(pool, out)] for g, r in STAGE.items()}
                state[key] = new
                side += [(recv[1] - recv[2]) / M, -(out[3] - out[2] / self.B(w, CCY[w])) * fb / M]
            for (q, e, kind), v in budget.items():
                if q == p:
                    side.append((v if kind == "buy" else -v) * self.F(e, CCY[e], True, mv, p))
            after = math.fsum(profit(s) for s in state.values())
            total[p] = (math.fsum(side), (before - after) / M)
            show.append({"period": p, "companies": math.fsum(side), "elimination": (before - after) / M, "balance": after / M})
            before = after
        return total, {"start": start / M, "rows": show}

    # --- 残りの月：契約リベート ----------------------------------------------
    def contract_rebates(self, sales, mv):
        """契約ごとの残りの額。{月: 円}と明細。sales は {(製品の鍵, 月): 取引の通貨の額}。
        対象の売上は、その状態のレートで契約の通貨に直してから、段階を判定し直す（反例08）。"""
        y, n, post, show = self.y, self.n, defaultdict(float), []
        for c in self.det.get("contracts") or []:
            sy, sp = c["start"]
            ey, ep = c["end"]
            if not (sy <= y <= ey) or c["entity"] in self.no_rebate:
                continue
            e, who, t = c["entity"], c["customer"], c["ccy"]
            act, fc, own = defaultdict(float), defaultdict(float), self.tx(e, who)
            for r in self.rows:
                if r[0] == e and r[4] == who and r[5] == "ACT":
                    act[r[2]] += r[7] * M / self.A(e, t, r[2])
            for (key, p), v in sales.items():
                if key[0] == e and key[1] == who:
                    fc[p] += v * self.F(e, own, True, mv, p) / self.F(e, t, True, mv, p)
            mine = [p for p in range(1, 13) if (sy < y or p >= sp) and (ey > y or p <= ep)]
            closed = math.fsum(act[p] for p in mine if p <= n)
            left = {p: fc[p] for p in mine if p > n}
            # 計上済みは、この契約の番号のものだけ。前の集計期間の精算は、別の番号なので数えない（反例06）
            paid = [(b[6], b[7]) for b in self.det.get("booked") or [] if b[8] == c["no"] and (b[0], b[1]) <= (y, n)]
            before = after = 0.0
            if sy < y:                                   # 前の年度に始まった契約：前の年度の月の売上も足す（反例07）
                past = [r for r in self.d["pvm"] if r[1] == y - 1 and r[0] == e and r[4] == who and r[5] == "ACT" and r[2] >= sp]
                if past:
                    before = math.fsum(r[7] * M / (1.0 if t == "JPY" else self.det["rates"][str(y - 1)][e][t]["A"][r[2] - 1]) for r in past)
                else:                                    # 2023年度だけは前の年度がないので、今年度の予算の同じ月と、標準の率で代える（推計）
                    before = math.fsum(r[7] for r in self.rows if r[0] == e and r[4] == who and r[5] == "PLN" and r[2] >= sp) * M / self.B(e, t)
                    paid.append((before * c["tiers"][1][1], self.B(e, t)))
            if ey > y:                                   # 翌年度まで続く契約：翌年度の売上は、今年度の同じ月と同じと置く（推計）
                after = math.fsum(act[p] if p <= n else fc[p] for p in range(1, ep + 1))
            in_year = closed + math.fsum(left.values())
            whole = before + in_year + after
            annual = tiered(whole, c["tiers"], c["method"])
            next_year = annual * after / whole if whole and self.rule["cross_year"] == "split" else 0.0
            booked = math.fsum(a for a, _ in paid)
            due = annual - next_year - booked            # 今年度に、これから計上する額
            open_sales = math.fsum(left.values())
            share = open_sales + (after if self.rule["cross_year"] == "all" else 0.0)
            future = (annual - next_year) * share / (whole - (after if self.rule["cross_year"] == "split" else 0.0)) if whole else 0.0
            late = due - future                          # 締めた月の分の過不足。マイナスは計上しすぎ
            yen = 0.0
            for p, v in left.items():                    # これからの分は、売上の月の属する四半期の末に計上する
                q = min(12, 3 * math.ceil(p / 3))
                part_ = future * v / open_sales * self.F(e, t, True, mv, q) if open_sales else 0.0
                post[q] += part_
                yen += part_
            when = max(left) if left and late < 0 and self.rule["over_month"] == "last" else n + 1
            changed = self.F(e, t, True, mv, when)
            first = math.fsum(a * r for a, r in paid) / booked if booked else changed
            rate = first if self.rule["over_rate"] == "booked" else changed
            post[when] += late * rate
            show.append({"no": c["no"], "ccy": t, "sales": whole, "annual": annual, "next_year": next_year, "booked": booked, "future": future, "late": late, "yen": (yen + late * rate) / M,
                         "rate_gap": -late * (changed - first) / M,    # 変わった月のレートと、当初のレートの、営業利益の差額（百万円。プラスは、変わった月のレートの方が利益が多い）
                         "rate_now": annual / whole if whole else 0.0, "near": [a for a, _ in c["tiers"] if a and abs(whole / a - 1) <= 0.01]})
        return {p: v / M for p, v in post.items()}, show

    # --- 続く割合 -------------------------------------------------------------
    def keep(self, case, b, other, group):
        """ケースの続く割合。続ける額ごとに、その額が利益を増やすか減らすかで向きを決める（反例04）。
        増やす額は 上振れ100%・下振れ50%、減らす額は 上振れ50%・下振れ100%。"""
        if case == "基本":
            return Keep(calc.K_BASE)
        if self.rule["case_sign"] == "group":
            return Keep(calc._case_k(b, case))
        by_item = self.rule["case_sign"] == "item"
        q, u = defaultdict(float), defaultdict(float)
        for key, item in b["items"].items():
            who, m = key if by_item else key[0], calc._multiplier(item, 1.0)
            for p in b["rest"]:
                if p in item["v"] and item["kind"] != "out":
                    bq, bs, _ = item["bud"][p]
                    q[who] += bq * (m - 1) * (bs / bq - item["v"][p])
                    u[who] -= bq * item["u"]
        way = lambda v: calc._keep(case, v)
        return Keep(way(group), {k: way(v) for k, v in q.items()}, {k: way(v) for k, v in u.items()}, {e: way(v) for e, v in other.items()}, by_item)

    def lines(self, b, k, volume=0.0, material=0.0):
        """本体の _lines と同じ。続く割合だけ、数量と単価で別の値を使える。"""
        k = k if isinstance(k, Keep) else Keep(k)
        out = {}
        for key, item in b["items"].items():
            if item["kind"] == "out":
                continue
            m = calc._multiplier(item, k.of(k.q, key))
            for p in b["rest"]:
                if p in item["v"]:
                    bq, bs, _ = item["bud"][p]
                    c, v = item["c"][p], item["v"][p]
                    out[key, p] = (0.0 if p in item.get("lost", ()) else bq * m * (1 + volume), bs / bq - item["u"] * k.of(k.u, key) + c * material * calc.PASS_THROUGH * b["g"], v + c * material, b["r"][item["entity"]], bq, bs, v)
        return out

    # --- 着地 ---------------------------------------------------------------
    def landing(self, k=None, fx=True, rebate=True, cons=True, volume=0.0, material=0.0, usd=0.0, detail=False, one_side=False, part=None, split=None, case=None):
        """part は為替の内訳用（リベートと連結調整を入れないときだけ）： tx＝取引のレートだけ ／ tr＝換算のレートだけを、予算から見通しに替える。
        split も同じく、ケースの usd を、取引だけ・換算だけに掛ける。case を渡すと、続く割合を case から決める。"""
        if self.closed_year:
            return (self.final, {"notices": self.notices, "note": "全部締まった年度なので、実績"}) if detail else self.final
        if self.rule["rebate"] == "rate":
            sample, rebate = rebate, False
        else:
            sample = False
        assert (part is None and split is None) or not (rebate or cons)
        b = self.b if fx or rebate or cons else self.b0
        terms, by, own, trade, info = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list), {}
        other, group = self.other(fx, rebate, cons)
        if one_side:                                     # 参考：消去の側だけを替えた誤りの計算
            other, group = self.other(fx, rebate, False)[0], group
        k = Keep(k) if case is None else self.keep(case, b, {e: v * self.F(e, CCY[e], fx, 0.0) for e, v in other.items()}, group)
        mt, mr = (usd if fx and split != "tr" else 0.0), (usd if fx and split != "tx" else 0.0)
        mv = usd if fx else 0.0

        def f(e, p):                                     # 会社の通貨 → 円
            return self.B(e, CCY[e]) if part == "tx" else self.F(e, CCY[e], fx, mr, p)

        def cross(e, t, p):                              # 取引の通貨 → 会社の通貨
            return self.B(e, t) / self.B(e, CCY[e]) if part == "tr" else self.F(e, t, fx, mt, p) / self.F(e, CCY[e], fx, mt, p)

        for p in self.rest:
            terms[p].append(self.op("CONS", "PLN", p) - math.fsum(self.op(e, "PLN", p) for e in ES))
            for e in ES:
                two = [self.op(e, "PLN", p) / self.B(e, CCY[e]) * f(e, p), other[e] / self.n * k.other(e) * f(e, p)]
                terms[p] += two
                by[e] += two
                own[e, p] += two
            terms[p].append(group / self.n * k.all)
        contract_sales = {}
        for (key, p), (qty, price, v2, r, bq, bs, v) in self.lines(b, k, volume, material).items():
            e, c = key[:2]
            t, item, r = self.tx(e, c), b["items"][key], self.r(e, rebate)
            add = item["c"][p] * material * calc.PASS_THROUGH * b["g"]          # 材料の転嫁分は、会社の通貨の単価に足す
            sale = qty * ((price - add) / self.B(e, t) * cross(e, t, p) + add / self.B(e, CCY[e]))
            contract_sales[key, p] = sale / cross(e, t, p) * M
            terms[p].append((sale * (1 - r) - (qty * v2 + bs - bq * v) / self.B(e, CCY[e])) * f(e, p))
            by[e].append(terms[p][-1])
            trade[e, "sales"].append(sale * (1 - r) * f(e, p))
            own[e, p].append(terms[p][-1])
        if rebate:
            post, info["rebate"] = self.contract_rebates(contract_sales, mv)
            info["rate_gap"] = math.fsum(c["rate_gap"] for c in info["rebate"])
            for p, v in post.items():
                terms[p].append(-v)
        elif sample and detail:                          # (B) 契約の計算は見本として並べるだけで、着地には入れない
            info["rebate_sample"] = self.contract_rebates(contract_sales, mv)[1]
        if b["u_month"] in self.rest:                    # 割合で計算する会社の、未計上の控除
            for e in ES:
                cut = -self.r(e, rebate) * math.fsum(self.pl[e, p, "ACT", "REV_EXT"] for p in range(b["q"] + 1, self.n + 1))
                terms[b["u_month"]].append(cut)
                by[e].append(cut)
                own[e, b["u_month"]].append(cut)
        if cons:
            table, info["inventory"] = self.inside_rest(k, volume, mv)
            for p, (side, elim) in table.items():
                terms[p] += [elim] if one_side else [side, elim]
        if fx:
            for z in self.rows:                          # グループ内の売買の為替。数量は予算のまま（増減は在庫の表で扱う）
                if z[5] == "PLN" and self.traded(z) and z[2] > self.n and not (cons and not one_side and self.inside(z)):
                    e, w, p, t = z[0], BUYER[z[4]], z[2], self.tx(z[0], z[4])
                    sold = (z[7] / self.B(e, t) * cross(e, t, p) - z[7] / self.B(e, CCY[e])) * f(e, p)
                    paid = (z[7] / self.B(e, t) * cross(w, t, p) - self.bought(z)) * f(w, p)
                    terms[p] += [sold, -paid]
                    by[e].append(sold)
                    by[w].append(-paid)
                    trade[e, "sales"].append(sold)
                    trade[w, "purchases"].append(-paid)
                    own[e, p].append(sold)
                    own[w, p].append(-paid)
        for p in self.rest:                              # 今の式の、ドルの感応度。為替を組み込まない会社の分だけ
            terms[p].append(math.fsum(self.exposure(e) for e in ES if not fx) * b["e"] * usd)
        total = math.fsum([b["actual"], *(x for v in terms.values() for x in v)])
        if not detail:
            return total
        info.update(notices=self.notices, own={k: math.fsum(v) for k, v in own.items()}, trade={k: math.fsum(v) for k, v in trade.items()}, by={e: math.fsum(v) for e, v in by.items()}, other=other, group=group, keep=k, months={p: math.fsum(v) for p, v in terms.items()})
        return total, info

    def exposure(self, e):
        """今の式の、1円動いたときの額の元（月平均、会社ごと）。3社の合計は b["exposure"]。"""
        s, n = self.d["scen_m"], self.n
        if e in ("1000", "2000"):
            key = "usd_sales" if e == "1000" else "op_local"
            return math.fsum(r[4] for r in s if r[0] == e and r[1] == self.y and r[2] <= n and r[3] == key) / n
        return math.fsum(self.op(e, "ACT", p) for p in self.done) / self.b["e"] / n if e == "4000" else 0.0

    def budget_mismatch(self):
        """同じ通貨の予算のレートが、売る会社と買う会社で違う分（円）。(締めた月, 残りの月)。"""
        out = [[], []]
        for z in self.rows:
            if self.traded(z) and (z[5] == "ACT" or z[2] > self.n):         # 締めた月は実績の数量、残りの月は予算の数量
                e, w = z[0], BUYER[z[4]]
                t = self.tx(e, z[4])
                out[z[2] > self.n].append(z[8] / self.B(e, t) * (self.B(w, t) - self.B(e, t)) / self.B(w, CCY[w]) * (self.F(w, CCY[w], True, 0.0, z[2]) if z[2] > self.n else math.fsum(self.F(w, CCY[w], True, 0.0, p) for p in self.rest) / len(self.rest)))
        return math.fsum(out[0]), math.fsum(out[1])

    def cases(self, **flags):
        """3ケース。継続率 → 数量 → 材料 → 為替の順に、1つずつ替える。"""
        if self.closed_year:
            return {c: {"landing": self.final, "carry": 0.0, "volume": 0.0, "material": 0.0, "fx": 0.0} for c in calc.CASES}
        base, out = self.landing(case="基本", **flags), {}
        for case in calc.CASES:
            volume, material, usd = calc.SHIFT[case]
            go = lambda **x: self.landing(case=case, **x, **flags)
            s = [base, go(), go(volume=volume), go(volume=volume, material=material)]
            last, yen = go(volume=volume, material=material, usd=usd), usd
            if usd and self.rule["fx_side"] == "better" and (flags.get("fx", True)):
                back = go(volume=volume, material=material, usd=-usd)
                if (back > last) == (case == "上振れ") and back != last:
                    last, yen = back, -usd
            s.append(last)
            out[case] = {"landing": last, **{name: s[i + 1] - s[i] for i, name in enumerate(("carry", "volume", "material", "fx"))}, "yen": "円安" if yen > 0 else "円高" if yen < 0 else ""}
        return out

    def alerts(self, cases):
        """上振れ≧基本≧下振れでない所と、段階まで1%以内の契約（反例04・10）。"""
        if self.closed_year:
            return []
        up, mid, low = (cases[c] for c in ("上振れ", "基本", "下振れ"))
        out = []
        if not up["landing"] >= mid["landing"] >= low["landing"]:
            out.append("着地の順番が 上振れ≧基本≧下振れ になっていない")
        if up["carry"] < -1e-6 or low["carry"] > 1e-6:
            out.append(f"続く割合だけの向きが逆（上振れ{up['carry']:+.1f}、下振れ{low['carry']:+.1f}百万円）")
        info = self.landing(case="基本", detail=True)[1]
        for c in info.get("rebate") or []:
            if c["near"]:
                out.append(f"契約 {c['no']} は、段階（{c['near'][0]:,}）まで1%以内")
        return out

    def fx_split(self, k, usd):
        """円に対するレートを usd だけ動かしたときの着地の差の内訳。4つの合計は着地の差と一致する（反例09）。"""
        only = {"rebate": False, "cons": False}
        a, d0 = self.landing(k), self.landing(k, **only)
        tx, tr, both = (self.landing(k, usd=usd, split=x, **only) - d0 for x in ("tx", "tr", None))
        reb = self.landing(k, usd=usd, cons=False) - self.landing(k, cons=False) - both
        total = self.landing(k, usd=usd) - a
        return {"取引": tx, "換算": tr, "重なった分": both - tx - tr, "リベート": reb, "連結調整の為替": total - both - reb, "合計": total}


class Keep:
    """続く割合。会社（または取引先×製品）ごとに、数量・単価・そのほかの差で別の値を持てる。"""
    def __init__(self, k, q=None, u=None, o=None, by_item=False):
        self.all, self.q, self.u, self.o, self.by_item = k, q or {}, u or {}, o or {}, by_item

    def of(self, table, key):
        return table.get(key if self.by_item else key[0], self.all)

    def other(self, e):
        return self.o.get(e, self.all)


def late_rebates(data, detail, y):
    """全部締まった年度の、契約どおりの額と計上の差（百万円）。今年度に終わる契約だけ。"""
    out = []
    for c in detail.get("contracts") or []:
        if c["end"][0] != y:
            continue
        rows = [r for r in data["pvm"] if r[0] == c["entity"] and r[4] == c["customer"] and r[5] == "ACT" and c["start"] <= [r[1], r[2]] <= c["end"]]
        if len({(r[1], r[2]) for r in rows}) < 12:
            continue                                     # 前の年度の実績がない契約は計算できない
        try:
            rate = lambda yy, p: 1.0 if c["ccy"] == "JPY" else detail["rates"][str(yy)][c["entity"]][c["ccy"]]["A"][p - 1]
            due = tiered(math.fsum(r[7] * M / rate(r[1], r[2]) for r in rows), c["tiers"], c["method"]) - math.fsum(b[6] for b in detail["booked"] if b[8] == c["no"])
            out.append((c["no"], due * rate(y, c["end"][1]) / M))
        except (KeyError, TypeError):
            continue
    return out


def forecast(data, detail, y, n, outlook=OUTLOOK, rules=None):
    """画面の入口。3ケースと、「簡易」にした会社の知らせを必ず一緒に返す。"""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        m = Model(data, detail, y, n, outlook, rules)
    cases = m.cases()
    return {"cases": cases, "alerts": m.alerts(cases), "notices": m.notices, "label": "簡易を含む" if any(x["treat"].startswith("簡易") for x in m.notices) else "", "note": NOTE}


def tiered(sales, tiers, method):
    """段階リベートの年額（部品の rebate_amount と同じ決まり）。"""
    if sales < 0:
        raise ValueError("集計期間の対象の売上の合計がマイナスです")
    if method == "all":
        return sales * [r for a, r in tiers if sales >= a][-1]
    return math.fsum(r * (min(sales, tiers[i + 1][0] if i + 1 < len(tiers) else math.inf) - a) for i, (a, r) in enumerate(tiers) if sales > a)


def actual_year(data, y):
    """答え合わせだけに使う、年間の連結の営業利益。"""
    return math.fsum(r[5] for r in data["pl"] if r[0] == "CONS" and r[1] == y and r[3] == "ACT" and r[4] in calc.OP)


def roll(state, recv, to_wip, to_fg, sold):
    """3段階の在庫の1か月。額は平均で移す。ベクトルは［数量, 円の内部売価, 円の原価, 買う会社の通貨の内部売価］。"""
    def issue(total, n):
        assert -1e-9 <= n <= total[0] + 1e-6, "在庫不足"
        s = 0.0 if total[0] == 0 else min(1.0, n / total[0])
        out = [x * s for x in total]
        return out, [x - o for x, o in zip(total, out)]
    add = lambda a, b: [x + z for x, z in zip(a, b)]
    w, parts = issue(add(state["parts"], recv), to_wip)
    f, wip = issue(add(state["wip"], w), to_fg)
    s, fg = issue(add(state["fg"], f), sold)
    return {"parts": parts, "wip": wip, "fg": fg}, s


def move(state, recv, end):
    """期末の総量 end を3段階の割合に分けるように、払い出しの数量を決めて動かす。"""
    q = {k: state[k][0] for k in STAGE}
    goal = {k: end * v for k, v in STAGE.items()}
    to_wip = q["parts"] + recv[0] - goal["parts"]
    to_fg = to_wip + q["wip"] - goal["wip"]
    sold = to_fg + q["fg"] - goal["fg"]
    if min(to_wip, to_fg, sold) < -1e-6:
        raise ValueError("払い出しがマイナスになりました")
    new, out = roll(state, recv, max(0, to_wip), max(0, to_fg), max(0, sold))
    return new, out, (to_wip, to_fg, sold)


def profit(state):
    return sum(v[1] - v[2] for v in state.values())


def past(m):
    """締めた月の実績に、もう入っている為替の差（会社ごと、連結だけ）。予算のレートの円。
    四半期の途中の、まだ計上していない控除は、実績に入っていない。続く差を出すときに円と会社の通貨で引いた額の差（late）は、為替に数えない。"""
    r0, g0 = m.other(False, False, False)
    r1, g1 = m.other(True, False, False)
    late = {e: math.fsum(m.r(e, False) * m.pl[e, p, "ACT", "REV_EXT"] * (1 - m.B(e, CCY[e]) / m.A(e, CCY[e], p)) for p in m.done if p > m.b["q"]) for e in ES}
    return {**{e: (r0[e] - r1[e]) * m.B(e, CCY[e]) + late[e] for e in ES}, "group": g0 - g1}


def gap_in_budget(m, k):
    """同じ通貨の予算のレートが、売る会社と買う会社で違う分（円）。{買う会社: 額}。残りの月の全額 − 締めた月に実績へ出た分が続くとした額。
    差は買う会社の通貨の額にしてから、見通しのレートで円に直す。"""
    out = defaultdict(list)
    for z in m.rows:
        if m.traded(z) and (z[5] == "ACT" or z[2] > m.n):
            e, w = z[0], BUYER[z[4]]
            t = m.tx(e, z[4])
            v = z[8] / m.B(e, t) * (m.B(w, t) - m.B(e, t)) / m.B(w, CCY[w]) * m.F(w, CCY[w], True, 0.0)
            out[w].append(v if z[5] == "PLN" else -v / m.n * len(m.rest) * k)
    return {w: math.fsum(v) for w, v in out.items()}


NAMES_OF_SPLIT = {"sales": "会社の通貨と違う通貨の売上", "purchases": "会社の通貨と違う通貨の仕入れ（グループ内から）"}
NAMES_OF_PARTS = {"stop": "締めた月の為替の差を、続く分から外す", "budget": "予算のレートが会社で違う分", "tx": "取引のレート", "tr": "換算のレート", "both": "重なった分", "known": "過ぎた月は実際のレート", "way": "連結・換算の端数"}


def parts(data, y, n, k, table=None, outlook=OUTLOOK, rules=None, volume=0.0, material=0.0, usd=0.0):
    """着地に入れた為替の内訳（続く割合 k。ケースの前提も渡せる）。{"parts": {内訳: {会社か group: 額}}, "currency": {通貨: {会社か group: 額}}}。どちらも、合計は着地の「為替」と一致する。"""
    only = {"rebate": False, "cons": False}
    t = TABLE if table is None else table

    def go(o=outlook, live=None, part=None, fx=True, **r):
        m = Model(data, t, y, n, o, {**(rules or {}), **r})
        m.live = live
        i = m.landing(k, fx=fx, part=part, detail=True, volume=volume, material=material, usd=usd if fx else 0.0, **only)[1]
        return {**i["by"], "group": i["group"] / n * (12 - n) * k, "trade": i["trade"]}

    who = (*ES, "group")
    minus = lambda a, b: {e: a.get(e, 0.0) - b.get(e, 0.0) for e in who}
    m = Model(data, t, y, n, outlook, rules)
    body, stop = go(fx=False), go("budget", fixed_months="flat")
    tx, tr, flat, full = go(part="tx", fixed_months="flat"), go(part="tr", fixed_months="flat"), go(fixed_months="flat"), go()
    b = gap_in_budget(m, k)
    seen = {w: math.fsum(v for z in m.rows if m.traded(z) and z[5] == "PLN" and z[2] > n and BUYER[z[4]] == w
                         for v in [z[8] / m.B(z[0], m.tx(z[0], z[4])) * (m.B(w, m.tx(z[0], z[4])) - m.B(z[0], m.tx(z[0], z[4]))) / m.B(w, CCY[w]) * m.F(w, CCY[w], True, 0.0)]) for w in ES}
    p = {"stop": minus(stop, body), "budget": {e: b.get(e, 0.0) for e in who}, "tx": minus(tx, stop), "tr": minus(tr, stop)}
    p["stop"] = {e: v - (b.get(e, 0.0) - seen.get(e, 0.0)) for e, v in p["stop"].items()}    # 会社差のうち、締めた月の分
    p["tx"] = {e: v - seen.get(e, 0.0) for e, v in p["tx"].items()}                          # 同じく、残りの月の分
    # 取引のレートの分を、売上（外部とグループ内）と、グループ内の仕入れに分ける。2つの合計は、会社ごとに p["tx"] と一致する
    gone = lambda e, q: tx["trade"].get((e, q), 0.0) - stop["trade"].get((e, q), 0.0)
    split = {e: {"sales": gone(e, "sales"), "purchases": gone(e, "purchases") - seen[e]} for e in ES}
    p["both"] = {e: flat[e] - tx[e] - tr[e] + stop[e] for e in who}
    p["known"] = minus(full, flat)
    # 円の損益と、会社の通貨×月のレートの差。会社の額ではないので、別の行にする
    p["way"] = {e: math.fsum(v.pop(e) for v in list(p.values())) if e == "group" else 0.0 for e in who}
    for v in p.values():
        v.setdefault("group", 0.0)
    names = sorted({c for v in t["rates"][str(y)].values() for c in v} - {"JPY"}) if t.get("rates", {}).get(str(y)) else []
    cur = {c: minus(go(live={c}), body) for c in names}
    cur["重なった分"] = {e: full[e] - body[e] - math.fsum(v[e] for v in cur.values()) for e in who}
    return {"parts": p, "tx_split": split, "currency": cur, "past": past(m), "rates": {c: v for c, v in m.f0.items() if c != "JPY"}, "total": math.fsum(full[e] - body[e] for e in who), "notices": m.notices}


EVIDENCE = "対象の額 ×（後のレート − 前のレート）× 円に直すレート × 倍率、の合計"
SRC_FLOW, SRC_PROFIT, SRC_PLAN = "売上明細（parts.json の pvm）と、共通の式の数量・単価", "会社の通貨の営業利益（parts.json の scen_m の op_local）", "損益（parts.json の pl）の予算と、共通の式"
SRC_RATE = "レートの表（fx_table.json）"


def evidence(m, k):
    """内訳の全部のます（要因×会社）の根拠。基本ケースの形（数量・材料・為替の前提を動かさない）。
    {要因: {会社か ADJ: {"value", "formula", "source", "pieces": [...]}}}。要因は parts と同じ名前に、tx_sales と tx_purchases（取引のレートの2つの中身）を足したもの。
    1つの行（piece）は {"name", "currency": 対象の額の通貨, "amount": 額（百万）, "before", "after": レート, "per": レートの単位, "yen": 円に直すレート, "times": 倍率, "month": 暦の月か None, "source", "value"}。
    value ＝ amount ×（after − before）× yen × times。landing() の内訳とは別の道筋で組み立てているので、合えば検算になる。"""
    y, n, b = m.y, m.n, m.b
    span = len(m.rest) / n * k                           # 締めた月の額が、残りの月に続くときの倍率
    cell = {q: {e: [] for e in (*ES, "ADJ")} for q in ("stop", "budget", "tx_sales", "tx_purchases", "tr", "both", "known", "way")}
    B = m.B
    word = fx_check.WORD

    def put(q, e, name, currency, amount, before, after, per, yen=1.0, times=1.0, month=None, source=SRC_FLOW):
        value = amount * (after - before) * yen * times
        if value:
            cell[q][e].append({"name": name, "currency": currency, "amount": amount, "before": before, "after": after, "per": per, "yen": yen, "times": times, "month": month, "source": source + "、" + SRC_RATE, "value": value})

    # 残りの月の、会社の通貨と違う通貨の売上（リベートを引いた後）と、グループ内の仕入れ。{(会社, 種類, 通貨, 期): 取引の通貨の額}
    flow, profit = defaultdict(list), defaultdict(list)
    for (key, p), (q, price, v2, r, bq, bs, v) in m.lines(b, k).items():
        e, t = key[0], m.tx(*key[:2])
        flow[e, "sales", t, p].append(q * price * (1 - r) / B(e, t))
        profit[e, p].append((q * price * (1 - r) - q * v2 - bs + bq * v) / B(e, CCY[e]))
    gap_ahead, gap_done = defaultdict(list), defaultdict(list)
    odd = defaultdict(list)                              # グループ内の売買の、予算レートの円の列の丸め（円）
    done = defaultdict(list)                             # 締めた月の、グループ内の売買（取引の通貨の額）
    for z in m.rows:
        if not m.traded(z):
            continue
        e, w, t, p = z[0], BUYER[z[4]], m.tx(z[0], z[4]), z[2]
        if z[5] == "PLN" and p > n:
            flow[e, "sales", t, p].append(z[7] / B(e, t))
            flow[w, "purchases", t, p].append(-z[7] / B(e, t))
            gap_ahead[w, e, t].append(z[7] / B(e, t))
        elif z[5] == "ACT":
            done[e, "sales", t, p].append(m.units(z))
            done[w, "purchases", t, p].append(-m.units(z))
            gap_done[w, e, t].append(z[8] / B(e, t))
            odd[e, p].append(m.units(z) * B(e, t) - z[8])
            odd[w, p].append(-(m.units(z) - z[8] / B(e, t)) * B(w, t))
    other, group = m.other(True, False, False)
    for e in ES:
        for p in m.rest:
            profit[e, p] += [m.op(e, "PLN", p) / B(e, CCY[e]), other[e] / n * k]
    total = lambda table, *key: math.fsum(v for q, x in table.items() if q[:len(key)] == key for v in x)
    says = {"sales": "売上", "purchases": "グループ内からの仕入れ"}

    for e in ES:
        F = lambda t, e=e: m.F(e, t, True, 0.0)           # 見通しのレート
        c, bc, fc = CCY[e], B(e, CCY[e]), F(CCY[e])
        moved = 0.0                                      # 取引のレートで変わる、会社の通貨の利益
        for kind in ("sales", "purchases"):
            for t in sorted({q[2] for q in flow if q[0] == e and q[1] == kind and q[2] != c}):
                amount = total(flow, e, kind, t)
                put("tx_" + kind, e, f"{word[t]}建ての{says[kind]}", t, amount, B(e, t) / bc, F(t) / fc, f"1{word[t]}あたりの{word[c]}", bc)
                moved += amount * (F(t) / fc - B(e, t) / bc)
        for (w, s_, t), x in sorted(gap_ahead.items()):  # 会社どうしの予算のレートの差は、別の行に出すので、仕入れから除く
            if w == e:
                a, z = B(s_, t) / bc, B(e, t) / bc
                who, per = f"{calc.NAMES[s_]}からの{word[t]}建ての仕入れ", f"1{word[t]}あたりの{word[c]}（前は{calc.NAMES[s_]}の予算、後は{calc.NAMES[e]}の予算）"
                put("tx_purchases", e, who + "のうち、予算のレートが会社で違う分（別の行に出すので除く）", t, -math.fsum(x), a, z, per, fc)
                put("budget", e, who + "（残りの月）", t, math.fsum(x), a, z, per, fc)
                put("budget", e, who + "（締めた月。続くとした分を除く）", t, -math.fsum(gap_done[w, s_, t]), a, z, per, fc, span)
                put("stop", e, who + "のうち、予算のレートが会社で違う分（別の行に出すので除く）", t, math.fsum(gap_done[w, s_, t]), a, z, per, fc, span)
        if c != "JPY":
            whole = math.fsum(v for (e2, p), x in profit.items() if e2 == e for v in x)
            put("tr", e, "残りの月の営業利益（取引のレートが予算のままのとき）", c, whole, bc, fc, f"1{word[c]}あたりの円", source=SRC_PLAN)
            put("both", e, "取引のレートで変わった、残りの月の営業利益", c, moved, bc, fc, f"1{word[c]}あたりの円")
        # もう過ぎた残りの月：見通しのレート → その月の実際のレート
        for p in m.rest:
            when = month_of(y, p, LEAD[e])
            if when > month_of(y, n) or c == "JPY":
                continue
            real, extra = (lambda t: m.F(e, t, True, 0.0, p)), 0.0
            for kind in ("sales", "purchases"):
                for t in sorted({q[2] for q in flow if q[0] == e and q[1] == kind and q[3] == p and q[2] != c}):
                    amount = math.fsum(flow[e, kind, t, p])
                    put("known", e, f"{word[t]}建ての{says[kind]}", t, amount, F(t) / fc, real(t) / real(c), f"1{word[t]}あたりの{word[c]}", fc, month=when)
                    extra += amount * (real(t) / real(c) - B(e, t) / bc)
            put("known", e, "営業利益", c, math.fsum(profit[e, p]) + extra, fc, real(c), f"1{word[c]}あたりの円", month=when, source=SRC_PLAN)
        # 締めた月の実績に入っていた為替の差。続けないので、倍率はマイナス
        for p in m.done:
            when, a = month_of(y, p, LEAD[e]), m.A(e, c, p)
            put("stop", e, "営業利益の実績を円に直したときの差", c, m.local[e, p], bc, a, f"1{word[c]}あたりの円", times=-span, month=when, source=SRC_PROFIT)
            put("stop", e, "円の損益と、会社の通貨の利益×月の平均レートの差", "JPY", m.op(e, "ACT", p) - m.local[e, p] * a, 0.0, 1.0, "そのまま", times=-span, month=when, source="損益（parts.json の pl）と、" + SRC_PROFIT)
            sold = defaultdict(list)
            for key, item in b["items"].items():
                if key[0] == e and p in item["act"] and (item["kind"] == "early" or item["kind"] in ("both", "no_actual") and p in item["v"]):
                    t = m.tx(*key[:2])
                    sold["sales", t].append(item["act"][p][1] / B(e, t) * (1 - b["r"][e] - (b["f"][e] if item["kind"] == "early" else 0.0)))
            for kind in ("sales", "purchases"):
                for t in {q[2] for q in done if q[0] == e and q[1] == kind and q[3] == p}:
                    sold[kind, t] += done[e, kind, t, p]
            for (kind, t), x in sorted(sold.items()):
                if t != c:
                    put("stop", e, f"{word[t]}建ての{says[kind]}の実績", t, math.fsum(x), B(e, t) / bc, m.A(e, t, p) / a, f"1{word[t]}あたりの{word[c]}", bc, -span, when)
            put("stop", e, "グループ内の売買の明細を、予算レートの円に直したときの端数", "JPY", math.fsum(odd[e, p]), 0.0, 1.0, "そのまま", times=-span, month=when)
            if p > b["q"]:
                put("stop", e, "まだ計上していない値引・リベート", c, b["r"][e] * m.pl[e, p, "ACT", "REV_EXT"] / a, a, bc, f"1{word[c]}あたりの円", times=-span, month=when, source="損益（parts.json の pl）")
        first = m.A(e, c, 1)
        put("stop", e, "一度だけの費用（標準原価の改定）", c, m.x[e] / first, first, bc, f"1{word[c]}あたりの円", times=-span, month=month_of(y, 1, LEAD[e]), source="原価差異（parts.json の costvar）")
    put("way", "ADJ", "連結だけにある、円の損益と会社の通貨の利益×月の平均レートの差（締めた月の合計）", "JPY", m.other(False, False, False)[1] - group, 0.0, 1.0, "そのまま", times=-span, source="損益（parts.json の pl）と、" + SRC_PROFIT)
    cell["tx"] = {e: cell["tx_sales"][e] + cell["tx_purchases"][e] for e in (*ES, "ADJ")}
    return {q: {e: {"value": math.fsum(r["value"] for r in x), "formula": EVIDENCE, "source": "、".join(dict.fromkeys(z for r in x for z in r["source"].split("、"))), "pieces": x} for e, x in row.items()} for q, row in cell.items()}


def sensitivity(data, y, n, k, table=None, outlook=OUTLOOK, rules=None):
    """見通しのレートを少し動かしたときの、着地の差（会社ごと）。もう過ぎた月は動かさない。
    yen＝1ドルが1円の円安（ドルに対する元・ペソの率はそのまま） ／ peso＝1ドルが1ペソのペソ安（円／ドルはそのまま）"""
    t, only = TABLE if table is None else table, {"rebate": False, "cons": False}
    f = {c: v for c, v in Model(data, t, y, n, outlook, rules).f0.items() if c != "JPY"}
    if "USD" not in f:
        return None                                      # 予算のレートのままなど、全社で1つの見通しのレートがない
    go = lambda rates: Model(data, t, y, n, rates, rules).landing(k, detail=True, **only)[1]["by"]
    base = go(f)
    moved = {"yen": {c: v * (1 + 1 / f["USD"]) for c, v in f.items()}}
    if "MXN" in f:
        moved["peso"] = {**f, "MXN": f["USD"] / (f["USD"] / f["MXN"] + 1)}
    return {name: {e: v - base[e] for e, v in go(r).items()} for name, r in moved.items()}


def peso_strong(b, k, step=1.0):
    """1ドルが step ペソ下がるペソ高（円とドルは動かさない）のときの、着地の差。{"rates": [前, 後]（1ドルあたりのペソ）, "by": {会社: 額}}。もう過ぎた月は動かさない。計算できない設定なら None。"""
    m = b["fx"]
    f = {c: v for c, v in m.f0.items() if c != "JPY"} if m and b["settings"]["fx"] else {}
    if not {"USD", "MXN"} <= set(f) or f["USD"] / f["MXN"] <= step:
        return None
    now = f["USD"] / f["MXN"]
    go = lambda rates: Model(m.d, m.det, m.y, m.n, rates, m.rule).landing(k, detail=True, rebate=False, cons=False)[1]["by"]  # noqa: E731
    base, moved = go(f), go({**f, "MXN": f["USD"] / (now - step)})
    return {"rates": [now, now - step], "by": {e: moved[e] - base[e] for e in ES}}


def page(b):
    """画面と事実カードに渡す、着地に入れた為替（基本ケース。total だけは3ケース）。b は calc._prep の結果。金額は百万円。為替を入れていなければ None。"""
    m, o = b["fx"], b["settings"]
    if not m or not o["fx"]:
        return None
    k, call = calc.K_BASE, (m.d, m.y, m.n, calc.K_BASE, m.det, o["outlook"])
    p, s = parts(*call), sensitivity(*call)
    adj = lambda v: {("ADJ" if e == "group" else e): x for e, x in v.items()}
    after = {c: calc._landing_body(b, calc._case_k(b, c), *calc.SHIFT[c][:2])[0] for c in calc.CASES}
    fx = {c: calc._added(b, calc._case_k(b, c), *calc.SHIFT[c])[0][0] for c in calc.CASES}
    market, here = m.det.get("market") or {}, month_of(m.y, m.n)
    rates = {}
    for c, v in p["rates"].items():
        if c == "own":
            continue
        known = [q for q, x in market.items() if q <= here and fx_check._part(x, c)] if o["outlook"] == "calendar" else []
        when = known[-1] if known else here
        rates[c] = {"rate": v, "month": [int(x) for x in when.split("-")], "source": "company" if isinstance(o["outlook"], dict) else "market", "estimated": when != here or o["outlook"] not in ("calendar",) and not isinstance(o["outlook"], dict),
                    "budget": {e: m.B(e, c) for e in ES if c in m.rt.get(e, {}) and (c == CCY[e] or c in {m.tx(z[0], z[4]) for z in m.rows if z[0] == e or m.traded(z) and BUYER[z[4]] == e})}}
    # 1ドルがその通貨でいくらか。stronger は、予算と比べて、その通貨がドルに対して何割高いか（0.081＝8.1%高い）
    per = {}
    for e in ES:
        c = CCY[e]
        if c not in ("JPY", "USD") and c in rates and "USD" in rates and "USD" in m.rt.get(e, {}):
            plan, now = m.B(e, "USD") / m.B(e, c), rates["USD"]["rate"] / rates[c]["rate"]
            per[c] = {"entity": e, "budget": plan, "rate": now, "stronger": plan / now - 1}
    days = {e: {"past": [q for q in m.rest if month_of(m.y, q, LEAD[e]) <= here], "ahead": [q for q in m.rest if month_of(m.y, q, LEAD[e]) > here]} for e in ES}
    proof = evidence(m, k)
    for q, row in proof.items():                         # 別の道筋の根拠が、内訳と合わなければ、画面を作らずに止まる
        for e, x in row.items():
            want = p["tx_split"][e][q[3:]] if q.startswith("tx_") and e != "ADJ" else 0.0 if q.startswith("tx_") else p["parts"][q].get("group" if e == "ADJ" else e, 0.0)
            if abs(x["value"] - want) > 1e-6:
                raise ValueError(f"為替の内訳と根拠が合いません：{NAMES_OF_PARTS.get(q, q)}・{calc.NAMES.get(e, '連結だけ')}（内訳 {want:.6f}、根拠 {x['value']:.6f}）")
    return {"evidence": proof, "total": fx, "before": after, "by": {e: math.fsum(v.get(e, 0.0) for v in map(adj, p["parts"].values())) for e in (*ES, "ADJ")},
            "parts": {q: adj(v) for q, v in p["parts"].items()}, "part_names": NAMES_OF_PARTS, "currency": {c: adj(v) for c, v in p["currency"].items()},
            "tx_split": {**p["tx_split"], "ADJ": {"sales": 0.0, "purchases": 0.0}}, "tx_split_names": NAMES_OF_SPLIT, "per_usd": per, "checked": fx_check.checked(m.d, m.det, m.y, m.n, o["outlook"]),
            "rates": rates, "periods": days, "sensitivity": {q: math.fsum(v.values()) for q, v in (s or {}).items()}, "sensitivity_by": s or {}, "notices": m.notices}
