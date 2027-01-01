"""今月の要点。承認が有効ならAIが選んだ文、そうでなければ定型文を返す（設計書 付録C6）。"""
from __future__ import annotations

import datetime
import hashlib
import html
import json
import re
from pathlib import Path

import hypotheses
import narrative
from approvers import APPROVERS

HERE = Path(__file__).resolve().parent
RULES = ("narrative.py", "hypotheses.py", "points.py", "facts.py", "approvers.py")      # 対応表・文の型・検査の決まり・仮説の一覧
FIXED = "定型文（AIは使っていない）"
AI_LOG, APPROVAL_LOG = "_AIの履歴.jsonl", "_承認の履歴.jsonl"      # 要点の記録の名前のあとに付ける。記録と同じフォルダに置く


def _rules_for_text(page: dict) -> dict:
    """会計の決まり（契約リベートとグループ内の在庫）の、弱い所の印と、過去の外れが大きくなったか（up・down・same。分からなければ None）。章がなければ空。"""
    rules = page.get("rules")
    if not rules:
        return {}
    before, after = (((rules.get("misses") or {}).get(k) or {}).get("all") for k in ("before", "after"))
    more = None if before is None or after is None else after - before
    return {"rules": {"weak": rules.get("weak"), "miss": None if more is None else "same" if abs(more) < 0.05 else "up" if more > 0 else "down"}}


def _flow(page: dict) -> dict:
    """固定費の回収の差（計算ずみ）。会社ごとと、連結。出していない締めでは空。"""
    baked = (page.get("ro") or {}).get("baked") or {}
    return {"group": baked["total"], **baked["by"]} if baked else {}


def _rebate(page: dict) -> dict:
    """売価の差のうち、値引・リベートの分。会社ごとと、連結。planned は、予算に値引・リベートが入っているか。"""
    by, whole = page["derived"].get("rebate"), page["derived"].get("rebate_total")
    return {"planned": page["meta"].get("rebate_planned") is not False, "group": whole, **by} if by and whole is not None else {}


def page_for_text(page: dict) -> dict:
    """文づくりに渡す分だけを取り出す。"""
    rates = list(((page.get("fx_in") or {}).get("rates") or {}).values())      # 着地に使った見通しのレート。月は、市場の値がある通貨の月
    months, kinds = {tuple(x["month"]) for x in rates if not x["estimated"]}, {x["source"] for x in rates}
    fx = {"month": list(*months) if len(months) == 1 else None, "source": kinds.pop() if len(kinds) == 1 else "mixed", "estimated": any(x["estimated"] for x in rates)} if rates else None
    out = {"fx": fx, "meta": {k: page["meta"][k] for k in ("year", "closed_months")}, "status": {"state": page["status"]["state"]}}
    if page["status"]["state"] == "hold":
        return {**out, "customers": [], "short_after": 0.0, "base_gap": 0.0, "recover": 0.0, "unsent": [], "once": {}}
    return {**out, **_rules_for_text(page), "customers": sorted({r[1] for r in page["drill"]["customer"]}), "short_after": page["talks"]["short_after"], "recover": page["talks"]["recover"], "unsent": [f["key"] for f in page["factors"] if f["total"] is None], "base_gap": page["talks"]["landing_before"] - page["bridge"]["budget"]["基本"]["budget"],
            "once": {"group": page["once"]["total"], **page["once"]["by"]}, "flow": _flow(page), "rebate": _rebate(page)}


def names_ok(page: dict) -> bool:
    """会社の番号と名前が、文づくりの対応表と同じか。違えば、画面と要点で別の会社を指してしまう。"""
    return not page["meta"].get("entities_fixed") and all(page["meta"]["entities"].get(k) == narrative._SUBJECT_NAMES[k] for k in ("1000", "2000", "3000", "4000"))


def _draft_ok(record: dict) -> bool:
    """まだ承認していない記録の形。"""
    kinds = {"close": list, "data": str, "selection": dict, "shown": dict, "stamp": str, "answers": list, "reasons": list, "version": str, "model": str}
    if not kinds.keys() | {"approval"} <= record.keys() or not all(isinstance(record[k], t) and record[k] for k, t in kinds.items()):
        return False
    rows = lambda x, keys: isinstance(x, list) and all(isinstance(r, dict) and all(isinstance(r.get(k), str) and r[k] for k in keys) for r in x)  # noqa: E731
    ids = lambda x: isinstance(x, list) and x and all(isinstance(i, str) and i for i in x)  # noqa: E731
    pick, shown = record["selection"], record["shown"]
    return (len(record["close"]) == 2 and all(type(x) is int for x in record["close"]) and all(len(record[k]) == 64 and not set(record[k]) - set("0123456789abcdef") for k in ("stamp", "data"))
            and narrative._shape_ok(pick) and rows(shown.get("lines"), {"text"}) and all(ids(x.get("cards")) for x in shown["lines"]) and rows(shown.get("hypotheses"), {"text"})
            and 1 <= len(pick["lines"]) <= 5 and len(pick["hypotheses"]) <= 3 and len(shown["lines"]) >= narrative.MUST and all(isinstance(x, list) and all(isinstance(r, dict) and isinstance(r.get("code"), str) and isinstance(r.get("at"), str) for r in x) for x in record["reasons"]) and 1 <= len(record["answers"]) <= 2
            and len(record["answers"]) == len(record["reasons"]) and all(isinstance(x, str) for x in record["answers"]) and all(isinstance(x, list) for x in record["reasons"]))


def read_record(path) -> dict | None:
    """要点の記録を読む。なければ None。壊れていて読めなければ、形の違う記録として返す（業績の画面は止めず、理由を出して定型文にする）。"""
    path = Path(path)
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8-sig"))      # 先頭の印（BOM）は、あってもなくても同じ中身
        return value if isinstance(value, dict) else {"壊れた記録": True}
    except (OSError, ValueError, RecursionError):
        return {"壊れた記録": True}


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def bundle(page: dict, cards: list, record: dict) -> dict:
    """承認の一式。画面に出す文の全部と、選んだAIの名前・指示文の版を含む。"""
    text, selection = page_for_text(page), record["selection"]
    shown = narrative.hypothesis_lines(text, cards, selection) if hypotheses.APPROVED_BY else []
    source = lambda name: (HERE / name).read_bytes().replace(b"\r\n", b"\n")  # noqa: E731  改行の形（Windows の CRLF）だけの違いでは、印を変えない
    return {"page": text, "close": page["meta"]["close_label"], "cards": [{k: c.get(k, "なし") for k in ("id", "key", "parent", "value", "unit", "state")} if isinstance(c, dict) else "辞書でない" for c in cards],
            "rules": {name: hashlib.sha256(source(name)).hexdigest() for name in RULES}, "selection": selection, "made": {k: record.get(k) for k in ("version", "model")},
            "lines": narrative.lines(text, cards, selection), "hypotheses": shown}


def _valid(approval) -> bool:
    """承認の記録の形：印は64けたの16進、承認した人は表にある番号、日付は実在する、今日までの日。"""
    if not isinstance(approval, dict) or set(approval) != {"stamp", "by", "at"} or not all(isinstance(v, str) for v in approval.values()):
        return False
    if len(approval["stamp"]) != 64 or set(approval["stamp"]) - set("0123456789abcdef") or approval["by"] not in APPROVERS:
        return False
    try:
        day = datetime.date.fromisoformat(approval["at"])
        return day.isoformat() == approval["at"] and day <= (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=14)).date()      # 未来の日は受け付けない。時差の進んだ場所で承認した日付もあるので、世界で一番進んだ場所の今日まで
    except ValueError:
        return False


def same_data(record: dict, text: dict, cards: list) -> bool:
    """AIに選ばせたときの数字と、いまの数字が同じか。"""
    return record.get("data") == digest([text, cards])


def audit(record: dict) -> bool:
    """承認の経緯が後から追えるか：AIの最後の返事が、検査に合格し、選んだ内容と同じか。"""
    answers, reasons = record.get("answers"), record.get("reasons")
    if not (isinstance(answers, list) and isinstance(reasons, list) and 1 <= len(answers) == len(reasons) <= 2 and isinstance(answers[-1], str)):
        return False
    if reasons[-1] != [] or not all(isinstance(record.get(k), str) and record[k] for k in ("version", "model")):
        return False
    try:
        return json.loads(answers[-1], parse_constant=narrative._reject_constant, object_pairs_hook=narrative._object) == record.get("selection")
    except ValueError:
        return False


def history_ok(record: dict, text: dict, cards: list) -> bool:
    """AIの返事を全部もう一度検査し、残してある結果と同じか。2回目があるのは、1回目に返事があって不合格だったときだけ。"""
    if not audit(record):
        return False
    for i, (answer, reasons) in enumerate(zip(record["answers"], record["reasons"])):
        if not isinstance(answer, str) or not answer.strip():
            return False                    # 返事がなければ、そこで終わる決まり（やり直しも合格もない）
        if narrative.check(text, cards, answer) != reasons or bool(reasons) != (i < len(record["answers"]) - 1):
            return False
    return True


def beside(path, name: str) -> Path:
    return Path(path).with_name(Path(path).name + name)


def _hex(value, size: int) -> bool:
    return isinstance(value, str) and len(value) == size and not set(value) - set("0123456789abcdef")


def marked(row: dict) -> dict:
    """履歴の行に、行の印（mark）を付ける。日時を含む全部の項目から作るので、1つでも書き換わると合わなくなる。"""
    body = {k: v for k, v in row.items() if k != "mark"}
    return {**body, "mark": digest(body)}


def _row_fault(row) -> str:
    """どちらの履歴にも共通の形：操作の番号、日時、通し番号（seq。2つの履歴を通した、確定した順番）、行の印。前の形の行には、通し番号も行の印もない。"""
    if not isinstance(row, dict):
        return "項目の並びでない"
    try:
        json.dumps(row, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except ValueError:                      # 記録に写すと、保存できない
        return "保存できない文字か数がある"
    if ("seq" in row) != ("mark" in row) or "mark" in row and row != marked(row):
        return "行の印が合わない（あとから書き換わっている）"
    if not _hex(row.get("run"), 32):
        return "操作の番号の形が違う"
    try:
        if not datetime.datetime.fromisoformat(row["at"]).tzinfo:
            return "日時に時差がない"
    except (KeyError, TypeError, ValueError):
        return "日時の形が違う"
    return "通し番号の形が違う" if "seq" in row and not (type(row["seq"]) is int and row["seq"] >= 1) else ""


def _ai_fault(row) -> str:
    """AIの履歴の1行の形。正しければ空の文字列。"""
    why = _row_fault(row)
    if why:
        return why
    if "dropped" in row:                    # 使わないことにした操作の行
        return "" if row["dropped"] is True and "done" not in row else "取りやめの印の形が違う"
    if type(row.get("done")) is not bool:
        return "終わりの印の形が違う"
    close, answers, reasons, pick = row.get("close"), row.get("answers"), row.get("reasons"), row.get("selection")
    if not (isinstance(close, list) and len(close) == 2 and all(type(x) is int for x in close)):
        return "締めの形が違う"
    if not _hex(row.get("data"), 64):
        return "データの印の形が違う"
    if not all(isinstance(row.get(k), str) and row[k] for k in ("version", "model")):
        return "AIの名前か指示文の版がない"
    if not (isinstance(answers, list) and 1 <= len(answers) <= 2 and all(isinstance(x, str) for x in answers)):
        return "返事の形か数が違う"
    if not (isinstance(reasons, list) and len(reasons) == len(answers) and all(isinstance(x, list) and all(isinstance(r, dict) and isinstance(r.get("code"), str) and isinstance(r.get("at"), str) for r in x) for x in reasons)):
        return "検査の理由の形か数が違う"
    if "selection" not in row or (pick is None) != bool(reasons[-1]) or pick is not None and not (row["done"] and narrative._shape_ok(pick) and audit(row)):
        return "選択が、返事か検査の理由と合わない"
    return ""


def _approval_fault(row) -> str:
    """承認の履歴の1行の形。before は、見たページに書いてあった前の承認（承認前のページなら None。前の形の行にはない）。"""
    why = _row_fault(row)
    if why:
        return why
    if not _hex(row.get("stamp"), 64):
        return "印の形が違う"
    if not (isinstance(row.get("by"), str) and row["by"]):
        return "承認した人の番号の形が違う"
    if not _hex(row.get("page"), 64):
        return "見たページの印の形が違う"
    if "seq" in row and "before" not in row:
        return "見たページの状態がない"
    old = row.get("before")
    return "" if old is None or isinstance(old, dict) and set(old) == {"by", "at"} and all(isinstance(x, str) for x in old.values()) else "見たページの状態の形が違う"


def _rows(path: Path, fault) -> tuple[list, list]:
    """（使える行, 使わない行の（行の番号, 理由））。古い順。履歴の行は、必ずここを通して読む。ファイルがない・読めないときは空。"""
    found, broken = [], []
    try:
        lines = path.read_bytes().split(b"\n")                          # 返事の中の特殊な改行では分けない
    except OSError:
        return found, broken
    for i, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line.decode("utf-8-sig"))
            why = fault(row)
        except (ValueError, RecursionError):
            why = "途中で切れているか、読めない"
        if why:
            broken.append((i, why))
        else:
            found.append(row)
    return found, broken


def proof(path) -> dict:
    """要点の記録と照らし合わせる履歴：AIに選ばせた操作（終わったもの。取りやめたものは入れない）、承認の操作、使わない行。

    まちがった書き換えを見つけるためのもので、履歴ごと書き換える偽造は防げない。"""
    (made, bad), (approvals, wrong) = _rows(beside(path, AI_LOG), _ai_fault), _rows(beside(path, APPROVAL_LOG), _approval_fault)
    dropped = {x["run"] for x in made if "dropped" in x}      # 取りやめた操作は、ここで外す。使い回し・承認・表示のどれにも使わない
    return {"runs": [x for x in made if x.get("done") and x["run"] not in dropped], "approvals": approvals,
            "broken": [("AIの履歴", *x) for x in bad] + [("承認の履歴", *x) for x in wrong], "last": max((x["seq"] for x in [*made, *approvals] if "seq" in x), default=0)}


def _same_check(row: dict, text: dict, cards: list) -> bool:
    """残してある検査の理由が、返事をいま検査し直した結果と同じか。合格の行も、不合格の行も見る。"""
    for i, (answer, reasons) in enumerate(zip(row["answers"], row["reasons"])):
        if not answer.strip():              # 返事がなければ、そこで終わる決まり
            return i == len(row["answers"]) - 1 and len(reasons) == 1 and reasons[0]["code"] in ("no_answer", "timeout")
        if narrative.check(text, cards, answer) != reasons or bool(reasons) != (i < len(row["answers"]) - 1 or row["selection"] is None):
            return False
    return True


def checked(logs: dict, text: dict, cards: list) -> dict:
    """いまの数字で選ばせた操作の返事を検査し直し、残してある理由と合わない行を外す。"""
    data, runs, broken = digest([text, cards]), [], list(logs["broken"])
    for x in logs["runs"]:
        if x["data"] != data or _same_check(x, text, cards):
            runs.append(x)
        else:
            broken.append(("AIの履歴", f"操作{x['run'][:8]}", "検査の理由が、返事を検査し直した結果と違う（書き換わったか、検査の決まりが変わった）"))
    return {**logs, "runs": runs, "broken": broken}


def broken_note(logs: dict) -> str:
    """使わなかった履歴の行の知らせ。なければ空の文字列。"""
    rows = [f"{name}の{i if isinstance(i, str) else f'{i}行目'}：{why}" for name, i, why in logs["broken"]]
    more = f"／ほか{len(rows) - 3}行" if len(rows) > 3 else ""
    return f"正しくない履歴の行は、使っていません（{'／'.join(rows[:3])}{more}。行は消していません）。" if rows else ""


SLACK = datetime.timedelta(hours=12)        # 順番は通し番号で決める。日時は、時計の小さなずれや戻りは許し、これより大きく食い違うときだけ、書き換えとみなす


def later(a: dict, b: dict) -> bool:
    """履歴の行 a は、b よりあとに確定したか。通し番号で決める。番号のない前の形の行は、番号のある行より前。どちらにもなければ日時で決め、同じ秒なら a をあととする。"""
    if "seq" in a or "seq" in b:
        return a.get("seq", 0) > b.get("seq", 0)
    when = datetime.datetime.fromisoformat
    return when(a["at"]) >= when(b["at"])


def made_ok(logs: dict | None, record: dict) -> bool:
    """記録にあるAIの返事・選択・締め・数字・AIの名前・指示文の版が、同じ操作の履歴と同じか。履歴になければ認めない。"""
    return any(all(x[k] == record.get(k) for k in ("run", "close", "data", "version", "model", "answers", "reasons", "selection")) for x in (logs or {}).get("runs", ()))


def _when(page) -> str:
    """「累計」が、会社ごとのどの月か。"""
    by, names, spans = page["periods"]["by"], page["meta"]["entities"], {}
    for k, x in by.items():
        if k in names:
            spans.setdefault(x["closed"], []).append(names[k])
    return "「累計」は、" + "、".join(f"{'・'.join(v)}が{k}" for k, v in spans.items()) + "。"


def _premises(page) -> list:
    """承認する人が、要点の数字を読むときに要る前提。画面のデータから作る。AIは書かない。"""
    yen, keep, talks, loose = narrative.yen, page["keep"], page["talks"], page.get("loose")
    rate = lambda v: f"{v * 100:.0f}%"  # noqa: E731
    d = lambda v: narrative._dec(v)  # noqa: E731
    out = [f"着地見込み（基本）は、数量と売価の、予算との差の{rate(keep['rate'])}が、残りの月も続くと仮定している。"]
    best = next((r for r in keep["rows"] if r["rate"] == keep["best"]), None)
    mine = next((r for r in keep["rows"] if r["rate"] == keep["rate"]), None)
    if best and mine and best is not mine and None not in (best["miss"], mine["miss"]):
        out[0] += f"過去{keep['count']}回の締めでは、{rate(best['rate'])}のほうが外れの平均が小さい（{mine['miss']:.1f}億円に対し{best['miss']:.1f}億円）。今回も{rate(best['rate'])}なら、着地見込みは{yen(d(best['landing']), best['landing'] < 0)}。"
    said = {"volume": ("数量が{}多い", "数量が{}少ない"), "material": ("材料が{}高い", "材料が{}安い"), "usd": ("{}の円安", "{}の円高")}
    for c in ("上振れ", "下振れ"):
        a = page["assumptions"][c]
        parts = [f"差の{rate(a['carry'])}が続く", *(said[k][a[k] < 0].format(rate(abs(a[k]))) for k in said if a[k])]
        row = next((r for r in keep["rows"] if r["rate"] == a["carry"]), None)
        miss = "" if not row or row["miss"] is None else f"{rate(a['carry'])}続くとしたときの、過去の外れの平均は{row['miss']:.1f}億円" + ("で、基本より大きく、根拠は弱い。" if mine and mine["miss"] is not None and row["miss"] > mine["miss"] + 0.05 else "。")
        out.append(f"{c}は、{'、'.join(parts)}と、同時に仮定した額。{miss}起こりやすさは未確認。")
    misses = (page.get("rules") or {}).get("misses") or {}
    before, after = ((misses.get(k) or {}).get("all") for k in ("before", "after"))
    if before is not None and after is not None:
        out.append(f"会計の決まりを入れると、過去{misses['count']}回の締めの、着地と実績の外れの平均は、{before:.1f}億円から{after:.1f}億円に変わる。")
    if loose and abs(loose["carried"]["基本"]) >= 0.5:
        out.append(f"製品の付かない売上（{yen(d(loose['total']), True)}）は、一度きりの可能性があるが、残りの月にも続くとして、着地見込みに{yen(d(loose['carried']['基本']), True)}を入れている。")
    if talks["effect"] >= 0.5:
        out.append(f"価格交渉の試算は、これから交渉できる期間の売価不足{yen(d(page['derived']['talks_base']['short']), False)}の{rate(talks['recover'])}を取り戻し、そのとき増えるリベートを引いた額。締めた月の売価・値引の差とは、期間も範囲も違う。値上げで注文が減る影響は含まず、交渉の費用は0と仮定。")
        short, look = (page.get("rules") or {}).get("shortfall"), talks.get("effect_outlook")
        if short and look is not None and talks.get("landing_outlook") is not None:
            two = lambda v: f"{narrative._rounded(d(v), v < 0, -2, 2)}億円"  # noqa: E731     2つのレートの差が見えるように、小数2桁
            out.append(f"価格交渉を2つのレートで比べると、予算のレートでは、売価不足{two(short['budget'])}、効果＋{two(talks['effect'])}、交渉後の着地{two(talks['landing_after'])}（参考）。見通しのレートでは、売価不足{two(short['outlook'])}、効果＋{two(look)}、交渉後の着地{two(talks['landing_outlook'])}。")
    gaps = page["bridge"].get("to_common")
    if gaps:
        whole, names = d(gaps["landing"]) - d(gaps["official"]), {"actualize": "締めた月を実績に置き換えた分", "carry": "予算との差が、どこまで続くかの見込みの違い", "once": "一度だけの費用を続けない分", "volume": "数量の計算方法の違い", "price": "単価の計算方法の違い", "rebate": "リベートの計算方法の違い", "fx": "着地に入れた為替", "deal": "リベートを契約どおりに計算し直した差", "stock": "グループ内の売買を在庫の表で計算し直した差"}
        same = [(k, d(gaps[k])) for k in names if gaps.get(k) is not None and (d(gaps[k]) < 0) == (whole < 0)]
        if abs(whole) >= narrative._HALF and same:
            top = max(same, key=lambda x: abs(x[1]))
            out.append(f"公式フォーキャストは{yen(d(gaps['official']), gaps['official'] < 0)}。着地見込みとの差{yen(whole, True)}の、いちばん大きい理由は、{names[top[0]]}（{yen(top[1], True)}）。")
    checked = (page.get("fx_in") or {}).get("checked_text")
    if checked:
        out.append(f"過ぎた月（中国・メキシコの、決算が早い分）は、その月のレートを使う。{checked}")
    if page["meta"].get("unchecked"):
        out.append("元の仕訳と照合していないもの：" + "、".join(page["meta"]["unchecked"]) + "。着地見込み、売価と工場の費用の差、為替、交渉の額は、これらを使った試算を含む。")
    return out


def sheet(page, stamp, lines, hyps, note, strange, approval=None) -> str:
    e = html.escape
    rows = lambda part: "".join(f"<li>{e(x['text'])}<small>（{e('、'.join(x['cards']))}）</small></li>" for x in part)  # noqa: E731
    count = narrative.must_count(lines)
    must, picked = lines[:count], lines[count:]     # 最初の行は、必ず出す行（着地見込み、営業利益、悪いほうと良いほうの着地、リベートと在庫を計算し直した差）
    asks = "".join(f"<li><b>仮説（未確認）</b>：{e(h['text'])}<br>もとの事実：{e(h['fact'])}<br>確かめる相手：{e(h['ask'])}／資料：{e(h['doc'])}</li>" for h in hyps)
    state = f"承認済み（{e(APPROVERS[approval['by']])}、{e(approval['at'])}）。" if approval else "承認前。会議では使わない。"
    return f"""<!DOCTYPE html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>要点の承認</title>
<style>body{{font:17px/1.8 "Hiragino Sans","Yu Gothic UI",Meiryo,sans-serif;max-width:900px;margin:0 auto;padding:24px;color:#1a1f26;background:#fff}}h1{{font-size:24px}}h2{{font-size:19px;margin-top:28px}}.warn{{border:3px solid #9c3524;padding:10px 16px;font-weight:700}}li{{margin:8px 0}}small{{color:#46515e}}code{{font-size:20px}}</style>
<h1>今月の要点（{e(page['meta']['close_label'])}、架空データ）</h1><p class="warn">{state}</p><p>この面接版には、ログインと本人確認がない。承認の記録は、「この文を見て選んだ」という手順の記録で、本人だという証明ではない（試用版では、ログインと役割で本人を確かめる）。</p>
<h2>必ず出す要点（{len(must)}件。プログラムが毎月出す。AIは選んでいない）</h2><ol>{rows(must)}</ol>
<h2>AIが選んだ要点（{len(picked)}件。文はプログラムが作る）</h2><ol start="{len(must) + 1}">{rows(picked) or '<li>なし</li>'}</ol>
<h2>数字を読むときの前提と、弱い所</h2><ul>{''.join(f'<li>{e(x)}</li>' for x in _premises(page))}</ul>
<h2>仮説（事実ではありません。確かめるための問いです）</h2><ul>{asks or '<li>なし</li>'}</ul><p>表示は四捨五入のため、合計が合わないことがあります。影響は、営業利益へのプラス・マイナスで書いています。{e(_when(page))}</p><p>{e(note)}</p><p>異常で使わなかったカード：{e('、'.join(strange)) or 'なし'}</p>
<h2>承認の印</h2><p><code>{stamp[:8]}</code>　この印と、承認する人の番号（{e('、'.join(f'{k}＝{v}' for k, v in APPROVERS.items()))}）を付けて承認すると、上の要点が画面と会議資料に、仮説が画面に出ます（会議資料には、仮説は出ません）。数字や文が1文字でも変わると、承認は無効になります。</p></html>"""


def odd(cards, strange) -> list:
    """承認用のページに出す、使わなかったカードの一覧。正しい形の番号だけをそのまま出す（元の文字は載せない）。"""
    out = []
    for i, card in enumerate(cards):
        name = card.get("id") if isinstance(card, dict) else None
        if (name if isinstance(name, str) else "?") in strange:
            out.append(name if isinstance(name, str) and re.fullmatch(r"F\d{3}", name, re.ASCII) else f"{i + 1}枚目（番号の形が違う）")
    return out


def draw(page, cards, record, approval=None) -> str:
    """承認用のページの全文。作るときも、承認の前に確かめるときも、これを使う。"""
    text, now = page_for_text(page), bundle(page, cards, record)
    asks = narrative.hypothesis_lines(text, cards, record["selection"])
    note = "" if hypotheses.APPROVED_BY else "仮説の一覧がまだ承認されていないので、承認しても、仮説は画面に出ません。"
    return sheet(page, digest(now), now["lines"], asks, note, odd(cards, narrative.abnormal(text, cards)), approval)


def page_mark(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _saw(page, cards, record, row, logs) -> bool:
    """承認のときに見たページを組み立て直し、履歴に残した印と同じか。前の形の行は、承認前のページか、同じ文の前の承認が書いてあるページのどれかと同じならよい。"""
    seen = [row["before"]] if "before" in row else [None, *({"by": x["by"], "at": x["at"][:10]} for x in logs["approvals"] if x["stamp"] == row["stamp"])]
    return any(page_mark(draw(page, cards, record, x)) == row["page"] for x in seen if x is None or x["by"] in APPROVERS)


def _unproved(page, cards, logs: dict | None, record: dict) -> str:
    """承認の記録が履歴と合わない理由。合えば空の文字列。同じ文を選び直して承認を引き継いだときは、前の操作の承認で認める。"""
    approval, when = record["approval"], datetime.datetime.fromisoformat
    if not made_ok(logs, record):
        return "AIの返事か選んだ内容が、AIの履歴にない"
    same = [x for x in logs["approvals"] if x["stamp"] == approval["stamp"] and x["by"] == approval["by"]]
    if not same:
        return "承認の履歴に、この承認がない"
    same = [x for x in same if x["at"][:10] == approval["at"]]
    if not same:
        return "承認の日付が、承認の履歴と違う"
    same = [x for x in same if any(y["run"] == x["run"] and y["selection"] == record["selection"] and when(y["at"]) - when(x["at"]) <= SLACK and later(x, y) for y in logs["runs"])]
    if not same:
        return "AIに選ばせた日時より前の承認になっている"
    return "" if any(_saw(page, cards, record, x, logs) for x in same) else "承認のときに見たページの印が、組み立て直したページと違う"


def points(page: dict, cards: list, record: dict | None = None, logs: dict | None = None) -> dict:
    """要点の欄。ここで何が起きても、業績の画面は止めない。"""
    try:
        return _points(page, cards, record, logs)
    except Exception:  # noqa: BLE001  要点は付け足しの機能なので、理由を書いて空にする
        try:
            return {**_points(page, cards, None), "note": "承認の確認ができないため、定型文に戻しました"}
        except Exception:  # noqa: BLE001
            return {"label": "要点は出していません（カードに異常があります）", "lines": [], "hypotheses": [], "note": ""}


def _points(page: dict, cards: list, record, logs=None) -> dict:
    """{"label", "lines", "hypotheses", "note"}。record は ai_select の記録に approval を足したもの。logs は proof() の履歴で、なければ承認を認めない。"""
    text = page_for_text(page)
    if page["status"]["state"] == "hold":
        return {"label": "算定保留のため、要点は出していません", "lines": [], "hypotheses": [], "note": ""}
    if not names_ok(page):
        return {"label": "要点は出していません（データの会社の番号か名前が、決められた対応表と違います。画面は、決められた会社名で作っています）", "lines": [], "hypotheses": [], "note": ""}
    plain = {"label": FIXED, "lines": narrative.fixed(text, cards), "hypotheses": [], "note": ""}
    if not plain["lines"]:
        return {**plain, "label": f"要点は出していません（カードに異常があります。{narrative.stopped(text, cards)}）"}
    if record is None:
        return plain
    if not isinstance(record, dict) or not _draft_ok(record):
        return {**plain, "note": "承認の記録が正しい形でないため、定型文に戻しました"}
    if record["approval"] is None:
        return plain                    # まだ承認していない
    approval, selection = record["approval"], record.get("selection")
    if not _valid(approval) or not isinstance(record.get("shown"), dict):
        return {**plain, "note": "承認の記録が正しい形でないため、定型文に戻しました"}
    if record.get("close") != [page["meta"]["year"], page["meta"]["closed_months"]] or record.get("stamp") != approval["stamp"] or not history_ok(record, text, cards):
        return {**plain, "note": "承認の記録が、いまの締めかAIの返事の記録と合わないため、定型文に戻しました"}
    if not same_data(record, text, cards):
        return {**plain, "note": "AIに選ばせたときの数字と、いまの数字が違うため、定型文に戻しました"}
    if not isinstance(selection, dict) or narrative.check(text, cards, json.dumps(selection, ensure_ascii=False)):
        return {**plain, "note": "選んだ内容が検査に合格しないため、定型文に戻しました"}
    now = bundle(page, cards, record)
    if approval.get("stamp") != digest(now) or record.get("shown") != {"lines": now["lines"], "hypotheses": now["hypotheses"]}:
        return {**plain, "note": "承認のあとで、数字・文・決まり・AIの記録のどれかが変わったため、定型文に戻しました"}
    why = _unproved(page, cards, checked(logs, text, cards) if logs else logs, record)
    if why:
        return {**plain, "note": f"{why}ため、定型文に戻しました。承認用のページを作り直して、承認を取り直してください"}
    return {"label": f"AIが選び、プログラムが検査し、{APPROVERS[approval['by']]}が{approval['at']}に承認（最初の{narrative.must_count(now['lines'])}行はプログラムが必ず出す。この面接版では本人確認なし）", "lines": now["lines"], "hypotheses": now["hypotheses"], "note": ""}
