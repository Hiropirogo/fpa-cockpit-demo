"""1つの締めから、画面・会議資料・事実カードに渡す一式を作る（設計書 付録D0）。"""
from __future__ import annotations

import copy
import hashlib
import json
import re
from pathlib import Path

import intake
import payload

try:                                    # 要点は付け足しの機能。部品が欠けても、業績の画面は作る
    import facts
    import points
except Exception:  # noqa: BLE001
    facts = points = None

HERE = Path(__file__).resolve().parent
RULES = ("calc.py", "fx.py", "fx_table.json", "fx_check.py", "fx_fingerprint.json", "rebates.py", "shortfall.py", "talks.py", "template.html", "deals.js", "deals_ui.js", "report.py", "metrics.py", "build_page.py", "intake.py", "narrative.py", "hypotheses.py", "points.py", "facts.py", "approvers.py")
BROKEN = {"label": "要点は出していません（要点の部品が読めません）", "lines": [], "hypotheses": [], "note": ""}


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def clean(value):
    """保存できない文字（対になっていないサロゲート）を、見て分かる印に置き換える。違う文字は違う印になる。"""
    if isinstance(value, str):
        return re.sub("[\ud800-\udfff]", lambda m: f"〔不正な文字{ord(m[0]):04X}〕", value)
    if isinstance(value, dict):
        return {clean(k): clean(v) for k, v in value.items()}
    return [clean(v) for v in value] if isinstance(value, (list, tuple)) else value


NAMES = {"1000": "日本", "2000": "米国", "3000": "中国", "4000": "メキシコ"}


def ready(data: dict) -> tuple[dict, bool]:
    """明細を検査し（会社番号などに誤りがあれば止まる）、会社の表が決められた番号・名前と違えば、決められた表に置き換える。（データ, 置き換えたか）。"""
    intake.check(data)
    if data["meta"].get("entities") == NAMES:
        return data, False
    return {**data, "meta": {**data["meta"], "entities": dict(NAMES)}}, True


def make_page(data: dict, submissions: dict, year: int, n: int) -> dict:
    data, fixed = ready(data)
    page = clean(json.loads(json.dumps(payload.build(data, submissions, year, n))))
    if fixed:
        page["meta"]["entities_fixed"] = True
    return page


def _writable(value) -> bool:
    try:
        json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode("utf-8")
        return True
    except (TypeError, ValueError, RecursionError):
        return False


def _odd(card) -> dict | None:
    """異常なカードの代わり。使えないが、番号・意味・親は残す（重なりと家族の検査に使う）。意味が分からなければ None。"""
    if not isinstance(card, dict):
        return None
    key = card.get("key")
    if not (isinstance(key, dict) and set(key) == {"metric", "subject", "period", "compare"} and all(v is None or isinstance(v, str) for v in key.values()) and _writable(key)):
        return None
    name = lambda v: v if isinstance(v, str) and re.fullmatch(r"F[0-9]{3}", v) else None  # noqa: E731
    return {"id": name(card.get("id")), "key": dict(key), "parent": name(card.get("parent")), "value": None, "unit": None, "state": "異常", "異常": "記録できない形か、元の値と合わない"}


def safe_cards(page: dict) -> list:
    """事実カード。元の値と合わないカード、記録できないカードは「異常」に置き換える。意味も分からないカードがあれば、要点を出さない（空にする）。"""
    if page["status"]["state"] == "hold" or facts is None:
        return []
    try:
        out = []
        for card in facts.facts(page):
            fine = _writable(card) and isinstance(card, dict) and isinstance(card.get("id"), str) and re.fullmatch(r"F[0-9]{3}", card["id"]) and facts.proved(page, card)
            card = json.loads(json.dumps(card)) if fine else _odd(card)
            if card is None:
                return []
            out.append(card)
        return out
    except Exception:  # noqa: BLE001  要点は止めても、業績の画面は止めない
        return []


def _content(name: str) -> str:
    try:
        return hashlib.sha256((HERE / name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    except OSError:
        return "読めない"


def build(data: dict, submissions: dict, year: int = 2025, n: int = 6, record: dict | None = None, logs: dict | None = None) -> dict:
    """logs は、要点の記録の隣にある履歴（points.proof）。なければ、承認を認めない。

    {"page", "cards", "points", "decisions", "number", "stamp"}。同じ一式からは、いつも同じ番号になる。"""
    page = make_page(data, submissions, year, n)
    cards = safe_cards(page)
    kit = {"page": page, "cards": cards, "points": points.points(page, cards, record, logs) if points and all(_content(n) != "読めない" for n in points.RULES) else BROKEN, "decisions": payload.decisions(page)}
    kit["summary"] = payload.summary(page, kit["decisions"])
    rules = {name: _content(name) for name in RULES}
    stamp = digest({**kit, "rules": rules})
    return {**kit, "number": stamp[:8], "stamp": stamp}


def _shown_cards(cards: list) -> list:
    """画面で番号を押したときに出す事実カード。異常なカードは、番号と状態だけを渡す。"""
    keep = ("id", "metric", "subject", "period", "compare", "value", "unit", "method", "source", "state")
    return [{"id": c.get("id"), "state": "異常"} if "異常" in c else {k: c.get(k) for k in keep} for c in cards if isinstance(c, dict)]


def screen(kit: dict, data: dict) -> dict:
    """画面のHTMLに入れるデータ。承認していないAIの文は入っていない。"""
    page = copy.deepcopy(kit["page"])
    page["meta"]["number"] = kit["number"]
    if page["status"]["state"] != "hold":
        page.update(payload.deals_block(ready(data)[0], kit["page"], page["meta"]["year"], page["meta"]["closed_months"]), deals_example=payload.deals_example())
    return clean({**page, "points": kit["points"], "decisions": kit["decisions"], "summary": kit.get("summary", []), "cards": _shown_cards(kit["cards"])})
