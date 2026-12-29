"""部品1：着地と橋（SPEC_common.md・SPEC_calc.md）。金額は百万円、利益にプラスの向き。

あいまい：仕様で決まっていない所と、選んだ解釈。
- 1の見出しは「どれも締めた月の累計」だが、f は式のとおり年間（12か月）の予算で計算する。
- 1の2の検査は3つの関数で同じ。「使う値」は、式に入る行だけを見る（対象年度。実績は締めた月まで）：
  pl＝CONSの予算・実績のOP、nが3,6,9なら版FCQ{n÷3}のOP（どの関数でも見る）、各社の予算 REV_EXT・S_FRT・S_WAR、
  各社の実績 REV_EXT（1〜n）・REV_DED（1〜q）、メキシコの実績OP。pvm＝外部の取引の数量と、予算は円の列、
  実績は予算レートの列。scen_m＝材料7区分、日本の usd_sales、米国の op_local。fx_m＝USD。
  costvar＝第1期の標準原価改定。これ以外の行（ほかの年度、締めた月より後の実績など）は読まない。
- 「率」は s, g, f, r と、為替の「メキシコの実績OP÷e」。割る数だけ0なら止め、両方0なら0。割る数がマイナスでも止めない。
- previous は、今回（n）と前回（n−1）の両方の率を、計算の前に検査する（前回の側では公式見通しは見ない）。
- CONSの実績 REV_EXT・C_STD の行は、締めた月（1〜n）にあればよい。
- 5つの表（pl, pvm, scen_m, fx_m, costvar）そのものが data にないときも ValueError にする。
- 表の中の行がないのは、1の2に書かれた場合のほかは0として扱う（pl 以外も同じ。同じ鍵の行は足す）。
- 「残りの月の予算数量がある」は、残りの月に0でない予算数量が1つでもあること、と読む。
- Qb＝0・Qa＝0・残りの月の予算なし（表にない）は、どこにも入れない。
- 表の5行目（残りの月の予算なし）の実績は W に足さない（W は4行目だけ）。
- X は、対象年度・第1期の「標準原価改定」だけを4社で足す。
- 4の判定は、G−X < −0.01 を未達、G−X > 0.01 を超過と読む。
- 5の「今の式」は、仕様の式（年間予算＋G＋G÷n×(12−n)×CARRY_BASE）をCONSの損益からそのまま計算する。
- 5の closed の v1 は今回の v（今回の s で計算した v）。P1 の実績数量が0なら P1＝P0。
- 6の to_common の carry が引く rest は、official の rest（残りの月の 公式−予算）。
- 今の式の3ケースは current_landing を呼ぶだけ。検査のあとで呼び、そこで出た例外はそのまま返す。
"""
from __future__ import annotations

from collections import defaultdict
import copy
import math

import fx_check

OP = ("REV_EXT", "REV_IC", "REV_DED", "C_STD", "C_VAR", "C_MFG", "S_PERS", "S_DEP", "S_FRT", "S_WAR", "S_OTH")
_COMPANIES = fx_check.companies(fx_check.load()[0])      # 会社の番号・名前・通貨の表は、fx_table.json だけ。読めなくても番号は返り、fx.missing_rates が保留にする
ENTITIES = tuple(_COMPANIES)
# 着地に入れるもの。変えるときは、ここだけを直す（1回だけ替えるなら、各関数の options に渡す）。
#   fx        False は、為替を入れていない試験用（本番の make.py では使えない。trial() の文字を画面に出す）。為替（取引・換算・重なり、予算のレートの会社差、もう過ぎた月の実際のレート）。本人が2026-12-28に「入れる」と決めた
#   outlook   見通しのレート。calendar＝締めの暦の月（基本）、{"USD":…, "CNY":…, "MXN":…}＝CFOが決めた率。ほかの値は fx.py の OUTLOOK
#   rebate    True＝架空の契約の年額に替える（本人が未定）。False＝今の割合
#   cons      True＝在庫の表で連結調整を動かす（本人が未定）。False＝今のまま
#   loose_sale keep＝製品の付かない売上を続く差に入れる（今のまま）、once＝一度きりとして外す（本人が未定）
#   table     fx_table.json の代わりの表（試験用）
SETTINGS = {"fx": True, "outlook": "calendar", "rebate": False, "cons": False, "loose_sale": "keep", "table": None}
MATERIALS = ("mat_STEEL", "mat_ALUMINUM", "mat_COPPER", "mat_RESIN", "mat_SEMICON", "mat_RUBBER", "mat_CPI")
PASSED = ("mat_STEEL", "mat_ALUMINUM")      # 売価に転嫁できる材料
PASS_THROUGH = 0.225
# 締めた月の差が、残りの月にも続く割合（どれも仮定）。変えるときは、ここだけを直す。計算・根拠・画面と会議資料の文・打ち手の計算は、全部ここから出る。
# 上振れ・下振れは、締めた月が予算に未達のときの値。予算を超えているときは、2つを入れ替えて使う。
# 基本の85%は、本人が2026-12-28に決めた。過去2年の締めで、比べた9つ（KEEP_TRIALS）の中で着地の外れの平均がいちばん小さかった割合。1%刻みでは83%が最小で、差は約0.04億円（根拠は payload の keep に計算して出す）。
# 参考に出す「今の式」（以前からの月次報告と同じ計算）は別で、current_landing.CARRY_BASE の割合のまま変えない。
KEEP = {"基本": 0.85, "上振れ": 0.5, "下振れ": 1.0}
K_BASE = KEEP["基本"]
KEEP_TRIALS = (0.5, 0.6, 0.7, 0.75, 0.8, 0.85, 0.9, 0.92, 1.0)      # 過去の締めで外れを比べる割合
KEEP_BAND = (0.80, 1.00)                    # 基本の割合を動かしてみる幅。過去の外れが小さいのは92〜100%の側なので、100%まで見せる。上振れ・下振れとは別のもの
BAND = 0.01                                 # 未達・超過を分ける幅
CASES = ("上振れ", "基本", "下振れ")
# ケースの追加前提：(数量, 材料, 円ドル)
SHIFT = {"上振れ": (0.01, -0.02, 0.03), "基本": (0.0, 0.0, 0.0), "下振れ": (-0.01, 0.02, -0.03)}


TABLES = ("pl", "pvm", "scen_m", "fx_m", "costvar")
NAMES = {e: v["name"] for e, v in _COMPANIES.items()}


def _number(value, name):
    """使う値は有限の数だけ（bool、NaN、無限は止める）。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{name}の値が数ではありません：{value!r}")
    return value


def _rate(top, bottom, name):
    """率。割る数だけが0なら止める。両方0なら0。"""
    if bottom != 0:
        return top / bottom
    if top != 0:
        raise ValueError(f"{name}を計算できません：割る数が0です")
    return 0.0


def _check(data, y, n, low=3):
    """引数の検査。"""
    if type(y) is not int or type(n) is not int:
        raise ValueError("年度と締めた月数は整数で指定してください")
    if not low <= n <= 11:
        raise ValueError(f"締めた月数は{low}〜11で指定してください")
    missing = [name for name in TABLES if not isinstance(data, dict) or name not in data]
    if missing:
        raise ValueError(f"データに表がありません：{'、'.join(missing)}")


def _current():
    """渡された current_landing を読む（同じフォルダも探す）。"""
    try:
        import current_landing
        return current_landing
    except ImportError:
        import importlib.util
        import os
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "current_landing.py")
        spec = importlib.util.spec_from_file_location("current_landing", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module


def _inspect(data, y, n, official=True):
    """欠けたデータの検査（1の2）と、使う行の読み込み。締めた月より後の実績は読まない。"""
    done, rest, year = range(1, n + 1), range(n + 1, 13), range(1, 13)
    q = 3 * (n // 3)
    forecast = f"FCQ{n // 3}" if official and n in (3, 6, 9) else None

    def used(entity, period, version, code):
        if code not in OP or period not in year:
            return False
        if entity == "CONS":
            return version in ("PLN", forecast) or (version == "ACT" and period <= n)
        if entity not in ENTITIES:
            return False
        if version == "PLN":
            return code in ("REV_EXT", "S_FRT", "S_WAR")
        if version == "ACT":
            return (code == "REV_EXT" and period <= n) or (code == "REV_DED" and period <= q) or \
                   (entity == "4000" and period <= n)
        return False

    pl = defaultdict(list)
    for row in data["pl"]:
        if row[1] == y and used(row[0], row[2], row[3], row[4]):
            pl[row[0], row[2], row[3], row[4]].append(_number(row[5], "損益（pl）"))
    for version, label, months in (("ACT", "実績", done), ("PLN", "予算", year)):
        for code in ("REV_EXT", "C_STD"):
            lost = [p for p in months if ("CONS", p, version, code) not in pl]
            if lost:
                raise ValueError(f"{y}年度の連結の{label}に {code} の行がありません：第{lost[0]}期")

    def total(entity, version, codes, months):
        return math.fsum(v for p in months for c in codes for v in pl.get((entity, p, version, c), ()))

    sc, seen = defaultdict(list), set()
    for row in data["scen_m"]:
        entity, period, item = row[0], row[2], row[3]
        if row[1] == y and period in done and ((entity in ENTITIES and item in MATERIALS) or
                                               (entity, item) in (("1000", "usd_sales"), ("2000", "op_local"))):
            sc[entity, item].append(_number(row[4], "シナリオの基礎値（scen_m）"))
            seen.add((entity, item, period))
    for entity, item, label in (("1000", "usd_sales", "日本のドル建て売上（usd_sales）"),
                                ("2000", "op_local", "米国の現地通貨の営業利益（op_local）")):
        lost = [p for p in done if (entity, item, p) not in seen]
        if lost:
            raise ValueError(f"{y}年度の{label}の行がありません：第{lost[0]}期")
    for entity in ENTITIES:
        for item in MATERIALS:                          # 買い始めた後の月は、行が続いていること
            have = [p for p in done if (entity, item, p) in seen]
            lost = [p for p in range(have[0], n + 1) if (entity, item, p) not in seen] if have else []
            if lost:
                raise ValueError(f"{y}年度の{NAMES[entity]}の材料の使用額（{item}）の行が途中でありません：第{lost[0]}期")

    rates = defaultdict(list)
    for row in data["fx_m"]:
        if row[0] == "USD" and row[1] == y and row[2] in done:
            rates[row[2]].append(_number(row[3], "為替レート（fx_m）"))
    wrong = [p for p in done if len(rates[p]) != 1]
    if wrong:
        raise ValueError(f"{y}年度のUSDの平均レートが、月ごとに1行ずつではありません：第{wrong[0]}期は{len(rates[wrong[0]])}行")

    x = -math.fsum(_number(row[4], "原価差異（costvar）") for row in data["costvar"]
                   if row[1] == y and row[2] == 1 and row[3] == "標準原価改定" and row[0] in ENTITIES)

    # 外部の取引だけ。予算は円の列、実績は予算レートの列
    raw = {"PLN": defaultdict(lambda: ([], [], [])), "ACT": defaultdict(lambda: ([], [], []))}
    for row in data["pvm"]:
        entity, period, version = row[0], row[2], row[5]
        if row[1] != y or entity not in ENTITIES or version not in raw or str(row[4])[:1] != entity[:1]:
            continue
        if period not in (year if version == "PLN" else done):
            continue
        cell = raw[version][(entity, row[4], row[3]), period]
        cell[0].append(_number(row[6], "数量（pvm）"))
        cell[1].append(_number(row[7] if version == "PLN" else row[8], "売上（pvm）"))
        cell[2].append(_number(row[9] if version == "PLN" else row[10], "標準原価（pvm）"))

    # 率。割る数だけが0なら、ここで止まる
    material = math.fsum(v for e in ENTITIES for k in MATERIALS for v in sc.get((e, k), ()))
    passed = math.fsum(v for e in ENTITIES for k in PASSED for v in sc.get((e, k), ()))
    s = _rate(material, -total("CONS", "ACT", ("C_STD",), done), "材料の割合 s")
    g = _rate(passed, material, "転嫁できる割合 g")
    f, r = {}, {}
    for e in ENTITIES:
        f[e] = _rate(-total(e, "PLN", ("S_FRT", "S_WAR"), year), total(e, "PLN", ("REV_EXT",), year),
                     f"{NAMES[e]}の運賃・保証費の率 f")
        r[e] = _rate(-total(e, "ACT", ("REV_DED",), range(1, q + 1)), total(e, "ACT", ("REV_EXT",), range(1, q + 1)),
                     f"{NAMES[e]}の連動割合 r")
    usd = math.fsum(rates[p][0] for p in done) / n
    mexico = _rate(total("4000", "ACT", OP, done), usd, "為替の影響（メキシコの実績÷USDの平均レート）")
    return {"data": data, "year": y, "n": n, "done": done, "rest": rest, "q": q, "total": total, "sc": sc, "x": x, "raw": raw,
            "s": s, "g": g, "f": f, "r": r, "e": usd, "mexico": mexico}


def _prep(checked, options=None):
    """締めの準備。着地に為替などを入れるときは、fx に計算の部品を付ける。"""
    b, o = _prep_body(checked), {**SETTINGS, **(options or {})}
    if set(o) != set(SETTINGS):
        raise ValueError(f"知らない設定です：{sorted(set(o) - set(SETTINGS))}")
    b["settings"], b["fx"] = o, None
    if o["fx"] or o["rebate"] or o["cons"] or o["loose_sale"] != "keep":
        import fx
        b["fx"] = fx.Model(checked["data"], fx.TABLE if o["table"] is None else o["table"], checked["year"], checked["n"], o["outlook"], {"loose_sale": o["loose_sale"]})
        unused = [k for k, on in (("契約リベート", o["rebate"]), ("連結調整", o["cons"])) if not on]
        b["fx"].notices = [x for x in b["fx"].notices if not x["kind"].startswith(tuple(unused))]      # 着地に使っていない明細の欠けは、知らせない
    return b


def _prep_body(checked):
    """年度・締めた月数で決まる数字（K とケースの前提に関係しないもの）。検査を通った結果から作る。"""
    n, done, rest, q, total, sc = (checked[k] for k in ("n", "done", "rest", "q", "total", "sc"))
    s, g, f, r, x, e = (checked[k] for k in ("s", "g", "f", "r", "x", "e"))
    unbooked = {entity: r[entity] * total(entity, "ACT", ("REV_EXT",), range(q + 1, n + 1)) for entity in ENTITIES}
    u_total = math.fsum(unbooked.values())

    table = {"PLN": defaultdict(dict), "ACT": defaultdict(dict)}
    for version, cells in checked["raw"].items():
        for (key, period), cell in cells.items():
            table[version][key][period] = tuple(math.fsum(part) for part in cell)

    items, s_terms, w_terms = {}, [], []
    for key in sorted(set(table["PLN"]) | set(table["ACT"])):
        entity = key[0]
        bud, act = table["PLN"].get(key, {}), table["ACT"].get(key, {})
        qb = math.fsum(bud[p][0] for p in done if p in bud)
        qa = math.fsum(act[p][0] for p in done if p in act)
        later = any(bud[p][0] != 0 for p in rest if p in bud)
        # 2の表の扱い：both＝1行目、no_actual＝2行目、later＝3行目、early＝4行目、out＝入れない
        if qb != 0:
            kind = "both" if qa != 0 else "no_actual"
        elif later:
            kind = "early" if qa != 0 else "later"
        else:
            kind = "out"
        v, c = {}, {}
        for p, (bq, bs, bc) in bud.items():
            if bq != 0:
                c[p] = bc * s / bq
                v[p] = (bc * s + bs * f[entity]) / bq
        u = 0.0
        if kind == "both":
            both = [p for p in done if p in v and p in act and act[p][0] != 0]
            if both:
                sold = math.fsum(act[p][0] for p in both)
                if sold != 0:                           # 実績数量の合計が0なら u＝0
                    u = math.fsum(act[p][0] * (bud[p][1] / bud[p][0]) - act[p][1] for p in both) / sold
        if kind in ("both", "no_actual"):               # 締めた月の式の差 S
            for p in done:
                if p in v:
                    aq, asales, _ = act.get(p, (0.0, 0.0, 0.0))
                    s_terms.append(asales * (1 - r[entity]) - aq * v[p] - (bud[p][1] - bud[p][0] * v[p]))
        if kind == "early":                             # 早く売れた分 W
            for p in done:
                if p in act:
                    w_terms.append(act[p][1] * (1 - r[entity] - f[entity]) - act[p][2] * s)
        items[key] = {"entity": entity, "kind": kind, "ratio": qa / qb if qb != 0 else 0.0, "u": u,
                      "bud": bud, "act": act, "v": v, "c": c}

    gap = total("CONS", "ACT", OP, done) - total("CONS", "PLN", OP, done)
    s_sum, w = math.fsum(s_terms), math.fsum(w_terms)

    exposure = math.fsum([math.fsum(sc.get(("1000", "usd_sales"), ())), math.fsum(sc.get(("2000", "op_local"), ())),
                          checked["mexico"]]) / n

    return {"n": n, "done": done, "rest": rest, "total": total, "s": s, "g": g, "f": f, "r": r, "q": q,
            "u_total": u_total, "u_month": q + 3, "x": x, "items": items, "gap": gap, "s_sum": s_sum, "w": w,
            "r0": gap - u_total - s_sum - x - w, "e": e, "exposure": exposure,
            "actual": total("CONS", "ACT", OP, done), "budget": total("CONS", "PLN", OP, range(1, 13))}


def _multiplier(item, k):
    """残りの月の数量の倍率 m。"""
    if item["kind"] == "both":
        return 1 + k * (item["ratio"] - 1)
    if item["kind"] == "no_actual":
        return 1 - k
    return 1.0


def without(b, entity, customer, months):
    """1つの取引先の、months の期の注文が全部なくなった場合の準備。ほかの月と、そのほかの差（固定費など）は変えない。lost は、注文がなくなる期。"""
    cut = lambda x: {**x, "items": {key: {**item, "lost": frozenset(months)} if key[:2] == (entity, customer) else item for key, item in x["items"].items()}}  # noqa: E731
    out = cut(b)
    if b["fx"]:
        m = out["fx"] = copy.copy(b["fx"])
        m.b, m.b0 = cut(m.b), cut(m.b0)
    return out


def _lines(b, k, volume=0.0, material=0.0):
    """残りの月の製品ごとの行：(鍵, 月) → (Q, P, v', r, 予算数量, 予算の売上, v)。"""
    out = {}
    for key, item in b["items"].items():
        if item["kind"] == "out":
            continue
        m, r = _multiplier(item, k), b["r"][item["entity"]]
        for p in b["rest"]:
            if p in item["v"]:
                bq, bs, _ = item["bud"][p]
                c, v = item["c"][p], item["v"][p]
                price = bs / bq - item["u"] * k + c * material * PASS_THROUGH * b["g"]
                out[key, p] = (0.0 if p in item.get("lost", ()) else bq * m * (1 + volume), price, v + c * material, r, bq, bs, v)
    return out


def _landing(b, k, volume=0.0, material=0.0, usd=0.0):
    """着地と、残りの月ごとの利益。設定に入れたもの（為替など）を含む。"""
    if not b["fx"]:
        return _landing_body(b, k, volume, material, usd)
    o = b["settings"]
    total, info = b["fx"].landing(k, fx=o["fx"], rebate=o["rebate"], cons=o["cons"], volume=volume, material=material, usd=usd, detail=True)
    return total, info["months"]


def _added(b, k, volume=0.0, material=0.0, usd=0.0):
    """予算レートの円で計算した着地（_landing_body）に足したもの：(為替, そのほかの切り替え)。どちらも (合計, 月ごと)。
    為替を入れるときは、円／ドルの感応度（exposure）は使わない。"""
    none = (0.0, dict.fromkeys(b["rest"], 0.0))
    if not b["fx"]:
        return none, none
    o = b["settings"]
    body = _landing_body(b, k, volume, material, 0.0 if o["fx"] else usd)
    full = _landing(b, k, volume, material, usd)
    if o["rebate"] or o["cons"] or o["loose_sale"] != "keep":
        if o["fx"]:
            rule, b["fx"].rule = b["fx"].rule, {**b["fx"].rule, "loose_sale": "keep"}
            total, info = b["fx"].landing(k, fx=True, rebate=False, cons=False, volume=volume, material=material, usd=usd, detail=True)
            b["fx"].rule = rule
            middle = total, info["months"]
        else:
            middle = body
    else:
        middle = full
    step = lambda x, y: (x[0] - y[0], {p: x[1][p] - y[1][p] for p in b["rest"]})
    return step(middle, body), step(full, middle)


def trial():
    """本番の設定でないときに、画面と会議資料のいちばん上に出す文字。ふだんは None。"""
    return "為替を入れていない試験用" if not SETTINGS["fx"] else "試験用のレートの表を使っている" if SETTINGS["table"] is not None else None


def notices(b):
    """「簡易」にした会社などの知らせ。画面に必ず出す。"""
    return b["fx"].notices if b["fx"] else []


def _landing_body(b, k, volume=0.0, material=0.0, usd=0.0):
    """予算レートの円で計算した着地と、残りの月ごとの利益（為替を入れる前の、共通の式）。"""
    terms = defaultdict(list)
    for (_, p), (qty, price, v2, r, bq, bs, v) in _lines(b, k, volume, material).items():
        terms[p].append(qty * price * (1 - r) - qty * v2 - (bs - bq * v))
    months = {}
    for p in b["rest"]:
        parts = [b["total"]("CONS", "PLN", OP, [p]), *terms[p], b["r0"] / b["n"] * k, b["exposure"] * b["e"] * usd]
        if p == b["u_month"]:
            parts.append(-b["u_total"])                 # 未計上の控除は次の四半期末に引く
        months[p] = math.fsum(parts)
    return math.fsum([b["actual"], *months.values()]), months


def _case_k(b, case):
    """ケースの継続率 K。未達が続くほど下振れ、超過が続くほど上振れ。"""
    over = b["gap"] - b["x"]
    return K_BASE if abs(over) <= BAND else _keep(case, over)


def _keep(case, over):
    """KEEP の値。予算を超えているとき（over がプラス）は、上振れと下振れを入れ替える。"""
    return KEEP[{"上振れ": "下振れ", "下振れ": "上振れ"}.get(case, case) if over > 0 else case]


def percent(value):
    """割合を、文に書く形にする（0.75 → 75%、0.825 → 82.5%）。"""
    return f"{value * 100:g}%"


def _common(b):
    """新しい式の3ケース。継続率→数量→材料→為替の順に1つずつ替える。

    続く割合・数量・材料の差は、予算レートの円で計算する（根拠カードの足し算と同じ）。為替（fx）は、ケースの着地に入る為替の全部 − 基本に入る為替。
    fx_shift＝レートを3%動かした分、fx_mix＝続く割合・数量・材料が変わって、為替の額も変わる分（2つの合計が fx）。"""
    if b["fx"]:
        base, (fx0, more0) = _landing_body(b, K_BASE)[0], (v[0] for v in _added(b, K_BASE))
        out = {}
        for case in CASES:
            k, (volume, material, usd) = _case_k(b, case), SHIFT[case]
            l1, l2, l3 = _landing_body(b, k)[0], _landing_body(b, k, volume)[0], _landing_body(b, k, volume, material)[0]
            l4 = _landing_body(b, k, volume, material, 0.0 if b["settings"]["fx"] else usd)[0]
            (fx1, more1), still = (v[0] for v in _added(b, k, volume, material, usd)), _added(b, k, volume, material)[0][0]
            row = {"landing": _landing(b, k, volume, material, usd)[0], "carry": l1 - base, "volume": l2 - l1, "material": l3 - l2, "fx": l4 - l3 + fx1 - fx0}
            if b["settings"]["fx"]:
                row.update(fx_in=fx1, fx_shift=fx1 - still, fx_mix=still - fx0)
            if more0 or more1:
                row.update(more_in=more1, more=more1 - more0)
            out[case] = row
        return out
    base = _landing(b, K_BASE)[0]
    out = {}
    for case in CASES:
        k, (volume, material, usd) = _case_k(b, case), SHIFT[case]
        l1 = _landing(b, k)[0]
        l2 = _landing(b, k, volume)[0]
        l3 = _landing(b, k, volume, material)[0]
        l4 = _landing(b, k, volume, material, usd)[0]
        out[case] = {"landing": l4, "carry": l1 - base, "volume": l2 - l1, "material": l3 - l2, "fx": l4 - l3}
    return out


def cases(data, y, n, options=None):
    """(common, now)。common＝新しい式の3ケースと内訳、now＝今の式の3ケースの着地。"""
    _check(data, y, n)
    common = _common(_prep(_inspect(data, y, n), options))
    cl = _current()
    basis = cl.basis(data, y, n)
    now = {case: cl.landing(basis, cl.assumptions(case, basis["gap"]))["total"] for case in CASES}
    return common, now


def _official(b, version):
    budget_done, budget_rest = b["total"]("CONS", "PLN", OP, b["done"]), b["total"]("CONS", "PLN", OP, b["rest"])
    fc_done, fc_rest = b["total"]("CONS", version, OP, b["done"]), b["total"]("CONS", version, OP, b["rest"])
    return {"budget": b["budget"], "closed": fc_done - budget_done, "rest": fc_rest - budget_rest,
            "official": b["total"]("CONS", version, OP, range(1, 13))}, fc_done


def _to_common(b, official, fc_done, landing):
    n = b["n"]

    def spread(value):                                  # 月平均が、残りの月も続く割合だけ続く
        return value / n * (12 - n) * K_BASE

    closed, rest = {"volume": [], "price": [], "rebate": []}, {"volume": [], "price": [], "rebate": []}

    def add(side, qty, sales, bq, bs, v, r):
        unit = bs / bq
        side["volume"].append((qty - bq) * (unit - v))
        side["price"].append(sales - qty * unit)
        side["rebate"].append(-sales * r)

    for item in b["items"].values():
        if item["kind"] in ("both", "no_actual"):
            r = b["r"][item["entity"]]
            for p in b["done"]:
                if p in item["v"]:
                    aq, asales, _ = item["act"].get(p, (0.0, 0.0, 0.0))
                    add(closed, aq, asales, item["bud"][p][0], item["bud"][p][1], item["v"][p], r)
    for qty, price, _, r, bq, bs, v in _lines(b, K_BASE).values():
        add(rest, qty, qty * price, bq, bs, v, r)
    diff = {name: math.fsum(rest[name]) - spread(math.fsum(closed[name])) for name in rest}
    fx, more = (v[0] for v in _added(b, K_BASE))
    extra = {**({"fx": fx} if b["settings"]["fx"] else {}), **({"more": more} if more else {})}
    return {**extra, "official": official["official"], "actualize": b["actual"] - fc_done,
            "carry": spread(b["gap"]) - official["rest"], "once": -spread(b["x"]),
            "volume": diff["volume"] - spread(b["w"]), "price": diff["price"], "rebate": diff["rebate"],
            "landing": landing}


def bridges(data, y, n, options=None):
    """予算からの橋（3ケース）。年間予算 ＋ gap ＋ carry ＋ fx（着地に入れた為替の全部）＝ 着地。carry は、為替を除いた残りの月の差。n が3,6,9なら、公式見通しの橋と、公式見通しから基本の着地への橋も返す。"""
    _check(data, y, n)
    b = _prep(_inspect(data, y, n), options)
    common = _common(b)
    out = {"budget": {case: {"budget": b["budget"], "gap": b["gap"],
                             "carry": common[case]["landing"] - b["budget"] - b["gap"],
                             "landing": common[case]["landing"], "short": b["budget"] - common[case]["landing"]}
                      for case in CASES}}
    for case, row in out["budget"].items():
        for name, key in (("fx", "fx_in"), ("more", "more_in")):
            if key in common[case]:
                row[name] = common[case][key]
                row["carry"] -= row[name]
    if n in (3, 6, 9):
        official, fc_done = _official(b, f"FCQ{n // 3}")
        out["official"] = official
        out["to_common"] = _to_common(b, official, fc_done, common["基本"]["landing"])
    return out


def previous(data, y, n, options=None):
    """前回（n−1）から今回（n）への着地の差。新しい式（common）と今の式（now）。"""
    _check(data, y, n, 4)
    checked1 = _inspect(data, y, n)                     # 計算の前に、今回と前回の両方を検査する
    checked0 = _inspect(data, y, n - 1, official=False)
    b0, b1 = _prep(checked0, options), _prep(checked1, options)
    (l0, months0), (l1, months1) = _landing(b0, K_BASE), _landing(b1, K_BASE)
    lines0, lines1 = _lines(b0, K_BASE), _lines(b1, K_BASE)
    later = range(n + 1, 13)
    actual_n = b1["total"]("CONS", "ACT", OP, [n])

    def split(total, rows, rebate_extra):
        """rows：(Q0, P0, v0, r0, Q1, P1, v1, 予算数量, 今回の控除)。"""
        part = {"total": total,
                "volume": math.fsum((q1 - q0) * (p0 - v0) for q0, p0, v0, _, q1, _, _, _, _ in rows),
                "price": math.fsum(q1 * (p1 - p0) for _, p0, _, _, q1, p1, _, _, _ in rows),
                "rebate": math.fsum([*(q0 * p0 * r0 - reb1 for q0, p0, _, r0, _, _, _, _, reb1 in rows), *rebate_extra]),
                "varcost": -math.fsum((q1 - bq) * (v1 - v0) for _, _, v0, _, q1, _, v1, bq, _ in rows)}
        part["other"] = total - math.fsum([part["volume"], part["price"], part["rebate"], part["varcost"]])
        return part

    def with_fx(part, fx):
        """その他・未説明から、為替を分ける。"""
        if b1["settings"]["fx"]:
            part["fx"] = fx
            part["other"] -= fx
        return part

    in0, in1 = _added(b0, K_BASE)[0][1], _added(b1, K_BASE)[0][1]

    # 第n期：今回は実績に替える
    rows = []
    for (key, p), (q0, p0, v0, r0, bq, _, _) in lines0.items():
        item = b1["items"][key]
        if p == n and item["kind"] != "out":
            aq, asales, _ = item["act"].get(n, (0.0, 0.0, 0.0))
            rows.append((q0, p0, v0, r0, aq, asales / aq if aq != 0 else p0, item["v"][n], bq, 0.0))
    extra = [b1["total"]("CONS", "ACT", ("REV_DED",), [n])]
    if b0["u_month"] == n:
        extra.append(b0["u_total"])
    closed = split(actual_n - months0[n], rows, extra)
    if b1["settings"]["fx"]:                            # 新しく締めた月の実績に入っている為替 − 前回見込んだ為替
        import fx
        closed = with_fx(closed, math.fsum(fx.past(b1["fx"]).values()) - math.fsum(fx.past(b0["fx"]).values()) - in0[n])

    # 第n+1〜12期
    rows = []
    for (key, p), (q0, p0, v0, r0, bq, _, _) in lines0.items():
        if p > n and (key, p) in lines1:
            q1, p1, v1, r1 = lines1[key, p][:4]
            rows.append((q0, p0, v0, r0, q1, p1, v1, bq, q1 * p1 * r1))
    extra = []
    if b0["u_month"] > n:
        extra.append(b0["u_total"])
    if b1["u_month"] <= 12:
        extra.append(-b1["u_total"])
    rest = with_fx(split(math.fsum(months1[p] - months0[p] for p in later), rows, extra), math.fsum(in1[p] - in0[p] for p in later))

    # 今の式：年間予算＋G＋G÷n×(12−n)×続く割合。割合は、以前からの月次報告のまま
    keep = _current().CARRY_BASE
    before = math.fsum([b0["budget"], b0["gap"], b0["gap"] / (n - 1) * (12 - (n - 1)) * keep])
    after = math.fsum([b1["budget"], b1["gap"], b1["gap"] / n * (12 - n) * keep])
    now_closed = actual_n - b1["total"]("CONS", "PLN", OP, [n]) - b0["gap"] / (n - 1) * keep
    return {"common": {"before": l0, "after": l1, "closed": closed, "rest": rest},
            "now": {"before": before, "after": after, "closed": now_closed, "rest": after - before - now_closed}}
