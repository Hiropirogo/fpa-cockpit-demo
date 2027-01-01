"""payload から事実カードの並びを作る。

あいまい：metric と subject の文字が書かれていないカードがある。
  → 指標・要因の total・着地・価格交渉の subject は「連結」。
    着地の metric は、差のカードにもケースと式の名前を入れる。
    要因の metric は payload の label、取引先は「売価の差」。
あいまい：着地の差の compare の文字。
  → 「年間予算」「公式フォーキャスト」「前回の見込み」。
あいまい：公式見通しの値は payload に2か所ある。→ bridge.official.official を使う。
あいまい：前回の見込みとの差に使う2つ。→ 同じ previous.common の after と before を使う。
あいまい：payload の場所そのものがないとき。→ None と同じく、カードを作らない。
あいまい：取引先の差が同じ値のとき。→ payload の順。
あいまい：単位が「ポイント」のときの direction の境目。→ % と同じ 0.05。
あいまい：着地の式の中身は書かれていない。
  → 共通の式は payload の bridge.budget の内訳（予算＋累計の差＋残りの月の影響＋リベートと在庫を計算し直した差）で説明し、
    今の式は中身を書かない。
あいまい：status の値の形が違うとき（state が3つの値以外、landing と official が
  真偽でない、factors が並びでない）。→ そろっていないとみなし ValueError。
"""

from metrics import FORMULA, factor_formula       # 計算式の言葉は、根拠の欄と同じ定義を使う

KPI_AMOUNT = (("op", "営業利益"), ("sales", "売上高"), ("gross", "粗利"))
KPI_RATE = (
    ("material_rate", "材料費率", "%", FORMULA["material_rate"],
     "ポイント", "実績の率 − 前年の同じ期間の率（ポイントの差）。率は、" + FORMULA["material_rate"]),
    ("dso", "売掛金の回転日数", "日", FORMULA["dso"],
     "日", "実績の日数 − 前年の同じ期間の日数。日数は、" + FORMULA["dso"]),
)
YEN = "百万円"
FX_RATES = {"USD": "1ドル", "CNY": "1元", "MXN": "1ペソ"}
CARRY = "残りの月も続くと見込む差（着地に入れた額）"
RULE_DIFFS = {"deal": "リベートを契約どおりに計算し直した差", "stock": "グループ内の売買を在庫の表で計算し直した差"}
FX_MOVES = {"yen": "1ドルが1円の円安", "peso": "1ドルが1ペソのペソ安"}


def _get(root, *keys):
    """場所をたどる。なければ None。"""
    for key in keys:
        if not isinstance(root, dict):
            return None
        root = root.get(key)
    return root


def _direction(value, unit):
    limit = 0.05 if unit in ("%", "ポイント", "日") else 0.5
    if value >= limit:
        return "up"
    if value <= -limit:
        return "down"
    return "flat"


def _status(payload):
    """state と affects の中身を取り出す。そろっていなければ ValueError。"""
    status = payload.get("status")
    state = _get(status, "state")
    if state not in ("ok", "hold", "provisional"):
        raise ValueError(f"status.state がないか、不明です: {state!r}")
    landing = _get(status, "affects", "landing")
    official = _get(status, "affects", "official")
    factors = _get(status, "affects", "factors")
    if not (isinstance(landing, bool) and isinstance(official, bool)
            and isinstance(factors, (list, tuple))):
        raise ValueError("status.affects の landing・official・factors がそろっていません")
    return state, landing, official, factors


def _talks_method(payload):
    """再交渉の試算の式。対象は、残りの月の全部ではなく、これから交渉できる期間だけ。過ぎた月は、画面の期間の言葉から取る。"""
    passed = _get(payload, "periods", "by", "3000", "passed")
    return FORMULA["talks"] + (f"。交渉できる期間は、中国・メキシコは{passed}を除く" if passed else "")


def facts(payload):
    meta = payload["meta"]
    names = meta["entities"]
    ytd = f"第1〜{meta['closed_months']}期の累計"
    year = "年間"

    overall, landing_hit, official_hit, hit_factors = _status(payload)

    cards = []

    def add(metric, subject, period, compare, value, unit, method, source, hit):
        if value is None:
            return
        if overall == "ok":
            state = "データ確認済み"
        elif overall == "hold":
            state = "算定保留"
        else:
            state = "仮" if hit else "データ確認済み"
        cards.append({
            "id": f"F{len(cards) + 1:03d}",
            "metric": metric,
            "subject": subject,
            "period": period,
            "compare": compare,
            "value": value,
            "unit": unit,
            "direction": None if compare is None else _direction(value, unit),
            "method": method,
            "source": source,
            "state": state,
        })

    def add_diff(metric, period, compare, left, right, unit, method, hit):
        """left − right のカード。left と right は場所の鍵の並び。"""
        a, b = _get(payload, *left), _get(payload, *right)
        value = None if a is None or b is None else a - b
        add(metric, "連結", period, compare, value, unit, method,
            [".".join(left), ".".join(right)], hit)

    # 1. 営業利益・売上高・粗利
    for key, metric in KPI_AMOUNT:
        actual = ("kpi", key, "actual")
        add(metric, "連結", ytd, None, _get(payload, *actual), YEN,
            FORMULA[key], [".".join(actual)], landing_hit)
        add_diff(metric, ytd, "予算", actual, ("kpi", key, "budget"), YEN,
                 f"{metric}の実績 − 予算。どちらも、{FORMULA[key]}", landing_hit)
        add_diff(metric, ytd, "前年", actual, ("kpi", key, "prior"), YEN,
                 f"{metric}の実績 − 前年の同じ期間の実績。どちらも、{FORMULA[key]}", landing_hit)

    # 2. 材料費率・回転日数
    for key, metric, unit, method, diff_unit, diff_method in KPI_RATE:
        actual = ("kpi", key, "actual")
        add(metric, "連結", ytd, None, _get(payload, *actual), unit,
            method, [".".join(actual)], landing_hit)
        add_diff(metric, ytd, "前年", actual, ("kpi", key, "prior"), diff_unit,
                 diff_method, landing_hit)

    # 3. 7要因：先に total、次に会社別
    factors = payload.get("factors") or []
    for i, factor in enumerate(factors):
        add(factor["label"], "連結", ytd, "予算", factor.get("total"), YEN,
            factor_formula(factor, "total"), [f"factors[{i}].total"],
            factor["key"] in hit_factors)
    for i, factor in enumerate(factors):
        for entity, value in (factor.get("by") or {}).items():
            subject = "連結調整" if entity == "ADJ" else names[entity]
            add(factor["label"], subject, ytd, "予算", value, YEN,
                factor_formula(factor, entity), [f"factors[{i}].by.{entity}"],
                factor["key"] in hit_factors)

    # 4. 売価の差が小さい取引先5件
    customers = [(row[2], i, row[0], row[1])
                 for i, row in enumerate(_get(payload, "drill", "customer") or [])
                 if row[2] is not None]
    customers.sort(key=lambda c: (c[0], c[1]))
    for value, i, entity, customer in customers[:5]:
        add("売価の差", f"{names[entity]} 取引先{customer}", ytd, "予算", value, YEN,
            FORMULA["customer_price"], [f"drill.customer[{i}]"],
            "price" in hit_factors)

    # 5. 着地（共通の式）
    for case in ("基本", "上振れ", "下振れ"):
        path = ("landing", "common", case, "landing")
        add(f"営業利益の着地・{case}（共通の式）", "連結", year, None, _get(payload, *path), YEN,
            FORMULA["landing" if case == "基本" else "landing_case"], [".".join(path)], landing_hit)
    base = ("landing", "common", "基本", "landing")
    add_diff("営業利益の着地と年間予算の差・基本（共通の式）", year, "年間予算", base, ("bridge", "budget", "基本", "budget"),
             YEN, "基本ケースの着地 − 年間予算。着地は、" + FORMULA["landing"], landing_hit)
    add_diff("営業利益の着地と公式フォーキャストの差・基本（共通の式）", year, "公式フォーキャスト", base, ("bridge", "official", "official"),
             YEN, "基本ケースの着地 − 公式フォーキャスト。着地は、" + FORMULA["landing"], official_hit)
    add_diff("営業利益の着地と前回の見込みの差・基本（共通の式）", year, "前回の見込み", ("previous", "common", "after"),
             ("previous", "common", "before"), YEN, "今回の基本ケースの着地 − 前回の基本ケースの着地。どちらも、" + FORMULA["landing"], landing_hit)

    # 6. 着地（今の式）
    path = ("landing", "now", "基本")
    add("営業利益の着地・基本（今の式）", "連結", year, None, _get(payload, *path), YEN,
        FORMULA["landing_now"], [".".join(path)], landing_hit)

    # 7. 価格交渉の試算
    add("価格交渉の試算（未合意）", "連結", year, "基本ケース",
        _get(payload, "talks", "effect"), YEN,
        _talks_method(payload), ["talks.effect"], landing_hit)

    # 8. 着地に入れた為替（基本ケース）。使ったレートの月と種類は、page の fx_in.rates にある
    add("着地に入れた為替・基本", "連結", year, "予算レート", _get(payload, "fx_in", "total", "基本"), YEN,
        FORMULA["landing_fx"], ["fx_in.total.基本"], landing_hit)
    for entity, value in (_get(payload, "fx_in", "by") or {}).items():
        add("着地に入れた為替・基本", "連結だけの端数" if entity == "ADJ" else names[entity], year, "予算レート", value, YEN,
            FORMULA["landing_fx_group" if entity == "ADJ" else "landing_fx"], [f"fx_in.by.{entity}"], landing_hit)
    for currency, word in FX_RATES.items():
        add(f"着地に使ったレート・{word}", "連結", year, None, _get(payload, "fx_in", "rates", currency, "rate"), "円",
            FORMULA["fx_rate"], [f"fx_in.rates.{currency}.rate"], landing_hit)
    for kind, word in FX_MOVES.items():
        add(f"為替の感応度・{word}", "連結", year, "基本ケース", _get(payload, "fx_in", "sensitivity", kind), YEN,
            FORMULA[f"fx_{kind}"], [f"fx_in.sensitivity.{kind}"], landing_hit)

    # 9. 上振れ・下振れの着地と年間予算の差。前のカードの番号を変えないように、いちばん後ろに足す
    for case in ("上振れ", "下振れ"):
        add_diff(f"営業利益の着地と年間予算の差・{case}（共通の式）", year, "年間予算", ("landing", "common", case, "landing"), ("bridge", "budget", "基本", "budget"),
                 YEN, f"{case}ケースの着地 − 年間予算。着地は、" + FORMULA["landing_case"], landing_hit)

    # 10. 着地に入れた、会計の決まりの2つの差（基本ケース）。計算を切った着地（決まりの章がなく、どちらも0）では作らない
    line = _get(payload, "bridge", "budget", "基本") or {}
    if payload.get("rules") or line.get("deal") or line.get("stock"):
        for key, name in RULE_DIFFS.items():
            add(name, "連結", year, "計算し直す前", line.get(key), YEN, FORMULA[key], [f"bridge.budget.基本.{key}"], landing_hit)

    # 11. 着地に入れた、このまま続く分（基本ケース）。必ず出す2行目に使う
    add(CARRY, "連結", year, None, line.get("carry"), YEN, FORMULA["carry"], ["bridge.budget.基本.carry"], landing_hit)

    _keys(payload, cards)
    return cards


COMPARE = {None: None, "予算": "plan", "前年": "prior", "年間予算": "budget", "公式フォーキャスト": "official", "前回の見込み": "previous", "基本ケース": "base", "予算レート": "rate", "計算し直す前": "before"}
CASE_KEY = {"基本": "landing", "上振れ": "landing_up", "下振れ": "landing_down"}


OTHER_SIDE = {"bridge.budget.基本.budget": "budget", "bridge.official.official": "official"}      # 基本の着地から引く相手


def _meaning(payload, source):
    """値の場所（1つか2つ）だけから決めた、カードの意味（key）と値。名前や比較相手の文字は使わない。決まりにない組み合わせは ValueError。"""
    def at(path):
        node = payload
        for part in path.replace("[", ".").replace("]", "").split("."):
            node = node[int(part)] if isinstance(node, list) else node[part]
        return node
    first, *second = source
    if len(second) > 1:
        raise ValueError(source)
    head, *rest = first.split(".")
    metric, subject, period, compare, value = None, "group", "year", None, at(first)
    if head == "kpi" and rest[1:] == ["actual"]:
        metric, period = rest[0], "ytd"
        if second:
            compare = {f"kpi.{metric}.budget": "plan", f"kpi.{metric}.prior": "prior"}[second[0]]
    elif head.startswith("factors[") and not second:
        factor = payload["factors"][int(head[8:-1])]
        metric, period, compare = "unknown" if factor.get("unconfirmed") else factor["key"], "ytd", "plan"
        subject = rest[1] if rest[0] == "by" else "group"
    elif head == "drill" and rest[0].startswith("customer[") and not second:
        entity, customer, value = value
        metric, subject, period, compare = "customer_price", f"c:{entity}:{customer}", "ytd", "plan"
    elif first == "talks.effect" and not second:
        metric, compare = "talks", "base"
    elif source == ["previous.common.after", "previous.common.before"]:
        metric, compare = "landing", "previous"
    elif first == "landing.now.基本" and not second:
        metric = "landing_now"
    elif head == "landing" and rest[0] == "common" and rest[2:] == ["landing"] and (not second or rest[1] == "基本" or second[0] == "bridge.budget.基本.budget"):
        metric = CASE_KEY[rest[1]]
        compare = OTHER_SIDE[second[0]] if second else None
    elif first == "fx_in.total.基本" and not second:
        metric, compare = "landing_fx", "rate"
    elif first.startswith("fx_in.by.") and not second:
        metric, subject, compare = "landing_fx", rest[1], "rate"
    elif first in {f"fx_in.rates.{c}.rate" for c in FX_RATES} and not second:
        metric = f"rate_{rest[1].lower()}"
    elif first in {f"fx_in.sensitivity.{k}" for k in FX_MOVES} and not second:
        metric, compare = f"fx_{rest[1]}", "base"
    elif first in {f"bridge.budget.基本.{k}" for k in RULE_DIFFS} and not second:
        metric, compare = rest[-1], "before"
    elif first == "bridge.budget.基本.carry" and not second:
        metric = "carry"
    if metric is None:
        raise ValueError(source)
    return {"metric": metric, "subject": subject, "period": period, "compare": compare}, value - at(second[0]) if second else value


def proved(payload, card) -> bool:
    """カードの意味・比較相手の文字・値が、値の場所から作り直したものと同じか。"""
    try:
        key, value = _meaning(payload, card["source"])
        return key == card["key"] and COMPARE[card["compare"]] == key["compare"] and abs(value - card["value"]) <= 1e-6
    except (KeyError, IndexError, TypeError, ValueError, AttributeError, OverflowError):
        return False


def _keys(payload, cards):
    """文づくりに使う記号（key）と、親のカードの番号（parent）を足す。名前の文字ではなく、値の場所から決める。"""
    factors = payload.get("factors") or []
    for card in cards:
        card["key"] = _meaning(payload, card["source"])[0]
    at = {tuple(c["key"].values()): c["id"] for c in cards}
    keys = {"unknown" if f.get("unconfirmed") else f["key"] for f in factors}
    for card in cards:
        metric, subject, period, compare = card["key"].values()
        card["parent"] = None
        if metric in keys and period == "ytd" and compare == "plan":
            card["parent"] = at.get(("op", "group", "ytd", "plan") if subject == "group" else (metric, "group", "ytd", "plan"))
        elif metric == "landing_fx" and subject != "group":
            card["parent"] = at.get((metric, "group", period, compare))
