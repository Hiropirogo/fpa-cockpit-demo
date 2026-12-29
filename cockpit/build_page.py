# 部品4：経営の1画面。render(payload) が template.html に payload を入れて、1つのHTMLを返す。
#
# あいまい：template.html の場所。「同じフォルダ」をこのファイルのあるフォルダと読んだ（実行した場所ではない）。
# あいまい：入れる JSON の書き方。日本語はそのまま（ensure_ascii=False）、鍵の順は変えない。
#   「<」だけを \u003c にする。NaN と無限大は ValueError で止める。
# あいまい：目印が template.html に1か所でないとき。仕様は1か所と決めているので ValueError にした。
# あいまい：符号。「＋」「−」は差と効果に付ける。水準（着地、予算、実績など）はプラスの記号を省き、
#   マイナスのときだけ「−」を付ける。丸めて 0.0 になる値は符号を付けない。けた区切りは入れない。
# あいまい：backtest（平均の外れ）。payload が億円・小数2桁で持つので、そのまま小数2桁で出す
#   （もう一度丸めると二重の丸めになるため）。unit が百万円なら、ほかの金額と同じ扱いにする。
# あいまい：指標の「差」。実績と予算の差、実績と前年の差の2つを出す。予算がない指標は「予算なし」。
#   材料費率は%（差はポイント）、回転日数は日で、どちらも小数1桁。
# あいまい：指標の良し悪し。売上高・売上総利益・営業利益は上がると「改善」、材料費率・回転日数は上がると「悪化」。
#   予算との差と前年との差の両方に、色と言葉を付ける。丸めて 0.0 になる差は、色も言葉も付けない。
# あいまい：「内訳が未提出の要因」。affects.factors に入っている other 以外の要因とした
#   （total が数でない要因も同じ扱い）。会社別の内訳も金額を出さない。
# あいまい：provisional の「仮」。landing は欄1・2、欄5の機械の試算と前回からの差、欄6①の試算に付ける。
#   official は欄5の公式見通しに付ける。factors は欄4のその要因と、欄6②（plant）③（material）に付ける。
#   指標（欄3）は affects に入っていないので付けない。
# あいまい：hold。過去の平均の外れも含めて、金額を1つも出さない。status.state が読めない値のときも hold と同じにする。
# あいまい：欄6①の見出しの「9月締め」。meta.close_label の「N月締め」を使う。
#   読めなければ closed_months から出す（第1期＝4月）。ケース名は talks.case を使う。
# あいまい：上位8つの取引先。効果の大きい順（同じなら payload の順）に並べ直してから8つ取る。
# あいまい：欄5。payload の bridge.official（予算 → 公式見通し）も、参考として同じ欄に出す。
#   基本以外では「選んだケースとの差」の1行を足し、内訳（続く分・数量・材料・為替）は欄1に小さく出す。
# あいまい：payload にない名前（取引先名、製品名、status の中身の形）は補わず、コードのまま出す。
# あいまい：欄4の右側。いつもどれかの要因の会社別を出す（開いたときは売価・値引。なければ先頭の要因）。
#   要因は左の一覧で選ぶので、戻る道（一つ戻る、位置の表示）は会社別より下にいるときだけ出す。
# あいまい：欄5の行の名前「同：単価」「同：リベート」。仕様書の書き方のまま出す。
# あいまい：欄4の合計。要因の足し算はせず、指標の営業利益の「実績 − 予算」を並べて出す。
import json
from pathlib import Path
import re

MARK = "/*__DATA__*/null"
TEMPLATE = "template.html"
DEALS = False                               # 打ち手の登録を画面に入れるか。変えるときは、ここだけを直す（True＝入れる）
DEALS_DATA = ("deals_input", "deals_cases", "deals_meta", "deals_example")      # 登録の画面だけが使うデータ。previous の n も同じ
DEALS_PART = re.compile(r"(?:/\*登録\[\*/|<!--登録\[-->)(.*?)(?:/\*\]登録\*/|<!--\]登録-->)", re.S)      # template.html の、登録の部分の目印
SCRIPTS = (("/*__DEALS_JS__*/", "deals.js"), ("/*__DEALS_UI__*/", "deals_ui.js"))


def render(payload, *, default_language="ja") -> str:
    """payload を template.html の目印に入れたHTMLを返す。payload は変えない。"""
    if default_language not in {"ja", "en"}:
        raise ValueError("画面の初期言語は ja または en を指定してください")
    home = Path(__file__).resolve().parent
    html = (home / TEMPLATE).read_text(encoding="utf-8")
    html = html.replace('data-default-language="ja"', f'data-default-language="{default_language}"', 1)
    i18n = (home / "i18n.js").read_text(encoding="utf-8")
    dictionary = (home / "i18n.json").read_text(encoding="utf-8").strip()
    if (html.count("/*__I18N_JS__*/") != 1
            or i18n.count("/*__I18N_JSON__*/null") != 1
            or "</script" in (i18n + dictionary).lower()):
        raise ValueError("言語切り替えの埋め込みを確認してください")
    i18n = i18n.replace("/*__I18N_JSON__*/null", dictionary, 1)
    html = html.replace("/*__I18N_JS__*/", i18n, 1)
    parts = len(DEALS_PART.findall(html))
    if not parts or any(html.count(mark) != n for mark, n in (("登録[", parts), ("]登録", parts))):
        raise ValueError("template.html の、登録の部分の目印が合いません")
    html = DEALS_PART.sub(r"\1" if DEALS else "", html)      # 入れるときは目印だけを消し、入れないときは中身ごと消す
    if not DEALS:
        payload = {k: v for k, v in payload.items() if k not in DEALS_DATA}
        if "n" in (payload.get("previous") or {}):
            payload["previous"] = {k: v for k, v in payload["previous"].items() if k != "n"}
    if html.count(MARK) != 1:
        raise ValueError("template.html の目印 " + MARK + " は1か所だけにしてください")
    data = json.dumps(payload, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    head, tail = html.split(MARK)
    page = head + data + tail
    for mark, name in SCRIPTS if DEALS else ():      # 打ち手の部品。ファイルがなければ、その欄を出さない
        path = Path(__file__).resolve().parent / name
        code = path.read_text(encoding="utf-8") if path.exists() else ""
        if "</script" in code.lower():
            raise ValueError(name + " に </script があります")
        if html.count(mark) != 1:
            raise ValueError("template.html の目印 " + mark + " は1か所だけにしてください")
        page = page.replace(mark, code, 1)
    return page


if __name__ == "__main__":
    # 使い方：python build_page.py payload.json > page.html
    import sys

    with open(sys.argv[1], encoding="utf-8") as f:
        print(render(json.load(f)), end="")
