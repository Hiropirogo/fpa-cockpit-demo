"""元の仕訳・予算の明細・連結の結果から「提出の記録」を作る。表示用のデータ（parts.json）は読まない。

使い方：python make_record.py dataフォルダ 出力.json　（pandas と pyarrow が要る。data は scripts/build.py が作る）
行のない勘定を「ゼロ」と認めるのは、次がそろった会社・期だけ。そろわなければ、記録に入れない（未提出になる）。
  実績：子会社の提出が受理され、その期の仕訳の貸借が一致している　　予算・見通し：その版の明細がその期にある
各社の営業利益は、勘定ごとの合計とは別に、勘定番号の先頭2桁で直接集計する。連結の実績の営業利益は、連結処理が別に出した年間の額（op_bridge）と一致するかを確かめる。
ほかに照合用として、外部売上の数量と円を取引先・製品ごと（items）、製品の付かない外部売上（loose）、標準原価の改定（revision、費用がプラス）、連結の売掛金の期末残高（ar）も入れる。
知らない勘定が1つでもあれば止める。
"""
from collections import defaultdict
import json
from pathlib import Path
import sys

import pandas as pd

OP = ("REV_EXT", "REV_IC", "REV_DED", "C_STD", "C_VAR", "C_MFG", "S_PERS", "S_DEP", "S_FRT", "S_WAR", "S_OTH")
DETAIL = ("D_PPV", "D_VAROTH", "D_MPERS", "D_MDEP", "D_MEXP", "D_MALLOC", "D_MFLOW")
OPERATING = {"41", "50", "51", "60", "61", "62", "63", "94"}      # 営業利益に入る勘定の先頭2桁（71〜73営業外・特別、81税金は入れない）
KNOWN = OPERATING | {"11", "12", "13", "15", "16", "17", "19", "21", "22", "31", "32", "33", "71", "72", "73", "81"}
ENTITIES, YEARS = ("1000", "2000", "3000", "4000"), (2023, 2024, 2025)


def account(a: str, area: str):
    """勘定番号と機能領域 → 11の勘定と、その内訳。"""
    head = a[:2]
    if head == "41":
        return ("REV_IC" if a == "41002000" else "REV_DED" if a == "41100000" else "REV_EXT"), None
    if a in ("50000000", "50100000"):
        return "C_STD", None
    if head == "50":
        return "C_VAR", "D_PPV" if a[:4] == "5020" else "D_VAROTH"
    if head == "51" or area == "YB20":
        kind = {"60": "D_MPERS", "61": "D_MDEP", "94": "D_MALLOC"}.get(head)
        return "C_MFG", kind or ("D_MFLOW" if head == "51" and a != "51100000" else "D_MEXP")
    return {"60": "S_PERS", "61": "S_DEP"}.get(head) or {"63000000": "S_FRT", "63500000": "S_WAR"}.get(a, "S_OTH"), None


def read(path: Path, version_column=None) -> pd.DataFrame:
    keep = ["RBUKRS", "GJAHR", "POPER", "RACCT", "RFAREA", "HSL", "KSL", "MSL", "MATNR", "KUNNR"] + ([version_column] if version_column else [])
    x = pd.read_parquet(path, columns=keep)
    x = x[x["POPER"].astype(str) != "000"]
    return x.assign(y=x["GJAHR"].astype(int), p=x["POPER"].astype(int).clip(upper=12), a=x["RACCT"].astype(str).str[-8:],
                    area=x["RFAREA"].fillna(""), v=x[version_column] if version_column else "ACT")


def main(folder: Path) -> dict:
    ledger, plan = read(folder / "etl" / "ACDOCA.parquet"), read(folder / "etl" / "ACDOCP.parquet", "CATEGORY")
    for x in (ledger, plan):
        strange = sorted(set(x["a"][~x["a"].str[:2].isin(KNOWN)]))
        if strange:
            raise ValueError(f"区分を決めていない勘定があります：{strange[:10]}")
    check = pd.read_parquet(folder / "consol" / "submission_check.parquet")
    check = check.sort_values("VER").groupby(["RBUKRS", "GFY", "P"]).tail(1)      # 出し直しがあれば、最新の版だけを見る
    accepted = {(str(r.RBUKRS), int(r.GFY), int(r.P)) for r in check.itertuples() if bool(r.ACCEPT) and bool(r.CHK_OK)}
    balance = ledger.groupby(["RBUKRS", "y", "p"])["HSL"].sum().abs()
    proved = {(*k, "ACT") for k, v in balance.items() if v < 0.01 and k in accepted}
    proved |= {(b, y, p, v) for b, y, p, v in plan.groupby(["RBUKRS", "y", "p", "v"]).size().index}
    values, op = defaultdict(lambda: defaultdict(float)), defaultdict(float)
    for x in (ledger, plan):
        x = x[x["a"].str[:2].isin(OPERATING)]
        for (b, y, p, v, a, area), amount in x.groupby(["RBUKRS", "y", "p", "v", "a", "area"])["KSL"].sum().items():
            for name in account(a, area):
                if name:
                    values[b, y, p, v][name] -= amount / 1e6
        for k, amount in x.groupby(["RBUKRS", "y", "p", "v"])["KSL"].sum().items():
            op[k] -= amount / 1e6
    # 連結の実績は連結処理の結果。連結の予算・見通しは4社の合計から、グループ内売上を標準原価と相殺する
    for r in pd.read_parquet(folder / "consol" / "cons_pl.parquet").itertuples():
        name, _, part = r.GACC.partition(":")
        if name not in OP + ("NOE", "NOI", "TAX") or (part and name in OP and part not in DETAIL):
            raise ValueError(f"区分を決めていない連結の損益があります：{r.GACC}")
        if name in OP:
            k = ("CONS", int(r.GFY), int(r.P), "ACT")
            op[k] -= r.JPY / 1e6
            for n in (name, part):
                if n:
                    values[k][n] -= r.JPY / 1e6
    yearly = pd.read_parquet(folder / "consol" / "op_bridge.parquet").set_index("GFY")["連結営業利益"] / 1e6
    for y in YEARS:
        gap = sum(op["CONS", y, p, "ACT"] for p in range(1, 13)) - float(yearly[y])
        if not abs(gap) <= 0.01:
            raise ValueError(f"連結の営業利益が、連結処理の集計と違います：{y}年度（差 {gap:.3f} 百万円）")
        for p in range(1, 13):
            if all((e, y, p, "ACT") in proved for e in ENTITIES) and ("CONS", y, p, "ACT") in values:
                proved.add(("CONS", y, p, "ACT"))
            for v in ("PLN", "FCQ1", "FCQ2", "FCQ3"):
                if all((e, y, p, v) in proved for e in ENTITIES):
                    k = ("CONS", y, p, v)
                    proved.add(k)
                    for e in ENTITIES:
                        op[k] += op[e, y, p, v]
                        for n, amount in values[e, y, p, v].items():
                            values[k]["C_STD" if n == "REV_IC" else n] += amount
    items, loose = {}, {}
    revision = ledger[ledger["a"] == "50220000"].groupby(["RBUKRS", "y", "p"])["KSL"].sum() / 1e6
    for x in (ledger, plan[plan["v"] == "PLN"]):
        x = x[(x["a"].str[:2] == "41") & ~x["a"].isin(["41002000", "41100000"])]
        x = x.assign(q=x["MSL"].astype(float).fillna(0.0), c=x["KUNNR"].fillna("").astype(str).str[-6:], m=x["MATNR"].fillna("").astype(str).str[-8:])
        for (b, y, p, v), s in x[x["m"] == ""].groupby(["RBUKRS", "y", "p", "v"])["KSL"].sum().items():
            loose[b, y, p, v] = -s / 1e6
        for (b, y, p, v, c, m), s in x[x["m"] != ""].groupby(["RBUKRS", "y", "p", "v", "c", "m"])[["q", "KSL"]].sum().iterrows():
            items[b, y, p, v, c, m] = [round(-s["q"], 3), round(-s["KSL"] / 1e6, 6)]
    bs = pd.read_parquet(folder / "consol" / "cons_bs.parquet")
    ar = bs[bs["GACC"].str.startswith("A121")].groupby(["GFY", "P"])["JPY"].sum() / 1e6
    out = {}
    for y in YEARS:
        rows = []
        for v in ("ACT", "PLN", "FCQ1", "FCQ2", "FCQ3"):
            for e in (*ENTITIES, "CONS"):
                for p in range(1, 13):
                    if (e, y, p, v) not in proved:
                        continue
                    got = values[e, y, p, v]
                    names = OP + (DETAIL if v in ("ACT", "PLN") else ())
                    rows.append({"entity": e, "period": p, "version": v, "op": op[e, y, p, v],
                                 "accounts": {n: {"state": "value", "value": got[n]} if abs(got.get(n, 0.0)) >= 0.0005 else {"state": "zero", "value": 0.0} for n in names}})
        out[y] = {"year": y, "records": rows, "items": [[b, p, v, c, m, *amounts] for (b, yy, p, v, c, m), amounts in sorted(items.items()) if yy == y],
                  "loose": [[b, p, v, amount] for (b, yy, p, v), amount in sorted(loose.items()) if yy == y],
                  "revision": [[b, p, float(amount)] for (b, yy, p), amount in revision.items() if yy == y],
                  "ar": {str(p): float(value) for (yy, p), value in ar.items() if yy == y and p > 0}}
    return out


if __name__ == "__main__":
    result = main(Path(sys.argv[1]))
    Path(sys.argv[2]).write_text(json.dumps(result, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print({y: len(r["records"]) for y, r in result.items()})
