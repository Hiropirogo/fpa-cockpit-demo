"""元データの入口の検査。計算に使う表に、知らない会社番号・年度・期・版・項目があれば、計算を始めずに止まる。

番号や項目名が1文字違うだけで、その行が黙って集計から外れ、正しく見える別の数字になるのを防ぐ。推測で振り替えることはしない。
行ごとの検査に通っても、元の仕訳と照合したときのデータと1文字でも違えば止まる（表ごとの指紋を fingerprint.json に残してある）。

データを新しくしたとき：make_record.py で提出の記録を作り直し、照合に通ったことを確かめてから、指紋を作り直す。
  python cockpit/intake.py demo/snapshots/parts.json"""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import sys

MARKS = Path(__file__).resolve().parent / "fingerprint.json"

COMPANIES = ("1000", "2000", "3000", "4000")
WITH_GROUP = (*COMPANIES, "CONS")
MATERIALS = ("mat_ALUMINUM", "mat_COPPER", "mat_CPI", "mat_RESIN", "mat_RUBBER", "mat_SEMICON", "mat_STEEL")
ACCOUNTS = ("C_MFG", "C_STD", "C_VAR", "D_MALLOC", "D_MDEP", "D_MEXP", "D_MFLOW", "D_MPERS", "D_PPV", "D_VAROTH", "NOE", "NOI", "REV_DED", "REV_EXT", "REV_IC", "REV_PFX",
            "S_DEP", "S_FRT", "S_OTH", "S_PERS", "S_WAR", "TAX")
BALANCES = ("A111", "A121", "A131", "A141", "A151", "A211", "A221", "A231", "E11", "E21", "E31", "E41", "L111", "L121", "L131", "L141", "L151", "L211", "L221")
# 表の名前: (1行の長さ, 会社か通貨, 決まった項目の位置と中身, 同じ行とみなす列の数, 数字が始まる列)
TABLES = {
    "pl": (6, WITH_GROUP, {3: ("ACT", "PLN", "FCQ1", "FCQ2", "FCQ3"), 4: ACCOUNTS}, 5, 5),
    "bs": (5, WITH_GROUP, {3: BALANCES}, 4, 4),
    "costvar": (5, COMPANIES, {3: ("製造差異", "標準原価改定", "棚卸減耗・評価損", "購入価格差異")}, 4, 4),
    "pvm": (11, COMPANIES, {5: ("ACT", "PLN")}, 6, 6),
    "scen_m": (5, COMPANIES, {3: (*MATERIALS, "mat_total", "op_local", "frt_war", "pers", "usd_sales")}, 4, 4),
    "fx_m": (4, ("USD", "CNY"), {}, 3, 3),
}


class DataError(ValueError):
    """元データに、計算してはいけない誤りがある。"""


def _row(name, row, years, data) -> str | None:
    size, who, fixed, _, first = TABLES[name]
    if not isinstance(row, list) or len(row) != size:
        return "列の数が違う"
    if row[0] not in who:
        return f"知らない{'通貨' if name == 'fx_m' else '会社番号'}「{row[0]}」"
    if type(row[1]) is not int or row[1] not in years:
        return f"知らない年度「{row[1]}」"
    if type(row[2]) is not int or not 1 <= row[2] <= 12:
        return f"知らない期「{row[2]}」"
    for place, allowed in fixed.items():
        if row[place] not in allowed:
            return f"知らない項目「{row[place]}」"
    if name == "pvm" and (row[3] not in data["matname"] or row[4] not in data["custname"]):
        return f"一覧にない製品か取引先「{row[3]}・{row[4]}」"
    if not all(type(v) in (int, float) and math.isfinite(v) for v in row[first:]):
        return "数でない値"
    if name == "scen_m" and (row[3] in MATERIALS or row[3] == "mat_total") and row[4] < 0:
        return "材料の使用額がマイナス"
    if name == "pvm" and not _sign(row[6]) == _sign(row[7]) == _sign(row[8]) == _sign(row[9]) == _sign(row[10]):
        return "数量・売上・原価の、プラスとマイナスとゼロが食い違う"
    return None


def _sign(v) -> int:
    return (v > 0) - (v < 0)


def problems(data: dict) -> list[str]:
    """見つかった誤りの一覧（表の名前、行の番号、理由）。"""
    out, years = [], set(data["meta"]["gfys"])
    for name, (_, _, _, same, _) in TABLES.items():
        seen = set()
        for i, row in enumerate(data[name]):
            why = _row(name, row, years, data)
            if why is None:
                key = tuple(row[:same])
                why = "同じ行が2つある" if key in seen else None
                seen.add(key)
            if why:
                out.append(f"表 {name} の{i + 1}行目：{why}")
    if out:
        return out
    months, used, total = {}, {}, {}
    for entity, year, period, item, value in data["scen_m"]:
        months.setdefault((entity, item), set()).add((year, period))
        if item in MATERIALS:
            used.setdefault((entity, year, period), []).append(value)
        elif item == "mat_total":
            total[entity, year, period] = value
    whole = sorted({(r[1], r[2]) for r in data["pl"] if r[0] == "CONS" and r[3] == "ACT"})        # 連結の実績がある月。材料の表からは作らない
    for (entity, item), have in sorted(months.items()):         # 一度出てきた項目は、最後の月まで毎月ある
        for year, period in whole:
            if (year, period) > min(have) and (year, period) not in have:
                out.append(f"表 scen_m の {entity}・{year}年度・第{period}期：{item} の行がない")
    for key in sorted((entity, *month) for entity in COMPANIES for month in whole):
        if key not in total:
            out.append(f"表 scen_m の {key[0]}・{key[1]}年度・第{key[2]}期：材料の合計の行がない")
    for key in sorted(used):                                    # 合計には、7区分のほかの材料も入る
        if key not in total or math.fsum(used[key]) > total[key] + 0.01:
            out.append(f"表 scen_m の {key[0]}・{key[1]}年度・第{key[2]}期：材料7区分の合計が、材料の合計より大きい")
    return out


def marks(data: dict) -> dict:
    """表ごとの指紋（SHA-256）。行の順番が違うだけなら同じになる。"""
    return {name: hashlib.sha256("\n".join(sorted(json.dumps(row, ensure_ascii=False) for row in data[name])).encode("utf-8", "backslashreplace")).hexdigest() for name in TABLES}


def check(data: dict) -> None:
    found = problems(data)
    if not found:
        try:
            known = json.loads(MARKS.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            known = {}
        now = marks(data)
        found = [f"表 {name}：元の仕訳と照合したときのデータと違う" for name in TABLES if known.get(name) != now[name]]
    if found:
        raise DataError("元データに誤りがあるため、計算していません。" + "／".join(found[:5]) + (f"／ほか{len(found) - 5}件" if len(found) > 5 else ""))


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")      # 出せない文字がある端末でも、終わったあとの知らせで落ちない（終わったのに失敗に見えるのを防ぐ）
    source = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8-sig"))
    wrong = problems(source)
    if wrong:
        raise SystemExit("指紋を作っていません。" + "／".join(wrong[:5]))
    MARKS.write_text(json.dumps(marks(source), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"指紋を作りました：{MARKS}")
