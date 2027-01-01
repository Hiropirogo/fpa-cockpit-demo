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

着地に足す2つの差（設計書の付録F。L(リベート, 在庫) は、2つの切り替えで計算した着地）
- deal＝リベートを契約どおりに計算し直した差 ＝ L(入,切) − L(切,切)。今までの率で計算した分との差で、リベートの総額ではない。
- stock＝グループ内の売買を在庫の表で計算し直した差 ＝ L(入,入) − L(入,切)。在庫の増減の額ではない。
- 順番はいつもこのとおり。片方だけを入れた設定では、入れていない方は0。どの行にも、いつも deal と stock の欄がある。
- to_common と previous の rebate は、率で計算したリベートの分のまま。率との差だけを deal に入れるので、二重にならない。rebate ＋ deal が、契約で計算したリベートの分になる。
- previous の closed の deal・stock は、前回その月に見込んだ額のマイナス（実績は、ほかの行に入っている）。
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
#   rebate    True＝リベートを契約どおりに計算し直す（架空の契約。付録FのF2〜F4）。本人が2026-12-31に「入れる」と決めた。False＝率で計算した額のまま
#   cons      True＝グループ内の売買を在庫の表で計算し直す（架空の明細。付録FのF5）。本人が2026-12-31に「入れる」と決めた。False＝予算のまま
#             2つとも、公認会計士の確認は受けていない。2つを False にすると、入れる前の着地に戻る
#   loose_sale keep＝製品の付かない売上を続く差に入れる（今のまま）、once＝一度きりとして外す（本人が未定）
#   table     fx_table.json の代わりの表（試験用）
#   material_base 材料の割合の分母。same＝割合を掛ける相手と同じ、外部の売上明細の標準原価の実績（本人が2026-12-31に決めた）、consol＝連結の標準原価の実績（前の計算に戻る）。割合は _prep_body の1か所だけで決め、fx.py もそれを使う
SETTINGS = {"fx": True, "outlook": "calendar", "rebate": True, "cons": True, "loose_sale": "keep", "table": None, "material_base": "same"}
MATERIALS = ("mat_STEEL", "mat_ALUMINUM", "mat_COPPER", "mat_RESIN", "mat_SEMICON", "mat_RUBBER", "mat_CPI")
PASSED = ("mat_STEEL", "mat_ALUMINUM")      # 売価に転嫁できる材料
PASS_THROUGH = 0.225
# 締めた月の差が、残りの月にも続く割合（どれも仮定）。変えるときは、ここだけを直す。計算・根拠・画面と会議資料の文・打ち手の計算は、全部ここから出る。
# 上振れ・下振れの2つの割合は、着地が大きくなる方を上振れ、小さくなる方を下振れに使う（_case_k）。下の並びは、割合が小さい方が着地が大きいときの値で、逆の締めでは2つを入れ替える。
# 基本の85%は、本人が2026-12-28に決めた。今の着地（為替・契約リベート・在庫を入れたもの）では、過去18回の締めの外れの平均は85%で6.47億円、100%で5.78億円で、100%のほうが小さい（根拠は payload の keep の表。画面と会議資料にも書く）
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
    outside = []                                        # 外部の売上明細の標準原価の実績。材料の使用額と同じ、記帳した月のレートの円（row[9]）。予算レートの円（row[10]）ではない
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
        if version == "ACT":
            outside.append(_number(row[9], "標準原価（pvm）"))

    # 率。割る数だけが0なら、ここで止まる
    material = math.fsum(v for e in ENTITIES for k in MATERIALS for v in sc.get((e, k), ()))
    passed = math.fsum(v for e in ENTITIES for k in PASSED for v in sc.get((e, k), ()))
    base = {"same": math.fsum(outside), "consol": -total("CONS", "ACT", ("C_STD",), done)}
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
            "material": material, "base": base, "material_base": SETTINGS["material_base"], "g": g, "f": f, "r": r, "e": usd, "mexico": mexico}


def _no_planned_rebate(data, y):
    """予算に値引・リベートが入っていれば止める（契約で計算した額と二重に引くため。付録FのF8）。"""
    found = defaultdict(set)
    for entity, year, period, version, code, value in data["pl"]:
        if year == y and version == "PLN" and code == "REV_DED" and value != 0:
            found[entity].add(period)
    if found:
        raise fx_check.Hold([{"entity": e, "currency": "", "kind": "契約リベート", "months": sorted(v), "why": f"{NAMES.get(e, '連結')}の{y}年度の予算に、値引・リベートの額がある（第{'・'.join(map(str, sorted(v)))}期）。契約で計算した額と二重に引くので、計算できない"} for e, v in sorted(found.items())])


def _prep(checked, options=None):
    """締めの準備。着地に為替などを入れるときは、fx に計算の部品を付ける。"""
    if "material_base" in (options or {}):
        checked = {**checked, "material_base": options["material_base"]}
    b, o = _prep_body(checked), {**SETTINGS, **(options or {})}
    if set(o) != set(SETTINGS):
        raise ValueError(f"知らない設定です：{sorted(set(o) - set(SETTINGS))}")
    b["settings"], b["fx"], b["memo"] = o, None, {}      # memo は、同じ前提の着地を2回計算しないための控え（_run）
    if o["rebate"]:
        _no_planned_rebate(checked["data"], checked["year"])
    if o["fx"] or o["rebate"] or o["cons"] or o["loose_sale"] != "keep":
        import fx
        b["fx"] = fx.Model(checked["data"], fx.TABLE if o["table"] is None else o["table"], checked["year"], checked["n"], o["outlook"], {"loose_sale": o["loose_sale"], "material_base": o["material_base"]})
        unused = [k for k, on in (("契約リベート", o["rebate"]), ("連結調整", o["cons"])) if not on]
        b["fx"].notices = [x for x in b["fx"].notices if not x["kind"].startswith(tuple(unused))]      # 着地に使っていない明細の欠けは、知らせない
    return b


def _prep_body(checked):
    """年度・締めた月数で決まる数字（K とケースの前提に関係しないもの）。検査を通った結果から作る。"""
    n, done, rest, q, total, sc = (checked[k] for k in ("n", "done", "rest", "q", "total", "sc"))
    g, f, r, x, e = (checked[k] for k in ("g", "f", "r", "x", "e"))
    s = _rate(checked["material"], checked["base"][checked["material_base"]], "材料の割合 s")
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
    out = {**cut(b), "memo": {}}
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


def _run(b, move, rebate, cons, loose):
    """リベート・在庫・製品の付かない売上の切り替えだけを替えた着地と、残りの月ごとの利益。為替は設定のまま。move は (続く割合, 数量, 材料, 円ドル)。
    同じ前提の計算は1回だけにして、b["memo"] の控えを使い回す。"""
    key = (*move, rebate, cons, loose)
    if key not in b["memo"]:
        k, volume, material, usd = move
        if not b["fx"] or not (b["settings"]["fx"] or rebate or cons or loose != "keep"):
            b["memo"][key] = _landing_body(b, k, volume, material, usd)
        else:
            rule, b["fx"].rule = b["fx"].rule, {**b["fx"].rule, "loose_sale": loose}
            try:
                total, info = b["fx"].landing(k, fx=b["settings"]["fx"], rebate=rebate, cons=cons, volume=volume, material=material, usd=usd, detail=True)
            finally:
                b["fx"].rule = rule
            b["memo"][key] = total, info["months"]
    total, months = b["memo"][key]
    return total, dict(months)


def _landing(b, k, volume=0.0, material=0.0, usd=0.0):
    """着地と、残りの月ごとの利益。設定に入れたもの（為替、契約リベート、在庫など）を全部含む。"""
    o = b["settings"]
    return _run(b, (k, volume, material, usd), o["rebate"], o["cons"], o["loose_sale"])


def _step(b, after, before):
    """2つの着地の差：(合計, 月ごと)。"""
    return after[0] - before[0], {p: after[1][p] - before[1][p] for p in b["rest"]}


def _fx_added(b, k, volume=0.0, material=0.0, usd=0.0):
    """着地に入る為替：(合計, 月ごと)。リベートと在庫を入れない側（L(切,切)）で計算する。為替を入れるときは、円／ドルの感応度（exposure）は使わない。"""
    o = b["settings"]
    body = _landing_body(b, k, volume, material, 0.0 if o["fx"] else usd)
    return _step(b, _run(b, (k, volume, material, usd), False, False, "keep"), body)      # 為替を入れない設定では、同じ計算どうしなので0


def _added(b, k, volume=0.0, material=0.0, usd=0.0):
    """予算レートの円で計算した着地（_landing_body）に足したもの：(為替, そのほかの切り替え, deal, stock)。どれも (合計, 月ごと)。
    そのほかの切り替えは、製品の付かない売上だけ（ふだんは0）。deal＝L(入,切)−L(切,切)、stock＝L(入,入)−L(入,切)。body ＋ 4つ ＝ _landing。"""
    o, move = b["settings"], (k, volume, material, usd)
    plain, off, deal, both = (_run(b, move, *x) for x in ((False, False, "keep"), (False, False, o["loose_sale"]), (o["rebate"], False, o["loose_sale"]), (o["rebate"], o["cons"], o["loose_sale"])))
    return _fx_added(b, *move), _step(b, off, plain), _step(b, deal, off), _step(b, both, deal)


def trial():
    """本番の設定でないときに、画面と会議資料のいちばん上に出す文字。ふだんは None。"""
    if not SETTINGS["fx"]:
        return "為替を入れていない試験用"
    if SETTINGS["table"] is not None:
        return "試験用のレートの表を使っている"
    off = [w for k, w in (("rebate", "契約リベート"), ("cons", "グループ内の在庫")) if not SETTINGS[k]] + (["材料の割合の新しい分母"] if SETTINGS["material_base"] != "same" else [])
    return "・".join(off) + "を入れていない試験用" if off else None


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
    """ケースの続く割合 K。数量・材料・為替は基本のまま、続く割合だけを50%と100%にした着地（設定に入れたものを全部含む）を比べ、
    着地が大きくなる方を上振れ、小さくなる方を下振れに使う（付録FのF1）。差が10,000円以内なら、どちらも基本の割合。
    向きは1つの準備 b につき1回だけ決まり、L(切,切)・L(入,切) の内訳にも同じ割合を使う。b は _prep の結果。"""
    if "settings" not in b:                             # 為替の部品の中の準備（fx.Model の b）だけでは、着地を計算できない。前の決め方（連結の予算差）で黙って代えない
        raise ValueError("続く割合の向きは、calc._prep の結果から決めてください")
    over = _landing(b, KEEP["下振れ"])[0] - _landing(b, KEEP["上振れ"])[0]
    return K_BASE if abs(over) <= BAND else _keep(case, over)


def _keep(case, over):
    """KEEP の値。over がプラス（下振れの割合の方が、着地が大きい）なら、上振れと下振れを入れ替える。"""
    return KEEP[{"上振れ": "下振れ", "下振れ": "上振れ"}.get(case, case) if over > 0 else case]


def percent(value):
    """割合を、文に書く形にする（0.75 → 75%、0.825 → 82.5%）。"""
    return f"{value * 100:g}%"


def _case_row(b, k, volume, material, usd):
    """1つのケースの着地と、基本との差の内訳。landing ＝ 基本の landing ＋ carry ＋ volume ＋ material ＋ fx ＋ deal ＋ stock（＋ more）。"""
    base = _landing_body(b, K_BASE)[0]
    l1, l2, l3 = _landing_body(b, k)[0], _landing_body(b, k, volume)[0], _landing_body(b, k, volume, material)[0]
    l4 = _landing_body(b, k, volume, material, 0.0 if b["settings"]["fx"] else usd)[0]
    (fx0, more0, deal0, stock0), (fx1, more1, deal1, stock1) = ([v[0] for v in x] for x in (_added(b, K_BASE), _added(b, k, volume, material, usd)))
    row = {"landing": _landing(b, k, volume, material, usd)[0], "carry": l1 - base, "volume": l2 - l1, "material": l3 - l2, "fx": l4 - l3 + fx1 - fx0}
    if b["settings"]["fx"]:
        still = _fx_added(b, k, volume, material)[0]
        row.update(fx_in=fx1, fx_shift=fx1 - still, fx_mix=still - fx0)
    if more0 or more1:
        row.update(more_in=more1, more=more1 - more0)
    return {**row, "deal_in": deal1, "stock_in": stock1, "deal": deal1 - deal0, "stock": stock1 - stock0}


def _common(b):
    """新しい式の3ケース。継続率→数量→材料→為替の順に1つずつ替える。

    続く割合・数量・材料の差は、予算レートの円で計算する（根拠カードの足し算と同じ）。為替（fx）は、ケースの着地に入る為替の全部 − 基本に入る為替。
    fx_shift＝レートを3%動かした分、fx_mix＝続く割合・数量・材料が変わって、為替の額も変わる分（2つの合計が fx）。
    deal_in・stock_in＝そのケースの着地に入る額（契約の段階の判定からケースごとに計算し直す）、deal・stock＝基本に入る額との差。"""
    return {case: _case_row(b, _case_k(b, case), *SHIFT[case]) for case in CASES}


ROW_NAMES = {"carry": "続く割合", "volume": "数量", "material": "材料", "fx": "為替", "more": "製品の付かない売上", "deal": "リベートを契約どおりに計算し直した差", "stock": "グループ内の売買を在庫の表で計算し直した差"}


def order(b):
    """上振れ≧基本≧下振れの検査。数量・材料・為替を動かす前と後の両方で見る。崩れていれば、逆にした行の額を書いた文、合っていれば None。止めない。
    基本との差で比べる。0.000001百万円以内の差は、計算の端数とみなす。"""
    base, out = _landing(b, K_BASE)[0], []
    for when, moved in (("数量・材料・為替を動かす前", False), ("数量・材料・為替を動かした後", True)):
        for case, sign, word in (("上振れ", 1, "小さい"), ("下振れ", -1, "大きい")):
            row = _case_row(b, _case_k(b, case), *(SHIFT[case] if moved else SHIFT["基本"]))
            gap = row["landing"] - base
            if gap * sign < -1e-6:
                wrong = "、".join(f"{name} {row[key]:+,.2f}百万円" for key, name in ROW_NAMES.items() if row.get(key, 0.0) * sign < -1e-6)
                out.append(f"{when}の{case}が、基本より{abs(gap):,.2f}百万円{word}（逆にした行：{wrong}）")
    return "順番が逆：" + "。".join(out) if out else None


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
    fx, more, deal, stock = (v[0] for v in _added(b, K_BASE))
    extra = {**({"fx": fx} if b["settings"]["fx"] else {}), **({"more": more} if more else {}), "deal": deal, "stock": stock}      # rebate は率で計算した分の差のまま。率と契約の差は deal だけに入れる
    return {**extra, "official": official["official"], "actualize": b["actual"] - fc_done,
            "carry": spread(b["gap"]) - official["rest"], "once": -spread(b["x"]),
            "volume": diff["volume"] - spread(b["w"]), "price": diff["price"], "rebate": diff["rebate"],
            "landing": landing}


def bridges(data, y, n, options=None):
    """予算からの橋（3ケース）。年間予算 ＋ gap ＋ carry ＋ fx（着地に入れた為替の全部）＋ deal ＋ stock ＝ 着地。carry は、ほかの行を除いた残りの月の差。n が3,6,9なら、公式見通しの橋と、公式見通しから基本の着地への橋も返す。"""
    _check(data, y, n)
    b = _prep(_inspect(data, y, n), options)
    common = _common(b)
    out = {"budget": {case: {"budget": b["budget"], "gap": b["gap"],
                             "carry": common[case]["landing"] - b["budget"] - b["gap"],
                             "landing": common[case]["landing"], "short": b["budget"] - common[case]["landing"]}
                      for case in CASES}}
    for case, row in out["budget"].items():
        for name, key in (("fx", "fx_in"), ("more", "more_in"), ("deal", "deal_in"), ("stock", "stock_in")):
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

    def with_added(part, fx, deal, stock):
        """その他・未説明から、為替・リベートの差・在庫の表の差を分ける。"""
        for name, value in (*((("fx", fx),) if b1["settings"]["fx"] else ()), ("deal", deal), ("stock", stock)):
            part[name] = value
            part["other"] -= value
        return part

    (in0, _, deal0, stock0), (in1, _, deal1, stock1) = ([v[1] for v in _added(x, K_BASE)] for x in (b0, b1))
    change = lambda now, before: math.fsum(now[p] - before[p] for p in later)      # noqa: E731  残りの月の、今回 − 前回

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
    fx_n = 0.0
    if b1["settings"]["fx"]:                            # 新しく締めた月の実績に入っている為替 − 前回見込んだ為替
        import fx
        fx_n = (math.fsum(fx.past(b1["fx"]).values()) - math.fsum(fx.past(b0["fx"]).values()) - in0[n])
    closed = with_added(split(actual_n - months0[n], rows, extra), fx_n, -deal0[n], -stock0[n])      # 契約と在庫の表で計算し直した差は、前回見込んだ額が実績に替わって消える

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
    rest = with_added(split(change(months1, months0), rows, extra), math.fsum(in1[p] - in0[p] for p in later), change(deal1, deal0), change(stock1, stock0))

    # 今の式：年間予算＋G＋G÷n×(12−n)×続く割合。割合は、以前からの月次報告のまま
    keep = _current().CARRY_BASE
    before = math.fsum([b0["budget"], b0["gap"], b0["gap"] / (n - 1) * (12 - (n - 1)) * keep])
    after = math.fsum([b1["budget"], b1["gap"], b1["gap"] / n * (12 - n) * keep])
    now_closed = actual_n - b1["total"]("CONS", "PLN", OP, [n]) - b0["gap"] / (n - 1) * keep
    return {"common": {"before": l0, "after": l1, "closed": closed, "rest": rest},
            "now": {"before": before, "after": after, "closed": now_closed, "rest": after - before - now_closed}}
