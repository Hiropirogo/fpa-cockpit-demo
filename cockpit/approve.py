"""AIが選んだ要点を、承認用のページで見せ、本人の承認を記録する。

  python approve.py select  parts.json record.json 要点の記録.json 承認用.html [年度 締めた月数] [もう一度]      AIに選ばせて、承認用のページを作る（承認はしない）
  python approve.py approve parts.json record.json 要点の記録.json 承認用.html 印の先頭8文字 承認する人の番号      ページで見た文を承認する（本人が行う。ページが1文字でも変わっていれば断る。番号は approvers.py）

承認は「要点の記録.json_承認の履歴.jsonl」にも残り、表示のたびに照合する。まちがった書き換えを見つけるためのもので、偽造を防ぐものではない。記録を移すときは、隣の2つの履歴も一緒に移す。"""
import contextlib
import datetime
import hashlib
import json
import os
import re
import shutil
from pathlib import Path
import sys
import tempfile
import unicodedata
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ai_select  # noqa: E402
import kit as kits  # noqa: E402
import points  # noqa: E402
from approvers import APPROVERS  # noqa: E402

draw = points.draw      # 承認用のページの全文。作るときも、承認の前に確かめるときも、表示のたびに照合するときも、同じものを使う


def load(a, b, year, n):
    data, record = (json.loads(Path(x).read_text(encoding="utf-8-sig")) for x in (a, b))
    page = kits.make_page(data, {int(y): s for y, s in record.items()}, year, n)
    return page, kits.safe_cards(page)


def keep(path: Path) -> None:
    """前のファイルの写しを、日時を付けて残す（元の場所にも残るので、途中で止まっても失わない）。"""
    if path.exists():
        old = path.with_name(f"{path.stem}_{datetime.datetime.now():%Y%m%d_%H%M%S_%f}{path.suffix}")
        with old.open("xb") as file:                                    # 同じ名前があれば止まる
            file.write(path.read_bytes())


def write(path: Path, text: str) -> None:
    """重ならない名前の一時ファイルに書き終えてから置き換える。中身が違うファイルがもうあれば、先に写しを残す。"""
    data = text.encode("utf-8")
    folder = Path(tempfile.mkdtemp(prefix=".要点_", dir=path.parent))    # ほかのファイルと重ならない、新しいフォルダ
    try:
        draft = folder / "書きかけ"
        draft.write_bytes(data)
        if path.exists() and path.read_bytes() != data:
            keep(path)
        draft.replace(path)
        if path.read_bytes() != data:
            raise OSError(f"保存した中身が違います：{path}")
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def same_place(a: Path, b: Path) -> bool:
    """同じファイルを指すか。大文字と小文字、文字の表し方だけが違う名前も、同じとみなす。"""
    plain = lambda p: unicodedata.normalize("NFC", str(p.resolve())).casefold()  # noqa: E731
    return plain(a) == plain(b) or (a.exists() and b.exists() and a.samefile(b))


def append(out: Path, name: str, row: dict) -> None:
    """履歴に1行書き足す（消さない）。2つの履歴を通した番号（確定した順番）を付ける。alone の中で呼ぶ。"""
    path = points.beside(out, name)
    row = json.loads(json.dumps(row, ensure_ascii=False).encode("utf-8", "replace"))      # 保存できない文字は、印を付ける前に置き換える
    row = points.marked({**row, "seq": points.proof(out)["last"] + 1})
    broken = path.exists() and path.stat().st_size and not path.read_bytes().endswith(b"\n")      # 前の行が途中で切れていれば、改行してから書く
    with path.open("ab") as file:
        file.write((b"\n" if broken else b"") + json.dumps(row, ensure_ascii=False).encode("utf-8") + b"\n")


def moment() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def log(out: Path, record: dict, done: bool) -> None:
    """AIの返事を、合格でも不合格でも、1回ごとに書き足す。run は1回の操作の番号、done はその操作が終わったか。"""
    with alone(out):
        append(out, points.AI_LOG, {"run": record["run"], "done": done, "at": moment(), **{k: record[k] for k in ("close", "data", "version", "model", "answers", "reasons", "selection")}})


def latest(logs: dict, close: list, data: str, passed: bool = False) -> dict | None:
    """AIの履歴から、同じ締め・同じ数字・同じ指示文の最後の結果。passed なら、検査に合格した最後の結果。"""
    found = [x for x in logs["runs"] if x["close"] == close and x["data"] == data and x["version"] == ai_select.VERSION and (x["selection"] or not passed)]
    return found[-1] if found else None


def state(path: Path):
    """いまの中身。書く直前に、読んだときから変わっていないかを比べる。"""
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None
    except OSError:
        return "読めない"


@contextlib.contextmanager
def alone(out: Path):
    """同じ記録を書く操作を、1つずつにする。鍵は一時フォルダに置き、途中で止まってもOSが外す。"""
    name = hashlib.sha256(unicodedata.normalize("NFC", str(out.resolve())).casefold().encode("utf-8", "replace")).hexdigest()[:16]
    try:
        file = (Path(tempfile.gettempdir()) / f"cockpit_{name}.lock").open("ab")
    except OSError:                         # 鍵が作れなくても、書く直前の確認はする
        file = None
    try:
        if file and os.name == "nt":
            import msvcrt
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
        elif file:
            import fcntl
            fcntl.flock(file, fcntl.LOCK_EX)
        yield
    finally:
        if file:
            file.close()


def copies(out: Path) -> list:
    """日時を付けて残した、前の記録の写し。新しい順。"""
    found = [p for p in out.parent.iterdir() if p.suffix == out.suffix and re.fullmatch(re.escape(out.stem) + r"_\d{8}_\d{6}_\d{6}", p.stem)]
    return [points.read_record(p) for p in sorted(found, reverse=True)]


def select(*args, **options) -> str:
    return choose(*args, **options)[0]


def choose(parts, record_path, out, *rest, **options) -> tuple[str, bool]:
    """（知らせ, 承認用のページを作れたか）。正しくない履歴の行があれば、それも知らせる。"""
    notes = []
    message, made = _choose(notes, parts, record_path, out, *rest, **options)
    return "".join(notes) + message, made


def _choose(notes, parts, record_path, out, sheet_path, year=2025, n=6, again=False, ask=ai_select.ask) -> tuple[str, bool]:
    out, sheet_path = Path(out), Path(sheet_path)
    places = [Path(p) for p in (parts, record_path, out, sheet_path, points.beside(out, points.AI_LOG), points.beside(out, points.APPROVAL_LOG))]
    if any(same_place(a, b) for i, a in enumerate(places) for b in places[:i]):
        raise SystemExit("元のデータ、提出の記録、要点の記録、承認用のページ、AIの履歴、承認の履歴の保存先が重なっています。別の名前にしてください。何も書いていません。")
    if not out.parent.is_dir():             # AIの返事を残せないので、呼ぶ前に止まる
        raise SystemExit(f"要点の記録を置くフォルダがありません：{out.parent}　AIは呼んでいません。何も書いていません。")
    for path in (points.beside(out, points.AI_LOG), points.beside(out, points.APPROVAL_LOG)):
        try:
            if path.exists():
                path.open("ab").close()
        except OSError as error:            # 返事や承認を残せないので、呼ぶ前に止まる
            raise SystemExit(f"履歴のファイルを開けません：{path}　AIは呼んでいません。何も書いていません。まず、そのファイルに書き込みの許可があるかを確かめてください。名前を変えた場合は、承認を取り直すことになります。（{error}）") from None
    page, cards = load(parts, record_path, year, n)
    text = points.page_for_text(page)
    if not points.names_ok(page):
        return "データの会社の番号か名前が、決められた対応表と違うので、AIには選ばせません。要点は出ません。会社の番号と名前を確かめてください。", False
    if not points.narrative.fixed(text, cards):
        return "必ず出す4行（着地、営業利益、悪いほうと良いほうの着地、2つの差と弱い所）が作れないので、AIには選ばせません。要点は出ません。" + points.narrative.stopped(text, cards) + "。足りない勘定か、カードの異常を直してください。", False
    close, data = [year, n], points.digest([text, cards])
    raw, logs = state(out), points.checked(points.proof(out), text, cards)
    notes.append(points.broken_note(logs))
    old = points.read_record(out)          # 壊れていれば、履歴から戻すか、選び直す（元のファイルは写しを残す）
    record, reuse = None, False
    fits = lambda x: isinstance(x, dict) and x.get("close") == close and x.get("data") == data and x.get("selection") and points.made_ok(logs, x) and ("stamp" not in x or points._draft_ok(x)) and points.history_ok(x, text, cards) and not points.narrative.check(text, cards, json.dumps(x["selection"], ensure_ascii=False))  # noqa: E731
    stands = lambda x: points.points(page, cards, x, logs)["label"].startswith("AIが選び")  # noqa: E731  承認が有効か（履歴とも照合する）
    settled = lambda x, new: stands(x) and any(a["stamp"] == x["stamp"] and points.later(a, new) for a in logs["approvals"])  # noqa: E731  その選択よりあとに、本人が承認したか
    last = None if again else latest(logs, close, data)
    if fits(last) and not (fits(old) and (old.get("run") == last["run"] or settled(old, last))):      # 合格したのに、ページか記録を保存できなかった、いちばん新しい選択（そのあとに前の文を承認していれば、承認した文のまま）
        record, reuse = {**{k: v for k, v in last.items() if k not in ("at", "done", "seq")}, "approval": None}, True
    elif not again and fits(old):
        record, reuse = old, True               # AIは呼ばず、いまの決まりで文と印を作り直す
    elif not again and fits(good := latest(logs, close, data, passed=True)):      # 選び直しが不合格のあと、記録がほかの締めに替わったか壊れた。最後に合格した選択に戻す（承認は、下で同じ文の写しがあるときだけ引き継ぐ）
        record, reuse = {**{k: v for k, v in good.items() if k not in ("at", "done", "seq")}, "approval": None}, True
    if record is None:
        if last and last["selection"] is None and last["answers"][-1].strip():      # 返事がなかっただけなら、もう一度呼ぶ
            return "同じ締め・同じ数字で、前回はAIの返事が検査に合格しませんでした。定型文を使います（選び直すなら、最後に もう一度 と付ける）。", False
        ids = {"run": uuid.uuid4().hex, "close": close, "data": data}
        record = {**ai_select.select(text, cards, ask, lambda r, done: log(out, {**r, **ids}, done)), **ids}
        if record["selection"] is None:
            return f"検査に合格する返事がありませんでした（返事と理由は、AIの履歴に残しました）。前に承認した文が有効なら、それを使い続けます。なければ定型文を使います。{record['reasons']}", False
        logs = points.checked(points.proof(out), text, cards)
    now = points.bundle(page, cards, record)
    stamp = points.digest(now)
    shown = {"lines": now["lines"], "hypotheses": now["hypotheses"]}
    same = reuse and record.get("stamp") == stamp and record.get("shown") == shown and "approval" in record and (record["approval"] is None or stands(record))      # 壊れた承認は、前の記録の写しを残して外す
    agreed = lambda x: fits(x) and x.get("stamp") == stamp and stands(x)  # noqa: E731
    before = None if same else next((x for x in (old, *copies(out)) if agreed(x)), None)       # ほかの締めを見てから戻ったときは、残してある写しから
    if before:
        record = {**before, **{k: record[k] for k in ("run", "answers", "reasons", "version", "model")}}      # 承認した文とまったく同じなら、承認を引き継ぐ
    elif not same:
        record = {**record, "shown": shown, "stamp": stamp, "approval": None}
    approved = stands(record)
    lost = ""                               # 同じ締めの前の承認が無効で外したときは、理由を知らせる
    if not approved and old and old.get("close") == close and old.get("approval") is not None and not stands(old):
        lost = f"前の承認は、{points.points(page, cards, old, logs)['note'].partition('ため、')[0]}ので外しました。"
    body = draw(page, cards, record, record["approval"] if approved else None)
    with alone(out):
        if state(out) != raw:               # 先に書いた操作（承認や、ほかの選び直し）を消さない
            if not reuse:
                append(out, points.AI_LOG, {"run": record["run"], "dropped": True, "at": moment()})      # 次の select で、この選択が先の結果に取って代わらないように
            raise SystemExit("この操作の間に、ほかの操作が要点の記録を書き換えました。この操作の結果は使わず、ページも記録も書いていません。もう一度動かしてください。")
        write(sheet_path, body)             # 先にページ。作れなければ、記録は前のまま
        if not same:
            write(out, json.dumps(record, ensure_ascii=False, indent=1))
    how = "同じ締め・同じ数字の記録を使い回し、AIは呼んでいません（選び直すなら、最後に もう一度 と付ける）。" if reuse else ""
    return f"{how}{lost}承認用のページを作りました。{'承認済み。' if approved else '承認前。'}印は、ページを開いて、文を読んでから確かめてください。", True


def approve(parts, record_path, out, sheet_path, stamp, by) -> str:
    """承認を記録する前に、選んだ内容・文・印と、本人が見た承認用のページをすべて確かめ直す。1つでも違えば、何も書かずに止まる。"""
    if by not in APPROVERS:
        raise SystemExit("承認する人の番号が、approvers.py の表にありません。承認していません。")
    try:
        raw = Path(out).read_bytes()
        record = json.loads(raw.decode("utf-8-sig"))
        logs = points.proof(out)
        year, n = record["close"]
        page, cards = load(parts, record_path, year, n)
        text = points.page_for_text(page)
        if not points.names_ok(page):
            raise ValueError("データの会社の番号か名前が、決められた対応表と違います")
        if not points._draft_ok(record) or not points.same_data(record, text, cards):
            raise ValueError("要点の記録が欠けているか、AIに選ばせたときの数字と違います")
        if record["approval"] is not None and not points.points(page, cards, record, logs)["label"].startswith("AIが選び"):
            raise ValueError("前の承認の記録が正しい形でないか、承認の履歴と違います")
        if points.narrative.check(text, cards, json.dumps(record["selection"], ensure_ascii=False)) or not points.history_ok(record, text, cards):
            raise ValueError("選んだ内容か、AIの返事の記録が、検査に合いません")
        logs = points.checked(logs, text, cards)
        if not points.made_ok(logs, record):
            raise ValueError("AIの返事か選んだ内容が、AIの履歴にありません。" + points.broken_note(logs))
        now = points.bundle(page, cards, record)
        if min(len(points.narrative.fixed(text, cards)), len(now["lines"])) < points.narrative.MUST:
            raise ValueError("必ず出す4行（着地、営業利益、悪いほうと良いほうの着地、2つの差と弱い所）が作れません。" + points.narrative.stopped(text, cards))
        if record["shown"] != {"lines": now["lines"], "hypotheses": now["hypotheses"]} or not record["stamp"] == points.digest(now):
            raise ValueError("要点の記録と、いまの数字・決まりから作った文が違います")
        if stamp != record["stamp"][:8]:
            raise SystemExit("承認していません。入れた印が、いまの記録の印と違います。承認用のページの8文字を、そのまま入れてください（前に作ったページを見ているなら、作り直して読み直す）。")
    except (OSError, ValueError, KeyError, TypeError, RecursionError) as error:
        raise SystemExit(f"承認していません。承認用のページを作り直してください（{error}）") from None
    again = "select をもう一度動かしてページを作り直し、読み直してから承認してください。"
    try:
        seen = Path(sheet_path).read_bytes().decode("utf-8-sig").replace("\r\n", "\n")      # 先頭の印（BOM）と改行の形だけの違いは、同じとみなす
    except (OSError, ValueError) as error:
        raise SystemExit(f"承認していません。承認用のページがないか、読めません（{error}）。{again}") from None
    if seen not in [draw(page, cards, record, x) for x in (None, record["approval"])]:      # 承認前のページか、いま有効な承認のページ
        raise SystemExit(f"承認していません。承認用のページが、いまのデータと記録から作ったページと違います（書き換わったか、ほかの締めか、前に作ったページです）。{again}")
    row = {"stamp": record["stamp"], "by": by, "at": moment(), "run": record["run"], "page": points.page_mark(seen), "before": None if seen == draw(page, cards, record, None) else {k: record["approval"][k] for k in ("by", "at")}}
    record["approval"] = {"stamp": row["stamp"], "by": by, "at": row["at"][:10]}
    result = points.points(page, cards, record, {**logs, "approvals": [*logs["approvals"], {**row, "seq": logs["last"] + 1}]})
    if not result["label"].startswith("AIが選び"):      # 記録しても画面に出ないなら（時計が戻っているなど）、記録したと言わない
        raise SystemExit(f"承認していません。{result['note'] or result['label']}（パソコンの日時も確かめてください）")
    with alone(Path(out)):
        if state(Path(out)) != raw:
            raise SystemExit(f"承認していません。この操作の間に、ほかの操作が要点の記録を書き換えました。{again}")
        try:
            append(out, points.APPROVAL_LOG, row)       # 先に履歴。残せなければ、承認しない
        except OSError as error:
            raise SystemExit(f"承認していません。承認の履歴を書けません（{error}）。まず、そのファイルに書き込みの許可があるかを確かめてください。名前を変えた場合は、承認を取り直すことになります。") from None
        write(Path(out), json.dumps(record, ensure_ascii=False, indent=1))
    return "承認を記録しました。承認用のページの「承認前」を「承認済み」に変えるには、もう一度 select を動かしてください（AIは呼びません）。"


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")      # 出せない文字がある端末でも、終わったあとの知らせで落ちない（終わったのに失敗に見えるのを防ぐ）
    mode, *rest = sys.argv[1:] or [""]
    again = mode == "select" and rest[-1:] == ["もう一度"]
    rest = rest[:-1] if again else rest
    if mode == "select" and len(rest) in (4, 6) and all(x.isascii() and x.isdigit() for x in rest[4:]):
        message, made = choose(*rest[:4], *(int(x) for x in rest[4:6]), again=again)
        if not made:                        # ページを作れなかった。終了コードも、うまくいかなかった値にする
            raise SystemExit(message)
        print(message)
    elif mode == "approve" and len(rest) == 6:
        print(approve(*rest))
    else:
        raise SystemExit("引数が違います。何もしていません。\n" + __doc__)
