"""事実カードの選択を検査し、定型文と確認用の仮説を返す。"""

# あいまい：同じ行・仮説の重複は先の出現を残し、後の出現を指摘する。
# あいまい：JSON の同名キーは選択が一意でないため shape とする。
# あいまい：rel の値は型にかかわらず関係の検査で判定する。
# あいまい：必須行と定型の比較は連結を使い、同じ鍵なら先のカードを使う。
# あいまい：反対側は最大にも付け、順位の親は額を出さないので番号を含めない。
# 予算との差が50万円未満のときは、届く・届かないを言わず「ほぼ同じ」とする（budget_gap）。
# あいまい：率と日数の水準の負号は丸める前の値で判定する。
# あいまい：会社別の「そのほか」は文例より丸め前の差引計算を優先する。

# 2つの為替：7要因の為替（fx）は、締めた月の外部の取引だけで、実績に入っている額。着地の為替（landing_fx）は、残りの月の見込みに入れた額。
# 名前を必ず「締めた月の為替」「残りの月の為替」と書き分け、同じ要点に並んだら、別の額だと書く。

import json
import math
import re
from collections import Counter
from decimal import Decimal, ROUND_HALF_UP, localcontext

from hypotheses import HYPOTHESES


__version__ = "2026.12.31.1"
MUST = 3        # プログラムが必ず出す行の数：着地見込みと予算、累計の営業利益と予算、悪いほうと良いほうの着地。リベートと在庫を計算し直した着地では、2つの差の行（rel が「差」）が1行増える

_HALF = Decimal("0.5")
_SMALL = Decimal("0.05")
_LARGE = Decimal("50")          # 残りの月の為替の合計が、この大きさ（百万円）以上なら、必ず1行にする
_ZERO_LIMIT = Decimal("1e-9")
_TOLERANCE = Decimal("0.01")


def _dec(value):
    return value if isinstance(value, Decimal) else Decimal(repr(value))


def _difference(value, *deductions):
    # 最上位から最下位までの桁数と繰り上がり分を確保する。
    terms = (value, *deductions)
    with localcontext() as ctx:
        ctx.prec = (max(v.adjusted() for v in terms)
                    - min(v.as_tuple().exponent for v in terms)
                    + len(str(len(terms))) + 1)
        for deduction in deductions:
            value -= deduction
        return value


_METRICS = {
    "op": "営業利益", "sales": "売上高", "gross": "粗利",
    "material_rate": "材料費率", "dso": "売掛金の回転日数",
    "price": "売価・値引", "volume": "数量・ミックス", "fx": "締めた月の為替",
    "material": "材料の購入価格", "plant": "工場の費用", "sga": "販管費・物流費",
    "other": "連結調整ほか", "unknown": "内訳未確認の差",
    "customer_price": "売価の差", "landing": "着地見込み",
    "landing_up": "着地見込み", "landing_down": "着地見込み",
    "landing_now": "着地見込み", "talks": "価格交渉の試算",
    "landing_fx": "残りの月の為替", "rate_usd": "1ドルのレート", "rate_cny": "1元のレート",
    "rate_mxn": "1ペソのレート", "fx_yen": "円安の感応度", "fx_peso": "ペソ安の感応度",
    "carry": "残りの月も続くと見込む差", "deal": "リベートを契約どおりに計算し直した差", "stock": "グループ内の売買を在庫の表で計算し直した差",
}
_LANDING_NAME = "営業利益のランニングアウトルック（着地見込み）"      # 最初の1回だけ。2回目からは「着地見込み」
_HYPOTHESIS_METRICS = {**_METRICS, "fx": "為替"}       # 仮説の一覧（本人が承認済み）での呼び名
_RATES = ("rate_usd", "rate_cny", "rate_mxn")
# 感応度：動かし方と、変えない率
_MOVES = {"fx_yen": ("1ドルが1円の円安", "ドルと、元・ペソの率"), "fx_peso": ("1ドルが1ペソのペソ安", "円とドルの率")}
_FX_CARDS = {"landing_fx", *_RATES, *_MOVES}
_RULE_CARDS = ("deal", "stock")       # 着地に入れた、会計の決まりの2つの差。文は、いつもプログラムが書く
# 着地見込みの弱い所。印の名前は、画面のデータの rules.weak と同じ。文に必ず書くのは _WEAK_SAID の分で、AIには全部を渡す
WEAK = {
    "stock_guess": "在庫の数量は仮。", "no_transit": "輸送中の在庫は含まない。",
    "miss_up": "会計の決まりを入れると、過去の外れの平均は大きくなる。",
    "cpa": "公認会計士は未確認。",
    "fifo": "在庫は、先に入れた順ではなく、平均で移す。", "loose_sale": "製品の付かない売上は、このまま続く分に入れたまま。",
}
_WEAK_SAID = ("stock_guess", "no_transit", "miss_up", "cpa")
_MISS_WORDS = {"up": "大きくなる", "down": "小さくなる", "same": "ほとんど変わらない"}
_PERIODS = {"ytd": "累計", "year": "年間"}
_COMPARE = {
    None: "", "plan": "予算", "prior": "前年", "budget": "年間予算",
    "official": "公式フォーキャスト", "previous": "前回の見込み", "base": "基本ケース",
    "rate": "予算レート", "before": "計算し直す前",
}
_SUBJECT_NAMES = {
    "group": "連結", "1000": "日本", "2000": "米国", "3000": "中国",
    "4000": "メキシコ", "ADJ": "連結調整",
}
_NO_COMPARE = ("landing_up", "landing_down", "landing_now", "carry", *_RULE_CARDS)      # carry は、必ず出す2行目にだけ、プログラムが書く
_FACTORS = {"price", "volume", "fx", "material", "plant", "sga", "other", "unknown"}
_COMPANIES = _SUBJECT_NAMES.keys() - {"group"}
_FIELDS = {"id", "key", "parent", "value", "unit", "state"}
_KEY_FIELDS = {"metric", "subject", "period", "compare"}
# 連結だけに許される指標ごとの期間・比較相手・単位。
_GROUP_RULES = {
    **{m: ("ytd", {None: "百万円", "plan": "百万円", "prior": "百万円"})
       for m in ("op", "sales", "gross")},
    "material_rate": ("ytd", {None: "%", "prior": "ポイント"}),
    "dso": ("ytd", {None: "日", "prior": "日"}),
    "landing": ("year", dict.fromkeys((None, "budget", "official", "previous"), "百万円")),
    **{m: ("year", {None: "百万円", "budget": "百万円"}) for m in ("landing_up", "landing_down")},
    "landing_now": ("year", {None: "百万円"}), "carry": ("year", {None: "百万円"}),
    **{m: ("year", {"base": "百万円"}) for m in ("talks", *_MOVES)},
    **{m: ("year", {None: "円"}) for m in _RATES},
    **{m: ("year", {"before": "百万円"}) for m in _RULE_CARDS},
}
_COUNTS = {"比較": (1,), "最大": (1,), "次に大きい": (2,), "内訳": (3, 4)}
_H_BY_ID = {h["id"]: h for h in HYPOTHESES}


def _card_id(value):
    return isinstance(value, str) and re.fullmatch(r"F[0-9]{3}", value) is not None


def _customer(subject, customers):
    match = re.fullmatch(r"c:([1-4]000):([0-9]{6})", subject)
    return bool(match and match[1][0] == match[2][0] and match[2] in customers)


def _rate_note(page):
    """見通しのレートの月と種類を書く文。分からない・形が違えば None（為替のカードは使わない）。"""
    info = page.get("fx")
    if not isinstance(info, dict) or info.keys() != {"month", "source", "estimated"} or type(info["estimated"]) is not bool:
        return None
    month, source, guess = info["month"], info["source"], info["estimated"]
    if source == "company":
        return "レートは会社が決めた率。"
    if source != "market" or month is None and not guess:
        return None
    if month is None:
        return "レートは市場の平均をもとにした仮の値。"
    if not (isinstance(month, list) and len(month) == 2 and all(type(x) is int for x in month) and 1 <= month[1] <= 12):
        return None
    text = f"今後の月は{month[1]}月の市場の平均。"
    return text + "市場のレートがまだない通貨は、仮の値。" if guess else text


def weak_lines(page, every=False):
    """着地見込みの弱い所の文。every は、文に書かない分も全部。印の一覧がない・形が違うときは、隠さずに全部あるとみなす。"""
    rules = page.get("rules")
    rules = rules if isinstance(rules, dict) else {}
    marks, miss = rules.get("weak"), rules.get("miss")
    marks = marks if isinstance(marks, list) else list(WEAK)
    out = []
    for key in WEAK if every else _WEAK_SAID:
        if key == "miss_up" and miss in _MISS_WORDS:      # 過去の外れの向きは、印ではなく数字で決める
            out.append(WEAK[key].replace(_MISS_WORDS["up"], _MISS_WORDS[miss]))
        elif key in marks:
            out.append(WEAK[key])
    return out


def _sound(card, page):
    customers = page.get("customers", ())
    if not isinstance(card, dict) or not _FIELDS <= card.keys():
        return False
    key, value = card["key"], card["value"]
    if not isinstance(key, dict) or key.keys() != _KEY_FIELDS:
        return False
    if not (type(value) is int or type(value) is float and math.isfinite(value)):
        return False
    if card["state"] not in ("データ確認済み", "仮"):
        return False
    metric, subject = key["metric"], key["subject"]
    period, compare = key["period"], key["compare"]
    parent, unit = card["parent"], card["unit"]
    if not isinstance(metric, str) or not isinstance(subject, str):
        return False
    if compare is not None and not isinstance(compare, str):
        return False
    if metric in _FACTORS:
        return (subject in _SUBJECT_NAMES and period == "ytd" and compare == "plan"
                and unit == "百万円" and (parent is None or _card_id(parent)))
    if metric in _FX_CARDS and _rate_note(page) is None:
        return False
    if metric == "landing_fx":
        return (subject in _SUBJECT_NAMES and period == "year" and compare == "rate" and unit == "百万円"
                and (parent is None or subject != "group" and _card_id(parent)))
    if metric in _RATES and value <= 0:
        return False
    if parent is not None:
        return False
    if metric == "customer_price":
        return (_customer(subject, customers) and period == "ytd"
                and compare == "plan" and unit == "百万円")
    if subject != "group" or metric not in _GROUP_RULES:
        return False
    expected_period, units = _GROUP_RULES[metric]
    return period == expected_period and compare in units and unit == units[compare]


def _identifier(card):
    value = card.get("id") if isinstance(card, dict) else None
    return value if isinstance(value, str) else "?"


def _meaning(card):
    """指標・対象・期間・比較相手の組。比べられない形なら None。"""
    key = card.get("key") if isinstance(card, dict) else None
    if not isinstance(key, dict) or key.keys() != _KEY_FIELDS:
        return None
    parts = tuple(key[k] for k in ("metric", "subject", "period", "compare"))
    return parts if all(p is None or isinstance(p, str) for p in parts) else None


def _valid(page, cards):
    counts = Counter(map(_identifier, cards))
    meanings = Counter(map(_meaning, cards))
    return {
        cid: {**{k: card[k] for k in _FIELDS}, "value": _dec(card["value"])} for card in cards
        if _card_id(cid := _identifier(card)) and counts[cid] == 1
        and _sound(card, page) and meanings[_meaning(card)] == 1
    }


def abnormal(page, cards):
    index = _valid(page, cards)
    return [cid for cid in map(_identifier, cards) if cid not in index]


def _blocked_parents(page, cards, index):
    blocked = {
        c["parent"] for c in cards
        if isinstance(c, dict) and _identifier(c) not in index and _card_id(c.get("parent"))
    }
    expected = _FACTORS - {"unknown"}
    unsent = page.get("unsent", ())
    if unsent:
        expected = (expected.difference(unsent) - {"other"}) | {"unknown"}
    parents = {c["parent"] for c in index.values() if c["parent"] is not None}
    for pid in parents - blocked:
        if not _family_ok(index, pid, expected):
            blocked.add(pid)
    return blocked


def _family_ok(index, parent_id, expected):
    if parent_id not in index:
        return False
    parent = index[parent_id]
    key = parent["key"]
    metric = key["metric"]
    factors = metric == "op"
    span = ("year", "rate") if metric == "landing_fx" else ("ytd", "plan")
    if (key["subject"] != "group" or (key["period"], key["compare"]) != span
            or not factors and metric != "landing_fx" and (metric not in _FACTORS or metric == "unknown")):
        return False
    values = {}
    for card in index.values():
        if card["parent"] != parent_id:
            continue
        child = card["key"]
        if (child["period"], child["compare"]) != span:
            return False
        if factors:
            name = child["metric"]
            if name not in _FACTORS or child["subject"] != "group":
                return False
        else:
            name = child["subject"]
            if child["metric"] != metric or name not in _COMPANIES:
                return False
        if name in values:
            return False
        values[name] = card["value"]
    return (values.keys() == (expected if factors else _COMPANIES)
            and _difference(parent["value"], *values.values()).copy_abs() <= _TOLERANCE)


def _ranked(index, parent_id, negative, blocked=()):
    """同じ側の子を、絶対値の大きい順に。少額の子も外さない（0だけ外す）。会議資料の「側の文」（付録D1）と同じ決まり。"""
    if parent_id not in index or parent_id in blocked:
        return []
    factors = index[parent_id]["key"]["metric"] == "op"
    children = (
        card for card in index.values()
        if card.get("parent") == parent_id
        and not (factors and card["key"]["metric"] == "unknown")
        and card["value"] != 0 and (card["value"] < 0) == negative
    )
    return sorted(children, key=lambda c: c["value"].copy_abs(), reverse=True)


def _clear(ranked, n):
    """1位から n 位までを言い切れるか。どれも0.5百万円以上で、次の順位（少額も含む）と0.5百万円以上離れているとき。"""
    return len(ranked) >= n and all(c["value"].copy_abs() >= _HALF for c in ranked[:n]) and all(
        _difference(a["value"].copy_abs(), b["value"].copy_abs()) >= _HALF
        for a, b in zip(ranked[:n], ranked[1:n + 1])
    )


def _record_errors(value, keys, at):
    """辞書の形：種類の違い、足りない項目、余分な項目。"""
    if not isinstance(value, dict):
        return [{"code": "type", "at": at}]
    found = [{"code": "missing", "at": f"{at}.{k}".lstrip(".")} for k in keys if k not in value]
    return found + ([{"code": "extra", "at": at}] if value.keys() - set(keys) else [])


def _shape_errors(answer):
    """返事の形の誤りを、場所つきで返す（先頭の20件まで）。type＝種類が違う、missing＝項目がない、extra＝余分な項目、size＝件数、id＝番号の形。"""
    found = _record_errors(answer, ("lines", "hypotheses"), "")
    if not isinstance(answer, dict):
        return found
    parts = (("lines", 1, 5, ("rel", "cards")), ("hypotheses", 0, 3, ("id", "card")))
    for part, least, most, keys in parts:
        if part not in answer:
            continue
        rows = answer[part]
        if not isinstance(rows, list):
            found.append({"code": "type", "at": part})
            continue
        if not least <= len(rows) <= most:
            found.append({"code": "size", "at": part})
            continue
        for i, row in enumerate(rows):
            at = f"{part}[{i}]"
            found += _record_errors(row, keys, at)
            if not isinstance(row, dict):
                continue
            if part == "hypotheses":
                if "id" in row and not (isinstance(row["id"], str) and re.fullmatch(r"H[0-9]{2}", row["id"])):
                    found.append({"code": "id", "at": at + ".id"})
                if "card" in row and not _card_id(row["card"]):
                    found.append({"code": "id", "at": at + ".card"})
            elif "cards" in row:
                if not isinstance(row["cards"], list):
                    found.append({"code": "type", "at": at + ".cards"})
                else:
                    found += [{"code": "id", "at": f"{at}.cards[{k}]"} for k, c in enumerate(row["cards"]) if not _card_id(c)]
    return found[:20]


def _shape_ok(answer):
    return not _shape_errors(answer)


def _line_error(index, blocked, rel, ids):
    if not isinstance(rel, str) or rel not in _COUNTS:
        return "rel"
    if len(ids) not in _COUNTS[rel]:
        return "count"
    if any(cid not in index for cid in ids):
        return "card"
    first = index[ids[0]]
    key = first["key"]
    if rel == "比較":
        if key["compare"] is None or key["metric"] in _NO_COMPARE:
            return "compare"
    elif rel == "内訳":
        if (ids[0] in blocked or first["value"].copy_abs() < _HALF
                or len(set(ids)) != len(ids)
                or any(index[cid].get("parent") != ids[0] for cid in ids[1:])):
            return "family"
    else:
        parent = first.get("parent")
        ranked = _ranked(index, parent, first["value"] < 0, blocked)
        if not _clear(ranked, len(ids)) or [c["id"] for c in ranked[:len(ids)]] != ids:
            return "rank"
    return None


def _entity(subject):
    return subject.split(":")[1] if subject.startswith("c:") else subject


def _once(page, card):
    return _dec(page.get("once", {}).get(_entity(card["key"]["subject"]), 0))


def _matches(page, card, hypothesis):
    key = card["key"]
    metric, subject = key["metric"], key["subject"]
    if not hypothesis or subject == "ADJ":
        return False
    expected = "price" if metric == "customer_price" and hypothesis["customer"] else metric
    if expected in _FX_CARDS or _HYPOTHESIS_METRICS.get(expected) != hypothesis["metric"]:       # 為替の仮説は、締めた月の為替だけに付ける
        return False
    days = metric == "dso"
    if key["compare"] != ("prior" if days else "plan"):
        return False
    entities = hypothesis["entities"]
    if entities is not None and (subject == "group" or _entity(subject) not in entities):
        return False
    value = card["value"]
    if metric == "plant":
        once = _once(page, card)
        value = once if hypothesis["once"] else _difference(value, once)
    adverse = value > 0 if days else value < 0
    return (adverse == (hypothesis["direction"] == "悪化")
            and value.copy_abs() >= (Decimal("1.0") if days else Decimal("50")))


def _reject_constant(token):
    raise ValueError(token)


def _object(pairs):
    obj = dict(pairs)
    return obj if len(obj) == len(pairs) else None


def check(page, cards, answer):
    if not isinstance(answer, str):
        return [{"code": "json", "at": ""}]
    try:
        data = json.loads(answer, parse_constant=_reject_constant, object_pairs_hook=_object)
    except (ValueError, RecursionError):
        return [{"code": "json", "at": ""}]
    wrong = _shape_errors(data)
    if wrong:
        return wrong

    index = _valid(page, cards)
    blocked = _blocked_parents(page, cards, index)
    whole = _lookup(index, "landing_fx", "year", "rate")
    total = whole is not None and _selection_line("比較", whole) in data["lines"]      # 残りの月の為替の、合計の行を選んだか
    top = _fx_top(index, blocked, whole) if total else None      # その行にプログラムが書く、会社別の1位
    moves = 0
    errors = []
    seen = set()
    for i, line in enumerate(data["lines"]):
        rel, ids = line["rel"], line["cards"]
        code = _line_error(index, blocked, rel, ids)
        if not code:
            signature = rel, (ids[0], *sorted(ids[1:])) if rel == "内訳" else tuple(ids)
            if signature in seen:
                code = "twice"
            seen.add(signature)
            added = [c["id"] for c in _other_side(index, index[ids[0]])] if rel in ("最大", "次に大きい") and not code else []
            if not code and top and top["id"] in (*ids, *added):      # 自動で足す反対側のカードも、重なりとして見る
                code = "again"
            if index[ids[0]]["key"]["metric"] in _MOVES:
                moves += 1
                code = code or ("many" if moves > 1 else None)
        if code:
            errors.append({"code": code, "at": f"lines[{i}]"})
    if whole is not None and not total and whole["value"].copy_abs() >= _LARGE:
        errors.append({"code": "need", "at": "lines"})

    seen_ids, seen_cards = set(), set()
    for i, item in enumerate(data["hypotheses"]):
        hid, cid = item["id"], item["card"]
        code = None
        if cid not in index:
            code = "card"
        elif hid in seen_ids or cid in seen_cards:
            code = "twice"
        elif not _matches(page, index[cid], _H_BY_ID.get(hid)):
            code = "hypothesis"
        if code:
            errors.append({"code": code, "at": f"hypotheses[{i}]"})
        seen_ids.add(hid)
        seen_cards.add(cid)
    return errors


def _scope(metric):
    """取引先の売価の差に、必ず付ける注記。要点の文でも、仮説の「もとの事実」でも使う。"""
    return "（値引・リベートは含まない）" if metric == "customer_price" else ""


def hypothesis_lines(page, cards, selection):
    index = _valid(page, cards)
    result = []
    for item in selection.get("hypotheses", []):
        h = _H_BY_ID.get(item["id"])
        card = index.get(item["card"])
        if not card or not _matches(page, card, h):
            continue
        key, value = card["key"], card["value"]
        metric = key["metric"]
        difference = _number(value, True) + "日" if metric == "dso" else yen(value, True)
        fact = (
            ("仮：" if card["state"] == "仮" else "")
            + f'{_subject(key["subject"])}の{_METRICS[metric]}{_scope(metric)}、{_PERIODS[key["period"]]}、'
            + f'{_COMPARE[key["compare"]]}との差{difference}（{card["id"]}）'
        )
        if metric == "plant":
            once = _once(page, card)
            rest = _difference(value, once)
            size = "は0円" if once == 0 else yen(once, True)
            fact += f"。うち、標準原価の改定の一時的な影響{size}。改定分を除くと"
            if rest.copy_abs() < _HALF:
                fact += "、0円" if rest == 0 else yen(rest, True) + "（ほぼ横ばい）"
            else:
                fact += yen(rest, True) + ("（改善）" if rest > 0 else "（悪化）")
        flow = (page.get("flow") or {}).get(key["subject"])
        if h["id"] == "H15" and flow is not None:      # 回収の差は計算ずみの事実。生産量のためかどうかが、仮説
            fact += "。このうち固定費の回収の差は" + ("、ほぼ0" if _dec(flow).copy_abs() < _HALF else yen(_dec(flow), True)) + "（計算ずみ。生産量によるものかが、確かめること）"
        cut = page.get("rebate") or {}
        if h["id"] == "H03" and cut.get(key["subject"]) is not None:      # 予算に入っていない値引・リベートは、条件が変わらなくても差になる
            part = _dec(cut[key["subject"]])
            fact += "。このうち値引・リベートは" + ("、ほぼ0" if part.copy_abs() < _HALF else yen(part, True)) + ("" if cut["planned"] else "（予算に入っていないので、条件が変わらなくても差になる。条件の変更もあったかが、確かめること）")
        result.append({
            "id": h["id"], "card": card["id"], "text": h["text"],
            "fact": fact, "ask": h["ask"], "doc": h["doc"],
        })
    return result


def _subject(subject):
    if subject.startswith("c:"):
        _, entity, customer = subject.split(":")
        return f"{_SUBJECT_NAMES[entity]}の取引先{int(customer):06d}"
    return _SUBJECT_NAMES[subject]


def _rounded(v, sign, shift, places):
    v = _dec(v)
    value = v.copy_abs()
    with localcontext() as ctx:
        ctx.prec = max(len(value.as_tuple().digits), value.adjusted() + shift + places + 3, 1)
        result = value.scaleb(shift).quantize(Decimal(1).scaleb(-places), rounding=ROUND_HALF_UP)
    prefix = ("−" if v < 0 else "＋") if sign and result else ""
    return prefix + str(result)


def _number(v, sign):
    return _rounded(v, sign, 0, 1)


def yen(v, sign):
    v = _dec(v)
    if v.copy_abs() < _ZERO_LIMIT:
        return "0円"
    large = _rounded(v, sign, -2, 1)
    if large == "0.0":
        small = _number(v, sign)
        if small != "0.0":
            return small + "百万円"
        return "ほぼ0円"
    return large + "億円"


def budget_gap(gap, name="予算"):
    """予算との差の言い方。文・画面の要約・会議資料が、同じこの決まりを使う。gap は、着地 − 予算（百万円。プラスは上回る）。

    0.5百万円（50万円）未満の差は、届く・届かないを言わず「ほぼ同じ」とする。
    {"side": near（ほぼ同じ）｜short（届かない）｜over（上回る）, "amount": 差の大きさ, "head", "tail": 額の前と後ろの言葉（near は tail が空で、額を書かない）, "text": 全部をつないだ文}"""
    gap = _dec(gap)
    size = gap.copy_abs()
    side = "near" if size < _HALF else "over" if gap > 0 else "short"
    head, tail = {"near": (f"{name}とほぼ同じ", ""), "short": (f"{name}に", "届かない"), "over": (f"{name}を", "上回る")}[side]
    return {"side": side, "amount": float(size), "head": head, "tail": tail, "text": head + (yen(gap, False) + tail if tail else "")}


def _lookup(index, metric, period, compare, subject="group"):
    key = {"metric": metric, "subject": subject, "period": period, "compare": compare}
    return next(
        (c for c in index.values() if all(c["key"][k] == v for k, v in key.items())),
        None,
    )


def _talks_text(page, v):
    percent = _rounded(page["recover"], False, 2, 0)
    start = f"売価不足の{percent}%を取り戻す交渉の試算は"
    basis = "（未合意、予算のレート）。"
    if v.copy_abs() < _HALF:
        return start + "、ほぼ0" + basis
    start += yen(v, True) + basis
    base, after = budget_gap(page["base_gap"], "年間予算"), budget_gap(-_dec(page["short_after"]), "年間予算")
    if base["side"] != "short":
        return start + "基本の着地見込みは、もともと" + ("年間予算に届く。" if base["side"] == "over" else base["text"] + "。")
    if after["side"] == "short":
        return start + "それでも" + after["text"] + "。"
    return start + "試算どおりなら、" + ("年間予算に届く計算になる。" if after["side"] == "over" else after["text"] + "になる計算。")


def _fx_text(index, blocked, card, shown, used):
    """着地に入れた、残りの月の為替。合計の行には、会社別で一番大きい1つを足す（順位がはっきりするときだけ）。"""
    subject, v = card["key"]["subject"], card["value"]
    who = "" if subject == "group" else f"（{_fx_who(subject)}）"
    text = f"着地に入れた為替（予算のレートとの差）{who}は" + ("、ほぼない。" if v.copy_abs() < _HALF else yen(v, True) + "。")
    top = _fx_top(index, blocked, card) if subject == "group" else None
    if top:
        shown.append(top)
        used.extend(c for c in index.values() if c["parent"] == card["id"])
        text += ("会社別" if top["key"]["subject"] != "ADJ" else "内訳") + f"で最大は{_fx_who(top['key']['subject'])}の{yen(top['value'], True)}。"
    return text


def _fx_who(subject):
    return "連結だけの端数" if subject == "ADJ" else _SUBJECT_NAMES[subject]


def _fx_top(index, blocked, card):
    """プラスとマイナスを通して、絶対値が一番大きい会社。2位との差が0.5百万円未満なら None。"""
    both = sorted(_ranked(index, card["id"], True, blocked) + _ranked(index, card["id"], False, blocked),
                  key=lambda c: c["value"].copy_abs(), reverse=True)
    return both[0] if _clear(both, 1) else None


def _move_text(card):
    what, still = _MOVES[card["key"]["metric"]]
    v = card["value"]
    size = "は、ほぼ変わらない" if v.copy_abs() < _HALF else f"は{yen(v, False)}{'増える' if v > 0 else '減る'}"
    return f"{what}になると、着地見込み{size}（試算。{still}は変えない）。"


def _compare_text(page, index, card, used, first=False):
    k, v = card["key"], card["value"]
    m, s, p = k["metric"], k["subject"], k["period"]
    target = _COMPARE[k["compare"]]
    if m == "talks":
        return _talks_text(page, v)
    name = f"{_subject(s)}の{_METRICS[m]}"
    units = {"material_rate": ("%", "ポイント", "高い", "低い"),
             "dso": ("日", "日", "長い", "短い")}
    if m not in units and m not in ("op", "sales", "gross", "landing"):
        amount = "、ほぼない" if v.copy_abs() < _HALF else yen(v, True)
        return f"{_PERIODS[p]}の営業利益と{target}の差のうち、{name}の影響は{amount}{_scope(m)}。"
    start = (_LANDING_NAME if first else _METRICS[m]) + "は" if m == "landing" else f"{_PERIODS[p]}の{name}は"
    level = None if m == "landing" and not first else _lookup(index, m, p, None, s)      # 着地の額は、1行目に出してある
    if level is None:
        start += "、"
    else:
        used.append(level)
        actual = level["value"]
        if m in units:
            start += ("−" if actual < 0 else "") + _number(actual, False) + units[m][0]
        else:
            start += yen(actual, actual < 0)
        inside = _lookup(index, "landing_fx", "year", "rate") if m == "landing" else None
        if inside:
            used.append(inside)
        ruled = [c for c in (_lookup(index, r, "year", "before") for r in _RULE_CARDS) if c] if m == "landing" else []
        used.extend(ruled)
        start += "（基本ケース）。" if m == "landing" else "。"
    if v.copy_abs() < (_SMALL if m in units else _HALF):
        return start + target + "とほぼ同じ。"
    if m in units:
        _, unit, up, down = units[m]
        return f"{start}{target}より{_number(v, False)}{unit}{up if v > 0 else down}。"
    return f"{start}{target}を{yen(v, False)}{'上回る' if v > 0 else '下回る'}。"


def _family_title(parent):
    metric = parent["key"]["metric"]
    if metric == "landing_fx":
        return "着地見込みに入れた、残りの月の為替の影響"
    return "累計の営業利益と予算の差" if metric == "op" else _METRICS[metric] + "の影響"


def _child_name(parent, child):
    if parent["key"]["metric"] == "op":
        return _METRICS[child["key"]["metric"]]
    if child["key"]["metric"] == "landing_fx":
        return _fx_who(child["key"]["subject"])
    return _subject(child["key"]["subject"])


def _range_text(down, up, worst, best):
    """必ず出す3行目。悪いほう（下振れ）と良いほう（上振れ）の着地と、年間予算との差。良いほうでも届かないときは、それを1文で言う。worst と best は、それぞれの着地 − 年間予算。"""
    level = lambda v: yen(v, v < 0)  # noqa: E731

    against = lambda gap: budget_gap(gap)["text"]  # noqa: E731

    if best <= -_HALF and worst <= best:
        return f"仮の前提を重ねた試算では、下振れ{level(down)}、上振れでも{level(up)}で、{against(best)}。"
    if worst >= _HALF and best >= worst:
        return f"仮の前提を重ねた試算では、下振れでも{level(down)}で、{against(worst)}。上振れなら{level(up)}。"
    return f"仮の前提を重ねた試算では、下振れ{level(down)}で、{against(worst)}。上振れ{level(up)}で、{against(best)}。"


def _rules_text(page, deal, stock):
    """プログラムが必ず出す4行目。着地に入れた2つの差と、弱い所。"""
    def said(card):
        v = card["value"]
        return _METRICS[card["key"]["metric"]] + "は" + ("、ほぼ0" if v.copy_abs() < _HALF else yen(v, True))

    return f"着地見込みのうち、{said(deal)}、{said(stock)}。" + "".join(weak_lines(page))


def must_count(rows):
    """要点のうち、プログラムが必ず出した行の数。残りは、AIが選んだ行か、定型文の行。"""
    return MUST + any(row["rel"] == "差" for row in rows)


def _parts_text(parent, missing, shown):
    def amount(v):
        return yen(v, True)                 # 内訳の額も、ほかの金額と同じ桁・同じ丸め（C3「値の桁」）

    parts = [_child_name(parent, c) + amount(c["value"]) for c in shown[1:]]
    add_missing = missing is not None and missing not in shown
    if add_missing:
        shown.append(missing)
    remainder = _difference(parent["value"], *(c["value"] for c in shown[1:]))
    parts.append(("確認済みのそのほか" if missing else "そのほか") + amount(remainder))
    if add_missing:
        parts.append(_METRICS["unknown"] + amount(missing["value"]))
    return _family_title(parent) + amount(parent["value"]) + "の内訳は、" + "、".join(parts) + "。"


def _other_side(index, first):
    """順位の行に自動で足す、反対側の1位（ほぼ同じ大きさのものは全部）。反対側の1位が、選んだ側の1位より小さければ足さない。"""
    opposite = _ranked(index, first["parent"], not first["value"] < 0)
    if not opposite or opposite[0]["value"].copy_abs() < first["value"].copy_abs():
        return []
    top = opposite[0]["value"].copy_abs()
    return [c for c in opposite if _difference(top, c["value"].copy_abs()) < _HALF]


def _once_text(page, shown):
    """要因の順位に、連結の工場の費用が出たとき、一度だけの分（標準原価の改定）と、除いた額を続ける。仮説は会議資料に出ないため。"""
    plant = next((c for c in shown if c["key"]["metric"] == "plant" and c["key"]["subject"] == "group"), None)
    once = _once(page, plant) if plant else None
    if once is None or once.copy_abs() < _HALF:
        return ""
    rest = _difference(plant["value"], once)
    return f"工場の費用のうち{yen(once, True)}は、標準原価の改定の一時的な影響（除くと" + ("、ほぼ0" if rest.copy_abs() < _HALF else yen(rest, True)) + "）。"


def _rank_text(index, parent, missing, shown):
    first = shown[0]
    negative = first["value"] < 0
    ranked = _ranked(index, parent["id"], negative)
    millions = len(ranked) > 1 and yen(first["value"], False) == yen(ranked[1]["value"], False)

    def amount(c):
        v = c["value"]
        return _number(v, True) + "百万円" if millions and v.copy_abs() >= _SMALL else yen(v, True)

    def item(c):
        return f"{_child_name(parent, c)}（{amount(c)}）"

    factors = parent["key"]["metric"] == "op"
    text = _family_title(parent) + "のうち、"
    if missing:
        text += "確認できた内訳の中では、"
    side, other = ("悪化側", "改善側") if negative else ("改善側", "悪化側")
    noun = "の" if factors or first["key"]["subject"] == "ADJ" else "会社"
    text += f"{side}で一番大きい{noun}は" + "、次は".join(map(item, shown)) + "。"
    tied = _other_side(index, first)
    if tied:
        shown.extend(tied)
        text += other + "では"
        count = len(tied)
        if count == 1:
            text += item(tied[0]) + "。"
        else:
            names = [_child_name(parent, c) for c in tied[:3]]
            if count == 2:
                text += "と".join(names)
            else:
                text += "、".join(names) + ("の" if count == 3 else "など") + f"{count}つ"
            values = ("、".join(map(amount, tied)) if count <= 3
                      else f"1つ{amount(tied[0])}前後")
            text += f"がほぼ同じ大きさ（{values}）。"
    if missing:
        shown.append(missing)
        text += f"ほかに、内訳未確認の差が{amount(missing)}ある。全体の順位は確定していない。"
    return text


def _selection_line(rel, *cards):
    return {"rel": rel, "cards": [c["id"] for c in cards]}


# 必ず出す3行に要るカード（指標、期間、比較相手、名前）。1枚でもなければ、要点を出さない
_NEEDED = (("landing", "year", "budget", "着地見込みと年間予算の差"), ("op", "ytd", "plan", "累計の営業利益と予算の差"),
           ("landing_down", "year", None, "下振れの着地"), ("landing_up", "year", None, "上振れの着地"),
           ("landing_down", "year", "budget", "下振れの着地と年間予算の差"), ("landing_up", "year", "budget", "上振れの着地と年間予算の差"))
# 比べる元の額。初めからなければ、額を書かずに文を作る。異常なカードがあって使えないときは、要点を出さない
_LEVELS = (("op", "ytd", None, "累計の営業利益の実績"), ("landing", "year", None, "着地見込みの額"))


def stopped(page, cards):
    """必ず出す3行を作れない理由。作れるなら空の文字列。要点も承認も、ここで止める。"""
    index = _valid(page, cards)
    for metric, period, compare, name in _NEEDED:
        if not _lookup(index, metric, period, compare):
            return f"「{name}」のカードがないか、異常です"
    broken = bool(abnormal(page, cards))
    for metric, period, compare, name in _LEVELS:
        if broken and not _lookup(index, metric, period, compare):
            return f"「{name}」のカードが異常です"
    counted = page.get("fx") is not None or any((_meaning(c) or ("",))[0] in _FX_CARDS for c in cards)
    if counted and not _lookup(index, "landing_fx", "year", "rate"):
        return "着地に為替を入れているのに、「残りの月の為替」の合計のカードが使えません"
    ruled = page.get("rules") is not None or any((_meaning(c) or ("",))[0] in _RULE_CARDS for c in cards)
    for metric in _RULE_CARDS if ruled else ():
        if not _lookup(index, metric, "year", "before"):
            return f"「{_METRICS[metric]}」のカードがないか、異常です"
    return ""


def lines(page, cards, selection):
    if page["status"]["state"] == "hold":
        return []
    if stopped(page, cards):
        return []
    index = _valid(page, cards)
    landing, op, down, up, worst, best = (_lookup(index, *key[:3]) for key in _NEEDED)
    blocked = _blocked_parents(page, cards, index)
    # 選択後にカードが欠けた場合も、不成立の行を使わない。
    chosen = [
        row for row in selection["lines"]
        if _line_error(index, blocked, row["rel"], row["cards"]) is None
    ]
    paired = {row["cards"][0] for row in chosen if row["rel"] == "次に大きい"}
    compared = set()
    output = []
    ruled = [c for c in (_lookup(index, m, "year", "before") for m in _RULE_CARDS) if c]      # 2枚ともあるか、1枚もないか（stopped で確かめた）
    must = [_selection_line("比較", landing), _selection_line("比較", op), _selection_line("幅", down, up, worst, best), *([_selection_line("差", *ruled)] if ruled else [])]
    for row in [*must, *chosen]:
        rel, ids = row["rel"], row["cards"]
        if rel == "最大" and ids[0] in paired:
            continue
        shown = [index[i] for i in ids]
        if rel == "比較":
            if ids[0] in compared:
                continue
            compared.add(ids[0])
            used = shown.copy()
            metric = shown[0]["key"]["metric"]
            if metric == "landing_fx":
                text = _fx_text(index, blocked, shown[0], shown, used)
            elif metric in _MOVES:
                text = _move_text(shown[0])
            else:
                text = _compare_text(page, index, shown[0], used, not output)
                more = _lookup(index, "carry", "year", None) if len(output) == 1 and metric == "op" else None
                if more:                    # 累計の差が、なぜ年間の差まで広がるか
                    shown.append(more)
                    used.append(more)
                    text += _METRICS["carry"] + "は" + ("、ほぼ0。" if more["value"].copy_abs() < _HALF else yen(more["value"], True) + "。")
        elif rel == "幅":                   # プログラムだけが作る行
            used = [*shown, *(c for c in (_lookup(index, "landing_fx", "year", "rate"),) if c), *ruled]
            text = _range_text(*(c["value"] for c in shown))
        elif rel == "差":                   # プログラムだけが作る行
            used = shown
            text = _rules_text(page, *shown)
        else:
            parent_id = ids[0] if rel == "内訳" else shown[0].get("parent")
            if parent_id not in index or parent_id in blocked:
                continue
            parent = index[parent_id]
            family = [c for c in index.values() if c.get("parent") == parent["id"]]
            used = [parent, *family]
            missing = None
            if parent["key"]["metric"] == "op":
                missing = next((c for c in family if c["key"]["metric"] == "unknown"), None)
            if rel == "内訳":
                text = _parts_text(parent, missing, shown)
            else:
                text = _rank_text(index, parent, missing, shown) + _once_text(page, shown)
        if any(c["state"] == "仮" for c in used):
            text = "仮：" + text
        output.append({"text": text, **_selection_line(rel, *shown)})
    # 為替の注：使ったレートは最初の為替の行に1回だけ。締めた月の為替と並んだら、残りの月の為替の最初の行に、別の額だと書く
    kinds = [{index[i]["key"]["metric"] for i in row["cards"]} for row in output]
    for row in [r for r, k in zip(output, kinds) if k & _FX_CARDS][:1]:
        row["text"] += _rate_note(page)
    if any("fx" in k for k in kinds):
        for row in [r for r, k in zip(output, kinds) if "landing_fx" in k][:1]:
            row["text"] += "要因の「締めた月の為替」とは、期間も範囲も違う別の額。"
    return output


def fixed(page, cards):
    if page["status"]["state"] == "hold":
        return []
    index = _valid(page, cards)
    op = _lookup(index, "op", "ytd", "plan")
    if not op:
        return []
    rows = []
    blocked = _blocked_parents(page, cards, index)
    factors = _ranked(index, op["id"], True, blocked)
    if _clear(factors, 1):
        if _clear(factors, 2):
            rows.append(_selection_line("次に大きい", *factors[:2]))
        else:
            rows.append(_selection_line("最大", factors[0]))
        leader = factors[0]["id"]
        companies = _ranked(index, leader, True, blocked)
        if _clear(companies, 1):
            rows.append(_selection_line("最大", companies[0]))
    prior = _lookup(index, "op", "ytd", "prior")
    talks = next((c for c in index.values() if c["key"]["metric"] == "talks"
                  and c["key"]["compare"] is not None), None)
    for c in (talks, prior, _lookup(index, "landing_fx", "year", "rate")):      # 入りきらない月は後ろからノートへ回るので、打ち手を先に置く
        if c:
            rows.append(_selection_line("比較", c))
    return lines(page, cards, {"lines": rows})
