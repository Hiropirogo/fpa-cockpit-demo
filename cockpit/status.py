"""提出データの欠けと食い違いを調べる。

あいまい：submission の year が y と違うときの扱いは書かれていない。
  → y 年度の記録はないとみなし、必要な記録をすべて未提出にする（year がなければ y とみなす）。
あいまい：state が value でも zero でもないとき。→ 「未提出」とする。
あいまい：state が zero で value の鍵がないとき。→ ゼロとみなす（鍵があれば数かどうかも調べる）。
あいまい：state が value なのに value の鍵がない、または記録に op がないとき。
  → 数でないので ValueError（op は合計を確かめる記録だけ）。
あいまい：内訳がゼロの予定なのに value のとき。→ 11勘定と同じく合格とし、notice に入れる。
あいまい：affects.landing の「未提出」に内訳を含むか。→ 含まない（11勘定だけ）。
"""
import math

ENTITIES = ("1000", "2000", "3000", "4000", "CONS")
OP = ("REV_EXT", "REV_IC", "REV_DED", "C_STD", "C_VAR", "C_MFG",
      "S_PERS", "S_DEP", "S_FRT", "S_WAR", "S_OTH")
DETAIL = ("D_PPV", "D_VAROTH", "D_MPERS", "D_MDEP", "D_MEXP", "D_MALLOC", "D_MFLOW")
FACTORS = ("price", "volume", "fx", "material", "plant", "sga", "other")
TOLERANCE = 0.01


def _number(value, where):
    """数でなければ ValueError。"""
    ok = isinstance(value, (int, float)) and not isinstance(value, bool)
    if ok:
        try:
            ok = math.isfinite(value)
        except OverflowError:
            ok = False
    if not ok:
        raise ValueError(f"値が数ではありません: {where}")
    return value


def _zero_expected(entity, period, version, account):
    """ゼロの予定なら True。"""
    if account in DETAIL:
        return version == "PLN" and account in ("D_PPV", "D_VAROTH")
    if account == "REV_IC":
        return entity in ("2000", "4000", "CONS")      # 連結は消去後なので、いつも0
    if account in ("REV_DED", "C_VAR"):
        # 実績を入れた月か
        actual = version == "ACT" or (
            version.startswith("FCQ") and period <= 3 * int(version[3:]))
        if account == "C_VAR":
            return not actual
        return not (actual and period % 3 == 0)
    return False


def _index(submission):
    """記録を鍵で引けるようにする。重複は ValueError。"""
    index = {}
    for record in submission["records"]:
        key = (record["entity"], record["period"], record["version"])
        if key in index:
            raise ValueError(f"同じ記録が2つあります: {key}")
        index[key] = record
    return index


def check(submission, y, n):
    index = _index(submission)
    if submission.get("year", y) != y:
        index = {}

    official = f"FCQ{n // 3}" if n in (3, 6, 9) else None
    needed = [("ACT", p) for p in range(1, n + 1)]
    needed += [("PLN", p) for p in range(1, 13)]
    if official:
        needed += [(official, p) for p in range(1, 13)]

    missing, mismatch, notice, detail_missing = [], [], [], []

    for entity in ENTITIES:
        for version, period in needed:
            record = index.get((entity, period, version))
            accounts = (record.get("accounts") or {}) if record is not None else {}
            watch_detail = version in ("ACT", "PLN") and period <= n
            values = []  # そろった11勘定の値

            for account in OP + (DETAIL if watch_detail else ()):
                is_op = account in OP
                item = {"entity": entity, "period": period,
                        "version": version, "account": account}
                cell = accounts.get(account) or {}
                state = cell.get("state")
                if state == "value" or "value" in cell:
                    _number(cell.get("value"), (entity, period, version, account))

                zero_ok = _zero_expected(entity, period, version, account)
                if state == "value":
                    if zero_ok:
                        notice.append(item)
                    if is_op:
                        values.append(cell["value"])
                elif state == "zero" and zero_ok and cell.get("value", 0) == 0:
                    if is_op:
                        values.append(0.0)
                else:
                    # zero なのに 0 でない値もここ
                    (missing if is_op else detail_missing).append(item)

            if len(values) == len(OP):
                op = _number(record.get("op"), (entity, period, version, "op"))
                diff = math.fsum(values) - op
                if abs(diff) > TOLERANCE:
                    mismatch.append({"entity": entity, "period": period,
                                     "version": version, "diff": diff})

    def order(item):
        return (item["entity"], item["period"], item["version"], item.get("account", ""))

    for items in (missing, mismatch, notice, detail_missing):
        items.sort(key=order)

    hold = any(m["version"] != official for m in missing)
    landing = hold or any(m["version"] != official for m in mismatch)

    if landing:
        factors = list(FACTORS)
    else:
        hit = set()
        for m in detail_missing:
            hit.add("material" if m["account"] == "D_PPV" else "plant")
            hit.add("other")
        factors = [f for f in FACTORS if f in hit]

    if hold:
        state = "hold"
    elif missing or mismatch or detail_missing:
        state = "provisional"
    else:
        state = "ok"

    return {
        "state": state,
        "missing": missing,
        "mismatch": mismatch,
        "notice": notice,
        "detail_missing": detail_missing,
        "affects": {
            "landing": landing,
            "official": bool(official) and (landing or bool(missing) or bool(mismatch)),
            "factors": factors,
        },
    }


def hold_rates(state, rates):
    """着地に要るレートか通貨が1つでも足りない・おかしいとき（fx.missing_rates の並びが空でないとき）は、勘定の欠けと同じ保留にする。"""
    if not rates:
        return {**state, "rates": []}
    return {**state, "state": "hold", "rates": list(rates), "affects": {"landing": True, "official": True, "factors": list(FACTORS)}}
