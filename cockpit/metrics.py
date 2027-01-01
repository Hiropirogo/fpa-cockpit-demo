"""部品2：指標 kpi と7要因 factors（どれも第1〜n期の累計、百万円）。"""
# あいまい：dso と material_rate の割る数が0のときの扱いは書かれていない。None（計算できない）を返す。
# あいまい：第n期末の A121 の行がないときの扱いは書かれていない。残高0とは決めつけず、dso を None にする。
# あいまい：「行がなければ0」「同じ鍵の行は足す」は pl の決まり。pvm・scen_m・bs でも同じ鍵の行は足し、
#           pvm と scen_m は行がなければ0とする。
# あいまい：共通の「外部の取引」（1文字目で判定）と部品2の除き方（"9000" で始まる）が違う。部品2に従う。
# あいまい：前年の行がない場合（2024年度以降）は、2023年度だけを None とする決まりに従い、金額は0とする。
# あいまい：返す形の "material_rate","dso":{"actual","prior"} は、sales・gross・op と同じ書き方とみて、
#           両方が {"actual","prior"} を持つと読む。
from collections import defaultdict
from math import fsum

ENTITIES = ("1000", "2000", "3000", "4000")
FIRST_YEAR = 2023

SALES = ("REV_EXT", "REV_IC", "REV_DED")
GROSS = SALES + ("C_STD", "C_VAR", "C_MFG")
OP = GROSS + ("S_PERS", "S_DEP", "S_FRT", "S_WAR", "S_OTH")

MATERIALS = frozenset((
    "mat_STEEL", "mat_ALUMINUM", "mat_COPPER", "mat_RESIN",
    "mat_SEMICON", "mat_RUBBER", "mat_CPI",
))

# 勘定の差から出す要因（price は REV_DED の分だけ）
FACTOR_ACCOUNTS = {
    "price": ("REV_DED",),
    "material": ("D_PPV",),
    "plant": ("D_VAROTH", "D_MPERS", "D_MDEP", "D_MEXP", "D_MALLOC", "D_MFLOW"),
    "sga": ("S_PERS", "S_FRT", "S_WAR", "S_DEP", "S_OTH"),
}
FACTORS = ("price", "volume", "fx", "material", "plant", "sga", "other")


def _div(a, b):
    """割る数が0なら None。"""
    return a / b if b else None


def _pl_values(data, y, n):
    """(会社, 版, 勘定) → 第1〜n期の額のリスト。"""
    out = defaultdict(list)
    for ent, year, p, ver, acc, amt in data["pl"]:
        if year == y and 1 <= p <= n:
            out[ent, ver, acc].append(amt)
    return out


def _total(pl, ent, ver, accounts):
    return fsum(v for acc in accounts for v in pl.get((ent, ver, acc), ()))


def _diff(pl, ent, accounts):
    """実績−予算。"""
    return fsum((_total(pl, ent, "ACT", accounts), -_total(pl, ent, "PLN", accounts)))


def _dso(data, y, n, sales):
    balance = [r[4] for r in data["bs"]
               if r[0] == "CONS" and r[1] == y and r[2] == n and r[3] == "A121"]
    if not balance:
        return None
    days = _div(fsum(balance), sales)
    return None if days is None else days * 365 * n / 12


def _material_rate(data, y, n, pl):
    """材料7区分の使用額 ÷ CONSの実績REV_EXT（%）。"""
    used = fsum(v for ent, year, p, item, v in data["scen_m"]
                if ent in ENTITIES and year == y and 1 <= p <= n and item in MATERIALS)
    rate = _div(used, _total(pl, "CONS", "ACT", ("REV_EXT",)))
    return None if rate is None else rate * 100


def kpi(data, y, n):
    cur = _pl_values(data, y, n)
    prev = _pl_values(data, y - 1, n) if y > FIRST_YEAR else None

    out = {}
    for name, accounts in (("sales", SALES), ("gross", GROSS), ("op", OP)):
        out[name] = {
            "actual": _total(cur, "CONS", "ACT", accounts),
            "budget": _total(cur, "CONS", "PLN", accounts),
            "prior": None if prev is None else _total(prev, "CONS", "ACT", accounts),
        }

    out["material_rate"] = {
        "actual": _material_rate(data, y, n, cur),
        "prior": None if prev is None else _material_rate(data, y - 1, n, prev),
    }
    out["dso"] = {
        "actual": _dso(data, y, n, out["sales"]["actual"]),
        "prior": None if prev is None else _dso(data, y - 1, n, out["sales"]["prior"]),
    }
    return out


def _deals(data, y, n):
    """(会社, 取引先, 製品) → {(版, 期): 5列それぞれの値のリスト}。グループ内は除く。"""
    out = defaultdict(lambda: defaultdict(lambda: ([], [], [], [], [])))
    for ent, year, p, prod, cust, ver, *values in data["pvm"]:
        if (ent in ENTITIES and year == y and 1 <= p <= n
                and ver in ("ACT", "PLN") and not cust.startswith("9000")):
            for box, v in zip(out[ent, cust, prod][ver, p], values):
                box.append(v)
    return out


def _deal_effects(cells, n):
    """1つの会社×取引先×製品の (売価の差, volume, fx)。"""
    def cum(ver, col):
        return fsum(v for p in range(1, n + 1) if (ver, p) in cells
                    for v in cells[ver, p][col])

    def month(ver, p, col):
        return fsum(cells[ver, p][col]) if (ver, p) in cells else 0.0

    # 列：0 数量, 1 売上（円）, 2 売上（予算レート）, 3 原価（円）, 4 原価（予算レート）
    qa, ra, va, ca, cva = (cum("ACT", c) for c in range(5))
    qb, rb, cb_sum = cum("PLN", 0), cum("PLN", 1), cum("PLN", 3)

    if qb:
        pb, cb = rb / qb, cb_sum / qb
    elif qa:
        pb, cb = va / qa, cva / qa
    else:
        pb = cb = 0.0

    parts = []
    for p in range(1, n + 1):
        plan_qty = month("PLN", p, 0)
        unit = month("PLN", p, 1) / plan_qty if plan_qty else pb
        parts.append(month("ACT", p, 0) * unit)
    h = fsum(parts)

    return (fsum((va, -h)),
            fsum((h, -qa * cb, -rb, cb_sum)),
            fsum((ra, -va, -ca, cva)))


def factors(data, y, n):
    pl = _pl_values(data, y, n)

    detail = []
    deal = {name: {ent: [] for ent in ENTITIES} for name in ("price", "volume", "fx")}
    for (ent, cust, prod), cells in sorted(_deals(data, y, n).items()):
        price, volume, fx = _deal_effects(cells, n)
        detail.append((ent, cust, prod, price))
        deal["price"][ent].append(price)
        deal["volume"][ent].append(volume)
        deal["fx"][ent].append(fx)

    def account_diffs(accounts):
        """勘定の差。ADJ は CONSの差−4社の差の合計。"""
        by = {ent: _diff(pl, ent, accounts) for ent in ENTITIES}
        by["ADJ"] = fsum([_diff(pl, "CONS", accounts)] + [-by[ent] for ent in ENTITIES])
        return by

    by_factor = {}
    for name in FACTORS[:-1]:
        by = account_diffs(FACTOR_ACCOUNTS.get(name, ()))
        for ent, values in deal.get(name, {}).items():
            by[ent] = fsum([by[ent]] + values)
        by_factor[name] = by

    # 残り＝営業利益の差−ほかの6要因
    op = account_diffs(OP)
    by_factor["other"] = {
        k: fsum([op[k]] + [-by_factor[name][k] for name in FACTORS[:-1]]) for k in op
    }

    result = {name: {"total": fsum(by_factor[name].values()), "by": by_factor[name]}
              for name in FACTORS}
    return result, detail


# ---------------------------------------------------------------- 7要因の内訳（会社 → 取引先・材料の区分・費目 → 製品）
# 設計書4.2の「下りる先」。どの段も、内訳の合計が上の段と合うことを確かめ、合わなければ ValueError で止まる。
MATERIAL_NAMES = {"STEEL": "鋼材", "ALUMINUM": "アルミ", "COPPER": "銅", "RESIN": "樹脂・塗料", "RUBBER": "ゴム", "SEMICON": "半導体", "CPI": "梱包材・油脂", "BR": "関係会社の部品：ブレーキ", "SU": "関係会社の部品：サスペンション", "EL": "関係会社の部品：電装部品", "AF": "関係会社の部品：補修部品"}      # 名前は、月次報告（scripts/report/analysis.py）と、製品のまとまりの表に合わせた
COST_NAMES = {"D_VAROTH": "そのほかの原価差異（標準原価の改定・棚卸の減りなど）", "D_MPERS": "工場の人件費", "D_MDEP": "工場の償却費", "D_MEXP": "工場の経費", "D_MALLOC": "工場への配賦", "D_MFLOW": "固定費の回収の差",
              "S_PERS": "販管の人件費", "S_DEP": "販管の償却費", "S_FRT": "運賃", "S_WAR": "保証費", "S_OTH": "そのほかの販管費"}
# 固定費の回収の差 ＝ 勘定 D_MFLOW（作った製品に割り当てた費用と、指図の決済）の差 ＋ 製造差異。指図の決済は、製造差異と同じ額で逆の向きなので、合わせて1行にする
RECOVERY = "製造差異"
RECOVERY_NOTE = "作った分に割り当てた費用の、予算との差。マイナスは、固定費を予算ほど回収できていないこと。製造差異は、指図の決済と打ち消し合うので、ここに含めた。原因が生産量かは未確認。"
VARIANCES = {"標準原価改定": "標準原価の改定（一度だけの費用）", "棚卸減耗・評価損": "棚卸の減り・評価損"}
OTHER_NAMES = {"REV_EXT": "外部売上のうち、製品・取引先の明細にない分", "REV_IC": "グループ内売上", "REV_DED": "値引・リベートの残り", "C_STD": "標準原価のうち、製品・取引先の明細にない分",
               "C_VAR": "原価差異の残り", "C_MFG": "工場の費用の残り", "S_PERS": "販管の人件費の残り", "S_DEP": "販管の償却費の残り", "S_FRT": "運賃の残り", "S_WAR": "保証費の残り", "S_OTH": "そのほかの販管費の残り"}
# 明細1行から使う値。qty＝数量、sales＝売上（円）、sales_plan_rate＝売上（予算レート）、at_plan_price＝その月の予算単価で見た売上、
# cost・cost_plan_rate＝標準原価（円・予算レート）、cost_at_plan＝予算の1個あたり原価で見た原価、plan_*＝予算
DEAL_FIELDS = ("qty", "sales", "sales_plan_rate", "at_plan_price", "cost", "cost_plan_rate", "cost_at_plan", "plan_qty", "plan_sales", "plan_cost")
TOL = 0.01                              # 百万円。元の表は小数3桁なので、月を足した端数（最大0.007）までを同じとみなす


def _deal_values(cells, n):
    """明細1つの DEAL_FIELDS。予算単価の決まりは _deal_effects と同じ。"""
    def cum(ver, col):
        return fsum(v for p in range(1, n + 1) if (ver, p) in cells for v in cells[ver, p][col])

    qa, ra, va, ca, cva = (cum("ACT", c) for c in range(5))
    qb, rb, cb = cum("PLN", 0), cum("PLN", 1), cum("PLN", 3)
    price, cost = (rb / qb, cb / qb) if qb else (va / qa, cva / qa) if qa else (0.0, 0.0)
    planned = []
    for p in range(1, n + 1):
        month = [fsum(cells["PLN", p][c]) for c in (0, 1)] if ("PLN", p) in cells else [0.0, 0.0]
        sold = fsum(cells["ACT", p][0]) if ("ACT", p) in cells else 0.0
        planned.append(sold * (month[1] / month[0] if month[0] else price))
    return (qa, ra, va, fsum(planned), ca, cva, qa * cost, qb, rb, cb)


def deal_factor(key, values):
    """DEAL_FIELDS の値から、売価・数量・為替の差を出す（付録A2）。"""
    x = dict(zip(DEAL_FIELDS, values))
    if key == "price":
        return fsum((x["sales_plan_rate"], -x["at_plan_price"]))
    if key == "volume":
        return fsum((x["at_plan_price"], -x["cost_at_plan"], -x["plan_sales"], x["plan_cost"]))
    return fsum((x["sales"], -x["sales_plan_rate"], -x["cost"], x["cost_plan_rate"]))


def _same(have, want, where, limit=TOL):
    if not abs(have - want) <= limit:
        raise ValueError(f"内訳の合計が上の段と合いません：{where}（内訳 {have:.4f}、上の段 {want:.4f} 百万円）")


def breakdown(data, y, n, result, names):
    """7要因の内訳。result は factors の1つ目（会社別の額）。total が None の要因（内訳が未提出）は None を返す。

    {"deals": {"fields", "company", "customer", "product"}, "rebate_reference": …, "other_basis": 連結調整ほかの勘定ごとの行,
     要因: {"unit": 段の名前, "rows": [[会社, 記号, 名前, 差, 実績, 予算]], "products": [[会社, 取引先（工場は費目）, 製品（工場は原価差異の種類）, 差]]}}"""
    pl = _pl_values(data, y, n)
    product, customer, company = [], defaultdict(list), defaultdict(list)
    for (e, c, m), cells in sorted(_deals(data, y, n).items()):
        values = _deal_values(cells, n)
        product.append([e, c, m, *values])
        customer[e, c].append(values)
        company[e].append(values)
    add = lambda rows: [fsum(v) for v in zip(*rows)] if rows else [0.0] * len(DEAL_FIELDS)  # noqa: E731
    customers = [[e, c, *add(rows)] for (e, c), rows in sorted(customer.items())]
    totals = {e: add(company[e]) for e in ENTITIES}
    out = {"deals": {"fields": list(DEAL_FIELDS), "company": [[e, *totals[e]] for e in ENTITIES], "customer": customers, "product": product}}
    both = lambda e, accounts: (_total(pl, e, "ACT", accounts), _total(pl, e, "PLN", accounts))  # noqa: E731
    adjust = lambda accounts: tuple(fsum([both("CONS", accounts)[i]] + [-both(e, accounts)[i] for e in ENTITIES]) for i in (0, 1))  # noqa: E731
    pair = lambda e, accounts: adjust(accounts) if e == "ADJ" else both(e, accounts)  # noqa: E731

    def put(key, unit, rows, products=()):
        """会社ごとに合計を確かめてから入れる。"""
        for e, whole in result[key]["by"].items():
            mine = [r[3] for r in rows if r[0] == e]
            if mine or e != "ADJ":
                _same(fsum(mine), whole, f"{names[key]}・{e}")
            elif abs(whole) > TOL:
                raise ValueError(f"内訳のない連結調整があります：{names[key]}（{whole:.4f} 百万円）")
        for e, code, *_, value in [(r[0], r[1], r[3]) for r in rows if products]:
            mine = [p[3] for p in products if p[:2] == [e, code]]
            if mine or key != "plant" and code != "REV_DED":
                _same(fsum(mine), value, f"{names[key]}・{e}・取引先{code}")
        order = {e: i for i, e in enumerate((*ENTITIES, "ADJ"))}
        out[key] = {"unit": unit, "rows": sorted(rows, key=lambda r: (order[r[0]], r[1] in ("REV_DED", "ROUND"), r[3], r[1])), "products": sorted(products, key=lambda r: (order[r[0]], r[1], r[3], r[2]))}

    sent = {k: result[k]["total"] is not None for k in FACTORS}
    for key in ("price", "volume", "fx"):
        rows = [[e, c, "取引先 " + c, deal_factor(key, values), None, None] for e, c, *values in customers]
        if key == "price":                      # 値引・リベートは、取引先に分けた元データがない
            for e in (*ENTITIES, "ADJ"):
                a, b = pair(e, ("REV_DED",))
                rows.append([e, "REV_DED", "値引・リベート（取引先に分けていない）", fsum((a, -b)), a, b])
        put(key, "取引先", rows, [[e, c, m, deal_factor(key, values)] for e, c, m, *values in product])

    if not sent["material"]:
        out["material"] = None
    else:                                       # 購入価格差異のうち、その月の費用に入った分
        used, months = defaultdict(list), defaultdict(list)
        for e, year, p, item, value in data.get("ppv", ()):
            if year == y and 1 <= p <= n and e in ENTITIES:
                used[e, item].append(value)
                months[e, p].append(value)
        rows = [[e, item, MATERIAL_NAMES.get(item, f"{item}（区分の名前は未登録）"), fsum(v), fsum(v), 0.0] for (e, item), v in used.items()]
        for e in ENTITIES:
            planned = both(e, ("D_PPV",))[1]
            if abs(planned) > TOL:
                rows.append([e, "PLN", "予算に入っていた購入価格差異", -planned, 0.0, planned])
        if used:
            by_month = defaultdict(float)
            for e, year, p, ver, acc, value in data["pl"]:
                if year == y and ver == "ACT" and acc == "D_PPV" and p <= n and e in ENTITIES:
                    by_month[e, p] += value
            for key in sorted(set(by_month) | set(months)):
                _same(fsum(months[key]), by_month[key], f"材料の購入価格・{key[0]}・第{key[1]}期")
            put("material", "材料の区分", rows)
        else:
            out["material"] = {"unit": "材料の区分", "rows": [], "products": []}

    def cost_rows(accounts):
        rows = []
        for e in (*ENTITIES, "ADJ"):
            for acc in accounts:
                a, b = pair(e, (acc,))
                rows.append([e, acc, COST_NAMES[acc], fsum((a, -b)), a, b])
        return rows

    if not sent["plant"]:
        out["plant"] = None
    else:
        parts, cost = [], defaultdict(list)     # そのほかの原価差異だけは、もう1段下（標準原価の改定・棚卸の減り）の明細がある
        for e, year, p, kind, value in data["costvar"]:
            if year == y and 1 <= p <= n and kind != "購入価格差異":
                cost[e, kind].append(-value)
        for e in ENTITIES:
            a, b = both(e, ("D_VAROTH",))
            mine = [[e, "D_VAROTH", kind, fsum(cost[e, kind])] for kind in VARIANCES if (e, kind) in cost]
            _same(fsum([r[3] for r in mine] + cost[e, RECOVERY]), a, f"工場の費用・{e}・原価差異")
            parts += mine + ([[e, "D_VAROTH", "予算に入っていた分", -b]] if abs(b) > TOL else [])
        rows = cost_rows(FACTOR_ACCOUNTS["plant"])
        for r in rows:                          # 製造差異を、そのほかの原価差異から、固定費の回収の差へ移す。合計は変わらない
            moved = fsum(cost[r[0], RECOVERY]) * {"D_MFLOW": 1, "D_VAROTH": -1}.get(r[1], 0) if r[0] != "ADJ" else 0.0
            r[3], r[4] = fsum((r[3], moved)), fsum((r[4], moved))
        put("plant", "費目", rows, parts)
        out["plant"]["note"] = RECOVERY_NOTE
        out["plant"]["names"] = dict(VARIANCES)
    put("sga", "費目", cost_rows(FACTOR_ACCOUNTS["sga"]))

    if not (sent["material"] and sent["plant"]):
        out["other"] = out["other_basis"] = None        # 内訳未確認の差が入っているため、分けられない
    else:                                       # 勘定ごとの差から、ほかの6要因に入れた分を除く
        rows = []
        taken = {"REV_DED": ("REV_DED",), "C_VAR": ("D_PPV", "D_VAROTH"), "C_MFG": FACTOR_ACCOUNTS["plant"][1:], **{a: (a,) for a in FACTOR_ACCOUNTS["sga"]}}
        for e in (*ENTITIES, "ADJ"):
            v, small = dict(zip(DEAL_FIELDS, totals.get(e, [0.0] * len(DEAL_FIELDS)))), []
            for acc in OP:
                a, b = pair(e, (acc,))
                x, z = pair(e, taken[acc]) if acc in taken else (v["sales"], v["plan_sales"]) if acc == "REV_EXT" else (-v["cost"], -v["plan_cost"]) if acc == "C_STD" else (0.0, 0.0)
                a, b = fsum((a, -x)), fsum((b, -z))
                name = {"REV_IC": "グループ内売上の消去", "C_STD": "グループ内取引の標準原価の消去"}.get(acc, OTHER_NAMES[acc]) if e == "ADJ" else OTHER_NAMES[acc]
                (rows if abs(a - b) >= 0.05 else small).append([e, acc, name, fsum((a, -b)), a, b])
            if small:
                rows.append([e, "ROUND", "端数", fsum(r[3] for r in small), fsum(r[4] for r in small), fsum(r[5] for r in small)])
        put("other", "勘定", rows)                # 画面で下りるのは会社まで。勘定ごとの行は、会社の数字の根拠にだけ使う
        out["other_basis"], out["other"] = out["other"]["rows"], {"unit": None, "rows": [], "products": []}

    # 値引・リベートの取引先別は、終わった前の年度の年間合計だけを参考に出す（設計書4.2）。今年度の年間合計は、まだ締めていない月を含むので使わない
    before = [[e, c, value] for e, year, c, acc, value in data.get("customer", ()) if year == y - 1 and acc == "REV_DED" and e in ENTITIES]
    year_pl = _pl_values(data, y - 1, 12) if before else {}
    if before and all(abs(fsum(r[2] for r in before if r[0] == e) - _total(year_pl, e, "ACT", ("REV_DED",))) <= 0.05 for e in ENTITIES):
        out["rebate_reference"] = {"year": y - 1, "rows": before}
    else:
        out["rebate_reference"] = None
    return out


# ---------------------------------------------------------------- 計算式の言葉。事実カードと、数字の根拠の欄が、同じこの定義を使う
PL_NAMES = {"REV_EXT": "外部売上", "REV_IC": "グループ内売上", "REV_DED": "値引・リベート", "C_STD": "標準原価", "C_VAR": "原価差異", "C_MFG": "工場の費用", "S_PERS": "販管の人件費",
            "S_DEP": "販管の償却費", "S_FRT": "運賃", "S_WAR": "保証費", "S_OTH": "そのほかの販管費"}
_ADD = lambda accounts: " ＋ ".join(PL_NAMES[a] for a in accounts) + "（値引と費用は、マイナスの額のまま足す）"  # noqa: E731
FORMULA = {
    "sales": _ADD(SALES), "gross": _ADD(GROSS), "op": _ADD(OP),
    "material_rate": "4社が外部から買った材料7区分の使用額 ÷ 連結の外部売上（値引・リベートを引く前）× 100",
    "dso": "期末の売掛金（貸倒引当金を引く前）÷ 売上高の累計（値引・リベートを引いた後）× 365 × 締めた月数 ÷ 12",
    "price": "実績の売上（予算レートで円に直した額）− 予算単価で見た売上（実績の数量 × その月の予算単価）＋ 値引・リベートの差（実績 − 予算）",
    "volume": "予算単価で見た売上（実績の数量 × その月の予算単価）− 予算の1個あたり原価で見た原価 −（予算の売上 − 予算の標準原価）",
    "fx": "（実績の売上：円 − 予算レートで直した額）−（実績の標準原価：円 − 予算レートで直した額）",
    "material": "材料の購入価格差異のうち、この期間の費用に入った分の、実績 − 予算（材料の区分ごとに足す）",
    "plant": "工場の人件費・償却費・経費・配賦の差と、固定費の回収の差（製造差異を含む）、標準原価の改定・棚卸の減りと評価損の、実績 − 予算（費用はマイナスの額）",
    "sga": "販管の人件費・償却費・運賃・保証費・そのほかの販管費の、実績 − 予算（費用はマイナスの額）",
    "other": "営業利益の差（実績 − 予算）− ほかの6要因の合計",
    "unconfirmed": "営業利益の差（実績 − 予算）− 内訳がそろった要因の合計（未提出の内訳を含む）",
    "customer_price": "実績の売上（予算レートで円に直した額）− 予算単価で見た売上（実績の数量 × その月の予算単価）。値引・リベートは含まない",
    "landing": "締めた月の実績 ＋ 残りの月の予算 ＋ このまま続く分 ＋ 着地に入れた為替 ＋ リベートを契約どおりに計算し直した差 ＋ グループ内の売買を在庫の表で計算し直した差",
    "landing_case": "基本ケースの着地に、前提を替えた差を、続く割合 → 数量 → 材料 → 為替 → リベートを契約どおりに計算し直した差 → グループ内の売買を在庫の表で計算し直した差の順に足す。為替と「計算し直した差」は、そのケースの着地に入る額 − 基本ケースに入る額",
    "landing_fx": "残りの月の営業利益を、会社の通貨で計算して月ごとのレートで円に直した額 − 予算のレートのまま円で計算した額。リベートと在庫の計算の中の為替は、ここに入れず、「計算し直した差」のほうに入る",
    "carry": "取引先・製品ごとの数量と売価の差と、そのほかの差の月平均（一度だけの費用を除く）が、残りの月にも、決めた割合だけ続くとした額",
    "deal": "リベートを契約の段階の率で計算した着地 − リベートを会社ごとの一律の率で続けた着地。プラスでも、リベートを払わないという意味ではない",
    "stock": "グループ内の売買を在庫の表で計算した着地 − 締めた月の差をそのまま続けた着地（どちらも、リベートは契約どおり）。在庫の増減の額ではない",
    "landing_fx_group": "連結の営業利益だけにある換算の端数を、残りの月に続けない分",
    "fx_rate": "残りの月に使う見通しのレート（1通貨あたりの円）。中国・メキシコのもう過ぎた月は、これを使わず、その月の実際のレートを使う",
    "fx_yen": "1ドルが1円の円安になったときの、基本ケースの着地の差。元・ペソも、ドルに対する率を変えずに円安にする。リベートと在庫も、動かしたレートで計算し直す。もう過ぎた月は動かさない",
    "fx_peso": "1ドルが1ペソのペソ安になったときの、基本ケースの着地の差。円／ドルは変えない。リベートと在庫も、動かしたレートで計算し直す。もう過ぎた月は動かさない",
    "landing_now": "年間予算 ＋ 締めた月の差 ＋ 差の月平均 × 残りの月数 × 続く割合（以前からの月次報告で使っている割合）",
    "talks": "取引先ごとの「値上げで増える売上 −（値上げ後のリベート − 値上げ前のリベート）」の合計。増える売上は、これから交渉できる期間の売価不足（基本ケースで残る分）× 取り戻す割合。リベートは、契約の段階ごとに計算し直す。金額は、予算のレートの円。不足がない取引先は0",
}
ADJUST = {
    "price": "値引・リベートの差（実績 − 予算）の、連結 − 4社の合計。外部の取引の売価は、4社の中だけで計算するので入らない",
    "volume": "外部の取引は4社の中だけで計算するので、連結調整は0", "fx": "外部の取引は4社の中だけで計算するので、連結調整は0",
    "material": "材料の購入価格差異の差（実績 − 予算）の、連結 − 4社の合計",
    "plant": "工場の費用と、材料の購入価格を除く原価差異の差（実績 − 予算）の、連結 − 4社の合計", "sga": "販管費・運賃・保証費の差（実績 − 予算）の、連結 − 4社の合計",
    "other": "営業利益の差（実績 − 予算）の「連結 − 4社の合計」から、ほかの6要因の連結調整を引いた残り",
    "unconfirmed": "営業利益の差（実績 − 予算）の「連結 − 4社の合計」から、内訳がそろった要因の連結調整を引いた残り",
}


def factor_formula(factor, where):
    """要因の計算式の言葉。where は total（連結の合計）、会社の番号、ADJ（連結調整）。"""
    key = "unconfirmed" if factor.get("unconfirmed") else factor["key"]
    if where == "ADJ":
        return ADJUST[key]
    return FORMULA[key] + ("。会社ごとに計算し、連結調整と合わせて足す" if where == "total" else "")
