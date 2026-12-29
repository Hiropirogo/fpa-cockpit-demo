"""年度の着地見込み（基本・上振れ・下振れ）と感度分析。部品メーカー版の連結営業利益を対象にする。

考え方
  着地 ＝ 締めた月の実績 ＋ 残りの月の予算 ＋ 足元の予算差の継続 ＋ 追加の前提変化（数量・売価・材料市況・為替・賃金）

- 「残りの月は予算どおり」は、すでに出ている予算差が締めた翌月からぴたりと止まる前提になる。そこで、締めた月の
  予算差の月平均が、残りの月も何割続くか（継続率）を前提として明示する。売価・値引の差と、そのほかの差は別々に動かせる
- 継続率と前提の変化幅は経営判断の仮説で、統計で推定した値ではない
- 計算に使うのは、対象年度の予算と、締めた月までの実績だけ。後日の実績は backtest（事後の答え合わせ）でしか使わない
- 金額は百万円、利益にプラスの向き。計算はすべてこのファイルで行い、文章を書く AI には計算させない

画面（demo/interview/template.html）にも landing() と sensitivity() と同じ式がある。
両方の結果が一致することは tests/test_interview_demo.py で確かめる。
"""
from __future__ import annotations

from collections import defaultdict
import math

OP = ("REV_EXT", "REV_IC", "REV_DED", "C_STD", "C_VAR", "C_MFG", "S_PERS", "S_DEP", "S_FRT", "S_WAR", "S_OTH")
REVENUE = ("REV_EXT", "REV_IC", "REV_DED")
REQUIRED = ("REV_EXT", "C_STD", "S_PERS")
ENTITIES = ("1000", "2000", "3000", "4000")
MATERIALS = ("STEEL", "ALUMINUM", "COPPER", "RESIN", "SEMICON", "RUBBER", "CPI")   # 外部から買う材料（市況指数の区分）
PASSED = ("STEEL", "ALUMINUM")                                                      # 市況の変化を売価に転嫁できる材料
DRIVERS = ("volume", "price", "material", "usd", "wage")
DRIVER_JA = {"carry": "予算差の継続", "volume": "販売数量", "price": "売価", "material": "材料市況", "usd": "円／ドル", "wage": "賃金"}
PASS_THROUGH = 0.225        # 鋼材・アルミの市況の変化のうち、売価に転嫁できる割合（仮説。ダッシュボードのシナリオ試算の初期値と同じ）
CARRY_BASE, CARRY_WIDTH = 0.75, 0.25
# 上振れ・下振れの追加前提（変化率。ドルはプラスが円安）。左右対称に置いた説明用の仮説
CASE_DRIVERS = {"基本": {}, "上振れ": {"volume": 0.01, "material": -0.02, "usd": 0.03},
                "下振れ": {"volume": -0.01, "material": 0.02, "usd": -0.03}}
SHOCK = 0.01                # 感度分析の変化幅。どの前提も 1% にそろえる
CARRY_SHOCK = 0.10


def _finite(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name}には有限の数値が必要です")
    return float(value)


def _table(data, year, last_actual):
    """使う行だけを表にする。締めた月より後の実績は、値の検査も含めて読まない。"""
    pl = defaultdict(float)
    for entity, fy, period, version, code, value in data["pl"]:
        if fy == year and (version == "PLN" or (version == "ACT" and period <= last_actual)):
            if entity == "CONS" or entity == "4000":
                pl[entity, period, version, code] += _finite(value, "損益")
    for version, months in (("PLN", range(1, 13)), ("ACT", range(1, last_actual + 1))):
        for period in months:
            missing = [c for c in REQUIRED if ("CONS", period, version, c) not in pl]
            if missing:
                raise ValueError(f"{year}年度 第{period}期の{'予算' if version == 'PLN' else '実績'}に勘定がありません：{'、'.join(missing)}")
    return pl


def basis(data: dict, year: int, cutoff: int, price_gap: float = 0.0) -> dict:
    """着地見込みの材料になる数字。cutoff は締めた月数（1〜11。6 なら 9月締め）。

    price_gap は、締めた月の予算差のうち売価・値引の分。2つの継続率が同じなら、結果に影響しない。"""
    if type(year) is not int or type(cutoff) is not int or not 1 <= cutoff <= 11:
        raise ValueError("年度は整数、締めた月数は1〜11の整数で指定してください")
    if set(data.get("meta", {}).get("entities", ENTITIES)) != set(ENTITIES):
        raise ValueError("着地見込みは部品メーカー版だけに対応しています")
    pl = _table(data, year, cutoff)
    done, rest = range(1, cutoff + 1), range(cutoff + 1, 13)

    def total(version, codes, months, entity="CONS"):
        return math.fsum(pl.get((entity, p, version, c), 0.0) for p in months for c in codes)

    sc, seen = defaultdict(float), set()
    for entity, fy, period, key, value in data["scen_m"]:
        if fy == year and period <= cutoff:
            sc[entity, key] += _finite(value, "シナリオの基礎値")
            seen.add((entity, period, key))
    need = [("1000", p, "usd_sales") for p in done] + [("2000", p, "op_local") for p in done]
    if any(k not in seen for k in need):
        raise ValueError("為替の感度に使うドル建ての実績がありません")
    rates = [_finite(r, "為替レート") for c, fy, p, r in data["fx_m"] if c == "USD" and fy == year and p <= cutoff]
    if len(rates) != cutoff:
        raise ValueError("為替レートの月数が締めた月数と合いません")
    usd = math.fsum(rates) / cutoff
    material = math.fsum(sc[e, "mat_" + m] for e in ENTITIES for m in MATERIALS)
    standard = -total("ACT", ("C_STD",), done)
    share = material / standard if standard > 0 else math.nan
    if not 0 < share < 1:
        raise ValueError("標準原価に占める材料費の割合が0〜1の範囲にありません")
    passed = math.fsum(sc[e, "mat_" + m] for e in ENTITIES for m in PASSED) / material
    left = 12 - cutoff
    actual, budget_done, budget_rest = total("ACT", OP, done), total("PLN", OP, done), total("PLN", OP, rest)
    plan_revenue, plan_material = total("PLN", REVENUE, rest), -total("PLN", ("C_STD",), rest) * share
    # ドルの影響：日本のドル建て売上と米国子会社の利益（ドル）、ドル建てで売るメキシコの利益（ペソはドルに連動と仮定）。月平均が続くと置く
    exposure = (sc["1000", "usd_sales"] + sc["2000", "op_local"] + total("ACT", OP, done, "4000") / usd) / cutoff * left
    return {
        "year": year, "cutoff": cutoff, "left": left, "actual": actual, "budget_done": budget_done, "budget_rest": budget_rest,
        "budget": budget_done + budget_rest, "gap": actual - budget_done, "gap_price": _finite(price_gap, "売価・値引の予算差"), "usd": usd,
        "material_share": share, "passed_share": passed,
        "plan_revenue": plan_revenue, "plan_material": plan_material,
        "plan_margin": plan_revenue - plan_material + total("PLN", ("S_FRT", "S_WAR"), rest),
        "plan_labor": -total("PLN", ("D_MPERS", "S_PERS"), rest), "usd_exposure": exposure,
        "actual_months": [total("ACT", OP, [p]) for p in done], "budget_months": [total("PLN", OP, [p]) for p in range(1, 13)],
    }


def assumptions(case: str, gap: float) -> dict:
    """ケースの前提。未達（gap がマイナス）が続くほど下振れ、超過が続くほど上振れなので、継続率の向きは差の符号で変わる。"""
    if case not in CASE_DRIVERS:
        raise ValueError("ケースは基本・上振れ・下振れのいずれかです")
    side = {"基本": 0, "上振れ": 1, "下振れ": -1}[case] * (1 if gap >= 0 else -1)
    carry = CARRY_BASE + CARRY_WIDTH * side
    return {"carry_price": carry, "carry": carry, "pass_through": PASS_THROUGH,
            **dict.fromkeys(DRIVERS, 0.0), **CASE_DRIVERS[case]}


def landing(b: dict, a: dict) -> dict:
    """着地見込みと内訳。内訳の合計は必ず着地に一致する。"""
    a = {k: _finite(a[k], DRIVER_JA.get(k, "前提")) for k in ("carry_price", "carry", "pass_through", *DRIVERS)}
    if not 0 <= a["pass_through"] <= 1 or any(not -1 <= a[k] <= 2 for k in ("carry_price", "carry")) or any(abs(a[k]) > 0.5 for k in DRIVERS):
        raise ValueError("前提が想定の範囲を超えています")
    volume = 1 + a["volume"]
    steps = {
        "carry": (b["gap_price"] * a["carry_price"] + (b["gap"] - b["gap_price"]) * a["carry"]) / b["cutoff"] * b["left"],
        "volume": b["plan_margin"] * a["volume"],
        "price": b["plan_revenue"] * volume * a["price"],
        "material": -b["plan_material"] * volume * a["material"] * (1 - a["pass_through"] * b["passed_share"]),
        "usd": b["usd_exposure"] * b["usd"] * volume * a["usd"],
        "wage": -b["plan_labor"] * a["wage"],
    }
    rest = b["budget_rest"] + math.fsum(steps.values())
    total = b["actual"] + rest
    if abs(total - (b["budget"] + b["gap"] + math.fsum(steps.values()))) > 1e-6:
        raise ValueError("着地見込みと内訳の合計が一致しません")
    per_month = math.fsum(steps.values()) / b["left"]
    months = b["actual_months"] + [v + per_month for v in b["budget_months"][b["cutoff"]:]]
    return {"total": total, "rest": rest, "vs_budget": total - b["budget"], "steps": steps, "months": months}


def cases(b: dict) -> dict:
    return {name: landing(b, assumptions(name, b["gap"])) for name in CASE_DRIVERS}


def sensitivity(b: dict, a: dict) -> list[dict]:
    """前提を1つずつ上下に動かしたときの着地の変化。影響の大きい順。"""
    base, rows = landing(b, a)["total"], []
    for key in ("carry", *DRIVERS):
        step = CARRY_SHOCK if key == "carry" else SHOCK
        keys = ("carry_price", "carry") if key == "carry" else (key,)
        up, down = (landing(b, {**a, **{k: a[k] + s for k in keys}})["total"] - base for s in (step, -step))
        rows.append({"key": key, "shock": step, "up": up, "down": down})
    return sorted(rows, key=lambda r: -max(abs(r["up"]), abs(r["down"])))


def actual_total(data: dict, year: int) -> float:
    """答え合わせ用の年間実績。見込みの計算からは呼ばない。"""
    rows = [(p, c, v) for e, fy, p, ver, c, v in data["pl"] if e == "CONS" and fy == year and ver == "ACT" and c in OP]
    if {p for p, _, _ in rows} != set(range(1, 13)):
        raise ValueError(f"{year}年度の実績が12カ月そろっていません")
    return math.fsum(_finite(v, "実績") for _, _, v in rows)


def backtest(data: dict, years=(2023, 2024, 2025), cutoffs=range(3, 12)) -> list[dict]:
    """過去の年度で、基本ケースと「残りの月は予算どおり」の外れ方を比べる。誤差は 見込み−実績。"""
    rows = []
    for year in years:
        actual = actual_total(data, year)
        for cutoff in cutoffs:
            b = basis(data, year, cutoff)
            c = cases(b)
            rows.append({"year": year, "cutoff": cutoff, "actual": actual, "base": c["基本"]["total"],
                         "low": c["下振れ"]["total"], "high": c["上振れ"]["total"], "budget_rest": b["actual"] + b["budget_rest"]})
    return rows
