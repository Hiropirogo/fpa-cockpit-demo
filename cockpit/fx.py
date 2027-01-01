# -*- coding: utf-8 -*-
"""着地に入れる為替の計算。calc.py が、残りの月の利益をこの部品で計算し直し、予算レートの円で計算した額との差を「為替」として1本だけ足す。

式は、設計書の「A3-F 着地の為替」。金額は百万円。会社・通貨・レートの表は fx_table.json だけに置く。
契約リベートとグループ内の在庫は、設計書の「付録F 会計の決まり」のとおり。入れるかどうかは calc.SETTINGS の rebate と cons。契約リベートの計算は rebates.py、在庫の表はこのファイルの inside_rest にある。
必要なレート・通貨・契約・計上・在庫の明細が1つでも欠けた・おかしいときは、着地を計算しない（fx_check.Hold）。別の値で代えない。検査は fx_check.py にある。計算してみて初めて分かるものだけ、ここで止める。
"""
import copy, functools, math, os, warnings
from collections import defaultdict

import calc
import fx_check

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE, BROKEN = fx_check.load()                          # 読めなければ空。missing_rates が理由を返す
_WHO = fx_check.companies(TABLE)
CCY = {e: v["currency"] for e, v in _WHO.items()}
LEAD = {e: v["lead"] for e, v in _WHO.items()}
HOME = next((e for e, v in _WHO.items() if v["currency"] == "JPY"), None)
BUYER = TABLE["buyers"] if isinstance(TABLE.get("buyers"), dict) else {}      # ふだんの表のもの（talks.py・shortfall.py も使う）。Model の中では、渡された表の buyers（Model.buyers）を使う
STAGE = {"parts": 0.5, "wip": 0.2, "fg": 0.3}            # 在庫の3段階の割合（仮定）。在庫の表を使うときだけ
TINY = 1e-6                      # 在庫の数量の、計算の誤差とみなす幅（個）。この幅までのマイナスは0とみなす
NOTE = "本人が承認した決まり。会計の専門家は未確認"
RULES = {
    # 本人が2026-12-31に承認した決まり（付録F）のうち、在庫の表が使うもの。会計の専門家は未確認。
    # 契約リベートの決まり（差額は締めていない最初の月にまとめて入れる、売り終わった分の直しは売ったときのレート、年度をまたぐ契約は今年度に引き渡した分と前年度の分の直しだけ）は rebates.py がいつもそのとおりに計算し、切り替えはない
    "profit_rate": "receipt",    # グループ内の利益を円に固定するレート： receipt＝売ったとき（買う会社に届いたとみなす月）のレートで固定し、グループの外に売れるまで変えない ／ forecast＝見通しのレートで評価し直す（採らなかった案。比べるときだけ）
    "loose_sale": "keep",        # 製品の付かない売上（2025年度第1期の日本 −1.5億円）： keep＝続く差に入れる（本人の2026-12-31の決定） ／ once＝一度きりとして外す（比べるときだけ）
    # ここから下は、反例の点検で足した決まり（2026-12-28）。後ろの値にすると、直す前の計算に戻る
    "fixed_months": "known",     # 中国・メキシコの残りの月のうち、もう過ぎた暦の月： known＝その月の実際のレート ／ flat＝見通しのレート（反例13）
    "material_base": None,       # 材料の割合の分母（反例15）。None＝calc.SETTINGS の material_base に従う。割合を決めるのは calc._prep_body だけ
}
# 見通しのレート（全社で1つ。市場のレートで、会社の決算の月とは別）
#   calendar＝締めの暦の月（基本） ／ company＝元・ペソだけ、会社が最後に締めた月（9月締めなら6月）のドルに対する率 × 直近のドル
#   avg＝年度の初めから締めの月までの平均 ／ budget＝会社ごとの予算のレート ／ {"USD":…, "CNY":…, "MXN":…}＝CFOが決めた率
OUTLOOK = "calendar"
LOOSE = 1.0                      # 製品の付かない売上とみなす差（百万円）
ES = calc.ENTITIES
M = 1e6


month_of = fx_check.month_of


def missing_rates(data, year, n, table=None, outlook=None, rebate=None, cons=None):
    """この締めの着地（と、前回との差）に要るのに、欠けている・おかしいレート・通貨・明細と、計算の途中で止まる理由。[{"entity", "currency", "kind", "months", "why"}]。なければ []。例外にしない。
    為替を入れない設定（試験用）なら []。1つでもあれば、着地を出さずに保留にする。
    rebate・cons は、契約リベート・在庫を着地に入れるか。渡さなければ calc.SETTINGS のとおり。入れるときだけ、その明細を調べる。"""
    if not calc.SETTINGS["fx"]:
        return []
    t = (calc.SETTINGS["table"] if calc.SETTINGS["table"] is not None else TABLE) if table is None else table
    how, seen, out = calc.SETTINGS["outlook"] if outlook is None else outlook, set(), []
    used = {k: bool(calc.SETTINGS[k] if v is None else v) for k, v in (("rebate", rebate), ("cons", cons))}
    for m in (n, *((n - 1,) if n > 3 else ())):
        try:
            found = fx_check.problems(data, t, year, m, how, t is TABLE, BROKEN if t is TABLE else None, **used)
            if m == 12 and not found:                    # 見込む月がないので、画面の着地見込みは作らない
                found = [{"entity": "", "currency": "", "kind": "計算", "months": [], "why": "12か月が全部締まった年度なので、着地見込みはない（年度の実績が着地）"}]
            elif any(used.values()) and not found:
                found = _stops(data, t, year, m, how, used, m == n)
        except Exception as error:  # noqa: BLE001  形の壊れ方が思いがけなくても、着地は出さない
            found = [{"entity": "", "currency": "", "kind": "表", "months": [], "why": f"レートの表を調べられない（{type(error).__name__}）"}]
        for r in found:
            if r["why"] not in seen:
                seen.add(r["why"])
                out.append(r)
    return out


def _stops(data, table, y, n, outlook, used, whole=True):
    """明細の検査は通ったのに、計算の途中で止まる理由（使用量や販売数量が0の組、売上の見込みがマイナスの契約など）。どんな止まり方でも理由にして返し、画面を保留にする。
    調べるのは、画面が使う組だけ（使わない組が計算できなくても、締めは正しい）：基本、続く割合の表、1つずつ動かす行、3つのケース。whole が偽なら、基本だけ（前回の締め）。
    基本は着地まで計算する。ほかの組は、ケースで止まり方が変わる所だけを Model.fragile で見て、止まりうる組だけ着地まで計算する。"""
    o = {**calc.SETTINGS, **used}
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            m = Model(data, table, y, n, outlook, {"loose_sale": o["loose_sale"]}, passed=used)
        m.landing(calc.K_BASE, **used)
        rows = [(k, 0.0, 0.0, 0.0) for k in sorted({*calc.KEEP.values(), *calc.KEEP_TRIALS, *calc.KEEP_BAND})] if whole else []
        for case, (volume, material, usd) in calc.SHIFT.items() if whole else ():
            rows += [(calc.K_BASE, volume, 0.0, 0.0), (calc.K_BASE, 0.0, material, 0.0), (calc.K_BASE, 0.0, 0.0, usd)]
            if any(m.fragile(k, volume, material, u, **used) for k in calc.KEEP.values() for u in (0.0, usd)):      # どちらの割合でも止まらなければ、向きを決めなくてよい
                k = calc._case_k({"settings": o, "memo": {}, "fx": m}, case)
                rows += [(k, volume, material, 0.0), (k, volume, material, usd)]
        for k, volume, material, usd in dict.fromkeys(rows):
            if m.fragile(k, volume, material, usd, **used):
                m.landing(k, volume=volume, material=material, usd=usd, **used)
    except fx_check.Hold as hold:
        return hold.reasons
    except Exception as error:  # noqa: BLE001  思いがけない止まり方でも、着地は出さない
        why = str(error) if type(error) is ValueError else f"着地の計算が、途中で止まった（{type(error).__name__}）"
        return [{"entity": "", "currency": "", "kind": "計算", "months": [], "why": why}]
    return []


def late_companies(data, y, n):
    """締めが遅れている会社があれば、止める。その月は、締めた月に数えられない（反例13）。"""
    here, planned = defaultdict(float), defaultdict(float)
    for e, fy, p, v, l, a in data["pl"]:
        if fy == y and p <= n and e in ES and l in calc.OP:
            if v == "ACT":
                here[e, p] += abs(a)
            elif v == "PLN":
                planned[e, p] += abs(a)
    late = [(e, p) for (e, p), v in sorted(planned.items()) if v and not here[e, p]]
    if late:
        raise ValueError("実績が届いていない会社があります：" + "、".join(f"{calc.NAMES[e]}の第{p}期" for e, p in late) + f"。全社がそろった第{min(p for _, p in late) - 1}期までで計算してください")


class Model:
    def __init__(self, data, detail, y, n, outlook=OUTLOOK, rules=None, passed=None):
        """passed は、同じ引数で fx_check.problems をいま通したばかりのときだけ渡す（{"rebate", "cons"}）。同じ検査を繰り返さない。"""
        unknown = set(rules or {}) - set(RULES)
        if unknown:
            raise ValueError(f"知らない決まりです：{unknown}")
        self.d, self.y, self.n = data, y, n
        self.rule = {**RULES, **(rules or {})}
        self.rule["material_base"] = self.rule["material_base"] or calc.SETTINGS["material_base"]
        self.notices, self.closed_year = [], n == 12
        if n == 12:                                      # 全部締まった年度：見込む月がないので、実績だけを返す（契約リベートと在庫の額は入れない）。明細は closed で、使うときに読む
            self.final, self.det = actual_year(data, y), detail
            return
        calc._check(data, y, n)                          # 本体と同じ締め月数の検査（3〜11）
        self.done, self.rest = range(1, n + 1), range(n + 1, 13)
        self.outlook, self.ready = outlook, self._ready(data, detail, y, n, outlook) if passed is None else {q for q, on in passed.items() if on}      # ready は、検査を通った明細
        late_companies(data, y, n)
        checked = {**calc._inspect(data, y, n, official=False), "material_base": self.rule["material_base"]}
        self.b0 = self.b = calc._prep_body(checked)      # 為替などを入れない側（b0）と入れる側（b）で、同じ材料の割合を使う
        self.buyers = detail["buyers"] if isinstance(detail.get("buyers"), dict) else BUYER
        self.det, self.rt, self.table = detail, (detail.get("rates") or {}).get(str(y)) or {}, detail.get("tx") or {}
        self.pl = defaultdict(float)
        for e, fy, p, v, l, a in data["pl"]:
            if fy == y and (v == "PLN" or (v == "ACT" and p <= n)):   # 締めた月より後の実績は読まない
                self.pl[e, p, v, l] += a
        self.local = {(r[0], r[2]): r[4] for r in data["scen_m"] if r[1] == y and r[3] == "op_local" and r[2] <= n}
        self.rows = [r for r in data["pvm"] if r[1] == y and (r[5] == "PLN" or r[2] <= n)]
        self.x = {e: -math.fsum(r[4] for r in data["costvar"] if r[0] == e and r[1] == y and r[2] == 1 and r[3] == "標準原価改定") for e in ES}
        # 製品の付かない売上（損益の外部売上 − 売上明細）。大きいものだけ
        self.loose = {}
        for e in ES:
            for p in self.done:
                v = self.pl[e, p, "ACT", "REV_EXT"] - math.fsum(r[7] for r in self.rows if r[0] == e and r[2] == p and r[5] == "ACT" and r[4] not in self.buyers)
                if abs(v) >= LOOSE:
                    self.loose[e, p] = v
        self.live = None                                 # None＝全部の通貨。集合を入れると、その通貨だけを動かす（内訳用）
        self.f0 = self._outlook(outlook)
        for x in self.notices:
            warnings.warn(f"{x['name']}の{x['kind']}は{x['treat']}：{x['why']}", stacklevel=2)

    @functools.cached_property
    def months(self):
        """締めた月の在庫の表。{期: {組: 系列}}。並び順に頼らず、年度・期で取る。行がない月は、動きも在庫もない月。在庫を入れないときは読まない。"""
        rows = {(m["year"], m["period"]): m["series"] for m in self.det.get("inventory") or [] if isinstance(m, dict) and isinstance(m.get("series"), dict)}
        return {p: rows.get((self.y, p), {}) for p in self.done}

    def tx(self, e, c):
        return self.table[f"{e}|{c}"]

    def traded(self, z):
        """グループ内の売買の行か。"""
        return z[4] in self.buyers

    @staticmethod
    def _ready(data, detail, y, n, outlook):
        """レートの検査。落ちたら止める。設定（calc.SETTINGS）で着地に入れる明細は、一度にまとめて調べる（同じレートの検査を繰り返さないため）。
        まとめた検査に落ちたら、レートだけで調べ直す。明細の側が理由なら、ここでは止めず、着地に入れるとき（check）に止める。{検査を通った明細}。"""
        look = lambda **used: fx_check.problems(data, detail, y, n, outlook, detail is TABLE, BROKEN if detail is TABLE else None, **used)  # noqa: E731
        used = {q: True for q in ("rebate", "cons") if calc.SETTINGS[q]}
        try:
            if used and not look(**used):
                return set(used)
        except Exception:  # noqa: BLE001  明細の形が壊れていても、切っているなら関係ない。レートの側の誤りなら、下で同じ誤りが出る
            pass
        lost = look()
        if lost:
            raise fx_check.Hold(lost)
        return set()

    def turned(self, outlook=None, **rules):
        """見通しのレートと決まりだけを替えた Model（内訳と感応度のため）。表とデータは同じなので、読み直さず、検査もやり直さない（替えるレートは、検査を通った見通しから作ったもの）。元の Model は変えない。"""
        m = copy.copy(self)
        m.notices, m.live, m.rule = [], None, {**self.rule, **rules}
        assert m.rule["material_base"] == self.rule["material_base"]      # 材料の割合は、作るときに決まる
        if outlook is not None and outlook != self.outlook:
            m.outlook, m.f0 = outlook, m._outlook(outlook)
        return m

    def check(self, rebate, cons):
        """着地に入れる明細（契約・計上・在庫）の検査（付録FのF8）。1つでもおかしければ、着地を出さずに止める。"""
        want = {q for q, on in (("rebate", rebate), ("cons", cons)) if on} - self.ready
        if want:
            pinned = self.det is TABLE
            found = fx_check.problems(self.d, self.det, self.y, self.n, self.outlook, pinned, BROKEN if pinned else None, rebate="rebate" in want, cons="cons" in want)
            if found:
                raise fx_check.Hold(found)
            self.ready |= want

    def __setattr__(self, name, value):
        """計算の元になる中身（b・rows・det など）を入れたり差し替えたりしたら、控えを捨てる。写し（copy.copy）を直しても、元の Model の控えは使わず、汚しもしない。"""
        object.__setattr__(self, name, value)
        if name not in ("live", "rule", "ready", "notices"):      # live と rule は、once の鍵に入っている。あとの2つは、計算に使わない
            self.__dict__["memo"] = {}
            for kept in ("months", "inner", "shelf", "gone"):
                self.__dict__.pop(kept, None)

    def once(self, name, *key, make):
        """同じ前提の計算は1回だけにする。控え（memo）は、この Model の中だけ。表やデータを替えたら Model を作り直すので、古い結果は残らない。
        鍵には、途中で替えられる決まり（rule）と、動かす通貨（live）も入れる。"""
        key = name, *key, None if self.live is None else frozenset(self.live), *self.rule.values()
        if key not in self.memo:
            self.memo[key] = make()
        return self.memo[key]

    @functools.cached_property
    def inner(self):
        """グループ内の売買の行。(締めた月の実績, 残りの月の予算)。"""
        rows = [z for z in self.rows if self.traded(z)]
        return [z for z in rows if z[5] == "ACT"], [z for z in rows if z[5] == "PLN" and z[2] > self.n]

    def closed(self, rebate):
        """全部締まった年度の、着地の外に並べる参考の額。{"after_close": 締めた後に分かった差額, "estimated": そのうち、翌年度の見込みを含む契約の番号, "waiting": 判定待ち, "failed": 検査に落ちた理由, "notices"}。
        estimated の契約は翌年度まで続き、率が翌年度の見込みで決まるので、額がまだ変わりうる。waiting の value は、計算できなければ None（理由は why）。
        契約・計上の検査に落ちたら、参考の額は出さない（None）。実績の着地には関係しない。リベートを入れないときは、明細を読まない。"""
        out = {"after_close": None, "estimated": None, "waiting": None, "failed": [], "notices": []}
        if not rebate:
            return out
        tell = lambda treat, why: out["notices"].append({"entity": "", "name": "グループ", "kind": "契約リベート", "treat": treat, "why": why})  # noqa: E731
        try:
            found = (fx_check.stale(self.det, True, False) if self.det is TABLE else []) or fx_check.details(self.d, self.det, self.y, self.n, True, False)
            if found:
                raise fx_check.Hold(found)
            import rebates
            after, wait = rebates.after_close(self.d, self.det, self.y), rebates.waiting(self.d, self.det, self.y)
            guess = [x for x in after if x[0] in rebates.estimated(self.det, self.y)]
        except fx_check.Hold as hold:
            out["failed"] = hold.reasons
        except Exception as error:  # noqa: BLE001  思いがけない止まり方でも、実績の着地は出す
            out["failed"] = [{"entity": "", "currency": "", "kind": "計算", "months": [], "why": f"参考の額の計算が、途中で止まった（{type(error).__name__}）"}]
        else:
            out.update(after_close=after, estimated=[x[0] for x in guess], waiting=wait)
            if after:
                tell("着地には入れない（締めた後に分かった差額。翌年度の締めで、契約ごとに計算し直す）", f"契約どおりの額と計上の差 {math.fsum(x[1] for x in after):,.1f}百万円"
                     + (f"。うち、翌年度の見込みを含み、まだ変わりうる契約（{'、'.join(x[0] for x in guess)}）の分が{math.fsum(x[1] for x in guess):,.1f}百万円" if guess else ""))
        if out["failed"]:
            tell("明細の検査に落ちたので、締めた後に分かった差額と判定待ちの額は出さない。実績の着地は変わらない", "／".join(r["why"] for r in out["failed"]))
        return out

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

    @functools.cached_property
    def gone(self):
        """締めの暦の月までに、もう過ぎた月。{(会社, 期): 暦の月}。"""
        return {(e, p): m for e in ES for p in range(1, 13) for m in (month_of(self.y, p, LEAD[e]),) if m <= month_of(self.y, self.n)}

    def F(self, e, c, fx, move_, p=None):
        """残りの月 p のレート。中国・メキシコの、もう過ぎた暦の月は、市場の実際のレート（ケースでも動かさない）。"""
        if c == "JPY":
            return 1.0
        if not self.moves(c):
            return self.B(e, c)
        if fx and p and LEAD[e] and self.rule["fixed_months"] == "known" and (e, p) in self.gone:
            return self.det["market"][self.gone[e, p]][c]
        if not fx or self.f0.get("own"):
            return self.B(e, c) * (1 + move_ if fx else 1)
        return self.f0[c] * (1 + move_)

    def earned(self, e, p, fx):
        """締めた月の利益（会社の通貨）。"""
        return self.local[e, p] if fx and self.moves(CCY[e]) else self.op(e, "ACT", p) / self.B(e, CCY[e])

    def r(self, e, rebate):
        """連動割合。契約リベートを入れるときは、全部の会社で0（付録FのF4）。"""
        return 0.0 if rebate else self.b["r"][e]

    def units(self, z):
        """グループ内の売買の、取引の通貨の額（実績）。"""
        t = self.tx(z[0], z[4])
        return z[7] / (1.0 if t == "JPY" else self.rt[z[0]][t]["A"][z[2] - 1])

    def bought(self, z):
        """グループ内の仕入れの額（買う会社の通貨）。取引の通貨の額を、買う会社のレートで直す。"""
        e, w, p = z[0], self.buyers[z[4]], z[2]
        t = self.tx(e, z[4])
        if z[5] == "ACT":
            return self.units(z) * self.A(w, t, p) / self.A(w, CCY[w], p)
        return z[7] / self.B(e, t) * self.B(w, t) / self.B(w, CCY[w])

    def op(self, e, v, p):
        if ("op", e, v, p) not in self.memo:
            self.memo["op", e, v, p] = math.fsum(self.pl[e, p, v, l] for l in calc.OP)
        return self.memo["op", e, v, p]

    # --- 締めた月：そのほかの差 --------------------------------------------
    def other(self, fx, rebate, cons):
        """そのほかの差。会社の分は会社の通貨、連結だけの分は円。{会社: 額}, 円の額。"""
        out, gap = self.once("other", bool(fx), bool(rebate), bool(cons), make=lambda: self._other(fx, rebate, cons))
        return dict(out), gap

    def _other(self, fx, rebate, cons):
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
                if rebate:                               # 計上済みの控除は、契約の側で1回だけ扱う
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
            if fx and not cons:                          # グループ内の売買の為替（売る会社と買う会社の両方）。在庫を入れるときは、在庫の表から出すので0
                for z in self.inner[0]:
                    t = self.tx(z[0], z[4])
                    if z[0] == e:
                        parts.append(-(self.units(z) * self.A(e, t, z[2]) / self.A(e, c0, z[2]) - z[8] / bc))
                    if self.buyers[z[4]] == e:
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
            gap -= math.fsum(v for v in hand if abs(v) >= 1)                   # 手動の消去（絶対値が1百万円以上の月の額。2025年度第9期の30百万円だけ）は、一度だけとみなす
        return {e: math.fsum(v) for e, v in out.items()}, gap

    def eliminated(self):
        """締めた月の消去（百万円）。期首の残る利益 − 期末の残る利益 ＝ 払い出した利益 − 受け入れた利益。"""
        return math.fsum((s["out"][1] - s["out"][2]) - (s["recv"][1] - s["recv"][2]) for series in self.months.values() for s in series.values()) / M

    def inside_closed(self):
        """締めた月のグループ内の売買が、各社の利益の予算差に入っている分（会社の通貨）。"""
        out = defaultdict(list)
        for z in self.rows:
            if self.traded(z) and z[2] <= self.n:
                e, w, p = z[0], self.buyers[z[4]], z[2]
                if z[5] == "ACT":
                    out[e].append((z[7] - z[9]) / self.A(e, CCY[e], p))
                else:
                    out[e].append(-(z[7] - z[9]) / self.B(e, CCY[e]))
                    out[w].append(self.bought(z) - z[9] / self.B(w, CCY[w]))
        for series in self.months.values():
            for k, s in series.items():
                w = self.buyers[k.split("|")[1]]
                out[w].append(-(s["out"][3] - s["out"][2] / self.B(w, CCY[w])) / M)
        return {e: math.fsum(v) for e, v in out.items()}

    # --- 残りの月：グループ内の在庫の表 --------------------------------------
    def stop(self, key, why, periods=()):
        """在庫の表を作れない組で止める。別の値で代えない。"""
        e, c, item = key.split("|")
        raise fx_check.Hold([{"entity": e, "currency": self.tx(e, c), "kind": "在庫", "months": [month_of(self.y, p, LEAD[e]) for p in periods],
                              "why": f"{calc.NAMES[e]}→{calc.NAMES[self.buyers[c]]}（取引先{c}）の製品{item}の、{why}" + (f"：{'、'.join(f'{self.y}年度第{p}期' for p in periods)}" if periods else "")}])

    @functools.cached_property
    def shelf(self):
        """在庫の表のうち、ケースで変わらない部分。(買う会社の、締めた月の外部の販売数量, {組: (第n期の期末, 1個の内部の売価と原価, 使用量, 在庫の月数)}, 残りの月の予算の内部の利益)。"""
        n, none = self.n, [0.0] * 4
        sold, rows, planned, out, budget = defaultdict(float), defaultdict(list), defaultdict(set), {}, defaultdict(float)
        for key, item in self.b["items"].items():
            sold[key[0]] += math.fsum(v[0] for v in item["act"].values())
        for z in self.inner[0]:
            rows[f"{z[0]}|{z[4]}|{z[3]}"].append(z)
        for z in self.inner[1]:
            if z[7]:
                planned[f"{z[0]}|{z[4]}|{z[3]}"].add(z[2])
        for key in dict.fromkeys([*(x for series in self.months.values() for x in series), *sorted(planned)]):
            e, c, _ = key.split("|")
            hist = {p: series.get(key) or {"out": none, "end": {}} for p, series in self.months.items()}
            state = {g: list(hist[n]["end"].get(g) or none) for g in STAGE}      # 締めた最後の月（第n期）の期末
            q = math.fsum(z[6] for z in rows[key])
            use = math.fsum(h["out"][0] for h in hist.values()) / n
            held = math.fsum(h["end"][g][0] for h in hist.values() for g in STAGE if g in h["end"]) / n      # 3段階だけ
            cover = held / use if use else 0.0
            if not sold[self.buyers[c]]:
                self.stop(key, f"買う会社（{calc.NAMES[self.buyers[c]]}）の、締めた月の外部の販売数量が0なので、残りの月の払い出しを決められない")
            if not use and planned[key]:
                self.stop(key, "締めた月の払い出しが0なのに、残りの月に内部売上の予算がある", sorted(planned[key]))
            t = self.tx(e, c)
            # 1個あたり：取引の通貨の内部の売価と、売る会社の通貨の原価（締めた月の平均）。締めた月の数量が0なら None
            unit = (math.fsum(z[8] for z in rows[key]) * M / self.B(e, t) / q, math.fsum(z[10] for z in rows[key]) * M / self.B(e, CCY[e]) / q) if q else None
            out[key] = state, unit, use, cover
        for z in self.inner[1]:
            w = self.buyers[z[4]]
            budget[z[2], z[0], "seller"] += (z[7] - z[9]) / self.B(z[0], CCY[z[0]])
            budget[z[2], w, "buyer"] += self.bought(z) - z[9] / self.B(w, CCY[w])
        return sold, out, budget

    def inside_rest(self, lines, mv):
        """残りの月の在庫の表（付録FのF5）。売る会社の側・買う会社の側・消去を、同じ表から出す。円の百万円、プラスは営業利益を増やす。lines は、そのケースの外部の売上（self.lines の結果）。
        ({"opening", "closing": 残る内部の利益, "by_month": [{"period", "seller", "buyer", "elimination", "balance"}], "lag": 決算の月のずれの差, "lag_rows": その組×月ごとの行}, {会社（消去は ADJ）: 額})。"""
        n, (sold, shelf, budget), future = self.n, self.shelf, defaultdict(float)
        for (key, p), row in lines.items():
            future[key[0], p] += row[0]
        state, unit, use, cover = {key: {g: list(v) for g, v in x[0].items()} for key, x in shelf.items()}, *({key: x[i] for key, x in shelf.items()} for i in (1, 2, 3))
        if self.rule["profit_rate"] == "forecast":       # 採らなかった案：期首の在庫を、見通しのレートで評価し直す（差は営業利益の外）
            for key, s in state.items():
                w = self.buyers[key.split("|")[1]]
                for v in s.values():
                    v[1] = v[3] * self.F(w, CCY[w], True, mv, n + 1)
        before = math.fsum(profit(s) for s in state.values())
        table, by, lag = {"opening": before / M, "closing": before / M, "by_month": [], "lag": 0.0}, defaultdict(list), []
        for p in self.rest:
            side = {"seller": [], "buyer": []}

            def put(kind, e, v):
                side[kind].append(v)  # noqa: B023
                by[e].append(v)

            for key in state:
                e, c, item = key.split("|")
                w, t = self.buyers[c], self.tx(e, c)
                fs, fb, ft, fw = self.F(e, CCY[e], True, mv, p), self.F(w, CCY[w], True, mv, p), self.F(e, t, True, mv, p), self.F(w, t, True, mv, p)
                out_q = use[key] * future[w, p] / (sold[w] / n)
                now = sum(v[0] for v in state[key].values())
                recv_q = max(0.0, cover[key] * out_q - now + out_q)
                if unit[key] is None and recv_q > TINY:
                    self.stop(key, "締めた月の内部売上の数量が0で単価を決められないのに、残りの月に受け入れが要る", [p])
                price, cost = unit[key] or (0.0, 0.0)
                recv = [recv_q, recv_q * price * ft, recv_q * cost * fs, recv_q * price * fw / fb]      # この円の額を固定し、グループの外に売れるまで変えない
                try:
                    new, out, _ = move(state[key], recv, max(0.0, now + recv_q - out_q))
                except ValueError:                       # どこかの移す数量がマイナスになる月は、3段階を合わせた平均で払い出し、残りを同じ割合に分ける
                    share = min(1.0, out_q / (now + recv_q))
                    pool = [sum(v[i] for v in state[key].values()) + recv[i] for i in range(4)]
                    out = [x * share for x in pool]
                    new = {g: [(x - o) * r for x, o in zip(pool, out)] for g, r in STAGE.items()}
                state[key] = new
                put("seller", e, (recv[1] - recv[2]) / M)
                put("buyer", w, -(out[3] - out[2] / self.B(w, CCY[w])) * fb / M)
                lag.append({"entity": e, "partner": w, "customer": c, "product": item, "period": p, "currency": t, "quantity": recv_q, "price": price, "seller_rate": ft, "buyer_rate": fw, "value": recv_q * price * (ft - fw) / M})
            for (q, e, kind), v in budget.items():
                if q == p:
                    put(kind, e, (v if kind == "buyer" else -v) * self.F(e, CCY[e], True, mv, p))
            after = math.fsum(profit(s) for s in state.values())
            by["ADJ"].append((before - after) / M)
            table["by_month"].append({"period": p, **{x: math.fsum(v) for x, v in side.items()}, "elimination": (before - after) / M, "balance": after / M})
            before = after
        table["closing"], table["lag"], table["lag_rows"] = before / M, math.fsum(r["value"] for r in lag), lag      # lag は、もう上の3つに入っている額の、説明用の内訳。着地に足さない
        return table, {e: math.fsum(v) for e, v in by.items()}

    # --- 残りの月：外部の売上 ------------------------------------------------
    def lines(self, b, k, volume=0.0, material=0.0):
        """本体の _lines と同じ。"""
        out = {}
        for key, item in b["items"].items():
            if item["kind"] == "out":
                continue
            m = calc._multiplier(item, k)
            for p in b["rest"]:
                if p in item["v"]:
                    bq, bs, _ = item["bud"][p]
                    c, v = item["c"][p], item["v"][p]
                    out[key, p] = (0.0 if p in item.get("lost", ()) else bq * m * (1 + volume), bs / bq - item["u"] * k + c * material * calc.PASS_THROUGH * b["g"], v + c * material, b["r"][item["entity"]], bq, bs, v)
        return out

    def sales(self, b, lines, material, cross):
        """残りの月の外部の売上。{(製品の鍵, 期): (会社の通貨の百万, 取引の通貨の実額)}。cross は、取引の通貨 → 会社の通貨のレート。"""
        out, items = {}, b["items"]
        place = {key: (t, self.B(key[0], t), self.B(key[0], CCY[key[0]])) for key in items for t in (self.tx(*key[:2]),)}      # 取引の通貨と、2つの予算のレート
        for (key, p), (qty, price, *_) in lines.items():
            t, bt, bc = place[key]
            x, add = cross(key[0], t, p), items[key]["c"][p] * material * calc.PASS_THROUGH * b["g"]      # 材料の転嫁分は、会社の通貨の単価に足す
            sale = qty * ((price - add) / bt * x + add / bc)
            out[key, p] = sale, sale / x * M
        return out

    def fragile(self, k, volume, material, usd, rebate, cons):
        """基本の着地が計算できたあと、この組では途中で止まりうるか。ケースで止まり方が変わるのは、契約の売上がマイナスの月と、単価を決められない組への受け入れだけ。ほかの理由（明細・レート・方式など）は、どの組でも同じ。"""
        if cons and any(x[1] is None for x in self.shelf[1].values()):
            return True
        if not rebate:
            return False
        lines = self.once("lines", True, k, volume, material, make=lambda: self.lines(self.b, k, volume, material))
        cross = functools.cache(lambda e, t, p: self.F(e, t, True, usd, p) / self.F(e, CCY[e], True, usd, p))
        month = defaultdict(float)
        for (key, p), (_, v) in self.sales(self.b, lines, material, cross).items():
            month[key[0], key[1], p] += v
        return any(not v >= 0 for v in month.values())

    # --- 着地 ---------------------------------------------------------------
    def landing(self, k, fx=True, rebate=True, cons=True, volume=0.0, material=0.0, usd=0.0, detail=False, part=None, split=None):
        """続く割合 k の着地。ケースごとの割合は calc._case_k が決める（ここでは決めない）。
        part は為替の内訳用（リベートと連結調整を入れないときだけ）： tx＝取引のレートだけ ／ tr＝換算のレートだけを、予算から見通しに替える。
        split も同じく、ケースの usd を、取引だけ・換算だけに掛ける。"""
        if self.closed_year:
            return (self.final, {**self.closed(rebate), "note": "全部締まった年度なので、実績"}) if detail else self.final
        assert (part is None and split is None) or not (rebate or cons)
        self.check(rebate, cons)
        go = lambda full: self.once(full, k, volume, material, usd, bool(fx), bool(rebate), bool(cons), part, split, make=lambda: self._landing(k, volume, material, usd, fx, rebate, cons, full, part, split))  # noqa: E731
        if not detail:
            return go(False)
        total, info = go(True)
        return total, self._apart(info)

    @staticmethod
    def _apart(info):
        """詳細の写し。受け取った側が書き足しても、控えは変わらない。"""
        rows = lambda x: [dict(r) for r in x]  # noqa: E731
        out = {q: dict(v) if isinstance(v, dict) else v for q, v in info.items()}
        if "deal" in out:
            out["deal"].update(rows=rows(out["deal"]["rows"]), waiting=rows(out["deal"]["waiting"]))
        if "stock" in out:
            out["stock"]["by_month"], out["lag_rows"] = rows(out["stock"]["by_month"]), rows(out["lag_rows"])
        return out

    def _landing(self, k, volume, material, usd, fx, rebate, cons, detail, part, split):
        b = self.b if fx or rebate or cons else self.b0
        terms, by, own, trade, info, gone = defaultdict(list), defaultdict(list), defaultdict(list), defaultdict(list), {}, []
        other, group = self.other(fx, rebate, cons)
        mt, mr = (usd if fx and split != "tr" else 0.0), (usd if fx and split != "tx" else 0.0)
        mv = usd if fx else 0.0

        @functools.cache
        def f(e, p):                                     # 会社の通貨 → 円
            return self.B(e, CCY[e]) if part == "tx" else self.F(e, CCY[e], fx, mr, p)

        @functools.cache
        def cross(e, t, p):                              # 取引の通貨 → 会社の通貨
            return self.B(e, t) / self.B(e, CCY[e]) if part == "tr" else self.F(e, t, fx, mt, p) / self.F(e, CCY[e], fx, mt, p)

        for p in self.rest:
            terms[p].append(self.op("CONS", "PLN", p) - math.fsum(self.op(e, "PLN", p) for e in ES))
            for e in ES:
                two = [self.op(e, "PLN", p) / self.B(e, CCY[e]) * f(e, p), other[e] / self.n * k * f(e, p)]
                terms[p] += two
                by[e] += two
                own[e, p] += two
            terms[p].append(group / self.n * k)
        contract_sales = {}
        lines = self.once("lines", b is self.b, k, volume, material, make=lambda: self.lines(b, k, volume, material))
        sales = self.once("sales", b is self.b, k, volume, material, usd, bool(fx), part, split, make=lambda: self.sales(b, lines, material, cross))
        rate, local = {e: self.r(e, rebate) for e in ES}, {e: self.B(e, CCY[e]) for e in ES}
        for (key, p), (qty, price, v2, _, bq, bs, v) in lines.items():
            e, (sale, own_) = key[0], sales[key, p]
            r, yen, bc = rate[e], f(e, p), local[e]
            contract_sales[key, p] = own_
            profit_ = (sale * (1 - r) - (qty * v2 + bs - bq * v) / bc) * yen
            terms[p].append(profit_)
            by[e].append(profit_)
            trade[e, "sales"].append(sale * (1 - r) * yen)
            own[e, p].append(profit_)
        if rebate:
            import rebates                               # 入れるときだけ読む
            # 在庫を入れても入れなくても、契約リベートは同じ
            post, info["deal"] = self.once("deal", k, volume, material, usd, bool(fx), split, make=lambda: rebates.landing(self, contract_sales, mv))
            for p, v in post.items():
                terms[p].append(-v)
            for c in info["deal"]["rows"]:
                by[c["entity"]] += [-c[q] for q in ("past", "closed", "unbooked", "future")]
        if b["u_month"] in self.rest:                    # 未計上の控除。契約リベートを入れるときは0
            for e in ES:
                cut = -self.r(e, rebate) * math.fsum(self.pl[e, p, "ACT", "REV_EXT"] for p in range(b["q"] + 1, self.n + 1))
                terms[b["u_month"]].append(cut)
                by[e].append(cut)
                own[e, b["u_month"]].append(cut)
        if cons:
            table, owner = self.inside_rest(lines, mv)
            for q in table["by_month"]:
                terms[q["period"]] += [q["seller"], q["buyer"], q["elimination"]]
            for e, v in owner.items():
                by[e].append(v)
        if fx:
            for z in self.inner[1]:                      # グループ内の売買の為替。数量は予算のまま（増減は在庫の表で扱う）
                e, w, p, t = z[0], self.buyers[z[4]], z[2], self.tx(z[0], z[4])
                sold = (z[7] / self.B(e, t) * cross(e, t, p) - z[7] / self.B(e, CCY[e])) * f(e, p)
                paid = (z[7] / self.B(e, t) * cross(w, t, p) - self.bought(z)) * f(w, p)
                if cons:                                 # 在庫の表から出すので、ここでは足さない（足さなかった額は、内訳の「外した分」に入る）
                    gone += [-sold, paid]
                    continue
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
        if cons:
            old, whole = self.other(fx, rebate, False)   # 続く差から外した分と、残りの月のグループ内の為替から外した分
            gone += [(other[e] - old[e]) / self.n * k * f(e, p) for e in ES for p in self.rest] + [(group - whole) / self.n * k * len(self.rest)]
            info["lag_rows"] = table["lag_rows"]         # 決算の月のずれの差（stock の lag）の根拠。組×月ごと
            info["stock"] = self.stock(table, gone, total - self.landing(k, fx, rebate, False, volume, material, usd, detail=True)[0])
        info.update(notices=self.notices, own={k: math.fsum(v) for k, v in own.items()}, trade={k: math.fsum(v) for k, v in trade.items()}, by={e: math.fsum(v) for e, v in by.items()}, other=other, group=group, keep=k, months={p: math.fsum(v) for p, v in terms.items()})
        return total, info

    @staticmethod
    def stock(table, gone, diff):
        """在庫を入れた差の内訳（受け渡しの表の rules.stock の元）。diff は、在庫を入れた着地と入れない着地の差。別々に出した4つの合計と合わなければ止める。"""
        side = {q: math.fsum(x[q] for x in table["by_month"]) for q in ("seller", "buyer", "elimination")}
        out = {"diff": diff, **side, "removed": math.fsum(gone), "lag": table["lag"], "opening": table["opening"], "closing": table["closing"], "by_month": table["by_month"]}
        whole = math.fsum([*side.values(), out["removed"]])
        if not abs(whole - diff) <= 1e-6:
            raise ValueError(f"在庫の表の内訳の合計（{whole:.6f}百万円）が、2つの着地の差（{diff:.6f}百万円）と合いません")
        return out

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
                e, w = z[0], self.buyers[z[4]]
                t = self.tx(e, z[4])
                out[z[2] > self.n].append(z[8] / self.B(e, t) * (self.B(w, t) - self.B(e, t)) / self.B(w, CCY[w]) * (self.F(w, CCY[w], True, 0.0, z[2]) if z[2] > self.n else math.fsum(self.F(w, CCY[w], True, 0.0, p) for p in self.rest) / len(self.rest)))
        return math.fsum(out[0]), math.fsum(out[1])

    def fx_split(self, k, usd):
        """円に対するレートを usd だけ動かしたときの着地の差の内訳。4つの合計は着地の差と一致する（反例09）。"""
        only = {"rebate": False, "cons": False}
        a, d0 = self.landing(k), self.landing(k, **only)
        tx, tr, both = (self.landing(k, usd=usd, split=x, **only) - d0 for x in ("tx", "tr", None))
        reb = self.landing(k, usd=usd, cons=False) - self.landing(k, cons=False) - both
        total = self.landing(k, usd=usd) - a
        return {"取引": tx, "換算": tr, "重なった分": both - tx - tr, "リベート": reb, "連結調整の為替": total - both - reb, "合計": total}


def actual_year(data, y):
    """答え合わせだけに使う、年間の連結の営業利益。"""
    return math.fsum(r[5] for r in data["pl"] if r[0] == "CONS" and r[1] == y and r[3] == "ACT" and r[4] in calc.OP)


def roll(state, recv, to_wip, to_fg, sold):
    """3段階の在庫の1か月。額は平均で移す。ベクトルは［数量, 円の内部売価, 円の原価, 買う会社の通貨の内部売価］。"""
    def issue(total, n):
        if not -TINY <= n <= total[0] + TINY:
            raise ValueError("在庫の数量が足りません")
        s = min(1.0, n / total[0]) if n > 0 and total[0] > 0 else 0.0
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
    if min(to_wip, to_fg, sold) < -TINY:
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
            e, w = z[0], m.buyers[z[4]]
            t = m.tx(e, z[4])
            v = z[8] / m.B(e, t) * (m.B(w, t) - m.B(e, t)) / m.B(w, CCY[w]) * m.F(w, CCY[w], True, 0.0)
            out[w].append(v if z[5] == "PLN" else -v / m.n * len(m.rest) * k)
    return {w: math.fsum(v) for w, v in out.items()}


NAMES_OF_SPLIT = {"sales": "会社の通貨と違う通貨の売上", "purchases": "会社の通貨と違う通貨の仕入れ（グループ内から）"}
NAMES_OF_PARTS = {"stop": "締めた月の為替の差を、続く分から外す", "budget": "予算のレートが会社で違う分", "tx": "取引のレート", "tr": "換算のレート", "both": "重なった分", "known": "過ぎた月は実際のレート", "way": "連結・換算の端数"}


def parts(data, y, n, k, table=None, outlook=OUTLOOK, rules=None, volume=0.0, material=0.0, usd=0.0):
    """着地に入れた為替の内訳（続く割合 k。ケースの前提も渡せる）。{"parts": {内訳: {会社か group: 額}}, "currency": {通貨: {会社か group: 額}}}。どちらも、合計は着地の「為替」と一致する。
    付録FのF1のとおり、契約リベートも在庫も入れない着地 L(切, 切) の側で計算する。"""
    only = {"rebate": False, "cons": False}
    t = TABLE if table is None else table

    m = Model(data, t, y, n, outlook, rules)

    def go(o=None, live=None, part=None, fx=True, **r):
        turned = m.turned(o, **r)
        turned.live = live
        i = turned.landing(k, fx=fx, part=part, detail=True, volume=volume, material=material, usd=usd if fx else 0.0, **only)[1]
        return {**i["by"], "group": i["group"] / n * (12 - n) * k, "trade": i["trade"]}

    who = (*ES, "group")
    minus = lambda a, b: {e: a.get(e, 0.0) - b.get(e, 0.0) for e in who}
    body, stop = go(fx=False), go("budget", fixed_months="flat")
    tx, tr, flat, full = go(part="tx", fixed_months="flat"), go(part="tr", fixed_months="flat"), go(fixed_months="flat"), go()
    b = gap_in_budget(m, k)
    seen = {w: math.fsum(v for z in m.rows if m.traded(z) and z[5] == "PLN" and z[2] > n and m.buyers[z[4]] == w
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
        e, w, t, p = z[0], m.buyers[z[4]], m.tx(z[0], z[4]), z[2]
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


def near_tiers(b):
    """売上の見込みが、契約の段階まで1%以内にある契約。3つのケースそれぞれについて、当てはまる段階を全部。b は calc._prep の結果で、契約リベートを入れていなければ []。
    [{"case", "no", "entity", "customer", "currency", "near": [段階の金額（契約の通貨）], "to_next": 次の段階までの残りか None}]。判定期間の全部の月が締まった契約は、率が動かないので出さない。"""
    m, o = b["fx"], b["settings"]
    if not m or not o["rebate"] or m.closed_year:
        return []
    out = []
    for case in calc.CASES:
        volume, material, usd = calc.SHIFT[case]
        info = m.landing(calc._case_k(b, case), fx=o["fx"], rebate=True, cons=False, volume=volume, material=material, usd=usd, detail=True)[1]
        out += [{"case": case, **{q: r[q] for q in ("no", "entity", "customer", "currency", "near", "to_next")}} for r in info["deal"]["rows"] if r["near"] and r["status"] != "確定"]
    return out


def _moved(before, after):
    """2つの着地 (合計, 詳細) の差を、会社ごと（連結だけの分は ADJ）に分ける。会社ごとの合計が、着地の差と合わなければ止める。"""
    out = {e: after[1]["by"].get(e, 0.0) - before[1]["by"].get(e, 0.0) for e in (*ES, "ADJ") if e in ES or e in after[1]["by"]}
    if not abs(math.fsum(out.values()) - (after[0] - before[0])) <= 1e-6:
        raise ValueError(f"感応度の会社ごとの合計（{math.fsum(out.values()):.6f}百万円）が、着地の差（{after[0] - before[0]:.6f}百万円）と合いません")
    return out


def sensitivity(data, y, n, k, table=None, outlook=OUTLOOK, rules=None, rebate=None, cons=None):
    """見通しのレートを少し動かしたときの、着地の差（会社ごと。在庫を入れるときは、連結だけの分の ADJ も）。もう過ぎた月は動かさない。
    契約リベート・在庫を入れた着地どうし（入れない設定なら、入れない着地どうし）の差。rebate・cons を渡さなければ、calc.SETTINGS のとおり。
    yen＝1ドルが1円の円安（ドルに対する元・ペソの率はそのまま） ／ peso＝1ドルが1ペソのペソ安（円／ドルはそのまま）"""
    t, used = TABLE if table is None else table, {q: calc.SETTINGS[q] if v is None else v for q, v in (("rebate", rebate), ("cons", cons))}
    m = Model(data, t, y, n, outlook, rules)
    f = {c: v for c, v in m.f0.items() if c != "JPY"}
    if "USD" not in f:
        return None                                      # 予算のレートのままなど、全社で1つの見通しのレートがない
    go = lambda rates: m.turned(rates).landing(k, detail=True, **used)
    base = go(f)
    moved = {"yen": {c: v * (1 + 1 / f["USD"]) for c, v in f.items()}}
    if "MXN" in f:
        moved["peso"] = {**f, "MXN": f["USD"] / (f["USD"] / f["MXN"] + 1)}
    return {name: _moved(base, go(r)) for name, r in moved.items()}


def peso_strong(b, k, step=1.0):
    """1ドルが step ペソ下がるペソ高（円とドルは動かさない）のときの、着地の差。着地は、sensitivity と同じく、設定のとおりに契約リベート・在庫を入れたもの。
    {"rates": [前, 後]（1ドルあたりのペソ）, "by": {会社（連結だけの分は ADJ）: 額}}。もう過ぎた月は動かさない。計算できない設定なら None。"""
    m, o = b["fx"], b["settings"]
    f = {c: v for c, v in m.f0.items() if c != "JPY"} if m and o["fx"] else {}
    if not {"USD", "MXN"} <= set(f) or f["USD"] / f["MXN"] <= step:
        return None
    now = f["USD"] / f["MXN"]
    go = lambda rates: m.turned(rates).landing(k, detail=True, rebate=o["rebate"], cons=o["cons"])  # noqa: E731
    return {"rates": [now, now - step], "by": _moved(go(f), go({**f, "MXN": f["USD"] / (now - step)}))}


def page(b):
    """画面と事実カードに渡す、着地に入れた為替（基本ケース。total だけは3ケース）。b は calc._prep の結果。金額は百万円。為替を入れていなければ None。"""
    m, o = b["fx"], b["settings"]
    if not m or not o["fx"]:
        return None
    k, call = calc.K_BASE, (m.d, m.y, m.n, calc.K_BASE, m.det, o["outlook"])
    rules = {"material_base": m.rule["material_base"]}
    p, s = parts(*call, rules=rules), sensitivity(*call, rules=rules, rebate=o["rebate"], cons=o["cons"])
    adj = lambda v: {("ADJ" if e == "group" else e): x for e, x in v.items()}
    after = {c: calc._landing_body(b, calc._case_k(b, c), *calc.SHIFT[c][:2])[0] for c in calc.CASES}
    fx = {c: calc._added(b, calc._case_k(b, c), *calc.SHIFT[c])[0][0] for c in calc.CASES}
    market, here = m.det.get("market") or {}, month_of(m.y, m.n)
    rates = {}
    for c, v in p["rates"].items():
        if c == "own":
            continue
        known = [q for q, x in market.items() if q <= here and fx_check._part(x, c)] if o["outlook"] == "calendar" else []
        when = max(known) if known else here              # 表の並び順には頼らない
        rates[c] = {"rate": v, "month": [int(x) for x in when.split("-")], "source": "company" if isinstance(o["outlook"], dict) else "market", "estimated": when != here or o["outlook"] not in ("calendar",) and not isinstance(o["outlook"], dict),
                    "budget": {e: m.B(e, c) for e in ES if c in m.rt.get(e, {}) and (c == CCY[e] or c in {m.tx(z[0], z[4]) for z in m.rows if z[0] == e or m.traded(z) and m.buyers[z[4]] == e})}}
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
