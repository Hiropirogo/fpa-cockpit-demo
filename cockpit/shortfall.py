"""売価の不足額を、予算のレートと見通しのレートの2通りで出す（付録F6）。金額は百万円で、丸めない。

計算の土台は、交渉の試算（talks）の「残りの月に続く不足」。式は写さず、製品・期ごとの額をそのまま使う。取引先ごとの合計は talks.parts の3番目と同じ。
プラスは不足、マイナスはもらいすぎ。値引・リベートの割合と、取り戻す割合は掛けない。"""
from __future__ import annotations

import math
from collections import defaultdict

ZERO = 1e-9          # 百万円。0.001円。小数の計算の端数を「不足あり」にしないための幅


def _currency(model, e: str, customer: str, item: str) -> str:
    """明細の取引の通貨。表に「会社|取引先|製品」の指定があればその通貨、なければ取引先の通貨（今のデータはこちらだけ）。"""
    return (getattr(model, "table", None) or {}).get(f"{e}|{customer}|{item}") or model.tx(e, customer)


def by_month(data: dict, y: int, n: int, model) -> dict:
    """不足の内訳。{(会社, 取引先): [{"period": 期, "currency": 取引の通貨, "budget": 予算のレートの円, "ratio": 見通し ÷ 予算のレート, "outlook": 見通しのレートの円}]}。
    製品ごとに通貨が違えば、同じ期でも通貨ごとに分ける。符号のままで、合計は two_rates の "budget"・"outlook" と同じ額になる（two_rates はこれを足したもの）。これから交渉できる月がなければ、空の一覧。"""
    import talks

    out = {}
    for (e, c), items in talks._shortage(data, y, n).items():      # 予算のある製品だけ。締めた月より後の実績は、どこにも使わない
        cells = defaultdict(list)
        for _, months, item in items:
            currency = _currency(model, e, c, item)
            for p, v in months.items():
                cells[p, currency].append(v)
        out[e, c] = rows = []
        for (p, currency), v in sorted(cells.items()):
            ratio, budget = 1.0 if currency == "JPY" else model.F(e, currency, True, 0.0, p) / model.B(e, currency), math.fsum(v)
            rows.append({"period": p, "currency": currency, "budget": budget, "ratio": ratio, "outlook": budget * ratio})
    return out


def two_rates(data: dict, y: int, n: int, model) -> dict:
    """取引先ごとの正味の不足を、2通りのレートで出す。model は y 年度・n か月締めの fx.Model。

    返す値（受け渡しの表の rules.shortfall）：{"budget", "outlook"（不足がプラスの取引先だけの合計）,
    "rows": [{"entity", "customer", "budget", "outlook"（符号つきの正味）, "differs"}],
    "differs"（結論が変わる取引先の数）, "outlook_only": [[会社, 取引先]]}"""
    months = by_month(data, y, n, model)
    budget, outlook = ({key: math.fsum(r[k] for r in lines) for key, lines in months.items()} for k in ("budget", "outlook"))      # 符号のまま足す。先に0で切らない
    rows = [{"entity": e, "customer": c, "budget": budget[e, c], "outlook": outlook[e, c],
             "differs": (budget[e, c] > ZERO) != (outlook[e, c] > ZERO)} for e, c in sorted(budget)]
    return {"budget": math.fsum(r["budget"] for r in rows if r["budget"] > ZERO),
            "outlook": math.fsum(r["outlook"] for r in rows if r["outlook"] > ZERO),
            "rows": rows,
            "differs": sum(r["differs"] for r in rows),
            "outlook_only": [[r["entity"], r["customer"]] for r in rows if r["differs"] and r["outlook"] > ZERO]}
