"""価格の再交渉の試算（付録FのF7）。値上げで増える売上から、契約の段階で計算し直したリベートの差を引く。金額は、断りがなければ百万円で、丸めない。"""
from __future__ import annotations

from collections import defaultdict
import math

import calc
import fx
import rebates
import shortfall

RECOVER = 0.30                                # 取り戻す割合（仮定）
CARRY = calc.K_BASE                           # 不足が続く割合
M = 1e6


def _shortage(data: dict, year: int, n: int, delay: int = 0, scale_fx=None) -> dict:
    """{(会社, 取引先): [(残りの月に続く不足の合計, {期: 額}, 製品), …]}。予算のレートの円。外部の取引だけ。マイナスは、予算より高く売れている分。

    効き始めは、日本・米国が締めた翌月、中国・メキシコは現地が3か月早いので4か月後の期。delay は、日本・米国の効き始めを遅らせる月数。
    scale_fx(会社, 取引先, 期) を渡すと、その倍率（見通しのレート ÷ 予算のレート）を掛ける。"""
    act, bud = defaultdict(lambda: [0.0, 0.0]), defaultdict(lambda: [0.0, 0.0])
    for e, y, p, item, customer, version, q, yen, at_budget, *_ in data["pvm"]:
        if y == year and customer[0] == e[0] and version in ("ACT", "PLN"):
            row = (act if version == "ACT" else bud)[e, customer, item, p]
            row[0] += q
            row[1] += at_budget if version == "ACT" else yen
    out = defaultdict(list)
    for key in sorted({k[:3] for k in bud}):
        a, b = {p: act.get((*key, p), (0.0, 0.0)) for p in range(1, n + 1)}, {p: bud.get((*key, p), (0.0, 0.0)) for p in range(1, 13)}
        both = [p for p in a if a[p][0] and b[p][0]]
        sold, planned = math.fsum(a[p][0] for p in both), math.fsum(b[p][0] for p in a)
        if not sold or not planned:
            continue
        short = math.fsum(a[p][0] * b[p][1] / b[p][0] - a[p][1] for p in both) / sold
        scale = 1 + CARRY * (math.fsum(v[0] for v in a.values()) / planned - 1)
        first = n + (1 + delay if key[0] in ("1000", "2000") else 4)
        qty = {p: b[p][0] * (scale_fx(key[0], key[1], p) if scale_fx else 1) for p in range(first, 13)}
        out[key[:2]].append((math.fsum(qty.values()) * scale * short * CARRY, {p: v * scale * short * CARRY for p, v in qty.items()}, key[2]))
    return dict(out)


def parts(data: dict, y: int, n: int, delay: int = 0, scale_fx=None) -> list:
    """[[会社, 取引先, 残りの月に続く正味の不足, 値引・リベートの率]]。率は、会社の平均（締めた四半期までの、値引・リベート ÷ 外部の売上）。

    正味の不足は、符号のまま（マイナスは不足なし）。率は、契約リベートを着地に入れないとき（calc.SETTINGS の rebate が切）だけ、effect で使う。並びは、この率で引いた額の大きい順。"""
    sales, cut, quarter = defaultdict(float), defaultdict(float), n // 3 * 3      # 値引・リベートは四半期ごとに計上する
    for e, fy, p, version, account, value in data["pl"]:
        if fy == y and version == "ACT" and p <= quarter:
            sales[e] += value if account == "REV_EXT" else 0.0
            cut[e] -= value if account == "REV_DED" else 0.0
    rows = [[e, who, math.fsum(v for v, *_ in items), cut[e] / sales[e] if sales[e] else 0.0] for (e, who), items in _shortage(data, y, n, delay, scale_fx).items()]
    return sorted(rows, key=lambda r: (-(RECOVER * max(0.0, r[2]) * (1 - r[3])), r[0], r[1]))


def sales_table(model) -> dict:
    """{(会社, 取引先): {期: 今年度の外部の売上}}。取引の通貨の実額（付録FのF3の手順1）。締めた月は実績、残りの月は着地と同じ、基本ケースの見込み。"""
    out = defaultdict(lambda: dict.fromkeys(range(1, 13), 0.0))
    for r in model.rows:
        if r[5] == "ACT" and r[4] not in fx.BUYER:
            out[r[0], r[4]][r[2]] += r[7] * M / model.A(r[0], model.tx(r[0], r[4]), r[2])
    for (key, p), (qty, price, *_) in model.lines(model.b, CARRY).items():      # 会社の通貨の額 × F(会社の通貨) ÷ F(取引の通貨) は、予算のレートの円 ÷ B(取引の通貨) と同じ
        out[key[0], key[1]][p] += qty * price / model.B(key[0], model.tx(*key[:2])) * M
    return dict(out)


def _level(whole: float, tiers: list) -> int:
    """届いた段階の番号。金額と同じなら、届いたとする（計算の端数の幅は、rebates.charge と同じ）。"""
    return sum(whole >= a - rebates.EPS for a, _ in tiers)


def rebate_change(model, e: str, who: str, table: dict, more: dict) -> tuple:
    """値上げで増える売上 more（{期: 契約の通貨の額}）による、着地に入るリベートの差（後 − 前）。(契約の通貨, 円, 段階が変わるか, 値上げ前の額（契約の通貨）)。契約のない取引先は0。
    数えるのは、more の期が入る契約だけ（値上げ前の額も）。more が全部0でも、値上げ前の額は出る。"""
    y, cc, yen, first, moved, left = model.y, [], [], [], False, {p for p, v in more.items() if v}
    mine = [c for c in rebates.contracts(model.det) if c["entity"] == e and c["customer"] == who]
    for c in mine:
        (sy, sp), (ey, ep) = c["start"], c["end"]
        inside = [p for p in more if (sy, sp) <= (y, p) <= (ey, ep)]
        if not inside:
            continue
        left -= set(inside)
        past, booked, rate = rebates.history(model, c)
        # 増える額は、この契約の期間の月だけに足す。翌年度の分（S後）は、値上げ前の額のまま率の判定に使う
        after = {p: v + (more[p] if p in inside else 0.0) for p, v in table.items()}
        # 13か月以上の契約で、同じ期が今年度と翌年度の両方に入るときは、S後も増えてしまう。その分だけ段階の金額を上げて、打ち消す
        twice = math.fsum(more[p] for p in inside if ey > y and p <= ep)
        shifted = {**c, "tiers": [[a + twice if a else a, r] for a, r in c["tiers"]]} if twice and c["method"] == "all" else c
        old, new = rebates.charge(c, table, past, booked, y, model.n, rate), rebates.charge(shifted, after, past, booked, y, model.n, rate)
        first += [v["cc"] for v in old["lines"].values()]
        for unit, out in (("cc", cc), ("yen", yen)):
            out += [v[unit] for v in new["lines"].values()] + [-v[unit] for v in old["lines"].values()]
        moved |= _level(old["whole"], c["tiers"]) != _level(new["whole"], shifted["tiers"])
    if mine and left:
        raise ValueError(f"会社{e}・取引先{who}の、第{min(left)}期の契約がありません")
    return math.fsum(cc), math.fsum(yen), moved, math.fsum(first)


def _effects(net: dict, gap: dict, model, table: dict, recover: float, rates: dict | None = None) -> list:
    """取引先ごとの行。net は正味の不足、gap は製品・期ごとの内訳（予算のレートの円）。値上げの額は、製品の取引の通貨ごとに直してから足す。正味の不足の、recover の割合だけ値上げする。正味が0以下なら、値上げしない。
    リベートは、契約の段階から計算し直す。rates（{会社: 平均の率}）を渡すと、契約の表を読まず、増える売上にその率を掛ける（契約リベートを着地に入れないとき）。
    before・after は、値上げ前・後の、着地に入るリベート（予算のレートの円）。契約なら値上げが効く月のある契約の①〜④、率なら、まだ計上していない月（締めた四半期の翌月〜第12期）の売上 × 率。"""
    out = []
    for (e, who), short in net.items():
        items = gap[e, who]
        gross, t = recover * max(0.0, short), model.tx(e, who)
        up = defaultdict(list)                           # {(通貨, 期): [予算のレートの円]}
        for _, months, item in items:
            for p, v in months.items() if short > 0 else ():
                up[shortfall._currency(model, e, who, item), p].append(recover * v)
        F, view, extra = lambda c, p: model.F(e, c, True, 0.0, p), [], defaultdict(list)      # noqa: B023, E731
        for (c, p), v in up.items():
            amount = math.fsum(v) / model.B(e, c)        # 取引の通貨の額
            view.append(amount * F(c, p))
            extra[p].append(amount * M if c == t else amount * M * F(c, p) / F(t, p))      # 契約の通貨が違えば、残りの月の売上と同じく、見通しのレートで直す
        more, sales, now = {p: math.fsum(extra[p]) for p in items[0][1]}, math.fsum(view), table.get((e, who), {})
        if rates is None:
            cc, yen, moved, before = rebate_change(model, e, who, now, more) if more else (0.0, 0.0, False, 0.0)
            cost, yen, before = cc * model.B(e, t) / M, yen / M, before * model.B(e, t) / M
        else:
            cost, yen, moved, before = gross * rates[e], sales * rates[e], False, math.fsum(v for p, v in now.items() if p > model.n // 3 * 3) * model.B(e, t) / M * rates[e]
        out.append({"entity": e, "customer": who, "short": short, "gross": gross, "cost": cost, "effect": gross - cost, "moved": moved, "before": before, "after": before + cost,
                    "outlook": (sales, yen, sales - yen)})
    return sorted(out, key=lambda r: (-r["effect"], r["entity"], r["customer"]))


def effect(data: dict, y: int, n: int, landing: float, budget: float, delay: int = 0, model=None, rebate: bool | None = None) -> dict:
    """価格の再交渉の試算（未合意）。取引先ごとの正味の不足の3割を取り戻す。効果 ＝ 増える売上 − リベートの差。予算のレートの円。

    landing は着地（基本ケース）、budget は年間予算。model は、着地と同じ fx.Model（渡さなければ作る）。交渉にかかる費用は0としている。
    rebate は、契約リベートを着地に入れるか（渡さなければ calc.SETTINGS のまま）。入れないときは、前と同じ会社の平均の率で計算し、契約の表は読まない。どちらで計算したかは rebate_method（"contract" 契約の段階 ／ "average" 会社の平均の率）。
    rebates は [[会社, 取引先, 値上げ前の、着地に入るリベート, 値上げ後]]。後 − 前 ＝ by_deal のリベートの差。"""
    if model is None:
        o = calc.SETTINGS
        model = fx.Model(data, fx.TABLE if o["table"] is None else o["table"], y, n, o["outlook"], {"loose_sale": o["loose_sale"]})
    first = parts(data, y, n, delay)
    rates = None if (calc.SETTINGS["rebate"] if rebate is None else rebate) else {e: rate for e, _, _, rate in first}
    net, gap, table = {(e, c): v for e, c, v, _ in first}, _shortage(data, y, n, delay), sales_table(model)
    rows = _effects(net, gap, model, table, RECOVER, rates)
    total = math.fsum(r["effect"] for r in rows)
    who = lambda r: [r["entity"], r["customer"]]  # noqa: E731
    return {"case": "基本", "effect": total, "landing_before": landing, "landing_after": landing + total,
            "short_after": budget - landing - total, "by_customer": [[*who(r), r["effect"]] for r in rows],
            "parts": [[*who(r), r["short"], r["cost"] / r["gross"] if r["gross"] else 0.0] for r in rows],      # 残りの月に続く不足（正味）と、増える売上に対するリベートの差の割合（関数 parts の、会社の平均の率とは違う）
            "deal_cost": math.fsum(r["cost"] for r in rows), "reference_after": landing + total,
            "by_deal": [[*who(r), r["gross"], r["cost"], r["effect"], r["moved"]] for r in rows],
            "rebate_method": "contract" if rates is None else "average", "rebates": [[*who(r), r["before"], r["after"]] for r in rows],
            "below_zero": [[*who(r), r["effect"]] for r in rows if r["effect"] < 0],                              # 段階を超えて、効果がマイナスになる取引先
            "recover": RECOVER, "full": math.fsum(r["effect"] for r in _effects(net, gap, model, table, 1.0, rates)),          # full＝不足を100%取り戻した場合。段階があるので、効果 ÷ 割合 とは違う
            "effect_outlook": math.fsum(r["outlook"][2] for r in rows), "outlook_rows": [[*who(r), r["outlook"][2]] for r in rows],
            "outlook_by_deal": [[*who(r), *r["outlook"]] for r in rows]}      # 見通しのレートでの、増える売上・リベートの差・効果
