"""会議資料（PowerPoint と Excel）。経営の数字はすべて kit（画面と同じ一式）から取り、ここでは計算し直さない（設計書 付録D）。

ここで計算するのは、Excelの検算の式とその結果、棒の長さなどの描画、数字の一覧の照合だけ。差・合計・割合は page["derived"] にある。"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
import json
import math
import os
import re
import shutil
import tempfile
from typing import NamedTuple
import zipfile

from openpyxl import Workbook, load_workbook
from openpyxl.formatting.rule import CellIsRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties
from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_TICK_LABEL_POSITION
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
from pptx.oxml.ns import qn
from pptx.util import Emu, Inches, Pt

import narrative

FONT, PITCH = "Meiryo", 1.2                # 行の間隔は、文字の大きさの1.2倍
TEXT, SUB, NEG, POS, LEVEL, LINE, SOFT, WHITE = (RGBColor.from_string(c) for c in ("1A1F26", "46515E", "9C3524", "17635A", "5A6878", "C3CAD3", "E8EBEF", "FFFFFF"))
CASES = ("基本", "上振れ", "下振れ")
DEAL, STOCK = "リベートを契約どおりに計算し直した差", "グループ内の売買を在庫の表で計算し直した差"      # 着地に足す2つの差（付録F1）
BRIDGE = (("actualize", "締めた月を実績に置き換える"), ("carry", "未達の続き方の違い"), ("once", "一度だけの費用を続けない"),
          ("volume", "計算方法の違い：数量"), ("price", "計算方法の違い：単価"), ("rebate", "計算方法の違い：リベート"), ("fx", "為替"), ("deal", DEAL), ("stock", STOCK))
SPLIT = (("volume", "数量"), ("price", "売価"), ("rebate", "値引・リベート"), ("varcost", "変動費"), ("fx", "為替"), ("deal", DEAL), ("stock", STOCK), ("other", "その他・未説明"), ("total", "合計"))
KPI = (("sales", "売上高"), ("gross", "売上総利益"), ("op", "営業利益"), ("material_rate", "材料費率（%）"), ("dso", "売掛金の回転日数（日）"))
ACCOUNT = {"REV_EXT": "外部売上", "REV_IC": "グループ内売上", "REV_DED": "値引・リベート", "C_STD": "標準原価", "C_VAR": "原価差異", "C_MFG": "工場の費用", "S_PERS": "販管費（人件費）",
           "S_DEP": "販管費（償却費）", "S_FRT": "運賃", "S_WAR": "保証費", "S_OTH": "販管費（その他）"}


OUTLOOK, FORECAST = "ランニングアウトルック", "公式フォーキャスト"      # 機械が毎月作る着地見込みと、会社の正式な見通しを、言葉で分ける
CURRENCY = {"USD": "ドル", "CNY": "元", "MXN": "ペソ"}


def _have(rows, values):
    """橋や内訳の行のうち、画面のデータにあるものだけ（為替を入れない設定では、為替の行がない）。"""
    return [(k, ja) for k, ja in rows if k in values]


def _ym(value) -> int:
    """年月（[2025, 9]、2025-09、2025年9月）を、比べるための数 202509 にする。読めなければ例外になる。"""
    if isinstance(value, (list, tuple)):
        year, month = map(int, value)
        return year * 100 + month
    m = re.fullmatch(r"(\d{4})(?:-|年)(\d{1,2})月?", str(value))
    return int(m[1]) * 100 + int(m[2])


# ---------------------------------------------------------------- 値の書き方
def _q(v: float, shift: int = 0, digits: int = 1) -> Decimal:
    return Decimal(repr(v)).scaleb(-shift).quantize(Decimal(1).scaleb(-digits), ROUND_HALF_UP)


def small(v: float) -> bool:
    return abs(v) < 0.5


def _weak(page, notes):
    """弱い所の文。画面のデータの印（rules.weak）の順に、資料の言葉にする。"""
    rules = page.get("rules") or {}
    words = {"stock_guess": "在庫の数量は、実際の記録ではなく仮の数字", "no_transit": "輸送中（運んでいる途中）の在庫は含まない",
             "cpa": "会計の決まりは、公認会計士が未確認", "fifo": "在庫は平均で移す計算。数量が合わない分の差が残る", "loose_sale": "製品の付かない売上は、続く差に入れたまま"}
    out = []
    for key in rules.get("weak") or []:
        if key == "miss_up":
            m = rules["misses"]
            old, new = (m[k]["all"] for k in ("before", "after"))
            shown = [notes.add(f"rules.misses.{k}.all", m[k]["all"], "num2", f"{_q(m[k]['all'], 0, 2)}億円") for k in ("before", "after")]
            end = "と変わらない" if _q(old, 0, 2) == _q(new, 0, 2) else "と大きくなる" if new > old else "と小さくなる"
            out.append(f"過去{notes.count('rules.misses.count', m['count'], '回')}の外れの平均は{shown[0]}→{shown[1]}{end}")
        elif key in words:
            out.append(words[key])
    return out


def money(v: float, sign: bool = False, million: bool = False) -> tuple[str, str]:
    """（文字, 種類）。sign は差と効果。False なら水準で、マイナスのときだけ符号を付ける。"""
    if v == 0:
        return "0円", "oku1"
    x, unit, kind = _q(v, 2), "億円", "oku1"
    if million or x == 0:
        x, unit, kind = _q(v), "百万円", "mil1"
        if x == 0:
            return "ほぼ0円", "mil1"
    return ("−" if x < 0 else "＋" if sign else "") + str(abs(x)) + unit, kind


class Notes:
    """資料に載せた数字の一覧。"""

    def __init__(self):
        self.rows, self.where, self.file = [], "", "pptx"

    def add(self, item, raw, kind, text, way=None):
        """資料に載せる数字を1つ記録する。way は、すぐ後ろに書く向きの言葉（プラスのとき、マイナスのとき）。元の値の符号と言葉が合うかを、保存後に照合する。sign は、＋−の書き方（signed＝付ける、level＝マイナスだけ、absolute＝文の言葉で向きを示すので付けない）。"""
        if any(c.isdigit() for c in text):
            sign = "signed" if text[:1] in "＋−" else "absolute" if raw is not None and raw < 0 and "ほぼ0" not in text else "level"
            self.rows.append({"file": self.file, "where": self.where, "item": item, "raw": raw, "kind": kind, "text": text, "sign": sign, "unit": _tokens(text)[0][2], **({"way": list(way)} if way else {})})
        return text

    def count(self, item, n, unit="件"):
        return self.add("calc:" + item, n, "count", f"{n}{unit}")

    def month(self, item, value):
        """レートの年月。月まで照合できるように、202509 の形で一覧に残す。"""
        n = _ym(value)
        return self.add(f"calc:年月（{item}）", n, "month", f"{n // 100}年{n % 100}月")

    def said(self, path, text, page, place=None):
        """画面のデータの文（path）をそのまま載せる。文の中の数字は、出てくる順に、元の値の場所と一緒に一覧へ載せる。元の値が決まらない数字は、照合で止まる。place は、ノートの段落。"""
        for j, token in enumerate(_said(text)):
            sign, size, unit, word = token
            base = _said_from(page, path, text)[j]
            self.rows.append({"file": self.file, "where": self.where, "item": f"calc:文の中の数（{path}・{j}）", "raw": _amount(token), "kind": "said", "text": "".join(token), "sign": "signed" if sign else "level", "unit": unit, "from": base and base[0], "base": base and base[1], "round": f"小数{_decimals(size)}桁に四捨五入", **({"place": place} if place else {}), **({"way": [word, word]} if word else {})})
        return text

    def unconfirmed(self, page):
        """照合する元データがないレートの月。文は画面のデータのまま使い、年月を一覧に載せる。"""
        rows = page["fx_in"]["checked"]["unconfirmed"]
        for i, x in enumerate(rows):
            for j, m in enumerate(MONTH.finditer(x["why"])):
                self.add(f"calc:照合していないレートの年月（{i}・{j}）", _ym(m[0]), "month", m[0])
        return "".join(x["why"] + "。" for x in rows)

    def free(self, i, text):
        """為替の知らせの文。会社の番号や件数は、文から決まった順に取り出し、画面のデータの同じ文と照合する。"""
        for j, (_, size, unit, _) in enumerate(_tokens(text)):
            self.add(f"calc:知らせの数（{i}・{j}）", int(size), "count", size + unit)
        return text

    def fixed(self, item, v, unit="億円", sign=True):
        """小数2桁の額やレート（感応度、1ドルの円、過去の外れ）。v は、億円なら百万円の値、円や%ならそのままの値。"""
        size = _q(abs(v), 2 if unit == "億円" else 0, 2)
        if v and not size:
            return self.add(item, v, "oku2" if unit == "億円" else "num2", "ほぼ0" + unit)
        return self.add(item, v, "oku2" if unit == "億円" else "num2", ("−" if v < 0 else "＋" if sign and v else "") + f"{size}{unit}")

    def points(self, kit):
        """要点の文の中の数字を、その行のカードと、同じ家族・同じ指標のカードとだけ突き合わせて載せる。合うものがなければ raw は null（試験で止まる）。"""
        cards = {c["id"]: c for c in kit["cards"] if isinstance(c.get("value"), (int, float))}
        for line in kit["points"]["lines"]:
            own = [cards[i] for i in line["cards"] if i in cards]
            shape = r"([−＋]?\d+\.\d+|\d+(?=%)|ほぼ0|(?<![\d.])0)(億円|百万円|円|日|ポイント|%)" + f"({WAY})?"
            head, _, tail = line["text"].partition("内訳未確認の差")      # この言葉の後の数字は、内訳未確認の差だけを指す
            found = re.findall(shape, head) + re.findall(shape, tail)
            before = len(re.findall(shape, head))
            unsent = [(x["id"], x["value"]) for x in cards.values() if x["key"]["metric"] == "unknown" and x["key"]["subject"] == "group"]
            pair = lambda c: (c["id"], c["value"])  # noqa: E731
            family = [x for x in cards.values() if own and own[0]["parent"] and x["parent"] == own[0]["parent"]]
            children = [c for c in own[1:] if c["parent"] == own[0]["id"]]
            if children:                                    # 内訳：親、示した子、確認済みのそのほか、内訳未確認の差
                unknown = [x for x in cards.values() if x["parent"] == own[0]["id"] and x["key"]["metric"] == "unknown"]
                rest = Decimal(repr(own[0]["value"])) - sum(Decimal(repr(c["value"])) for c in children + unknown)
                near = [pair(own[0]), *map(pair, children), (f"{own[0]['id']}−示した内訳", float(rest)), *map(pair, unknown)]
            elif line.get("rel") == "幅":
                near = [*map(pair, own[:2]), *((f"bridge.budget.{c}.short", kit["page"]["bridge"]["budget"][c]["short"]) for c in ("下振れ", "上振れ"))]
            elif any(word in line["text"] for word in ("一番大きい", "ほぼ同じ大きさ")):      # 順位：示したカード、同じ家族
                near = [*map(pair, own), *(pair(x) for x in family if x not in own and x["key"]["metric"] != "unknown")]
                if "標準原価の改定の一時的な影響" in line["text"]:      # 文の終わりに続けた、工場の費用の一度だけの分と、除いた額
                    once = kit["page"]["once"]["total"]
                    near += [("once.total", once), ("一度だけを除いた工場の費用（計）", next(f for f in kit["page"]["factors"] if f["key"] == "plant")["total"] - once)]
            else:                                           # 比較：数字が2つなら、1つ目は実績や着地そのもの、2つ目は差
                near = [pair(x) for c in own for x in cards.values() if x["key"] == {**c["key"], "compare": None}] if len(found) > 1 or "とほぼ同じ" in line["text"] else []
                near += [("page.talks.recover×100", float(Decimal(repr(kit["page"]["talks"]["recover"])) * 100))] if own and own[0]["key"]["metric"] == "talks" else []
                near += [*map(pair, own), *([("talks.short_after", kit["page"]["talks"]["short_after"])] if own and own[0]["key"]["metric"] == "talks" else [])]
            for place, (number, unit, word) in enumerate(found):
                kind, shift = {"億円": ("oku1", 2), "百万円": ("mil1", 0), "円": ("mil1", 0), "日": ("days1", 0)}.get(unit, ("pct1", 0))
                size, sign = Decimal(number.lstrip("−＋ほぼ")), number[0]
                if place == before and unsent and not children:      # この言葉のあとに、工場の費用の一度だけの分が続くことがある
                    near = [*unsent, *(x for x in near if x[0] == "once.total" or x[0].startswith("一度だけを除いた"))]
                hit = next((x for x in near if abs(_q(x[1], shift)) == size and (sign not in "−＋" or (x[1] < 0) == (sign == "−"))), None)
                if hit:
                    near.remove(hit)                        # 同じ値を2回使わない（出てくる順に役割が決まる）
                name, raw = hit or ("元の値が見つからない", None)
                self.add(f"calc:要点（{name}）", raw, kind, number + unit, SHORT if name.endswith(".short") and word in SHORT else WAYS.get(word))      # 足りない額は、プラスが「届かない」、マイナスが「上回る」
            rates = (kit["page"].get("fx_in") or {}).get("rates") or {}
            for m in MONTH.finditer(line["text"]):          # レートの年月。文と画面のデータが違えば、一覧と合わず照合で止まる
                near = [(c, x["month"]) for c, x in rates.items()]
                c, month = next((x for x in near if _ym(x[1]) == _ym(m[0])), near[0] if near else (None, None))
                if month:
                    self.month(f"fx_in.rates.{c}.month", month)
            for c in own:                                   # 必ず出す2行目と4行目の、表示して0の差。「ほぼ0」には単位が付かない
                if c["key"]["metric"] in ("carry", "deal", "stock") and abs(c["value"]) < 0.5:
                    self.add(f"calc:要点（{c['id']}）", c["value"], "oku2", "差は、ほぼ0")
            if "試算は、ほぼ0" in line["text"]:
                self.add("talks.effect", kit["page"]["talks"]["effect"], "oku2", "試算は、ほぼ0")

    def percent(self, item, v, sign=False, way=None):
        """前提の割合（0.3 など）。一覧には%にした値を残す。"""
        value = float(Decimal(repr(v)) * 100)
        return self.add(f"calc:{item}×100", value, "pct1", ("−" if v < 0 else "＋") * sign + f"{abs(value):g}%", way)

    def column(self, values):
        """並べて比べる金額の書き方を返す。単位は億円にそろえ、桁は、0でない額が0に見えない1〜2桁にする。2桁でも0になる額は「ほぼ0円」。"""
        digits = 2 if any(v and not _q(abs(v), 2, 1) for v in values if v is not None) else 1

        def write(item, v, sign=False, absolute=False):
            size = _q(abs(v), 2, digits)
            if v and not size:
                return self.add(item, v, "oku2", "ほぼ0円")
            return self.add(item, v, f"oku{digits}", ("" if absolute or not size else "−" if v < 0 else "＋" if sign else "") + f"{size}億円")
        return write

    def money(self, item, v, sign=False, million=False, absolute=False, way=None):
        text, kind = money(abs(v) if absolute else v, sign, million)
        return self.add(item, v, kind, text, way)


def side(notes, items, word, total, quote=False, tail=None):
    """側の文。items は［名前, 値, 場所］。total は、その側の合計［場所, 値］（共通データ）。"""
    items = [x for x in items if x[1]]
    big = sorted(items, key=lambda x: -abs(x[1]))            # 少額の要因も外さない。首位との差が0.5百万円未満なら、少額でも同じ順位
    name = (lambda s: f"「{s}」") if quote else (lambda s: s)
    if not items:
        return None
    if small(big[0][1]):                                     # その側の全部が少額
        return f"{word}は少額の{notes.count('少額の件数（' + '、'.join(x[2] for x in items) + '）', len(items))}で合計{notes.money(total[0], total[1], True)}"
    top = Decimal(repr(abs(big[0][1])))
    tied = [x for x in big if top - Decimal(repr(abs(x[1]))) < Decimal("0.5")]
    values = [notes.money(x[2], x[1], True) for x in (tied if len(tied) <= 3 else tied[:1])] if len(tied) > 1 else []
    alike = '同じ大きさの数（' + '、'.join(x[2] for x in tied) + '）'
    if len(tied) == 2:
        return f"{word}は{name(tied[0][0])}と{name(tied[1][0])}がほぼ同じ大きさ（{'、'.join(values)}）"
    if len(tied) == 3:
        return f"{word}は{'、'.join(name(x[0]) for x in tied)}の{notes.count(alike, 3, 'つ')}がほぼ同じ大きさ（{'、'.join(values)}）"
    if len(tied) > 3:
        return f"{word}は{'、'.join(name(x[0]) for x in tied[:3])}など{notes.count(alike, len(tied), 'つ')}がほぼ同じ大きさ（1つ{values[0]}前後）"
    million = len(big) > 1 and money(abs(big[0][1]))[0] == money(abs(big[1][1]))[0]
    return f"{word}の最大は{name(big[0][0])}（{notes.money(big[0][2], big[0][1], True, million)}{tail(big[0][2]) if tail else ''}）"


def sides(notes, rows, diff, words, page, name, share=False, quote=False):
    """name は、側の合計を持つ共通データの名前（factors か to_common）。"""
    total = lambda way: (f"derived.side_total.{name}.{way}", page["derived"]["side_total"][name][way])  # noqa: E731
    groups = [([x for x in rows if x[1] < 0], words[0], total("minus")), ([x for x in rows if x[1] > 0], words[1], total("plus"))]
    order = groups if small(diff) or diff < 0 else groups[::-1]
    top = lambda g: max([abs(x[1]) for x in g[0] if not small(x[1])] or [0])  # noqa: E731
    use = order if small(diff) or top(order[1]) >= top(order[0]) else order[:1]

    def tail(word):
        def make(place):
            share = page["derived"]["share"][place]
            tenth = int(_q(share, 1, 0))
            part = word.replace("側", "分")
            if tenth == 0:
                return ""
            return f"、{part}のほぼ全部" if tenth == 10 else "、" + notes.add(f"calc:derived.share[{place}]", share, "wari", f"{part}の約{tenth}割")
        return make
    out = [side(notes, g, w, t, quote, tail(w) if share and i == 0 else None) for i, (g, w, t) in enumerate(use)]
    return [x for x in out if x]


# ---------------------------------------------------------------- PowerPoint の部品
class Deck:
    def __init__(self, kit, notes):
        self.prs, self.kit, self.notes = Presentation(), kit, notes
        self.prs.slide_width, self.prs.slide_height = Inches(13.333), Inches(7.5)

    def page(self, title: str):
        self.slide = self.prs.slides.add_slide(self.prs.slide_layouts[5])      # 題の欄がある白紙。読み上げと一覧が、題として扱える
        width = lambda s: sum(1 if ord(c) > 255 else 0.58 for c in s)  # noqa: E731
        first, _, rest = title.partition("。")          # 長い題は、文の切れ目で2行にする
        lines = [title] if width(title) <= 33 or not rest else [first + "。", rest]
        rows = lambda size: sum(-(-width(x) // (12.33 * 72 * 0.97 / size)) for x in lines)  # noqa: E731
        size = 26 if rows(26) == 1 else 24
        if rows(24) > 3:                                     # 3行に入らない題は、1文目だけを題にし、続きをすぐ下に置く
            small_size = next((s for s in (18, 16, 14, 12) if -(-width(rest) * s // (12.33 * 72 * 0.95)) * s * 1.3 <= 0.78 * 72), 11)
            self.text(0.5, 0.05, 12.33, 0.44, [first + "。"], 24, bold=True, anchor=MSO_ANCHOR.MIDDLE, shape=self.slide.shapes.title)
            self.text(0.5, 0.5, 12.33, 0.8, [rest], small_size, bold=True, anchor=MSO_ANCHOR.MIDDLE)
            lines = []
        tall = rows(size) > 2                                # 3行になる題だけ、上の余白を使う
        if lines:
            self.text(0.5, 0.05 if tall else 0.3, 12.33, 1.25 if tall else 0.98, lines, size, bold=True, anchor=MSO_ANCHOR.MIDDLE, shape=self.slide.shapes.title)
        self.box(0.5, 1.32, 12.33, 0.025, TEXT)
        meta = self.kit["page"]["meta"]
        self.text(0.5, 7.02, 11.35, 0.34, [f"{meta['close_label']}｜架空データ｜資料の番号 {self.kit['number']}｜金額は原則 億円、少額は百万円。四捨五入のため、足した額と合わないことがある"], 11, SUB)
        self.text(11.9, 7.02, 0.93, 0.34, [str(len(self.prs.slides))], 11, SUB, align=PP_ALIGN.RIGHT)
        self.notes.where = f"スライド{len(self.prs.slides)}"
        if meta.get("trial"):
            self.text(0.5, 0.06, 12.33, 0.22, [str(meta["trial"])], 12, NEG, True, PP_ALIGN.RIGHT)

    def box(self, x, y, w, h, fill=None, line=None, dash=False, weight=1.0):
        s = self.slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
        s._element.spPr.append(s._element.makeelement(qn("a:effectLst"), {}))        # 影を付けない
        style = s._element.find(qn("p:style"))
        if style is not None:
            s._element.remove(style)
        if fill is None:
            s.fill.background()
        else:
            s.fill.solid()
            s.fill.fore_color.rgb = fill
        if line is None:
            s.line.fill.background()
        else:
            s.line.color.rgb, s.line.width = line, Pt(weight)
            if dash:
                s.line.dash_style = 4
        mark = s._element.nvSpPr.cNvPr                      # 線・枠・棒は飾り。値は隣の文字にあるので、読み上げでは飛ばす印を付ける
        ext = mark.makeelement(qn("a:extLst"), {})
        ext.append(ext.makeelement(qn("a:ext"), {"uri": "{C183D7F6-B498-43B3-948B-1728B52AA6E4}"}))
        ext[0].append(ext.makeelement("{http://schemas.microsoft.com/office/drawing/2017/decorative}decorative", {"val": "1"}))
        mark.append(ext)
        return s

    def run(self, paragraph, text, size, color=TEXT, bold=False):
        r = paragraph.add_run()
        r.text, r.font.size, r.font.bold, r.font.name, r.font.color.rgb = text, Pt(size), bold, FONT, color
        r._r.get_or_add_rPr().append(r._r.makeelement(qn("a:ea"), {"typeface": FONT}))

    def text(self, x, y, w, h, lines, size=14, color=TEXT, bold=False, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP, space=0, gap=None, shape=None):
        """lines の1つは、文字か、［文字, 大きさ, 色, 太字］の並び（1行の中で変える）。"""
        if shape is None:
            s = self.slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        else:
            s = shape
            s.left, s.top, s.width, s.height, s.name = Inches(x), Inches(y), Inches(w), Inches(h), "題"
        f = s.text_frame
        f.word_wrap, f.vertical_anchor = True, anchor
        f.margin_left = f.margin_right = f.margin_top = f.margin_bottom = Emu(0)
        for i, line in enumerate(lines):
            p = f.paragraphs[0] if i == 0 else f.add_paragraph()
            p.alignment, p.space_after = align, Pt(space)
            parts = [[line]] if isinstance(line, str) else line
            tallest = max(part[1] if not isinstance(part, str) and len(part) > 1 else size for part in parts)
            p.line_spacing = Pt(round(tallest * PITCH * (gap or 1.0), 1))       # 行の間隔は字体まかせにせず、点数で決める
            for part in parts:
                part = [part] if isinstance(part, str) else part
                head, *more = part[0].split("\v")              # 縦タブは、段落の中の改行
                for tail in more:
                    self.run(p, head, part[1] if len(part) > 1 else size, part[2] if len(part) > 2 and part[2] is not None else color, part[3] if len(part) > 3 else bold)
                    p.add_line_break()
                    head = tail
                self.run(p, head, part[1] if len(part) > 1 else size, part[2] if len(part) > 2 and part[2] is not None else color, part[3] if len(part) > 3 else bold)
        return s

    def table(self, x, y, widths, rows, size=12, height=0.32, bold_last=False, tint=(), left=(), head=None):
        """rows の1つ目は見出し。値は文字か、（文字, 色）。"""
        t = self.slide.shapes.add_table(len(rows), len(widths), Inches(x), Inches(y), Inches(sum(widths)), Inches(height * len(rows))).table
        t._tbl.tblPr.set("firstRow", "1")                  # 1行目は見出し。色と太字は下で決める
        t._tbl.tblPr.set("bandRow", "0")
        for i, w in enumerate(widths):
            t.columns[i].width = Inches(w)
        for r, row in enumerate(rows):
            t.rows[r].height = Inches(head if head and r == 0 else height)
            for c, value in enumerate(row):
                cell = t.cell(r, c)
                value, color = value if isinstance(value, tuple) else (value, None)
                cell.fill.solid()
                cell.fill.fore_color.rgb = SOFT if r == 0 or (r, c) in tint else WHITE
                cell.margin_left = cell.margin_right = Inches(0.06)
                cell.margin_top = cell.margin_bottom = Inches(0.02)
                cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                parts = value if isinstance(value, list) else [[value, size, color or TEXT, r == 0 or (bold_last and r == len(rows) - 1)]]
                for i, part in enumerate(parts):            # 1つのます目に2行（名前と前提など）を入れるときは、行ごとに大きさを変える
                    p = cell.text_frame.paragraphs[0] if i == 0 else cell.text_frame.add_paragraph()
                    p.alignment, p.line_spacing = PP_ALIGN.LEFT if c == 0 or c in left else PP_ALIGN.RIGHT, Pt(round(part[1] * PITCH, 1))
                    self.run(p, *part)

    def bars(self, x, y, w, h, rows, floor=0.0, label=2.9, value=1.25):
        """橋の横棒。rows は［名前, 値, 種類（level・delta・rest）, 表示］。floor は棒の左端の値。"""
        run, spans, self.tiny = 0.0, [], False                 # tiny：見えるように、最小の長さで描いた棒があるか
        for _, v, kind, _ in rows:
            a, b = (0.0, v) if kind == "level" else (run, run + v)
            run = b if kind != "rest" else run
            spans.append((min(a, b), max(a, b)))
        low = floor if floor else min(0.0, *(a for a, _ in spans))
        high = max(b for _, b in spans)
        step, width = h / len(rows), w - label - value - 0.2
        scale = width / (high - low) if high > low else 0
        if low < 0 < high:                                  # 赤字をまたぐときは、0円の位置に線を引く
            self.box(x + label + 0.1 - low * scale, y, 0.012, h, TEXT)
        for i, ((name, v, kind, shown), (a, b)) in enumerate(zip(rows, spans)):
            top = y + i * step
            self.text(x, top, label, step, [name], 13, bold=kind == "level", anchor=MSO_ANCHOR.MIDDLE)
            a = max(a, low)
            size, thick = max((b - a) * scale, 0.02), min(step * 0.56, 0.3)
            self.tiny = self.tiny or bool(v) and (b - a) * scale < 0.02
            start = x + label + 0.1 + ((b - low) * scale - size if kind == "delta" and v < 0 else (a - low) * scale)      # 短いマイナスの棒は、右端をそろえて左へ伸ばす
            bar = (start, top + (step - thick) / 2, size, thick)
            if kind == "rest" and v:
                self.box(*bar, None, TEXT, True, 1.5)
            elif kind == "level" or v:                       # 0円の棒は描かない
                self.box(*bar, LEVEL if kind == "level" else NEG if v < 0 else POS)
            self.text(x + w - value, top, value, step, [shown], 14, NEG if kind == "delta" and v < 0 else POS if kind == "delta" and v > 0 else TEXT, True, PP_ALIGN.RIGHT, MSO_ANCHOR.MIDDLE)
        return low


LIFT = ("上げている", "下げている")


def _loose(page, names, notes, rest_name):
    """製品の付かない売上の説明（画面の7章と同じ内容）。額の前までの文。"""
    items = [f"{names[x['entity']]}の第{x['period']}期に、製品の付かない売上{notes.money(f'loose.items[{i}].value', x['value'], True)}" + (f"（前年度の期末に同じ額の{'＋' if x['value'] < 0 else '−'}あり）" if x["reversal"] else "") for i, x in enumerate(page["loose"]["items"])]
    return "、".join(items) + f"がある。「{rest_name}」に入る。一度きりの可能性があるが、続く差に含めていて、"


def _names(kit):
    return {**kit["page"]["meta"]["entities"], "CONS": "連結", "ADJ": "連結調整"}


def _signed(notes, item, v):
    """表の中の差。億円・小数2桁にそろえる（単位を混ぜず、小さい額も消さない）。"""
    size = _q(abs(v), 2, 2)
    if v and not size:
        return notes.add(item, v, "oku2", "ほぼ0"), None
    shown = ("" if v == 0 else "−" if v < 0 else "＋") + str(size)
    notes.add(item, v, "oku2", shown)
    return shown, None if v == 0 else NEG if v < 0 else POS


class Item(NamedTuple):
    """画面のデータの値1つと、その場所。"""
    path: str
    value: object


class Fx(NamedTuple):
    """着地に入れた為替（画面のデータの fx_in）。場所を知っているのは _fx だけ。"""
    before: dict                    # ケース → 為替を入れる前の着地
    total: dict                     # ケース → 着地に入れた為替
    after: dict                     # ケース → 入れた後の着地
    parts: list                     # ［名前, {会社: 値}, 合計］。要因ごと
    split: list                     # 同じ形。「取引のレート」の中身（ドル建ての売上と仕入れ）。要因とは別に持ち、合計には足さない
    trade: str                      # 「取引のレート」の名前
    currency: list                  # 同じ形。通貨ごと
    by: dict                        # 会社 → 為替の合計
    rates: dict                     # 通貨 → {rate, month}
    market: bool                    # True＝市場のレート、False＝会社（CFO）が決めた率
    guessed: bool                   # True＝締めた月のレートがなく、前の月などで代わりにした
    gaps: list                      # ［会社, 通貨, 予算のレート, 使ったレート, 差（%）］
    sense: dict                     # yen・peso → {"by": {会社: 値}, "total": 値}。ないときは空
    miss: dict                      # before・after → 年度（か all）→ {whole, each, offset}。億円と%。ないときは空
    past: list                      # ［会社, もう過ぎた現地の月］。過ぎた月に実際のレートを使った会社だけ
    notices: list


WHO = ("1000", "2000", "3000", "4000", "ADJ")      # 為替の表の列。ADJ は、連結だけに出る端数


def _fx(page):
    """fx_in を読む。為替を入れていないとき（fx_in がないとき）は None。"""
    f = page.get("fx_in")
    if not f:
        return None
    at = lambda path: Item("fx_in." + path, _at(page, "fx_in." + path))  # noqa: E731
    cases = lambda k: {c: at(f"{k}.{c}") for c in CASES}  # noqa: E731
    table = lambda k, names, total: [(names[x], {e: at(f"{k}.{x}.{e}") for e in WHO}, at(f"{total}.{x}")) for x in names if x in f[k]]  # noqa: E731
    sense, miss, rates = f.get("sensitivity") or {}, f.get("miss") or {}, f["rates"]
    return Fx(cases("before"), cases("total"), cases("after"), table("parts", f["part_names"], "part_total"),
              [(ja, {e: at(f"tx_split.{e}.{k}") for e in WHO}, Item(f"calc:取引のレートの内訳の合計（{k}）", _split_total(page, k))) for k, ja in f["tx_split_names"].items()], f["part_names"]["tx"], table("currency", f["currency_names"], "currency_total"), {e: at(f"by.{e}") for e in WHO},
              {c: {k: at(f"rates.{c}.{k}") for k in ("rate", "month")} for c in rates}, all(x["source"] == "market" for x in rates.values()), any(x["estimated"] for x in rates.values()),
              [(e, c, at(f"rates.{c}.budget.{e}"), at(f"rates.{c}.rate"), Item(f"calc:予算のレートとの差（{e}・{c}）", _rate_gap(page, e, c))) for e in WHO[:4] for c in ("USD", "CNY", "MXN") if e in rates.get(c, {}).get("budget", {})],
              {k: {"by": {e: at(f"sensitivity_by.{k}.{e}") for e in WHO[:4]}, "total": at(f"sensitivity.{k}")} for k in ("yen", "peso") if k in sense},
              {k: {y: {x: at(f"miss.{k}.{y}.{x}") for x in ("whole", "each", "offset")} for y in miss[k]} for k in ("before", "after") if k in miss},
              [(e, f["words"][e]["past"]) for e in WHO[:4] if f["words"][e]["past"] != "なし"], f.get("notices") or [])


def _rate_gap(page, entity, currency):
    """使ったレートが、予算のレートより何%高いか（画面のデータの2つのレートから）。"""
    x = page["fx_in"]["rates"][currency]
    return (x["rate"] / x["budget"][entity] - 1) * 100


def _burden(page, key):
    """工場の費用（一度だけの費用を除く）か材料の値上がりの、会社ごとの差。"""
    by = next(f["by"] for f in page["factors"] if f["key"] == key) or {}
    once = page["once"]["by"] if key == "plant" else {}
    return {k: _sum((by[k], -once.get(k, 0.0))) for k in WHO[:4] if k in by}


def _split_total(page, kind):
    """「取引のレート」の中身（sales か purchases）の、4社の合計。"""
    return _sum(v[kind] for v in page["fx_in"]["tx_split"].values())


def _fx_reason(page, fx, names, notes):
    """為替が効く理由（1〜2行）。いちばん大きい会社と、その中でいちばん大きい要因を、画面のデータから選ぶ。"""
    who = max(WHO[:4], key=lambda e: abs(fx.by[e].value))
    name, by, _ = max(fx.parts, key=lambda p: abs(p[1][who].value))
    amount = f"「{name}」{notes.money(by[who].path, by[who].value, True)}"
    own, x = next(((c, x) for c, x in page["fx_in"]["per_usd"].items() if x["entity"] == who), (None, None))
    proof = page["fx_in"]["evidence"]                       # 売買の通貨。円建ての売買がある会社に「ドル建て」と書かない
    traded = {piece["currency"] for k in ("tx_sales", "tx_purchases") for piece in proof[k][who]["pieces"]}
    if x and name == fx.trade and traded == {"USD"}:        # 取引のレートは差し引きの額なので、売上と仕入れを分けて書く
        cut, up, word = page["fx_in"]["tx_split"][who], x["stronger"] > 0, CURRENCY[own]
        if cut["sales"] * x["stronger"] < 0:
            part = lambda k: notes.money(f"fx_in.tx_split.{who}.{k}", cut[k], True)  # noqa: E731
            rate = notes.add(f"calc:fx_in.per_usd.{own}.stronger×100", x["stronger"] * 100, "pct1", f"{_q(abs(x['stronger'] * 100))}%", ("高い", "安い"))
            second = f"ドル建ての仕入れは{'安く' if cut['purchases'] > 0 else '高く'}なる（{part('purchases')}）。差し引きが{amount}" if cut["purchases"] else f"これが{amount}"
            return [f"理由：{word}が、ドルに対して予算より{rate}{'高い' if up else '安い'}。{names[who]}のドル建ての売上は、{word}に直すと{'目減りする' if up else '増える'}（{part('sales')}）", [[second, 13, TEXT, False]]]
    return [f"いちばん大きいのは{names[who]}で、その中では{amount}"]


def _fx_source(fx):
    """見通しのレートの出どころ。市場のレート、CFOが決めた率、予算のレートのまま、の3通り。"""
    if not fx.rates:
        return "残りの月は、予算のレートのまま計算した。"
    return "レートは市場のレート（架空）で、会社が決めた率ではない。" if fx.market else "レートはCFOが決めた率。"


def _fx_months(fx, notes):
    """レートの年月。通貨で違うときは、通貨ごとに書く。"""
    rates = {c: x["month"] for c, x in fx.rates.items()}
    if len({_ym(x.value) for x in rates.values()}) == 1:
        x = next(iter(rates.values()))
        return notes.month(x.path, x.value)
    return "、".join(f"{CURRENCY.get(c, c)}は{notes.month(x.path, x.value)}" for c, x in rates.items())


def _fx_slide(deck, notes, names, page, fx, mark):
    """為替の1枚目：なぜ着地が動くか。左が会社ごとの棒、右が会社×要因の表。"""
    names = {**names, "ADJ": "連結・換算の端数"}
    total, shade = fx.total["基本"], lambda v: NEG if v <= -0.5 else POS if v >= 0.5 else TEXT  # noqa: E731
    top = max(WHO[:4], key=lambda e: abs(fx.by[e].value))
    if small(total.value):
        title = "為替の影響は、差し引きでほぼなし"
    else:
        title = f"為替は、着地見込みを{notes.money(total.path, total.value, absolute=True, way=LIFT)}{'下げている' if total.value < 0 else '上げている'}"
    deck.page(f"{mark}{title}。会社ごとの最大は{names[top]}（{notes.money(fx.by[top].path, fx.by[top].value, True)}）")
    deck.text(0.5, 1.42, 12.33, 0.5, _fx_reason(page, fx, names, notes), 14, bold=True, anchor=MSO_ANCHOR.MIDDLE)
    # 左：会社ごとの棒
    deck.text(0.5, 2.05, 3.9, 0.3, ["会社ごとの影響（基本ケース）"], 14, SUB, True)
    rows = [(names[e], fx.by[e]) for e in WHO]
    low, high = min(0.0, *(x.value for _, x in rows)), max(0.0, *(x.value for _, x in rows))
    left, room = 1.5, 1.7
    scale = room / (high - low) if high > low else 0.0
    zero = left - low * scale
    cell = notes.column([x.value for _, x in rows] + [total.value])
    step, tiny = 0.5, False
    deck.box(zero - 0.006, 2.45, 0.012, step * len(rows), TEXT)      # 基準線を先に描き、棒は線の外側から始める
    for i, (name, x) in enumerate(rows):
        y = 2.45 + i * step
        deck.text(0.5, y, 1.0, step, ["連結・換算\vの端数" if i == len(rows) - 1 else name], 14 if i < len(rows) - 1 else 12, anchor=MSO_ANCHOR.MIDDLE)
        if x.value:
            size = max(abs(x.value) * scale, 0.025)
            tiny = tiny or abs(x.value) * scale < 0.025
            deck.box(zero - 0.006 - size if x.value < 0 else zero + 0.006, y + 0.1, size, step - 0.2, NEG if x.value < 0 else POS)
        deck.text(3.2, y, 1.15, step, [cell(x.path, x.value, True)], 14, shade(x.value), True, PP_ALIGN.RIGHT, MSO_ANCHOR.MIDDLE)
    y = 2.45 + step * len(rows) + 0.04
    deck.box(0.5, y, 3.85, 0.015, LINE)
    deck.text(0.5, y + 0.03, 1.0, 0.42, ["合計"], 14, bold=True, anchor=MSO_ANCHOR.MIDDLE)
    deck.text(3.2, y + 0.03, 1.15, 0.42, [cell(total.path, total.value, True)], 14, shade(total.value), True, PP_ALIGN.RIGHT, MSO_ANCHOR.MIDDLE)
    # 右：会社×要因。額の大きい要因から並べる
    deck.text(4.7, 2.05, 8.13, 0.3, ["会社×要因（億円。プラスは営業利益が増える、マイナスは減る）"], 14, SUB, True)
    table = [["要因", *(names[e] for e in WHO[:4]), "端数", "合計"]]
    for name, by, whole in sorted(fx.parts, key=lambda p: -abs(p[2].value)):
        table.append([name, *(_signed(notes, x.path, x.value) for x in by.values()), _signed(notes, whole.path, whole.value)])
        if name == fx.trade:
            table += [["うち " + ja.partition("（")[0], *(_signed(notes, x.path, x.value) for x in cut.values()), _signed(notes, all_.path, all_.value)] for ja, cut, all_ in fx.split]
    table.append(["合計（着地に入れた為替）", *(_signed(notes, x.path, x.value) for x in fx.by.values()), _signed(notes, total.path, total.value)])
    column = WHO.index(top) + 1
    deck.table(4.7, 2.42, [3.15] + [0.83] * 6, table, 12, 0.305, True, {(len(table) - 1, c) for c in range(7)} | {(r, column) for r in range(1, len(table))})
    # 下：入れる前と後
    a, b = fx.before["基本"], fx.after["基本"]
    deck.box(0.5, 5.86, 12.33, 0.46, SOFT)
    line = page["bridge"]["budget"]["基本"]
    if "deal" in line:                                       # 為替のあとに、2つの差を足すと着地になる
        flow = [["為替を入れる前 ", 13], [notes.money(a.path, a.value), 16, TEXT, True]]
        for word, path, value in (("為替", total.path, total.value), ("リベートの直し", "bridge.budget.基本.deal", line["deal"]), ("在庫の直し", "bridge.budget.基本.stock", line["stock"])):
            flow += [[f" → {word} ", 13], [notes.money(path, value, True), 16, TEXT, True]]
        flow += [[" → 着地見込み ", 13], [notes.money("landing.common.基本.landing", page["landing"]["common"]["基本"]["landing"]), 18, TEXT, True]]
    else:
        flow = [["ランニングアウトルック（着地見込み）　為替を入れる前 ", 14], [notes.money(a.path, a.value), 18, TEXT, True], ["　→　入れた後 ", 14], [notes.money(b.path, b.value), 18, TEXT, True]]
    deck.text(0.65, 5.86, 12.0, 0.46, [flow], 14, anchor=MSO_ANCHOR.MIDDLE)
    deck.text(0.5, 6.38, 12.33, 0.62, [*([[["知らせ：" + "、".join(dict.fromkeys(f"{x['name']}の{x['kind']}" for x in fx.notices[:2])) + ("など" if len(fx.notices) > 2 else "") + "は、データが足りず、代わりの方法で計算した。中身はExcelの「為替」のシート", 12, NEG, True]]] if fx.notices else []),
                                      *(["色を付けた列は影響が最大の会社。" + ("小さい棒は最小の長さ。" if tiny else "") + "表の為替は、リベートと在庫の直しの分を含まない。",
                                         "費用は会社の通貨とみなした（材料の元の通貨は未確認）。為替予約は含まない。締めた月の「為替」の要因とは別。"] if "deal" in line else
                                        ["色を付けた列は、影響がいちばん大きい会社。" + ("ごく小さい棒は、見えるように最小の長さで描いた（金額に比例しない）。" if tiny else ""),
                                         "費用は会社の通貨とみなした（材料の元の通貨は未確認）。為替予約は含まない。締めた月の「為替」の要因とは別のもの。"])], 13, SUB)


def _fx_rates_slide(deck, notes, names, page, fx, mark):
    """為替の2枚目：使ったレート、レートが動いたときの着地見込み、過去の外れの3列。"""
    if {"yen", "peso"} <= fx.sense.keys():
        yen, peso = (fx.sense[k]["total"] for k in ("yen", "peso"))
        title = f"1ドルが1円上がると、着地見込みは{notes.fixed(yen.path, yen.value)}。1ドルが1ペソ上がると{notes.fixed(peso.path, peso.value)}"
    else:
        title = "着地見込みに使った為替レートと、過去の外れ"
    deck.page(mark + title)
    # 左：レート
    first = next(iter(fx.rates.values()), None)
    if first:
        deck.text(0.5, 1.5, 7.0, 0.3, ["使ったレート（" + (_fx_months(fx, notes) + "の月平均" + ("で代用" if fx.guessed else "") if fx.market else "CFOが決めた率") + "）"], 14, SUB, True)
        table = [["1ドル・1元・1ペソが何円か", "予算", "使ったレート", "予算との差"]]
        for who, money_, budget, rate, gap in fx.gaps:
            table.append([f"{CURRENCY[money_]}（{names[who]}）", notes.fixed(budget.path, budget.value, "円", False), notes.fixed(rate.path, rate.value, "円", False), notes.add(gap.path, gap.value, "pct1", "ほぼ0%" if gap.value and not _q(abs(gap.value)) else ("−" if gap.value < 0 else "＋" if gap.value else "") + f"{_q(abs(gap.value))}%")])
        deck.table(0.5, 1.87, [2.8, 1.35, 1.5, 1.35], table, 14, 0.36)
        against = []                                        # 円に対する率だけでは、ドル建ての取引への効き方が分からないので、ドルに対する率も書く
        for c, x in page["fx_in"]["per_usd"].items():
            v = x["stronger"] * 100
            against.append(f"{CURRENCY[c]} " + (notes.add(f"calc:fx_in.per_usd.{c}.stronger×100", v, "pct1", f"{_q(abs(v))}%", ("高い", "安い")) + ("高い" if v > 0 else "安い") if _q(abs(v)) else "ほぼ同じ"))
        deck.text(0.5, 4.12, 7.0, 0.5, ["「予算との差」は円に対する率で、プラスは利益の増加を意味しない。" + (f"ドルに対して予算より：{'、'.join(against)}。" if against else "")], 12, SUB)
    else:
        deck.text(0.5, 1.5, 7.0, 0.6, ["全社で同じ見通しのレートがないため、レートの表は出していない"], 14)
    # 右：感応度
    deck.text(7.9, 1.5, 4.93, 0.3, ["レートが動いたときの着地見込み（感応度）"], 14, SUB, True)
    words = {"yen": ("1ドルが1円上がる（円安）", "元・ペソも、ドルと同じ率で動くとした"), "peso": ("1ドルが1ペソ上がる（ペソ安）", "円とドルの間は動かないとした")}
    for i, (k, x) in enumerate(fx.sense.items()):
        y = 1.87 + i * 1.18
        v = x["total"].value
        deck.box(7.9, y, 4.93, 1.06, None, LINE)
        deck.text(8.05, y, 3.0, 1.06, [[[words[k][0], 14, TEXT, True]], [[words[k][1], 11, SUB]]], 14, anchor=MSO_ANCHOR.MIDDLE)
        deck.text(11.0, y, 1.7, 1.06, [notes.fixed(x["total"].path, v)], 22, NEG if v <= -0.5 else POS if v >= 0.5 else TEXT, True, PP_ALIGN.RIGHT, MSO_ANCHOR.MIDDLE)
    usd = page["fx_in"]["per_usd"]
    if usd:
        pair = lambda c, k: notes.add(f"fx_in.per_usd.{c}.{k}", usd[c][k], "num2", str(_q(usd[c][k], 0, 2)))  # noqa: E731
        deck.text(7.9, 4.2, 4.93, 0.25, ["1ドル：" + "、".join(f"{CURRENCY[c]} {pair(c, 'budget')}→{pair(c, 'rate')}" for c in usd) + "（予算→使った）"], 11, SUB)
    if not fx.sense:
        deck.text(7.9, 1.87, 4.93, 0.6, ["全社で同じ見通しのレートがないため、感応度は出していない"], 14)
    # 下：過去の外れの3列。連結が小さく見えるのは、会社どうしの打ち消しのおかげか
    if fx.miss:
        deck.text(0.5, 4.62, 12.33, 0.3, [f"過去の外れ（終わった年度の締め{notes.count('keep.count', page['keep']['count'], '回')}の平均。着地と年間の実績の差の絶対値）"], 14, SUB, True)
        table = [["", "連結全体", "会社ごとの外れの合計", "打ち消し合って消えた割合"]]
        for k, ja in (("before", "為替を入れる前"), ("after", "為替を入れた後")):
            x = fx.miss[k]["all"]
            table.append([ja, *(notes.add(x[c].path, x[c].value, "num2", f"{_q(x[c].value, 0, 2)}億円") for c in ("whole", "each")), notes.add(x["offset"].path, x["offset"].value, "pct1", f"{_q(x['offset'].value)}%")])
        now = ((page.get("rules") or {}).get("misses") or {}).get("after")      # 今の着地（リベートと在庫も直した後）の外れ。会社ごとには出していない
        if now:
            table.append(["リベート・在庫も直す", notes.add("rules.misses.after.all", now["all"], "num2", f"{_q(now['all'], 0, 2)}億円"), "出していない", "出していない"])
        deck.table(0.5, 4.97, [2.2, 1.6, 2.4, 2.8], table, 14, 0.32 if now else 0.36)
        one, two = (fx.miss[k]["all"] for k in ("before", "after"))
        if two["each"].value < one["each"].value and two["whole"].value > one["whole"].value:
            deck.text(9.8, 4.97, 3.03, 1.2, ["会社ごとの外れの合計は小さくなった。会社どうしの打ち消しが減ったので、連結全体の外れは大きくなった。"], 12)
    else:
        deck.text(0.5, 4.62, 12.33, 0.3, ["終わった年度の記録がないため、過去の外れは出していない"], 14)
    deck.text(0.5, 6.3, 12.33, 0.6, [_fx_source(fx) + (f"もう過ぎた月（{'、'.join(names[e] + 'の' + when for e, when in fx.past)}）は、その月の実際のレートを使った。" if fx.past else ""), notes.unconfirmed(page) + "感応度では、もう過ぎた月は動かさない。"], 12, SUB)


# ---------------------------------------------------------------- リスクと機会
SHARE, SHARE_ITEM = 100, "calc:ro.big.share×100"        # 占める割合は、画面のデータでは 0〜1
NO_BAKED = "すでに起きていて、基本の着地に入っているもの：工場の費用の内訳が未提出のため、出していない"      # ro.baked がないとき。2枚目・ノート・Excelで同じ文


def _beside(page, notes, write=False):
    """着地の橋のとなりに置く参考の額。write のときだけ、数字を一覧に載せて文にする。リベートか在庫を入れていない版では、空。"""
    rules = page.get("rules") or {}
    if not (rules.get("deal") and rules.get("stock")):
        return []
    return ["参考"] if not write else [f"参考（着地に足さない）：今年度のリベートの総額{notes.money('rules.deal.year_total', rules['deal']['year_total'])}、グループ内の利益の消去だけで{notes.money('rules.stock.elimination', rules['stock']['elimination'], True)}。"]


def _ro_reason(page):
    """リスクと機会を出さない理由。画面のデータに文があれば、それを使う。"""
    return page["meta"].get("ro_note") or "着地が決まらないか、残りの月がないため、リスクと機会は出していない"


def _ro_said(page):
    """2枚目の発表者ノートの段落。［［決まった文か、（画面のデータの場所, 文）］, …］。根拠・見張る数字・次にやることと、注の全部。"""
    ro, out = page.get("ro"), []
    if not ro:
        return out
    for side, title in (("risks", "リスク"), ("chances", "機会（条件がそろえば増える額の試算）")):
        for i, x in enumerate(ro[side]):
            say = lambda k, i=i, x=x, side=side: (f"ro.{side}[{i}].{k}", x[k])  # noqa: E731
            out.append([f"【{title}】", say("name"), "（", say("when"), "）　起こりやすさ：", say("odds"), "。根拠：", say("why"), "　見張る数字：", say("watch"), "　次にやること（案）：", say("next")])
    if ro.get("big"):
        out.append(["【打撃が大きいもの】", ("ro.big.name", ro["big"]["name"]), "　", ("ro.big.why", ro["big"]["why"])])
    out.append(["【すでに起きていること】", (f"ro.baked.name", ro["baked"]["name"]), "　", ("ro.baked.why", ro["baked"]["why"])] if ro.get("baked") else [NO_BAKED])
    return [*out, *(["【注】", (f"ro.notes[{i}]", x)] for i, x in enumerate(ro["notes"])), ["【注】「未確認」は、起こりやすさを示すデータがないこと。"]]


def _ro_note(page):
    return ["".join(part if isinstance(part, str) else part[1] for part in line) for line in _ro_said(page)]


def _ro_passed(ro):
    """材料・数量の額が、中国・メキシコのもう過ぎた月も含むという断り。月は、行の「いつ」の文から取る。"""
    month = next((m[1] for x in ro["risks"] + ro["chances"] if x["id"].startswith(("material", "volume")) and (m := re.search(r"過ぎた(現地[^）]+)を含む", x["when"]))), None)
    return f"材料・数量の額は、中国・メキシコの、もう過ぎた{month}も含む。" if month else ""


def _ro_slide(deck, notes, names, page, mark):
    """リスクと機会：悪いほう・良いほうの着地、リスクの全部、機会の全部、取引先を失う場合、すでに起きていること。"""
    ro, extra = page.get("ro"), page["derived"]
    if not ro:
        deck.page("リスクと機会は、この締めでは出していません")
        deck.text(0.5, 1.7, 12.33, 0.5, [_ro_reason(page)], 16)
        return
    vs, base = extra["landing_vs_budget"], extra["landing_vs_base"]
    short = {c: narrative.budget_gap(vs[c])["side"] for c in CASES}          # vs は 着地−予算。near＝ほぼ同じ／short＝届かない／over＝上回る
    far = lambda c, word="": notes.money(f"derived.landing_vs_budget.{c}", vs[c], absolute=True, way=("上回る", "届かない") if word in ("上回る", "届かない") else None) + word  # noqa: E731     word は、向きの照合もする
    if short["上振れ"] == "near":
        title = f"良いほうに動いて、やっと予算とほぼ同じ。悪いほうなら、予算に{far('下振れ', '届かない')}"
    elif short["上振れ"] == "short":
        title = f"良いほうに動いても、予算に{far('上振れ', '届かない')}。悪いほうなら、不足は{far('下振れ')}"
    elif short["下振れ"] != "short":
        title = "悪いほうに動いても、予算" + ("とほぼ同じ" if short["下振れ"] == "near" else f"を{far('下振れ', '上回る')}")
    else:
        title = f"悪いほうなら予算に{far('下振れ')}届かず、良いほうなら{far('上振れ', '上回る')}"
    deck.page(mark + title)
    # 3つの着地
    third = 4.03
    gap = lambda c: "予算とほぼ同じ" if short[c] == "near" else f"予算に{far(c)}{'不足' if short[c] == 'short' else '超過'}"  # noqa: E731
    for i, (key, c, word, color) in enumerate((("down", "下振れ", "悪いほう（下振れケース）", NEG), ("base", "基本", "基本の着地", LEVEL), ("up", "上振れ", "良いほう（上振れケース）", POS))):
        x = 0.5 + i * (third + 0.12)
        deck.box(x, 1.42, third, 0.6, None, LINE)
        deck.box(x, 1.42, third, 0.045, color)
        deck.text(x + 0.1, 1.47, 2.0, 0.54, [[[word, 12, color if c != "基本" else TEXT, True]], [[notes.money(f"ro.{key}", ro[key]), 20, color if c != "基本" else TEXT, True]]], 12, anchor=MSO_ANCHOR.MIDDLE)
        more = [f"予算は{notes.money('ro.budget', ro['budget'])}"] if c == "基本" else [f"基本から{notes.money(f'derived.landing_vs_base.{c}', base[c], True)}"]
        deck.text(x + 2.1, 1.47, third - 2.2, 0.54, [*more, gap(c)], 12, SUB, align=PP_ALIGN.RIGHT, anchor=MSO_ANCHOR.MIDDLE)
    # リスクと機会の表。全部の行を出す
    tiny = [(side, i) for side in ("risks", "chances") for i, r in enumerate(ro[side]) if abs(r["effect"]) < 5 and r["id"] != "talks"]      # 0.05億円未満の行
    kept = {side: [i for i in range(len(ro[side])) if (side, i) not in tiny] for side in ("risks", "chances")}
    if not (tiny and len(kept["chances"]) <= 4 and max(map(len, kept.values()))):      # 右の表の下に空きがないときは、表に残す
        tiny, kept = [], {side: list(range(len(ro[side]))) for side in kept}
    most = max(*map(len, kept.values()), 1)
    row_h = min(0.415, max(0.372, 2.1 / most))                # 11ポイント2行が入る高さより、低くしない
    down = max(0.0, 2.35 + 0.28 + most * row_h - 4.72)         # 行が多い締めは、下の3つの段を、その分だけ下げる
    wide = {side: 1.41 if any(len(r["odds"]) > 4 for r in ro[side]) else 1.05 for side in ("risks", "chances")}      # 「過去は五分五分」が1行に入る幅
    if wide["risks"] == wide["chances"]:
        wide = dict.fromkeys(wide, 1.22)
    for side, title, x, color in (("risks", "リスク：利益が減るおそれ", 0.5, NEG), ("chances", "機会：条件がそろえば、利益が増える額（試算）", 0.5 + 4.86 + wide["risks"] + 0.15, POS)):
        deck.text(x, 2.07, 4.86 + wide[side], 0.28, [title], 14, color, True)
        if not ro[side]:
            deck.text(x, 2.45, 5.8, 0.4, ["当てはまるものはない"], 13)
            continue
        table = [["何が起きたら", "影響", "着地", [["起こりやすさ", 11, TEXT, True]]]]
        for i in kept[side]:
            r, where = ro[side][i], f"ro.{side}[{i}]."
            notes.said(where + "name", r["name"], page)
            name, mark_, width = r["name"].partition("（") if r["id"] in ("peso", "keep") else (r["name"], "", "")      # 名前のかっこ（18.5→17.5、一度だけの費用を除く）は、2行目の頭に置く
            table.append([[[name, 11, TEXT, True], [mark_ + width + notes.said(where + "when", r["when"], page).partition("（")[0] + ("。予算のレート" if r["id"] == "talks" else "") + ("。自分たちで動かせる" if r["own"] else ""), 11, SUB, False]],
                          (notes.money(where + "effect", r["effect"], True), NEG if r["effect"] < 0 else POS), notes.money(where + "landing", r["landing"]), [[notes.said(where + "odds", r["odds"], page), 13 if len(r["odds"]) <= 8 else 11, TEXT, len(r["odds"]) <= 8]]])
        deck.table(x, 2.35, [2.9, 1.0, 0.96, wide[side]], table, 12, row_h, left=(3,), head=0.28)
    if tiny:
        said = "。".join(notes.said(f"ro.{side}[{i}].name", ro[side][i]["name"], page) + "　" + notes.money(f"ro.{side}[{i}].effect", ro[side][i]["effect"], True) for side, i in tiny)
        deck.text(0.5 + 4.86 + wide["risks"] + 0.15, 2.35 + 0.28 + 0.415 * len(kept["chances"]) + 0.19, 4.86 + wide["chances"], 0.2, [[["小さいリスク：" if all(side == "risks" for side, _ in tiny) else "ほかに、", 11, TEXT, True], [said, 11, SUB]]], 11)
    # 取引先を失う場合
    big, top = ro.get("big"), 4.76 + down
    deck.box(0.5, top, 12.33, 0.72, SOFT)
    deck.box(0.5, top, 0.06, 0.72, NEG)
    if big:
        deck.text(0.68, top, 12.05, 0.72, [[["起きたときの打撃が大きいもの：" + notes.said("ro.big.name", big["name"], page) + "　", 13, TEXT, True], [notes.money("ro.big.effect", big["effect"], True), 14, NEG if big["effect"] < 0 else POS, True]],
                                           [[notes.said("ro.big.why", big["why"], page) + "。悪いほうの着地には入れていない。", 13]]], 13, anchor=MSO_ANCHOR.MIDDLE)
    else:
        deck.text(0.68, top, 12.05, 0.72, ["起きたときの打撃が大きいもの：売価の不足があり、これから来る月もある取引先がないため、取引先を失う場合は出していない"], 13, anchor=MSO_ANCHOR.MIDDLE)
    # すでに起きていること
    baked = ro.get("baked")
    if baked:
        who = [e for e in (*WHO[:4], "ADJ") if e in baked["by"] and not small(baked["by"][e])]
        each = "（" + "、".join(names[e] + notes.money(f"ro.baked.by.{e}", baked["by"][e], True) for e in who) + "）。" if who else ""
        deck.text(0.5, 5.54 + down, 12.33, 0.44, [[["すでに起きていて、基本の着地に入っているもの：" + baked["name"] + " ", 13, TEXT, True], [notes.money("ro.baked.total", baked["total"], True), 13, NEG if baked["total"] < 0 else POS, True]],
                                           [[each + "原因が生産量かは未確認。根拠と次にやることは、ノートとExcel。", 13]]], 13)
    else:
        deck.text(0.5, 5.54 + down, 12.33, 0.44, [NO_BAKED], 13)
    deck.text(0.5, 6.03 + down, 12.33, 0.95 - down, ["".join(notes.said(f"ro.notes[{i}]", x, page) for i, x in enumerate(ro["notes"])) + _ro_passed(ro)], 13)
    deck.slide.notes_slide.notes_text_frame.text = "\n".join(_ro_note(page))
    for j, line in enumerate(_ro_said(page), 1):            # ノートの数字も、段落の番号と元の値を付けて一覧に載せる
        for path, text in (part for part in line if not isinstance(part, str)):
            notes.said(path, text, page, f"ノート・段落{j}")


# ---------------------------------------------------------------- 9枚
def _slides(kit, notes):
    page, deck = kit["page"], Deck(kit, notes)
    names, affects, n = _names(kit), page["status"]["affects"], page["meta"]["closed_months"]
    mark = lambda *flags: "仮：" if any(flags) else ""  # noqa: E731
    land, common, b = affects["landing"], page["landing"]["common"], page["bridge"]["budget"]["基本"]
    of, tc, talks = page["bridge"].get("official"), page["bridge"].get("to_common"), page["talks"]
    B, extra, fx = "bridge.budget.基本.", page["derived"], _fx(page)

    def begin():
        notes.where = f"スライド{len(deck.prs.slides) + 1}"

    # 1 着地
    begin()
    short = b["short"]
    side_ = narrative.budget_gap(-short)["side"]                     # short は 予算−着地
    title = f"{mark(land)}{OUTLOOK}（着地見込み）は{notes.money(B + 'landing', b['landing'])}。予算" + ("とほぼ同じ" if side_ == "near" else f"に{notes.money(B + 'short', short, way=SHORT)}届かない" if side_ == "short" else f"を{notes.money(B + 'short', short, absolute=True, way=SHORT)}上回る")
    deck.page(title)
    deck.text(0.5, 1.5, 4.6, 0.3, ["年間の営業利益の着地見込み"], 14, SUB, True)
    deck.text(0.5, 1.8, 4.6, 0.95, [[[notes.money("landing.common.基本.landing", common["基本"]["landing"]), 44, TEXT, True], ["　基本ケース", 14, SUB]]], 14)
    rows, cell = [["", "着地", *(["うち為替"] if fx else []), "着地−予算"]], notes.column(list(extra["landing_vs_budget"].values()))
    for c in CASES:
        inside = [(notes.money(fx.total[c].path, fx.total[c].value, True), NEG if fx.total[c].value <= -0.5 else POS if fx.total[c].value >= 0.5 else TEXT)] if fx else []
        rows.append([c + ("" if fx else "ケース"), notes.money(f"landing.common.{c}.landing", common[c]["landing"]), *inside, (cell(f"derived.landing_vs_budget.{c}", extra["landing_vs_budget"][c], True), NEG if extra["landing_vs_budget"][c] < 0 else POS)])
    deck.table(0.5, 2.55 if fx else 2.65, [0.95, 1.2, 1.15, 1.3] if fx else [1.6, 1.4, 1.6], rows, 13, 0.27 if fx else 0.3)
    if of and tc:
        d = extra["official_gap"]
        lines = [f"年間予算 {notes.money(B + 'budget', b['budget'])}。{FORECAST} {notes.money('bridge.official.official', of['official'])}", f"基本の着地は、{FORECAST}" + ("とほぼ同じ" if small(d) else f"を{notes.money('derived.official_gap', d, absolute=True, way=MORE)}{'下回る' if d < 0 else '上回る'}"), *([] if fx else [f"{FORECAST}を直すかはCFOが決める"])]
        gaps = extra.get("landing_vs_official") or {}
        line = "公式との差：" + "、".join(f"{c}{money(gaps[c], True)[0]}" for c in CASES) if all(gaps.get(c) is not None for c in CASES) else ""
        if line and sum(1 if ord(x) > 255 else 0.62 for x in line) <= 33:
            notes.rows = [x for x in notes.rows if not (x["item"] == "derived.official_gap" and x["where"] == notes.where)]      # 基本だけの文は使わない
            lines[1] = [["公式との差：" + "、".join(c + notes.money(f"derived.landing_vs_official.{c}", gaps[c], True) for c in CASES), 11]]
    else:
        lines = [f"年間予算 {notes.money(B + 'budget', b['budget'])}", page["meta"].get("official_note") or f"この月は、{FORECAST}の版がない"]
    moved, more = b.get("fx", 0.0), [(k, ja, short_ja) for k, ja, short_ja in (("deal", DEAL, "リベートの直し"), ("stock", STOCK, "在庫の直し")) if k in b]
    if side_ == "short" and b["gap"] < 0 and b["carry"] < 0 and (more or moved <= 0):
        line = [f"不足{notes.money(B + 'short', short)}＝既に出た{'' if fx else '不足'}{notes.money(B + 'gap', b['gap'], absolute=True)}＋このまま続く{'分' if fx else '不足'}{notes.money(B + 'carry', b['carry'], absolute=True)}"]
        for k, word in ([("fx", "為替")] if fx else []) + [(k, x) for k, _, x in more]:      # 不足を増やすものは＋、減らすものは−
            if b.get(k):
                line.append(("\v" if k == next((x for x, _, _ in more if b.get(x)), None) else "") + f"{'＋' if b[k] < 0 else '−'}{word}{notes.money(B + k, b[k], absolute=True)}")
        deck.text(5.6, (3.88 if fx else 4.3) if more else (4.15 if fx else 4.66), 7.23, 0.56 if more else 0.28, ["".join(line)], 14, bold=True)
    band = page["keep"]["band"]
    pairs = [(notes.percent(f"keep.band.rates[{i}]", rate), _rate_row(page, rate)[0], _rate_row(page, rate)[1]["landing"]) for i, rate in enumerate(band["rates"])]      # 割合と着地を、1組ずつ並べる
    lines += [f"着地は、続く割合が{'、'.join(f'{rate}なら' + notes.money(f'keep.rows[{j}].landing', landing) for rate, j, landing in pairs)}。{BAND_WORDS[band['all']]}（上振れ・下振れとは別の幅）"]
    deck.text(0.5, 3.69 if fx else 3.92, 5.08, 1.08, lines, 12)
    left = "予算との差" if side_ == "near" else "まだ埋まらない額" if side_ == "short" else "予算を上回る額"
    cell = notes.column([b["budget"], b["gap"], b["carry"], *([b["fx"]] if fx else []), *(b[k] for k, _, _ in more), b["landing"], *([] if side_ == "near" else [short])])
    height = (2.02 if fx else 2.42) if more else (2.3 if fx else 2.75)
    deck.bars(5.6, 1.8, 7.23, height, [["予算", b["budget"], "level", cell(B + "budget", b["budget"])], ["既に出た差", b["gap"], "delta", cell(B + "gap", b["gap"], True)],
                                  ["このまま続く分", b["carry"], "delta", cell(B + "carry", b["carry"], True)], *([["為替", b["fx"], "delta", cell(B + "fx", b["fx"], True)]] if fx else []),
                                  *([ja, b[k], "delta", cell(B + k, b[k], True)] for k, ja, _ in more), ["着地", b["landing"], "level", cell(B + "landing", b["landing"])],
                                  [left, short, "rest", "ほぼ同じ" if side_ == "near" else cell(B + "short", short, absolute=True)]], label=3.9 if more else 1.8, value=1.3 if more else 1.25)
    guess = "stock_guess" in ((page.get("rules") or {}).get("weak") or [])
    deck.text(5.6, 1.5, 7.23, 0.3, [[["予算までの橋（基本ケース）", 14, SUB, True], *([["　在庫の数量は仮の数字", 14, NEG, True]] if guess else []), *([["　小さい棒は最小の長さ" if guess else "　ごく小さい棒は最小の長さで描いた", 12 if guess else 14, SUB, not guess]] if deck.tiny else [])]], 14)
    top = 4.5 if fx else 5.02                                 # 為替の行が増えるので、要点の枠を上に広げる
    deck.box(0.5, top, 12.33, 6.95 - top, None, LINE)
    points = [[["今月の要点　", 14, TEXT, True], [kit["points"]["label"], 12, SUB]]] + [f"・{x['text']}（{'・'.join(x['cards'])}）" for x in kit["points"]["lines"]]
    wide, room = lambda s: sum(1 if ord(c) > 255 else 0.62 for c in s), 62.5  # noqa: E731     横12.26インチに、14ポイントの全角は63字入る
    space, must = int((6.9 - top) * 72 / (14 * PITCH) / 0.9), kit["points"].get("must", 4)      # 14ポイントで入る行の数と、必ず載せる行の数

    def lines(x):                                             # 1つの文が使う行の数。カードの番号だけが残る分は、下で字を詰めて前の行に収める
        size = wide(x)
        return int(-(-(size - (size % room if size > room and size % room <= wide(x[x.rfind("（F"):]) + 1 else 0)) // room))
    rows, cut = lambda some: 1 + sum(map(lines, some)), len(points)  # noqa: E731
    while cut > must + 1 and rows(points[1:cut]) + (cut < len(points)) > space:             # 入りきらない行は、重ねずに後ろから外し、ノートに全文があると書く
        cut -= 1
    notes.points({**kit, "points": {**kit["points"], "lines": kit["points"]["lines"][:cut - 1]}})
    if cut < len(points):
        rest = kit["points"]["lines"][cut - 1:]              # 外した行は、この枚のノートに全文を書き、数字も一覧に載せる
        for j, line in enumerate(rest, 2):
            start = len(notes.rows)
            notes.points({**kit, "points": {**kit["points"], "lines": [line]}})
            for x in notes.rows[start:]:
                x["place"] = f"ノート・段落{j}"
        deck.slide.notes_slide.notes_text_frame.text = "\n".join(["今月の要点の続き", *(f"{x['text']}（{'・'.join(x['cards'])}）" for x in rest)])
        points = points[:cut] + ["（要点の続きは、この枚のノートにある）"]
    tight, count = {}, 1
    for i, x in enumerate(points[1:], 1):
        size = wide(x)
        tail = size % room
        spot = x.rfind("（F")
        stop = x.rfind("。", 0, spot - 1)
        if size > room and wide(x[spot:]) + 1 < tail <= wide(x[spot:]) + 4 and stop > 0:       # 詰めるには長いときは、最後の文ごと次の行へ送る
            points[i] = x[:stop + 1] + "\v" + x[stop + 1:]
        if size > room and tail <= wide(x[spot:]) + 1:       # カードの番号だけが次の行に残るときは、字の間を少し詰めて前の行に収める
            tight[i], size = -round((tail + 0.4) * 14 / len(x), 2), size - tail
        count += int(-(-size // room))
    shape = deck.text(0.56, top + 0.03, 12.26, 6.9 - top, points, 14, gap=min(1.0, (6.9 - top) * 72 / (14 * PITCH) / (count + bool(tight))))      # 詰めても次の行に出る字体があるので、1行の余りを見る
    for i, space in tight.items():
        for r in shape.text_frame.paragraphs[i].runs:
            r._r.get_or_add_rPr().set("spc", str(round(space * 100)))

    # 2 リスクと機会（予算までの橋のすぐ後）
    begin()
    _ro_slide(deck, notes, names, page, mark(land))

    # 3 差の理由
    begin()
    diff = extra["kpi_vs_budget"]["op"]
    unknown = [i for i, f in enumerate(page["factors"]) if f["label"] == "内訳未確認の差"]
    unsent = [f["label"] for f in page["factors"] if f["total"] is None]
    rows = [(f["label"], f["total"], f"factors[{i}].total") for i, f in enumerate(page["factors"]) if f["total"] is not None and i not in unknown]
    title = f"{mark(land, affects['factors'])}累計の営業利益は予算" + ("とほぼ同じ" if small(diff) else f"を{notes.money('derived.kpi_vs_budget.op', diff, absolute=True, way=MORE)}{'下回る' if diff < 0 else '上回る'}")
    ranked = sides(notes, rows, diff, ("悪化側", "改善側"), page, "factors", share=not (unknown or unsent))
    if unknown or unsent:
        ranked = ["確認済みの要因では、" + x if i == 0 else x for i, x in enumerate(ranked)]
    parts = [title] + ranked
    if unknown:
        f = page["factors"][unknown[0]]
        parts.append(f"内訳未確認の差が{notes.money(f'factors[{unknown[0]}].total', f['total'], True)}あり、全体の順位は未確定")
    deck.page("。".join(parts))
    deck.text(0.5, 1.5, 5.1, 0.3, ["営業利益の差（実績−予算）を、要因に分けたもの"], 14, SUB, True)
    peak, mid, half = max([abs(r[1]) for r in rows] + [abs(f["total"]) for f in page["factors"] if f["total"] is not None] + [1e-9]), 3.3, 1.0
    tiny, cell = False, notes.column([f["total"] for f in page["factors"]])
    for i, f in enumerate(page["factors"]):
        y = 1.95 + i * 0.6
        deck.text(0.5, y, 1.9, 0.5, [f["label"]], 14, anchor=MSO_ANCHOR.MIDDLE)
        if f["total"] is None:
            deck.text(3.4, y, 2.1, 0.5, ["内訳が未提出"], 14, bold=True, align=PP_ALIGN.RIGHT, anchor=MSO_ANCHOR.MIDDLE)
            continue
        w = abs(f["total"]) / peak * half
        deck.box(mid - 0.006, y, 0.012, 0.5, TEXT)          # 基準線を先に描き、棒は線の外側から始める（小さい棒が線に隠れないように）
        if not small(f["total"]):
            tiny, w = tiny or w < 0.025, max(w, 0.025)
            deck.box(mid - 0.006 - w if f["total"] < 0 else mid + 0.006, y + 0.12, w, 0.26, NEG if f["total"] < 0 else POS)
        deck.text(4.3, y, 1.2, 0.5, [cell(f"factors[{i}].total", f["total"], True)], 14, NEG if f["total"] <= -0.5 else POS if f["total"] >= 0.5 else TEXT, True, PP_ALIGN.RIGHT, MSO_ANCHOR.MIDDLE)
    deck.text(0.5, 6.2, 5.1, 0.7, [*(["内訳が未提出の要因がある。"] if unknown or unsent else []), "棒は、左が悪化、右が改善。" + ("ごく小さい額は、見えるように同じ最小の長さで描いた（金額に比例しない）。" if tiny else "")], 11, SUB)
    keys = ["1000", "2000", "3000", "4000", "ADJ"]
    table = [["要因（億円）"] + [names[k] for k in keys] + ["合計"]]
    for i, f in enumerate(page["factors"]):
        if f["total"] is None:
            table.append([f["label"]] + ["未提出"] * 6)
        else:
            table.append([f["label"]] + [_signed(notes, f"factors[{i}].by.{k}", f["by"][k]) for k in keys] + [_signed(notes, f"factors[{i}].total", f["total"])])
    table.append(["合計"] + [_signed(notes, f"derived.op_by.{k}", extra["op_by"][k]) for k in keys] + [_signed(notes, "derived.kpi_vs_budget.op", diff)])
    deck.text(5.85, 1.5, 6.9, 0.3, ["要因×会社（実績−予算）"], 14, SUB, True)
    deck.table(5.85, 1.85, [1.5] + [0.913] * 6, table, 12, 0.4, True, {(len(table) - 1, c) for c in range(7)})
    cut = extra.get("rebate_total")
    leak = [f"値引・リベートは予算に入っていないため、実績の{notes.money('derived.rebate_total', cut, True)}が全額、差に出ている。"] if cut is not None and not small(cut) and page["meta"].get("rebate_planned") is False else []
    deck.text(5.85, 5.58, 6.98, 1.35, [*leak, f"中国・メキシコは決算が3か月早く、現地の1〜{n}月の分。日本・米国は4月から{(n + 2) % 12 + 1}月の分。", "表は億円の小数2桁。営業利益へのプラス・マイナスで書いている。", *(["リベートと在庫の計算し直しは着地だけ。この表の実績には入れていない。"] if page.get("rules") else []), *(["この表の「為替」は、締めた月の外部の取引だけ。着地に入れた為替とは別のもの。"] if fx else [])], 12, SUB)

    # 4 見通しの違い
    previous = page.get("previous") or {}
    if tc or previous:
        begin()
        steps = _have(BRIDGE, tc or {})
        if tc:
            d = extra["official_gap"]
            title = f"{mark(land, affects['official'])}{OUTLOOK}は{FORECAST}" + ("とほぼ同じ" if small(d) else f"を{notes.money('derived.official_gap', d, absolute=True, way=MORE)}{'下回る' if d < 0 else '上回る'}")
            title = "。".join([title] + sides(notes, [(ja, tc[k], f"bridge.to_common.{k}") for k, ja in steps], d, ("押し下げ", "押し上げ"), page, "to_common", quote=True))
        else:
            d = extra["landing_vs_previous"]
            title = f"{mark(land)}前回の見込み" + ("とほぼ同じ" if small(d) else f"から{notes.money('derived.landing_vs_previous', d, absolute=True, way=RISE)}{'下がった' if d < 0 else '上がった'}")
        deck.page(title)
        left = 0.5
        if tc:
            quarter = f"（第{n // 3}四半期の版）" if n % 3 == 0 else ""
            deck.text(0.5, 1.5, 6.7, 0.3, [f"{FORECAST}から着地見込みまで（基本ケース）"], 14, SUB, True)
            cell = notes.column([tc["official"], tc["landing"], *(tc[k] for k, _ in steps)])
            rows = [[FORECAST + ("\v" + quarter if quarter else ""), tc["official"], "level", cell("bridge.to_common.official", tc["official"])]] + [[ja, tc[k], "delta", cell(f"bridge.to_common.{k}", tc[k], True)] for k, ja in steps]
            rows.append(["着地見込み（共通の式）", tc["landing"], "level", cell("bridge.to_common.landing", tc["landing"])])
            run = low = tc["official"]
            for k, _ in steps:
                run += tc[k]
                low = min(low, run)
            floor = float(int(low / 1000 - 0.2) * 1000) if low > 2000 else 0.0
            added = "deal" in tc                              # 2行が増え、名前が長いので、名前の欄を広げる
            low = deck.bars(0.5, 1.88, 6.6, 4.15 if fx else 4.35, rows, floor, 3.9 if added else 2.75, 1.25)
            tiny = "ごく小さい棒は最小の長さ。" if deck.tiny else ""
            deck.text(0.5, 6.08 if fx else 6.3, 6.6, 0.82 if fx else 0.6, [f"棒の左端は0ではなく{notes.add('calc:棒の左端', floor, 'oku1', f'{int(floor / 100)}億円')}。差を見やすくするため。" + tiny if floor else "棒の左端は" + notes.money("calc:棒の左端", low) + "。縦の線が0円。" + tiny if low < 0 else "棒の左端は0。" + tiny, f"プラスは、着地見込みのほうが上。{FORECAST}を直すかはCFOが決める。", *([f"「為替」は、着地に入れた全額。{FORECAST}の中の為替の分は、分けていない。"] if fx else [])], 12, SUB)
            left = 7.5
        deck.text(left, 1.5, 5.3, 0.3, [f"前回（{(n + 1) % 12 + 1}月締め）からの差（共通の式、億円）"], 14, SUB, True)
        if previous:
            q = previous["common"]
            deck.text(left, 1.9, 5.3, 0.7, [[["前回 ", 14], [notes.money("previous.common.before", q["before"]), 18, TEXT, True], ["　→　今回 ", 14], [notes.money("previous.common.after", q["after"]), 18, TEXT, True]], f"差（今回−前回） {notes.money('derived.landing_vs_previous', extra['landing_vs_previous'], True)}"], 14)
            table = [["", "新しく締めた月", "残りの月"]] + [[ja, _signed(notes, f"previous.common.closed.{k}", q["closed"][k]), _signed(notes, f"previous.common.rest.{k}", q["rest"][k])] for k, ja in _have(SPLIT, q["closed"])]
            added = "deal" in q["closed"]
            deck.table(left, 2.6 if added else 2.7, [2.45, 1.5, 1.38] if added else [2.1, 1.6, 1.4], table, 13, 0.3 if added else 0.38, True)
            deck.text(left, 6.2 if added else 5.9, 5.3, 0.78 if added else 1.0, ["「その他・未説明」は、固定費・原価" + ("" if fx else "・為替") + "・連結調整" + ("（在庫は別の行）。" if added else "をまとめたもの。"), "表は億円の小数2桁。四捨五入で合計が合わないことがある。" if added else "表は億円の小数2桁。表示は四捨五入のため、合計が合わないことがあります。", *_beside(page, notes, True)], 12, SUB)
        else:
            deck.text(left, 1.9, 5.3, 0.5, ["前回の試算はない（6月締めが最初）"], 14)
            if _beside(page, notes):
                deck.text(left, 6.2, 5.3, 0.5, _beside(page, notes, True), 12, SUB)

    # 5・6 着地に入れた為替
    if fx:
        begin()
        _fx_slide(deck, notes, names, page, fx, mark(land))
        begin()
        _fx_rates_slide(deck, notes, names, page, fx, mark(land))

    # 7 価格の再交渉
    begin()
    room = extra["landing_vs_budget"]["基本"]
    def against():
        return "予算とほぼ同じ" if small(room) else f"予算{'に' if room < 0 else 'を'}{notes.money('derived.landing_vs_budget.基本', room, absolute=True, way=('上回る', '届かない'))}{'届かない' if room < 0 else '上回る'}"
    if talks["effect"] < 0.5:
        title = f"価格の再交渉は、いまの条件では未合意の{notes.add('talks.effect', talks['effect'], 'oku2', '試算が、ほぼ0')}。基本の着地は{against()}"
    elif narrative.budget_gap(room)["side"] != "short":
        title = ("基本の着地は予算とほぼ同じ" if small(room) else f"基本の着地は既に{against()}見込み") + f"。価格の再交渉の試算は、さらに{notes.money('talks.effect', talks['effect'], True)}（未合意）"
    else:
        after = narrative.budget_gap(-talks["short_after"])["side"]             # 交渉のあとも、ほぼ同じ・届かない・上回るの3つ
        if after == "short":
            then = f"実現しても予算に{notes.money('talks.short_after', talks['short_after'], way=SHORT)}届かない"
        else:
            then = "実現すれば予算とほぼ同じになる計算" if after == "near" else "実現すれば予算を上回る計算"
        title = f"価格の再交渉は、未合意の試算で{notes.money('talks.effect', talks['effect'], True)}。{then}"
    deck.page(mark(land) + title)
    deck.box(0.5, 1.55, 6.3, 5.3, None, TEXT, True, 1.75)
    deck.text(0.7, 1.65, 5.9, 0.5, [[["未合意", 22, NEG, True], ["　基本ケースの試算。着地には足していない", 14, SUB]]], 14, anchor=MSO_ANCHOR.MIDDLE)
    after = talks["short_after"]
    goal = (extra.get("official_short") or {}).get("effect")
    cell = notes.column([talks["landing_before"], talks["effect"], talks["landing_after"], *(x for x in (after, goal) if x is not None and not small(x))])
    table = [["", "金額"], ["着地（対策なし）", cell("talks.landing_before", talks["landing_before"])], ["価格の再交渉の効果", (cell("talks.effect", talks["effect"], True), POS if talks["effect"] >= 0.5 else TEXT)],
             ["試算どおりの着地", cell("talks.landing_after", talks["landing_after"])], ["予算との差", "ほぼ同じ"] if small(after) else ["予算までの不足" if after > 0 else "予算を上回る額", cell("talks.short_after", after, absolute=True)]]
    if goal is not None:
        table.append([f"{FORECAST}との差", "ほぼ同じ"] if small(goal) else [f"{FORECAST}までの不足" if goal > 0 else f"{FORECAST}を上回る額", cell("derived.official_short.effect", goal, absolute=True)])
    deck.table(0.7, 2.25, [3.6, 2.2], table, 14, 0.4 if goal is None else 0.33)
    cost = talks.get("deal_cost")
    conditions = ["前提", f"・全取引先と合意し、これから交渉できる{'' if cost is not None else '期間の'}売価不足の{notes.percent('talks.recover', talks.get('recover', 0.3))}を取り戻す（仮定）", "・" + _talks_from(page, n)]
    if talks.get("late") is not None:
        conditions.append(f"・日本・米国の開始が{talks['late_month']}月に遅れると、効果の合計は{notes.money('talks.late', talks['late'], True)}")
    if any(row[2] < 0 for row in talks["by_customer"]):
        conditions.append("・段階を超えてリベートが増え、効果がマイナスになる取引先がある")
    conditions.append(f"・この売価不足を{notes.percent('取り戻す割合の上限', 1.0)}取り戻しても{notes.money('talks.full', talks['full'], True)}")
    conditions.append("・値上げで注文が減る影響は含まない。値引・リベートは、会社の平均の率による推計" if cost is None else
                      "・値上げで注文が減る影響と、交渉の費用は含まない。リベートは契約（架空）で計算し直し、" + ("ほとんど変わらない" if small(cost) else f"{'増える' if cost > 0 else '減る'}分{notes.money('talks.deal_cost', cost, absolute=True)}を{'引いた' if cost > 0 else '足した'}"))
    if talks.get("effect_outlook") is not None:
        conditions.append(f"・効果は予算のレートで計算。見通しのレートなら{notes.fixed('talks.effect_outlook', talks['effect_outlook'])}" + (f"（着地は{notes.fixed('talks.landing_outlook', talks['landing_outlook'], sign=False)}）" if talks.get("landing_outlook") is not None else ""))
    deck.text(0.7, 4.32, 5.9, 2.5, conditions, 13 if talks.get("effect_outlook") is not None else 14, space=1)
    cell = notes.column([talks["effect"], extra["talks_rest"]["effect"], *(talks["by_customer"][i][2] for i in extra["talks_top"])])
    table = [["取引先（効果の大きい順）", "効果"]]
    for i in extra["talks_top"]:
        e, c, v = talks["by_customer"][i]
        table.append([f"{names[e]}・取引先{c}", cell(f"talks.by_customer[{i}][2]", v, True)])
    rest = extra["talks_rest"]
    if rest["count"]:
        table.append(["そのほか" + notes.count("derived.talks_rest.count", rest["count"]), cell("derived.talks_rest.effect", rest["effect"], True)])
    table.append(["全" + notes.count("derived.talks_count", extra["talks_count"]) + "の合計", cell("talks.effect", talks["effect"], True)])
    deck.table(7.2, 1.55, [3.9, 1.7], table, 13, 0.4, True)
    deck.text(7.2, 6.15, 5.6, 0.6, ["件数は、効果が0の取引先も入れた全件。表示は四捨五入のため、合計が合わないことがあります。"], 11, SUB)

    # 8 今月決めること
    begin()
    todo = kit["decisions"]
    gap_ = extra.get("official_gap")
    also = gap_ is not None and not small(gap_)      # 公式フォーキャストを直すかも、この枚で決める
    deck.page("今月決めることは" + ("施策" if also else "") + notes.count("決めることの件数", len(todo)) + (f"と{FORECAST}の扱い" if also else "") if todo else f"今月決めることは{FORECAST}の扱い" if also else "今月、新しく決める案件はありません")
    if todo and extra["first"]:                              # 画面と同じ、先に決めるものと理由
        deck.text(0.5, 1.42, 12.33, 0.3, [extra["first"]], 14, bold=True)
    room_h = min(1.68, (4.75 if also else 5.15) / max(len(todo), 1) - 0.12)
    if also:
        deck.box(0.5, 6.53, 12.33, 0.42, None, LINE)
        deck.text(0.7, 6.58, 9.0, 0.32, [[[f"{FORECAST}の扱い", 13, TEXT, True], [f"：保つ・直す・保留のどれか（着地との差 {notes.money('derived.official_gap', gap_, True)}）。保留なら来月に決め直す", 13]]], 13)
        deck.text(9.8, 6.58, 2.95, 0.32, ["担当：CFO　期限：未定　状態：案"], 12, bold=True)
    for i, d in enumerate(todo[:5]):
        y = 1.8 + i * (room_h + 0.12)
        deck.box(0.5, y, 12.33, room_h, None, LINE)
        mark_no = "①②③④⑤"[i]
        head = [[f"{mark_no}　{d['title']}", 18, TEXT, True]]
        if d.get("amount") is not None:
            deal = d["title"] == "価格の再交渉"
            head.append([f"　{'試算（未合意）' if deal else '実績−予算'} {notes.money('talks.effect' if deal else 'calc:予算との差（' + d['title'] + '）', d['amount'], True)}", 16, POS if d["amount"] > 0 else NEG, True])
        deck.text(0.7, y + 0.08, 11.9, 0.4, [head], 16)
        lines = ["・" + x for x in (d["notes"][:1] + ["。".join(d["notes"][1:])] if len(d["notes"]) > 2 else d["notes"])]
        if d.get("once") is not None and not small(d["once"]):
            lines.append(f"・うち一度だけ {notes.money('once.total', d['once'], True)}、一度だけを除いた額 {notes.money('calc:decisions.rest（工場の費用）', d['rest'], True)}（続くおそれのある分）。会社別はExcel")
        key = {"工場の費用": "plant", "材料の値上がり": "material"}.get(d["title"])
        hit = [(k, v) for k, v in _burden(page, key).items() if v <= -0.5] if key else []
        if hit:                                             # 画面の6章と同じ：工場の費用は、一度だけの分を除いた額で並べる
            lines.append(f"・対象の会社{'（一度だけを除いた額）' if key == 'plant' else ''}：" + "、".join(f"{names[k]} {notes.money(f'calc:対象の会社の額（{key}・{k}）', v, True)}" for k, v in sorted(hit, key=lambda x: x[1])))
        deck.text(0.7, y + 0.5, 9.45, room_h - 0.52, lines, 14 if len(lines) < 5 else 13)
        deck.text(10.3, y + 0.5, 2.4, room_h - 0.55, [f"担当：{d['owner']}", f"期限：{d['due']}", f"状態：{d['state']}"], 14, bold=True)
    if not todo:
        deck.text(0.5, 1.7, 12.3, 0.5, [("新しく決める施策はない。" if also else "") + "前の月までに決めたことは、打ち手の一覧で確かめる。"], 14)

    # 9 前提と限界
    begin()
    deck.page("前提と限界")
    meta, assume, rules = page["meta"], page["assumptions"], page.get("rules")
    percent = lambda c, k, sign=False, way=None: notes.percent(f"assumptions.{c}.{k}", assume[c][k], sign, way)  # noqa: E731
    lines = [[["仮定", 14, TEXT, True]], f"・基本ケースは、数量・売価の差の{percent('基本', 'carry')}が続くとして取引先・製品ごとに試算（リベートは{'契約で計算' if rules else '実績の率'}）。そのほかの差は、一度だけの費用を除いた月平均の{percent('基本', 'carry')}が続くと仮定"]
    for c in CASES[1:]:
        a = assume[c]
        lines.append(f"・{c}：続く割合{percent(c, 'carry')}、数量{percent(c, 'volume', True)}、材料が{percent(c, 'material', way=('高い', '安い'))}{'高い' if a['material'] > 0 else '安い'}、{percent(c, 'usd', way=('の円安', 'の円高'))}の{'円安' if a['usd'] > 0 else '円高'}")
    lines += [f"・価格の再交渉は、{'' if rules else 'これから交渉できる期間の'}売価不足の{notes.percent('talks.recover', talks.get('recover', 0.3))}を取り戻すと仮定。未合意で、着地には入れていない", "・上振れ・下振れは、起こりやすさや上限を示さない" + ("" if fx else "。為替は円／ドルだけ"), *([f"・為替は、{'残りの月も予算のレートのまま' if not fx.rates else '締めた時点の市場のレートが続く' if fx.market else 'CFOが決めた率になる'}と仮定。上振れ・下振れでは、ドル・元・ペソをすべて同じ率だけ動かす"] if fx else []), [["元の仕訳との照合", 14, TEXT, True]], "・照合済み：" + "、".join(meta.get("checked", [])), "・照合していない：" + "、".join(meta.get("unchecked", []))]
    rest_name = page["factors"][-1]["label"]
    if page.get("loose"):
        moved = page["loose"]["carried"]["基本"]
        effect = f"基本の着地を約{notes.money('loose.carried.基本', moved, absolute=True, way=LIFT)}{'下げている' if moved < 0 else '上げている'}" if abs(moved) >= 5 else "着地への影響はごくわずか"      # 5百万円未満は、億円で0.0になる
        lines.append("・" + _loose(page, names, notes, rest_name) + effect)
    lines += (["・要点の文：" + kit["points"]["label"] + "。途中の月の会議用（年度末の月次報告とは感応度の期間が違う）。会社、取引先、金額はすべて架空"] if rules else
              [[["そのほか", 14, TEXT, True]], "・要点の文：" + kit["points"]["label"], "・途中の月の会議用。年度末の月次報告とは、感応度の計算期間が違う", "・会社、取引先、金額はすべて架空"])
    deck.text(0.5, 1.42 if rules else 1.5, 7.7 if rules else 7.6, 4.35 if rules else 5.4, lines, 13 if fx or rules else 14, space=0 if rules else 2 if fx else 3)
    years = sorted(k for k in page["backtest"] if k != "unit")
    deck.text(8.5, 1.5, 4.33, 0.28, [f"着地と実績の差の平均（億円。6月〜2月締めの{notes.count('締め月の数', 9, '回')}）"], 12, SUB, True)
    if years:
        old, new = notes.percent("keep.now_rate", page["keep"]["now_rate"]), notes.percent("assumptions.基本.carry", assume["基本"]["carry"])
        table = [["年度", "予算どおり", f"今の式（{old}）", f"共通の式（{new}）"]]
        for y in years:
            row = page["backtest"][y]
            table.append([y] + [notes.add(f"backtest.{y}.{k}", row[k], "num2", str(_q(row[k], 0, 2))) for k in ("budget", "now", "common")])
        deck.table(8.5, 1.8, [0.7, 1.1, 1.2, 1.33], table, 12, 0.3)
    else:
        deck.text(8.5, 1.85, 4.3, 0.4, ["終わった年度の記録はない"], 14)
    deck.text(8.5, 2.95, 4.33, 0.42, ["差は絶対値。共通の式＝この資料の着地。今の式＝以前からの月次報告と同じ計算（参考）。"], 12, SUB)
    y = 3.62
    study = page["keep"]
    chosen = notes.percent("keep.rate", study["rate"])
    lines = [[["続く割合" if rules else "続く割合と、弱い所", 14, TEXT, True]], f"・続く割合{chosen}は、本人が決めた"]
    if study["years"]:
        n_years = len(study["years"])
        mine, best = (_rate_row(page, k) for k in (study["rate"], study["best"]))
        miss = lambda i, r: notes.add(f"keep.rows[{i}].miss", r["miss"], "num2", f"{_q(r['miss'], 0, 2)}億円")  # noqa: E731
        if study["best"] != study["rate"]:                   # 決めた割合が、過去の外れのいちばん小さい割合でないことを、隠さずに書く
            lines[-1] += f"。過去の外れの平均は{miss(*mine)}で、{notes.percent('keep.best', study['best'])}なら{miss(*best)}と小さい"
        else:
            lines[-1] += f"。過去の外れの平均は{miss(*mine)}"
        lines.append(f"・過去{notes.count('keep.years（年の数）', n_years, '年')}分しかない。合う割合は、締める月により{notes.percent('keep.by_close.min', study['by_close']['min'])}から{notes.percent('keep.by_close.max', study['by_close']['max'])}までばらつく")
    else:
        lines.append("・終わった年度の記録がないため、過去の外れとは比べていない")
    lines += ["・固定費の回収の差は「そのほかの差」に含む。生産量による先の変化は予測していない" if rules else "・固定費の回収の差は「そのほかの差」に含めて続くとみる。この先の生産量による変化は、個別に予測していない"]
    deck.text(8.5, 3.45 if rules else y, 4.33, 2.35 if rules else 6.95 - y, lines, 13, space=0 if rules else 3)
    if rules:                                                # 弱い所は、下の幅いっぱいに、本文より大きい字で書く
        weak = _weak(page, notes)
        deck.box(0.5, 5.84, 12.33, 1.14, SOFT)
        deck.box(0.5, 5.84, 0.08, 1.14, NEG)
        deck.text(0.7, 5.87, 12.0, 0.27, ["この着地の弱い所"], 15, NEG, True)
        half = (len(weak) + 1) // 2
        for i, part in enumerate((weak[:half], weak[half:])):
            deck.text(0.7 + i * 6.1, 6.17, 6.0, 0.8, ["・" + x for x in part], 14, bold=True)
    return deck.prs


# ---------------------------------------------------------------- Excel
HEAD, MONEY, RATE = PatternFill("solid", fgColor="E8EBEF"), "#,##0.0;-#,##0.0", "0.00;-0.00"      # マイナスの色は、画面と同じ濃い赤を文字に付ける（書式の赤は、白地で読みにくい）


WIDE = 64                               # 列の幅の上限。これより長い文は折り返す


class Formula(NamedTuple):
    """検算の式と、その計算結果。結果もファイルに入れ、計算し直さない環境でも読めるようにする。"""
    text: str
    value: float


CHECK = {"#,##0.0;-#,##0.0": "#,##0.000;-#,##0.000", "0.00;-0.00": "0.000;-0.000"}      # 検算の差の列は、0.01を超えた差が見えるように小数3桁


def _sum(values):
    return float(sum((Decimal(repr(v)) for v in values), Decimal(0)))


class Judge(NamedTuple):
    """文字を返す式と、その結果。"""
    text: str
    value: str


class Book:
    def __init__(self, kit, notes):
        self.notes = notes
        self.kit, self.wb, self.results = kit, Workbook(), {}
        self.rates = {}                                     # 文に書く続く割合の、画面のデータでの場所 {表示: 場所}
        self.wb.remove(self.wb.active)

    def sheet(self, name, title, header, unit="単位：百万円。画面と会議資料は億円。表示は小数1桁で、元の値は丸めていない"):
        ws = self.ws = self.wb.create_sheet(name)
        ws["A1"], ws["A2"] = title, unit
        ws["A3"] = f"{self.kit['page']['meta']['close_label']}｜架空データ｜資料の番号 {self.kit['number']}" + (f"｜{self.kit['page']['meta']['trial']}" if self.kit["page"]["meta"].get("trial") else "")
        ws["A1"].font = Font(name=FONT, bold=True, size=14)
        for c in (ws["A2"], ws["A3"]):
            c.font = Font(name=FONT, size=10)
        for i, h in enumerate(header, 1):
            c = ws.cell(5, i, h)
            c.font, c.fill, c.alignment = Font(name=FONT, bold=True, size=11), HEAD, Alignment(horizontal="center", wrap_text=True)
        ws.freeze_panes, self.row, self.top, self.many = "B6", 6, 5, False

    def head(self, header):
        """1枚に2つ目からの表を置くときの、途中の見出し。1行あけて書く。"""
        self.row, self.many = self.row + 1, True
        self.ws.freeze_panes = "B5"                         # 5行目の見出しは、下の表には合わない。固定するのは説明の行まで
        for i, h in enumerate(header, 1):
            c = self.ws.cell(self.row, i, h)
            c.font, c.fill, c.alignment = Font(name=FONT, bold=True, size=11), HEAD, Alignment(horizontal="center", wrap_text=True)
        self.top, self.row = self.row, self.row + 1

    def words(self, column, write):
        """文の中に数字があるときに使う。write は、数字を一覧に載せながら文を作る関数。いまの行の、その列に載せる。"""
        self.notes.file, self.notes.where = "xlsx", f"{self.ws.title}!{get_column_letter(column)}{self.row}"
        return write()

    def lead(self, text):
        """見出しの上（4行目）に、前提や注意を1つ書く。長い文は折り返す。"""
        c = self.ws["A4"]
        c.value, c.font, c.alignment = text, Font(name=FONT, size=10, bold=True), Alignment(wrap_text=True, vertical="top")

    def add(self, values, bold=False, fmt=MONEY, items=(), styles=None):
        """1行を書く。items は、数字の列の順に「共通データのどこの値か」。検算の式の分は書かなくてよい。数と合わなければ止まる。styles は、行の中で書式が違う列 {列の番号: 書式}。"""
        items, usual = list(items), fmt
        for i, v in enumerate(values, 1):
            c = self.ws.cell(self.row, i)
            if v is None:
                continue
            fmt = (styles or {}).get(i, usual)
            if isinstance(v, Judge):
                c.value, c.font = v.text, Font(name=FONT, size=11, bold=bold)
                self.results[self.ws.title, c.coordinate] = v.value
                continue
            if not isinstance(v, str):
                value = v.value if isinstance(v, Formula) else v
                item = "calc:検算の式" if isinstance(v, Formula) else items.pop(0)
                kind, digits, style = *(("num2", 2) if fmt == RATE else ("mil1", 1)), fmt
                if isinstance(v, Formula) and "差" in str(self.ws.cell(self.top, i).value):
                    digits, style, value = 3, CHECK[fmt], 0.0 if abs(value) < 1e-9 else value
                    v = Formula(v.text, value)
                shown = _q(value, 0, digits)
                self.notes.rows.append({"file": "xlsx", "where": f"{self.ws.title}!{c.coordinate}", "item": item, "raw": value, "kind": kind, "text": ("−" if shown < 0 else "") + str(abs(shown)), "sign": "level", "unit": "",
                                        "sheet": self.ws.title, "cell": c.coordinate, "format": style, **({"digits": 3} if digits == 3 else {}), **({"formula": v.text} if isinstance(v, Formula) else {})})
            if isinstance(v, Formula):
                c.value, c.number_format = v.text, style
                self.results[self.ws.title, c.coordinate] = v.value
            elif isinstance(v, str):
                c.value = v
                c.data_type = "s"                       # = や + で始まっても、式にしない
                self.notes.file, self.notes.where = "xlsx", f"{self.ws.title}!{c.coordinate}"
                for shown in RATE_WORDS.findall(v):
                    if shown in self.rates:             # 場所を決めていない割合は載せない（照合で止まる）
                        self.notes.percent(self.rates[shown], _at(self.kit["page"], self.rates[shown]))
                if v[:1] in ("=", "+", "-", "@"):
                    c.quotePrefix = True
            else:
                c.value, c.number_format = v, fmt
            number = v.value if isinstance(v, Formula) else v
            c.font = Font(name=FONT, size=11, bold=bold, color=str(NEG) if not isinstance(number, str) and _q(number, 0, 2) < 0 else None)
        if items:
            raise ValueError(f"Excelの数字と、一覧の項目の数が合いません：{self.ws.title} {self.row}行目")
        self.row += 1
        return self.row - 1

    def foot(self, text):
        """表の下に、説明を1つ書く。close() のあとに呼ぶ（列の幅を変えないため）。"""
        widths = [self.ws.column_dimensions[get_column_letter(i)].width for i in range(1, 9)]
        r = self.row + 1
        c = self.ws.cell(r, 1, text)
        c.font, c.alignment = Font(name=FONT, size=10), Alignment(wrap_text=True, vertical="top")
        self.ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=len(widths))
        self.ws.row_dimensions[r].height = -(-sum(2.3 if ord(ch) > 255 else 1.25 for ch in text) // (sum(widths) - 3)) * 17 + 4

    def save(self, path):
        """保存し、式の計算結果を書き足す（openpyxl は式だけを書くため）。"""
        self.wb.save(path)
        draft = f"{path}.tmp"
        with zipfile.ZipFile(path) as old, zipfile.ZipFile(draft, "w", zipfile.ZIP_DEFLATED) as new:
            for item in old.infolist():
                data = old.read(item)
                match = re.fullmatch(r"xl/worksheets/sheet(\d+)\.xml", item.filename)
                if match:
                    name = self.wb.sheetnames[int(match[1]) - 1]
                    def fill(m, name=name):
                        v = self.results[name, m[2]]
                        return f"{m[1]}<v>{v!r}</v>" if not isinstance(v, str) else m[1].replace("><f>", ' t="str"><f>', 1) + f"<v>{v}</v>"
                    data = re.sub(r'(<c r="([A-Z]+\d+)"[^>]*><f>[^<]*</f>)<v\s*(?:/>|></v>)', fill, data.decode("utf-8")).encode("utf-8")
                new.writestr(item, data)
        os.replace(draft, path)

    def close(self, checks=()):
        for ref in checks:
            for op, limit in (("greaterThan", "0.01"), ("lessThan", "-0.01")):
                self.ws.conditional_formatting.add(ref, CellIsRule(operator=op, formula=[limit], fill=PatternFill("solid", bgColor="FF9999"), font=Font(color="9C0006", bold=True)))
        self.ws.page_setup.orientation, self.ws.page_setup.fitToWidth, self.ws.page_setup.fitToHeight = "landscape", 1, 0      # 印刷は、横向きで幅を1枚に収める
        self.ws.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
        self.ws.print_title_rows = "1:3" if self.many else "1:5"      # 3行目に、締めの名前・架空データ・資料の番号がある
        size = lambda t: sum(2.3 if ord(ch) > 255 else 1.25 for ch in t)  # noqa: E731     Meiryo 11ポイントの文字の幅（列の幅の単位）
        widths = {}
        for col in self.ws.columns:
            shown = [size(c.value) if isinstance(c.value, str) and c.data_type != "f" else 13 for c in col if c.row >= 6 and c.value is not None]
            letter = get_column_letter(col[0].column)
            widths[letter] = self.ws.column_dimensions[letter].width = min(max([*shown, 0]) + 2, WIDE) if max([*shown, 0]) + 2 > 17 else 17
        if self.ws["A4"].value:                             # 4行目の文は、表の幅いっぱいを使う
            last, room = 0, 0.0
            for letter, w in widths.items():
                if last >= 5 and room > 100 or last and room + w > 200:      # 印刷の1枚目の幅を超えない
                    break
                last, room = last + 1, room + w
            self.ws.merge_cells(start_row=4, start_column=1, end_row=4, end_column=last)
            self.ws.row_dimensions[4].height = -(-size(self.ws["A4"].value) // (room - 3)) * 17 + 4
        if sum(widths.values()) > 230:                      # 幅の広いシートは、A4では字が小さくなりすぎるので、A3で印刷する
            self.ws.page_setup.paperSize = self.ws.PAPERSIZE_A3
        if sum(widths.values()) > 330:                      # それでも小さいシートは、横に2枚以上に分ける。1列目は、どの紙にも出す
            self.ws.page_setup.fitToWidth, self.ws.print_title_cols = -(-int(sum(widths.values())) // 230), "A:A"
        for line in self.ws.iter_rows(min_row=5):
            tall = 1
            for c in line:
                if isinstance(c.value, str) and c.data_type != "f":
                    rows = -(-size(c.value) // (widths[c.column_letter] - 3))
                    tall = max(tall, int(rows))
                    if rows > 1 or c.row == 5:
                        head = c.row == 5 or c.fill == HEAD
                        c.alignment = Alignment(horizontal="center" if head else None, vertical="center" if head else "top", wrap_text=True)
            for a, c in zip(line, line[1:]):                # 数字のすぐ右の文は、1字ぶん離す
                if c.row > 5 and isinstance(c.value, str) and c.data_type != "f" and a.data_type in ("n", "f") and a.value is not None:
                    c.alignment = Alignment(vertical=c.alignment.vertical, wrap_text=c.alignment.wrap_text, indent=1)
            if tall > 1:
                for c in line:
                    if c.row > 5 and not c.alignment.wrap_text:
                        c.alignment = Alignment(vertical="top")
            self.ws.row_dimensions[line[0].row].height = tall * 19 + 2


ADDED = (("deal", DEAL), ("stock", STOCK))      # Excel の列と行に足す二つの差
SHOWN = "#,##0"                             # 件数や、契約の通貨の実額


def _talks_from(page, n, book=False):
    """価格の再交渉が、どの会社に、いつから効くか。中国・メキシコは決算が3か月早いので、残りの月がもう過ぎていれば、対象の月がない。"""
    start, theirs = page["talks"]["start_month"], page["periods"]["by"]["3000"]
    if theirs["future"] == "なし":
        return f"日本・米国は現地{start}月から効く（{12 - n}か月）。中国・メキシコは、残りの月（{theirs['passed']}）がもう過ぎたので、対象の月がない"
    if book:
        return f"4社とも現地{start}月から効く（対象は、日本・米国が{12 - n}か月、中国・メキシコが{theirs['passed']}を除く{max(0, 9 - n)}か月）"
    return f"4社とも現地{start}月から効く（日本・米国は{12 - n}か月、中国・メキシコは{theirs['passed']}を除く{max(0, 9 - n)}か月）"


def _case_note(book, notes, page):
    """続く割合だけを替えた額が、このシートと「リスクと機会」で違う理由。同じ割合のケースがあり、額が違うときだけ書く。"""
    ro, study = page.get("ro"), page["keep"]
    if not ro:
        return
    side, i, keep = next(((side, i, x) for side in ("risks", "chances") for i, x in enumerate(ro[side]) if x["id"] == "keep"), (None, None, None))
    j = next((j for j, r in enumerate(study["rows"]) if keep and abs(r["landing"] - keep["landing"]) <= 0.01), None)
    if j is None:
        return
    for c in CASES[1:]:
        v = page["landing"]["common"][c]["carry"]
        if page["assumptions"][c]["carry"] == study["rows"][j]["rate"] and abs(v - keep["effect"]) > 0.05:
            book.row += 2
            notes.file, notes.where = "xlsx", f"着地とケース!A{book.row + 1}"
            amount = lambda path, v: notes.add(path, v, "mil1", ("−" if v < 0 else "＋") + f"{_q(abs(v))}百万円")  # noqa: E731
            book.foot(f"続く割合を{notes.percent(f'keep.rows[{j}].rate', study['rows'][j]['rate'])}にした額は、このシートの{c}の行では{amount(f'landing.common.{c}.carry', v)}、「リスクと機会」のシートでは{amount(f'ro.{side}[{i}].effect', keep['effect'])}で、一致しない。"
                      "このシートは、前提を順に替えた内訳で、続く割合・数量・材料が変わって動く為替も「基本からの増減：為替」の列に入れている"
                      + ("（リベートと在庫の計算し直しの分も、それぞれの列）" if "deal" in page["landing"]["common"][c] else "") + "。「リスクと機会」は、続く割合だけを替えた額で、為替の動き" + ("や、リベートと在庫の分" if "deal" in page["landing"]["common"][c] else "") + "も含む。")
            return


def _ro_sheet(book, notes, names, page):
    """リスクと機会のシート。どの行も、基本の着地＋影響−着地＝0 を検算する。"""
    ro, extra = page.get("ro"), page["derived"]
    head = ["種類", "何が起きたら", "前提と時期", "利益への影響", "そのときの着地", "検算：基本の着地＋影響", "検算：差（この行の着地との差）", "自分たちで動かせるか", "起こりやすさ", "根拠", "見張る数字", "次にやること（案）"]
    book.sheet("リスクと機会", "リスクと機会（基本の着地からの増減。年間の営業利益）", head, "単位：百万円。画面と会議資料は億円。影響は、基本ケースからその行だけを動かした増減（" + ("為替込み。リベートと在庫の計算し直しも込み" if "deal" in page["landing"]["common"]["基本"] else "為替込み") + "。価格の再交渉だけは、予算のレート）。機会は、条件がそろえば利益が増える額（試算）")
    if not ro:
        book.add([_ro_reason(page)])
        book.close()
        return
    notes.file, notes.where = "xlsx", "リスクと機会!A4"
    book.lead("".join(notes.said(f"ro.notes[{i}]", x, page) for i, x in enumerate(ro["notes"])) + "取引先を失う場合は、悪いほうの着地に入れていない。「未確認」は、起こりやすさを示すデータがないこと。")
    first = book.row
    base, vs = ro["base"], extra["landing_vs_base"]
    book.add(["基本", "基本の着地", None, None, base], True, items=["ro.base"])

    def line(kind, name, when, effect, landing, items, more=()):
        r = book.row
        proof = [None, None] if landing is None else [Formula(f"=E${first}+D{r}", _sum((base, effect))), Formula(f"=F{r}-E{r}", _sum((base, effect, -landing)))]
        book.add([kind, name, when, effect, landing, *proof, *more], items=items)
    for key, c, word in (("down", "下振れ", "悪いほう（下振れケース）"), ("up", "上振れ", "良いほう（上振れケース）")):
        line("ケース", word, "続く割合・数量・材料・為替を、同時に動かした", vs[c], ro[key], [f"derived.landing_vs_base.{c}", f"ro.{key}"])
    for side, ja in (("risks", "リスク"), ("chances", "機会（条件つきの試算）")):
        for i, x in enumerate(ro[side]):
            where = f"ro.{side}[{i}]."
            say = lambda column, k, x=x, where=where: book.words(column, lambda: notes.said(where + k, x[k], page))  # noqa: E731
            name, when = say(2, "name"), say(3, "when")
            more = ["はい" if x["own"] else "いいえ", *(say(column, k) for column, k in ((9, "odds"), (10, "why"), (11, "watch"), (12, "next")))]
            line(ja, name, when, x["effect"], x["landing"], [where + "effect", where + "landing"], more)
    big = ro.get("big")
    if big:
        line("打撃が大きいもの", book.words(2, lambda: notes.said("ro.big.name", big["name"], page)), book.words(3, lambda: "これから来る月（" + notes.said("ro.big.when", big["when"], page) + "）"), big["effect"], None, ["ro.big.effect"], ("いいえ", "未確認", book.words(10, lambda: notes.said("ro.big.why", big["why"], page))))
    last = book.row - 1
    baked, checks = ro.get("baked"), [f"G{first + 1}:G{last}"]
    if baked:
        keys = [e for e in (*WHO[:4], "ADJ") if e in baked["by"]]
        book.head(["種類", "すでに起きていて、基本の着地に入っているもの", "", *(names[e] for e in keys), "合計", "検算：会社の合計", "検算：差（合計の列との差）", "説明"])
        r, cells = book.row, [baked["by"][e] for e in keys]
        end, total = get_column_letter(3 + len(keys)), get_column_letter(4 + len(keys))
        proof = get_column_letter(5 + len(keys))
        book.add(["起きていること", baked["name"], None, *cells, baked["total"], Formula(f"=SUM(D{r}:{end}{r})", _sum(cells)), Formula(f"={proof}{r}-{total}{r}", _sum((*cells, -baked["total"]))), book.words(6 + len(keys) + 1, lambda: notes.said("ro.baked.why", baked["why"], page))],
                 items=[*(f"ro.baked.by.{e}" for e in keys), "ro.baked.total"])
        checks.append(f"{get_column_letter(6 + len(keys))}{r}")
    else:
        book.row += 1
        book.add(["起きていること", NO_BAKED])
    if big:
        book.head(["種類", "取引先", "", f"第1〜{page['meta']['closed_months']}期の累計の売上", "同じ期間の、外部売上に占める割合（%）"])
        r = book.row
        book.add(["打撃が大きいもの", f"{names[big['entity']]}の取引先{big['customer']}", None, big["sales"], big["share"] * SHARE], items=["ro.big.sales", SHARE_ITEM])
    book.close(checks)


def _fx_sheet(book, notes, names, fx):
    """為替のシート：会社×要因、会社×通貨、感応度、レートと日付、過去の外れ。合計は、列と行の両方を検算する。"""
    who, base = [names[e] for e in WHO[:4]] + ["連結だけ"], fx.total["基本"]
    cross = ["表", "行", *who, "合計", "検算：会社の合計", "検算：差（合計の列との差）", "説明", "", "検算の対象", "検算：上の行の合計", "検算：差（合計の行との差）"]
    book.sheet("為替", "着地に入れた為替（基本ケース、年間の営業利益への影響）", cross, "単位：百万円。画面と会議資料は億円。レートは円、差は%。利益への影響の額は、プラスが営業利益の増加、マイナスが減少。レートの表の「予算との差」は、予算のレートに対する変化率で、利益への影響の向きとは別")
    notes.file, notes.where = "xlsx", "為替!A4"
    book.lead(notes.unconfirmed(book.kit["page"]) + _fx_source(fx) + (f"もう過ぎた月（{'、'.join(names[e] + 'の' + when for e, when in fx.past)}）は、その月の実際のレートを使った。" if fx.past else "") + "費用は会社の通貨とみなした（材料の元の通貨は未確認）。為替予約は含まない。" + ("為替の内訳は、リベートと在庫の二つを入れる前の側で測った額。感応度は、レートを動かすと着地がいくら変わるかで、リベートも在庫も入れた着地どうしの差。" if "deal" in book.kit["page"]["landing"]["common"]["基本"] else "") + "「要因×会社」のシートの為替は、締めた月の外部の取引だけで、この表とは別のもの。" + ("知らせがある。いちばん下の表を見ること。" if fx.notices else ""))
    checks = []

    def grid(kind, rows, inner=()):
        """会社ごとの表。最後に、基本ケースに入れた為替と比べる合計の行を足す。"""
        whole_rows = list(rows)
        shown, under = [], []                                 # under は「うち」の行の番号。縦の合計から引く
        for row in rows:
            shown.append(row)
            if inner and row[0] == fx.trade:
                under = [book.row + len(shown) + i for i in range(len(inner))]
                shown += [("うち " + ja, by, total) for ja, by, total in inner]
        first, last = book.row, book.row + len(shown)         # last は合計の行
        less = lambda c: "".join(f"-{c}{r}" for r in under)  # noqa: E731
        proof = [(name, f"=SUM({c}{first}:{c}{last - 1}){less(c)}", f"{c}{last}", _sum(by[e].value for _, by, _ in whole_rows), fx.by[e].value) for name, c, e in zip(who, "CDEFG", WHO)]
        proof.append(("合計", f"=SUM(H{first}:H{last - 1}){less('H')}", f"H{last}", _sum(total.value for _, _, total in whole_rows), base.value))
        if under:                                            # 「うち」の行を足すと、取引のレートになる
            trade = next(total.value for name, _, total in whole_rows if name == fx.trade)
            proof.append((f"「{fx.trade}」の中身", f"=SUM(H{under[0]}:H{under[-1]})", f"H{under[0] - 1}", _sum(total.value for _, _, total in inner), trade))
        for i in range(max(len(shown) + 1, len(proof))):      # 右の検算の表：縦の合計を、合計の行と比べる
            r, right = book.row, [None] * 4
            if i < len(proof):
                name, text, cell, whole, want = proof[i]
                right = [None, name, Formula(text, whole), Formula(f"=N{r}-{cell}", _sum((whole, -want)))]
            if i > len(shown):
                book.add([None] * 11 + right)
                continue
            ja, by, total = shown[i] if i < len(shown) else ("合計（着地に入れた為替）", fx.by, base)
            cells = [x.value for x in by.values()]
            book.add([kind, ja, *cells, total.value, Formula(f"=SUM(C{r}:G{r})", _sum(cells)), Formula(f"=I{r}-H{r}", _sum((*cells, -total.value))), "合計には足さない（上の行の中身）" if ja.startswith("うち") else None] + right, i == len(shown), items=[*(x.path for x in by.values()), total.path])
        checks.extend([f"J{first}:J{last}", f"O{first}:O{first + len(proof) - 1}"])
    grid("要因", fx.parts, fx.split)
    book.head(cross)
    grid("通貨", fx.currency)
    if fx.sense:
        book.head(["表", "レートの動き", *who, "合計", "検算：会社の合計", "検算：差（合計の列との差）", "説明"])
        words = {"yen": ("1ドルが1円上がる（円安）", "元・ペソも、ドルと同じ率で動くとした。もう過ぎた月は動かさない"), "peso": ("1ドルが1ペソ上がる（ペソ安）", "円とドルの間は動かないとした。もう過ぎた月は動かさない")}
        first = book.row
        whole = "。着地がいくら変わるか（リベートも在庫も入れた着地どうしの差）" if "deal" in book.kit["page"]["landing"]["common"]["基本"] else ""
        for k, x in fx.sense.items():
            r, cells, by = book.row, [v.value for v in x["by"].values()], book.kit["page"]["fx_in"]["sensitivity_by"][k]
            alone = [by["ADJ"]] if "ADJ" in by else []       # 在庫も入れた差は、連結だけに出る分がある
            cells += alone
            book.add(["感応度", words[k][0], *cells, *([] if alone else [""]), x["total"].value, Formula(f"=SUM(C{r}:G{r})", _sum(cells)), Formula(f"=I{r}-H{r}", _sum((*cells, -x["total"].value))), words[k][1] + whole], items=[*(v.path for v in x["by"].values()), *([f"fx_in.sensitivity_by.{k}.ADJ"] if alone else []), x["total"].path])
        checks.append(f"J{first}:J{book.row - 1}")
    if fx.gaps:
        book.head(["表", "会社と通貨", "予算のレート（円）", "使ったレート（円）", "予算との差（%）", "レートの年月", "出どころ"])
        for e, c, budget, rate, gap in fx.gaps:
            x = fx.rates[c]
            when = book.words(6, lambda x=x: notes.month(x["month"].path, x["month"].value) + "の月平均") if fx.market else "CFOが決めた率"
            book.add(["レート", f"{names[e]}・{CURRENCY[c]}", budget.value, rate.value, gap.value, when, "市場のレート（架空）" + ("。締めた月の値がなく、代用" if fx.guessed else "") if fx.market else "会社"], fmt=RATE, items=[budget.path, rate.path, gap.path])
    usd = book.kit["page"]["fx_in"]["per_usd"]
    if usd:                                                 # 「ドルに対して何%高いか」を、この表の2つのレートから計算し直せるようにする
        book.head(["表", "会社と通貨", "予算のレート", "使ったレート", "予算より高い割合（%）", "予算との比べ", "", "", "", "", "説明"])
        for c, x in usd.items():
            where, v = f"fx_in.per_usd.{c}", x["stronger"] * 100
            said = book.words(6, lambda where=where, v=v: "予算より" + notes.add(f"calc:{where}.stronger×100", v, "pct1", f"{_q(abs(v))}%", ("高い", "安い")) + ("高い" if v > 0 else "安い") if _q(abs(v)) else "予算とほぼ同じ")
            book.add(["1ドルあたり", f"{names[x['entity']]}・{CURRENCY[c]}", x["budget"], x["rate"], v, said, None, None, None, None, "（予算のレート ÷ 使ったレート − 1）× 100。1ドルあたりの額が小さいほど、その通貨は高い。マイナスは安い"], fmt=RATE, items=[f"{where}.budget", f"{where}.rate", f"calc:{where}.stronger×100"])
    if fx.miss:
        book.head(["表", "着地の外れ（平均）", "全体", "会社ごとの合計", "打ち消しで消えた割合（%）", "説明"])
        rules = " ／ リベートと在庫は入れていない" if book.kit["page"].get("rules") else ""      # 二つも入れた外れは、「会計の決まり」のシート
        for k, ja in (("before", "為替を入れる前"), ("after", "為替を入れた後")):
            for y, x in fx.miss[k].items():
                said = book.words(6, lambda: f"締め{notes.count('keep.count', book.kit['page']['keep']['count'], '回')}の平均。外れは、着地と年間実績の差の絶対値。会社ごとの合計は、連結だけに出る分も含む" + rules) if y == "all" else None
                book.add(["過去の外れ", f"{ja}（{'全部の年度' if y == 'all' else y + '年度'}）", x["whole"].value * 100, x["each"].value * 100, x["offset"].value, said], items=[*(f"calc:{x[c].path}×100（億円を百万円に直す）" for c in ("whole", "each")), x["offset"].path])
    if fx.notices:
        book.head(["表", "会社と種類", "扱い", "理由"])
        for i, x in enumerate(fx.notices):
            why = book.words(4, lambda i=i, x=x: notes.free(i, x["why"]))
            book.add(["知らせ", f"{x['name']}・{x['kind']}", x["treat"], why])
    book.close(checks)


# ---------------------------------------------------------------- 会計の決まり（付録F）のシート
WEAK = {"stock_guess": "在庫の数量は、実際の記録ではなく仮の数字。部品・仕掛品・製品に分ける割合も仮定",
        "no_transit": "運んでいる途中（輸送中）の在庫は、含んでいない。中国・メキシコは決算が3か月早いが、数量は同じ月に動くとみなしている。加工で減る分も含まない",
        "fifo": "在庫は、古い順ではなく、平均で移す計算。在庫から払い出した数量と、外への販売から求めた数量が合わない分は、原価を消しきれずに差が残る。数量を動かすケースでは、グループ内の売価も、わずかに連結の利益に残る",
        "miss_up": "過去の締めで確かめると、二つを入れた方が、外れの平均が大きくなる（上の「過去の締めの外れ」の表）",
        "cpa": "この会計の決まりは、公認会計士の確認を受けていない",
        "loose_sale": "製品の付かない売上は、今のまま、この先も続く差に入れている"}
CCY_NAME = {"JPY": "円", **CURRENCY}
DIFF = "検算：差（この行との差）"


def _term(point) -> str:
    """契約の期間の端 [年度, 期]。"""
    return f"{point[0]}年度の第{point[1]}期"


def _proved(book, label, value, item, cells, parts, why="", checks=None):
    """画面の値の行を書き、上の行のます目（cells）から足し直して確かめる。parts は［符号, 値］。"""
    r = book.row
    text = "=" + "".join(("-" if sign < 0 else "+" if i else "") + cell for i, (sign, cell) in enumerate(cells))
    whole = _sum(sign * v for sign, v in parts)
    book.add([label, None, value, Formula(text, whole), Formula(f"=D{r}-C{r}", _sum((whole, -value))), why], True, items=[item])
    if checks is not None:
        checks.append(f"E{r}")
    return r


def _against(book, rows, what):
    """画面の合計と、明細から足し直した額を並べる表。rows は［行の名前, 画面の値, その場所, 式, 式の結果］。差の列の番地を返す。"""
    book.head(["項目", "画面の合計", f"検算：{what}", "検算：差（画面の合計との差）"])
    first = book.row
    for label, value, item, formula, whole in rows:
        r = book.row
        book.add([label, value, Formula(formula, whole), Formula(f"=C{r}-B{r}", _sum((whole, -value)))], True, items=[item])
    return f"D{first}:D{book.row - 1}"


def _rules_sheet(book, names, page):
    """二つの差の内訳、過去の外れと材料の割合の前と後、弱い所。"""
    rules = page["rules"]
    R, S, M = rules.get("deal"), rules.get("stock"), rules.get("misses")
    head = ["項目", "", "金額", "検算：上の行からの再計算額", DIFF, "説明"]
    book.sheet("会計の決まり", "会計の決まりを入れて変わる額（基本ケース）", head, "単位：百万円。画面と会議資料は億円。断りがなければ、プラスは営業利益が増える")
    book.lead("契約とグループ内の在庫の明細は、すべて架空。公認会計士の確認は受けていない。")
    checks = []
    one = lambda label, v, item, why="": book.add([label, None, v, None, None, why], items=[item])  # noqa: E731
    for k, ja, why in (("deal", DEAL, "今までの一律の率との差。リベートの総額ではない"), ("stock", STOCK, "在庫の増減の額ではない")):
        one(ja, page["bridge"]["budget"]["基本"][k], f"bridge.budget.基本.{k}", why)

    if R:
        book.head(["リベート（今年度）", *head[1:]])
        booked = book.row
        one("計上済み（費用の額）", R["booked"], "rules.deal.booked")
        first = book.row
        for k, ja in (("past", "前の年度の分の直し"), ("closed", "今年度の締めた分の直し"), ("unbooked", "締めたが、まだ計上していない分"), ("future", "これから売る分")):
            one(ja, R[k], "rules.deal." + k, "営業利益への影響。費用はマイナス")
        ahead = _proved(book, "これから入れる額（費用の額）", R["ahead"], "rules.deal.ahead", [(-1, f"SUM(C{first}:C{first + 3})")], [(-1, R[k]) for k in ("past", "closed", "unbooked", "future")], "上の四つの行の、符号を替えた合計", checks)
        _proved(book, "今年度のリベートの総額（費用の額）", R["year_total"], "rules.deal.year_total", [(1, f"C{booked}"), (1, f"C{ahead}")], [(1, R["booked"]), (1, R["ahead"])], "計上済み＋これから入れる額", checks)
        one("まだ戻していない額（未確認。着地の外）", R["held"], "rules.deal.held")
        book.add(["判定の記録がない契約の数", None, R["unjudged"], None, None, "記録がないと、利益を増やす直しは入れない"], items=["rules.deal.unjudged"], styles={3: SHOWN})

        book.head(["外貨の直し方（二つの方法の差）", *head[1:]])
        one("前の年度の分", R["gap_past"], "rules.deal.gap_past", "着地は、売ったときのレート。直した月のレートで計算した場合との差で、着地には足さない")
        one("今年度の分", R["gap_this"], "rules.deal.gap_this", "直した月のレートに替えたときの、営業利益の変化（プラスは増える）")

        book.head(["翌年度の見込みがずれた場合", *head[1:]])
        one("翌年度の見込みが一割少ないときの、着地の差", R["next_year"]["low"], "rules.deal.next_year.low")
        one("翌年度の見込みが一割多いときの、着地の差", R["next_year"]["high"], "rules.deal.next_year.high")

        if R["waiting"]:
            book.head(["判定待ちの契約（着地の外）", "取引先", "入れた場合の利益の変化", *head[3:]])
            first = book.row
            for i, x in enumerate(R["waiting"]):
                _, _, year, customer = x["no"].split("-")          # 番号は、年度と取引先でできている
                company = next(e for e in WHO[:4] if e[0] == customer[0])
                value = x["value"]              # None は、明細が欠けて額が出ない契約。理由の文は番号の入った長い文なので、画面に任せる
                why = x["why"] + "。" + x["word"] if value is not None else "明細が欠けていて、額は計算できない（理由は画面の「会計の決まり」の章）"
                book.add([f"{names[company]}・{year}年度の契約", customer, value, None, None, why], items=[] if value is None else [f"rules.deal.waiting[{i}].value"])
            total = R["waiting_total"]
            if total["value"] is not None:
                _proved(book, "合計（額が出る契約）" if total["missing"] else "合計", total["value"], "rules.deal.waiting_total.value", [(1, f"SUM(C{first}:C{book.row - 1})")], [(1, x["value"]) for x in R["waiting"] if x["value"] is not None], "着地にも、リベートの総額にも入れていない", checks)
            if total["missing"]:
                book.add(["額が出ない契約の数", None, total["missing"]], items=["rules.deal.waiting_total.missing"], styles={3: SHOWN})

    if S:
        book.head(["グループ内の在庫", *head[1:]])
        first = book.row
        for k, ja in (("seller", "売る会社の側"), ("buyer", "買う会社の側"), ("elimination", "グループ内の利益を消す分（消去）"), ("removed", "今までの見込み方から外した分（続く差と、グループ内の為替）")):
            one(ja, S[k], "rules.stock." + k)
        _proved(book, "在庫の表で計算し直した差（上の四つの合計）", S["diff"], "rules.stock.diff", [(1, f"SUM(C{first}:C{first + 3})")], [(1, S[k]) for k in ("seller", "buyer", "elimination", "removed")], "月ごとは「グループ内の在庫」のシート", checks)

    if M:
        book.head(["過去の締めの外れ（平均）", "", "二つを入れる前", "二つを入れた後", "", "説明"])
        for y in [*sorted(k for k in M["before"] if k != "all"), "all"]:
            book.add([f"{'全部の年度' if y == 'all' else y + '年度'}", None, M["before"][y] * 100, M["after"][y] * 100, None, "外れは、着地と年間実績の差の絶対値。どちらも為替は入っている" if y == "all" else None],
                     items=[f"calc:rules.misses.{side}.{y}×100（億円を百万円に直す）" for side in ("before", "after")])
        book.add(["確かめた締めの数", None, M["count"]], items=["rules.misses.count"], styles={3: SHOWN})
        book.add(["実績に近づいた締めの数", None, M["closer"]], items=["rules.misses.closer"], styles={3: SHOWN})

    book.head(["材料の割合（%）", "", "直す前", "直した後", "", "説明"])
    book.add(["材料の使用額 ÷ 標準原価の実績", None, rules["material"]["before"] * 100, rules["material"]["after"] * 100, None, "直す前の分母は、連結の標準原価の実績。直した後は、外部の売上明細の標準原価の実績"],
             fmt=RATE, items=["calc:rules.material.before×100", "calc:rules.material.after×100"])

    if rules.get("weak"):
        book.head(["この計算の弱い所", *[""] * 5])
        for k in rules["weak"]:
            if k in WEAK:
                book.add([WEAK[k]])
                book.ws.merge_cells(start_row=book.row - 1, start_column=1, end_row=book.row - 1, end_column=6)
    book.close(checks)
    for line in book.ws.iter_rows(min_row=6):                  # 結合した弱い所の文は、表の幅で高さを決め直す
        if any(line[0].value == text for text in WEAK.values()):
            line[0].alignment = Alignment(wrap_text=True, vertical="top")
            book.ws.column_dimensions["A"].width = max(book.ws.column_dimensions["A"].width, 48)
            book.ws.row_dimensions[line[0].row].height = 38


def _contract_sheet(book, names, page):
    """契約ごとの率、判定の記録、金額。列の合計を、画面の合計と比べる。"""
    R = page["rules"]["deal"]
    rows, col = R["rows"], get_column_letter
    near = max([len(x["near"] or []) for x in rows] + [1])
    head = ["会社", "取引先", "通貨", "期間", "決め方", "見込みの率（%。超えた分だけの方式は平均）", "計上に使う率（%。同じく平均）", "状態", "判定した役職", "前の年度の分の直し", "締めた分の直し", "未計上の分", "これから売る分",
            "一段上の率なら", "一段下の率なら", "次の段階まで（契約の通貨）", *(["近い段階の金額（契約の通貨）"] * near), "判定の理由"]
    book.sheet("契約ごとの明細", "契約リベートの、契約ごとの明細（基本ケース。契約はすべて架空）", head, "単位：百万円（率は%。段階までの額は契約の通貨の実額）。金額は営業利益への影響で、プラスは利益が増える")
    book.lead("段階の欄は、その率に替えたときの着地の差。空の欄は、その段階がない（超えた分だけの方式は、段階ごとに率が違うので、率の列は期間の平均）。近い段階の金額は、一％以内にあるものだけ（上の明細は基本ケース。三つのケースは下の表）。")
    first = book.row
    for i, x in enumerate(rows):
        r, K = book.row, f"rules.deal.rows[{i}]."
        four = [x[k] for k in ("past", "closed", "unbooked", "future")]
        more = [x["up"], x["down"], x["to_next"], *((x["near"] or []) + [None] * near)[:near]]
        keys = ["up", "down", "to_next", *(f"near[{j}]" for j in range(near))]
        book.add([names[x["entity"]], x["customer"], CCY_NAME[x["currency"]], f"{_term(x['start'])}〜{_term(x['end'])}", {"all": "届いた段階の率を全部に", "excess": "超えた分だけ"}[x["method"]],
                  x["rate"] * 100, x["used_rate"] * 100, x["status"], x["by"] or ("まだ始まっていない" if x["status"] == "これから始まる" else "記録なし"), *four, *more, x["why"] or "記録なし"],
                 items=[f"calc:{K}rate×100", f"calc:{K}used_rate×100", *(K + k for k in ("past", "closed", "unbooked", "future")), *(K + k for k, v in zip(keys, more) if v is not None)],
                 styles={6: RATE, 7: RATE, **{n: SHOWN for n in range(16, 16 + near + 1)}})
    last = book.row - 1
    book.ws.auto_filter.ref = f"A5:{col(len(head))}{last}"
    rows_ = []
    for j, (k, ja) in enumerate((("past", "前の年度の分の直し"), ("closed", "今年度の締めた分の直し"), ("unbooked", "締めたが、まだ計上していない分"), ("future", "これから売る分"))):
        c = col(10 + j)
        rows_.append((ja, R[k], f"rules.deal.{k}", f"=SUM({c}{first}:{c}{last})", _sum(x[k] for x in rows)))
    diffs = _against(book, rows_, "上の明細の合計")
    if R.get("near_cases"):                               # どれかのケースで段階まで一％以内に近づく契約（付録FのF4）
        book.head(["項目", "ケース", "近い段階の金額（契約の通貨）", "次の段階まで（契約の通貨）", "一段上の率なら", "一段下の率なら", "契約の通貨"])
        for i, x in enumerate(R["near_cases"]):
            K = f"rules.deal.near_cases[{i}]."
            for j, amount in enumerate(x["near"]):
                rest = [x[k] if j == 0 else None for k in ("to_next", "up", "down")]
                book.add([f"{names[x['entity']]}・取引先 {x['customer']}", x["case"], amount, *rest, CCY_NAME[x["currency"]]],
                         items=[f"{K}near[{j}]", *(K + k for k, v in zip(("to_next", "up", "down"), rest) if v is not None)], styles={3: SHOWN, 4: SHOWN})
    book.close([diffs])


def _stock_sheet(book, page):
    """グループ内の在庫の月ごとの動き。残る内部の利益は、前の月の残りから消去を引いて確かめる。"""
    S = page["rules"]["stock"]
    book.sheet("グループ内の在庫", "グループ内の在庫（残りの月、基本ケース。明細はすべて架空）", ["月", "期", "売る会社の側", "買う会社の側", "消去", "残る内部の利益", "検算：前の残り−消去", "検算：差（残る内部の利益との差）"],
               "単位：百万円。画面と会議資料は億円。売る側・買う側・消去は、プラスが営業利益の増加")
    book.lead("売った月のレートで円の額を決め、グループの外に売れるまで変えない。消去＝月の初めに残る内部の利益−月の末に残る内部の利益。")
    opening = book.row
    book.add(["残りの月の初め", None, None, None, None, S["opening"]], items=["rules.stock.opening"])
    first, before = book.row, S["opening"]
    for i, m in enumerate(S["by_month"]):
        r, K = book.row, f"rules.stock.by_month[{i}]."
        three = [m[k] for k in ("seller", "buyer", "elimination")]
        left = _sum((before, -m["elimination"]))
        book.add([f"{(m['period'] + 2) % 12 + 1}月", f"第{m['period']}期", *three, m["balance"], Formula(f"=F{r - 1}-E{r}", left), Formula(f"=G{r}-F{r}", _sum((left, -m["balance"])))],
                 items=[K + k for k in ("seller", "buyer", "elimination", "balance")])
        before = m["balance"]
    last = book.row - 1
    rows = [(f"{ja}（残りの月の合計）", S[k], f"rules.stock.{k}", f"=SUM({c}{first}:{c}{last})", _sum(m[k] for m in S["by_month"]))
            for k, ja, c in (("seller", "売る会社の側", "C"), ("buyer", "買う会社の側", "D"), ("elimination", "消去", "E"))]
    gone = _sum(m["elimination"] for m in S["by_month"])
    rows.append(("年度の末に残る内部の利益", S["closing"], "rules.stock.closing", f"=F{opening}-SUM(E{first}:E{last})", _sum((S["opening"], -gone))))
    book.close([f"H{first}:H{last}", _against(book, rows, "上の月ごとの表から")])


def _shortfall_sheet(book, names, page):
    """取引先ごとの不足額を、予算のレートと見通しのレートで。合計は、不足がある取引先だけを足す。"""
    F = page["rules"]["shortfall"]
    book.sheet("二通りのレートの不足額", "売価の不足額（取引先の正味。予算のレートと、見通しのレート）", ["会社", "取引先", "予算のレート", "見通しのレート", "予算のレートの結論", "見通しのレートの結論", "レートで結論が変わるか"],
               "単位：百万円。画面と会議資料は億円。プラスは不足、マイナスは予算より高く売れている額")
    book.lead("交渉できる期間の、不足している額から、もらいすぎの額を引いた額。合計は、不足がある取引先だけを足した額。結論は、丸める前の額で決める。")
    word = lambda v: "不足あり" if v > 0 else "不足なし"  # noqa: E731     shortfall.py の線（0より大きければ不足）と同じ
    judge = lambda c, v: Judge(f'=IF({c}{book.row}>0,"不足あり","不足なし")', word(v))  # noqa: E731     金額を直すと、結論も変わる
    first = book.row
    for i, x in enumerate(F["rows"]):
        K = f"rules.shortfall.rows[{i}]."
        book.add([names[x["entity"]], x["customer"], x["budget"], x["outlook"], judge("C", x["budget"]), judge("D", x["outlook"]), Judge(f'=IF(E{book.row}=F{book.row},"同じ","変わる")', "変わる" if x["differs"] else "同じ")],
                 items=[K + "budget", K + "outlook"])
    last = book.row - 1
    pick = lambda c: f'=SUMIFS(${c}${first}:${c}${last},${c}${first}:${c}${last},">0")'  # noqa: E731     結論の列でなく、金額そのもので選ぶ
    rows = [(f"不足がある取引先の合計（{ja}）", F[k], f"rules.shortfall.{k}", pick(c), _sum(x[k] for x in F["rows"] if word(x[k]) == "不足あり"))
            for k, ja, c in (("budget", "予算のレート", "C"), ("outlook", "見通しのレート", "D"))]
    rows.append(("レートで結論が変わる取引先の数", F["differs"], "rules.shortfall.differs", f'=COUNTIF($G${first}:$G${last},"変わる")', float(F["differs"])))
    book.close([_against(book, rows, "上の明細から")])


def _rules_sheets(book, names, page):
    """会計の決まりのシート。切り替えを切った方と、データがない方は出さない。"""
    rules = page.get("rules")
    if not rules:
        return
    _rules_sheet(book, names, page)
    if rules.get("deal"):
        _contract_sheet(book, names, page)
    if rules.get("stock"):
        _stock_sheet(book, page)
    if rules.get("shortfall"):
        _shortfall_sheet(book, names, page)


def _plant_rows(book, page, names, at, plant_row):
    """工場の費用を、一度だけの分（標準原価の改定）と、除いた額に分ける。会社ごとに、足すと上の表の「工場の費用」になる。返すのは、検算の差の範囲。"""
    plant, once = page["factors"][at], page["once"]
    book.head(["項目", "会社", "工場の費用の差", "うち一度だけ", "一度だけを除いた額", "検算：一度だけ＋除いた額", "検算：差（工場の費用の差との差）", "", "今月決めることの対象"])
    first = book.row
    for k in [*names_order(plant["by"]), "計"]:
        whole = plant["total"] if k == "計" else plant["by"][k]
        cut = once["total"] if k == "計" else once["by"].get(k, 0.0)
        r, rest = book.row, _sum((whole, -cut))
        item = f"factors[{at}].total" if k == "計" else f"factors[{at}].by.{k}"
        part = "once.total" if k == "計" else f"once.by.{k}"
        ours = "" if k in ("ADJ", "計") else "対象（除いた額が悪化）" if rest <= -0.5 else "対象でない（除くと悪化が残らない）"
        book.add(["工場の費用", "合計" if k == "計" else names[k], whole, None if k == "ADJ" else cut, rest, Formula(f"=D{r}+E{r}", _sum((cut, rest))), Formula(f"=F{r}-C{r}", _sum((cut, rest, -whole))), None, ours], k == "計",
                 items=[item, *([] if k == "ADJ" else [part]), f"calc:一度だけを除いた工場の費用（{k}）"])
    return f"G{first}:G{book.row - 1}"


def names_order(by):
    return [k for k in ("1000", "2000", "3000", "4000", "ADJ") if k in by]


SAME = (      # 同じ額が、2つ以上のシートに出るもの：(名前, もとの場所, 同じ額が出る場所)
    ("着地見込み（基本）", "landing.common.基本.landing", ("bridge.budget.基本.landing", "bridge.to_common.landing", "previous.common.after", "talks.landing_before", "keep.rows[{mine}].landing", "ro.base")),
    ("着地見込み（上振れ）", "landing.common.上振れ.landing", ("bridge.budget.上振れ.landing", "ro.up")),
    ("着地見込み（下振れ）", "landing.common.下振れ.landing", ("bridge.budget.下振れ.landing", "ro.down")),
    ("年間予算", "bridge.budget.基本.budget", ("bridge.budget.上振れ.budget", "bridge.budget.下振れ.budget", "bridge.official.budget")),
    ("公式フォーキャスト", "bridge.official.official", ("bridge.to_common.official",)),
    ("営業利益の、累計の予算との差", "derived.kpi_vs_budget.op", tuple(f"bridge.budget.{c}.gap" for c in CASES)),
    ("リベートを契約どおりに計算し直した差", "bridge.budget.基本.deal", ("landing.common.基本.deal_in", "bridge.to_common.deal", "rules.deal.diff")),
    ("グループ内の売買を在庫の表で計算し直した差", "bridge.budget.基本.stock", ("landing.common.基本.stock_in", "bridge.to_common.stock", "rules.stock.diff")),
    ("着地に入れた為替", "bridge.budget.基本.fx", ("fx_in.total.基本", "bridge.to_common.fx")),
    ("価格交渉の試算", "talks.effect", ("ro.chances[{deal}].effect",)),
)


def _same_sheet(book, page):
    """同じ額がほかのシートでも同じかを、シートをまたぐ式で確かめる。出ている所は、一覧（notes）から探すので、もれない。"""
    study, seen = page["keep"], {}
    mine = next((i for i, r in enumerate(study["rows"]) if r["rate"] == study["rate"]), -1)
    for x in book.notes.rows:
        if x.get("sheet") and "formula" not in x:
            seen.setdefault(x["item"], []).append((x["sheet"], x["cell"], x["raw"]))
    deal = next((i for i, x in enumerate((page.get("ro") or {}).get("chances") or []) if x["id"] == "talks"), -1)
    rows = []
    for name, base, others in SAME:
        try:
            value = _at(page, base)
        except (KeyError, IndexError, TypeError):
            continue
        places = [p for item in (base, *(o.format(mine=mine, deal=deal) for o in others)) for p in seen.get(item, [])]
        if value is not None and len(places) > 1:
            rows += [(name, value, base, place) for place in dict.fromkeys(places)]
    book.sheet("シートの照合", "同じ額が、どのシートでも同じか", ["項目", "見るシート", "もとの額", "検算：そのシートの額", "検算：差（もとの額との差）"])
    first = book.row
    for name, value, base, (sheet, cell, raw) in rows:
        r = book.row
        book.add([name, sheet, value, Formula(f"='{sheet}'!{cell}", raw), Formula(f"=D{r}-C{r}", _sum((raw, -value)))], items=[base])
    book.close([f"E{first}:E{book.row - 1}"])


def _book(kit, notes):
    page, book, names = kit["page"], Book(kit, notes), _names(kit)
    common, now, budget = page["landing"]["common"], page["landing"]["now"], page["bridge"]["budget"]
    study, fx = page["keep"], _fx(page)
    rate = lambda v: f"{v * 100:g}%"  # noqa: E731
    old, new = rate(study["now_rate"]), rate(study["rate"])
    added = [(k, ja) for k, ja in ADDED if k in common["基本"]]
    short = {"deal": "リベートの計算し直し", "stock": "在庫の表の計算し直し"}
    inside = [*(["着地に入れた為替"] if fx else []), *(ja for _, ja in added)]      # 入れる前の着地に足すと、着地になる額
    before_name = "為替" + ("・リベート・在庫" if added else "") + "を入れる前の着地（基本だけ）"
    check_name = "検算：差（入れる前＋為替" + ("＋二つの差" if added else "") + "−着地）"
    split = [*([before_name, *inside, check_name] if fx else inside)]
    change = ["carry", "volume", "material", "fx", *(k for k, _ in added)]
    book.sheet("着地とケース", f"年間の営業利益の{OUTLOOK}（着地見込み）", ["ケース", "着地（共通の式）", "年間予算", "予算との差（着地−予算）", "基本からの増減：続く割合", "基本からの増減：数量", "基本からの増減：材料", "基本からの増減：為替", *(f"基本からの増減：{short[k]}" for k, _ in added), "参考：今の式の着地", *split, "検算：基本の着地＋増減", "検算：差（この行の着地との差）", "検算：着地−予算−予算との差", "", "続く割合", "着地（その割合にしたとき）", "着地−予算（その割合にしたとき）", "過去の外れの大きさの平均"],
               "単位：百万円。画面と会議資料は億円。「基本からの増減」は、基本ケースの着地から、前提を変えたことで動いた額（基本は0）。右の表は、基本ケースの続く割合だけを動かした着地で、上振れ・下振れとは別のもの")
    if page.get("loose"):
        notes.file, notes.where = "xlsx", "着地とケース!A4"
        carried = page["loose"]["carried"]
        effect = "着地を動かしている（" + "、".join(f"{c}{notes.add(f'loose.carried.{c}', carried[c], 'mil1', ('−' if carried[c] < 0 else '＋') + str(_q(abs(carried[c]))) + '百万円')}" for c in CASES) + "）" if max(map(abs, carried.values())) >= 5 else "着地への影響はごくわずか"
        book.lead(_loose(page, names, notes, page["factors"][-1]["label"]) + effect)
    top = book.row
    for j, trial in enumerate(study["rows"]):
        i, where = book.row, f"keep.rows[{j}]."
        book.rates = {rate(trial["rate"]): where + "rate"}
        right = [None, f"続く割合{rate(trial['rate'])}" + ("（基本）" if trial["rate"] == study["rate"] else ""), trial["landing"], trial["vs_budget"], "記録なし" if trial["miss"] is None else trial["miss"] * 100]
        right_items = [where + "landing", where + "vs_budget", *([] if trial["miss"] is None else [f"calc:{where}miss×100（億円を百万円に直す）"])]
        col = get_column_letter
        now_at = 5 + len(change)                               # 参考：今の式の着地の列
        proof_at = now_at + len(split) + 1                     # 検算：基本の着地＋増減の列
        if j >= len(CASES):
            book.add([None] * (proof_at + 3) + right[1:], items=right_items)
            continue
        c = CASES[j]
        r, d = common[c], page["derived"]["landing_vs_budget"][c]
        whole = _sum((common["基本"]["landing"], *(r[k] for k in change)))
        put, add = [], []
        parts = [*([("fx", fx.total[c].value, fx.total[c].path)] if fx else []), *((k, r[k + "_in"], f"landing.common.{c}.{k}_in") for k, _ in added)]
        if fx:                                  # 入れる前と、入れた額。足すと着地になる
            first = c == "基本"                  # 上振れ・下振れの「為替を除いた着地」は、以前の版の上振れ・下振れと意味が違うので並べない
            start_, end_ = col(now_at + 1), col(now_at + 1 + len(parts))
            put = [fx.before[c].value if first else None, *(v for _, v, _ in parts), Formula(f"=SUM({start_}{i}:{end_}{i})-B{i}", _sum((fx.before[c].value, *(v for _, v, _ in parts), -r["landing"]))) if first else None]
            add = [*([fx.before[c].path] if first else []), *(path for _, _, path in parts)]
        else:
            put, add = [v for _, v, _ in parts], [path for _, _, path in parts]
        side_ = col(proof_at)
        moved = {k: Formula(f"={col(now_at + 2 + a)}{i}-{col(now_at + 2 + a)}${top}", r[k]) for a, (k, *_) in enumerate(parts)} if fx else {}
        if any(abs(v - (common["基本"][k + "_in"] if k != "fx" else fx.total["基本"].value) - r[k]) > 1e-6 for k, v, _ in parts):
            raise ValueError(f"基本からの増減が、着地に入れた額の差と合いません：{c}")
        book.add([c, r["landing"], budget[c]["budget"], d, *(moved.get(k, r[k]) for k in change), now[c], *put, Formula(f"=B${top}+SUM(E{i}:{col(4 + len(change))}{i})", whole), Formula(f"={side_}{i}-B{i}", _sum((whole, -r["landing"]))), Formula(f"=B{i}-C{i}-D{i}", _sum((r["landing"], -budget[c]["budget"], -d)))] + right,
                 items=[f"landing.common.{c}.landing", f"bridge.budget.{c}.budget", f"derived.landing_vs_budget.{c}", *(f"landing.common.{c}.{k}" for k in change if k not in moved), f"landing.now.{c}", *add, *right_items])
    end_ = 5 + len(change) + len(split)                        # 検算の基本の着地＋増減の、手前の列
    diffs = [f"{get_column_letter(end_ + 2)}{top}:{get_column_letter(end_ + 3)}{book.row - 1}"]
    book.close([*([f"{get_column_letter(end_)}{top}:{get_column_letter(end_)}{book.row - 1}"] if fx else []), *diffs])
    notes.file, notes.where = "xlsx", f"着地とケース!A{book.row + 1}"
    book.foot("参考の「今の式の着地」は、以前からの月次報告と同じ計算。続く割合は、" + "、".join(f"{c}{notes.percent(f'now_assumptions.{c}.carry', page['now_assumptions'][c]['carry'])}" for c in CASES) + "。右端の「過去の外れの大きさ」は、終わった年度の締めごとの、着地と年間実績の差の絶対値。プラスとマイナスを打ち消し合わせずに平均した。" + ("「基本からの増減：為替」は、そのケースに入れた為替と、基本に入れた為替の差。会社別・通貨別の内訳は、基本ケースだけ（「為替」のシート）。" if fx else "") + ("「リベートの計算し直し」「在庫の表の計算し直し」も、そのケースの着地に入る額と、基本に入る額の差。中身は「会計の決まり」のシート。" if added else "") + ("順番が逆：上振れ、基本、下振れの大きさの順が崩れている。逆にした行は、上の「基本からの増減」の符号を見る。" if (page.get("rules") or {}).get("order") else ""))
    _case_note(book, notes, page)
    book.rates = {new: "keep.rate", old: "keep.now_rate"}

    book.sheet("橋", "着地と見通しの橋", ["橋", "行", "金額", "検算：明細からの再計算額", "検算：差（この行との差）", "使った版と、引き算の向き"])
    checks, n = [], page["meta"]["closed_months"]
    official = f"{FORECAST}（第{n // 3}四半期の版）" if n % 3 == 0 else FORECAST

    def bridge(name, rows, total_name, total, total_item, version=""):
        """rows は［行の名前, 値, 共通データの場所, 使った版］。"""
        first = book.row
        for ja, v, item, source in rows:
            book.add([name, ja, v, None, None, source], items=[item])
        r, whole = book.row, _sum(x[1] for x in rows)
        book.add([name, total_name, total, Formula(f"=SUM(C{first}:C{r - 1})", whole), Formula(f"=D{r}-C{r}", _sum((whole, -total))), version], True, items=[total_item])
        checks.append(f"E{r}")
        book.row += 1
        return first, r
    for c in CASES:
        b, B, half = budget[c], f"bridge.budget.{c}.", page["case_bridge"][c]
        more = [(k, ja) for k, ja in ADDED if k in b]
        left_out = ("（為替と、下の二つの差を除く）" if more else "（為替を除く）") if fx else ("（下の二つの差を除く）" if more else "")
        if c == "基本":
            going = [("このまま続く分", b["carry"], B + "carry", "残りの月の、着地見込み−予算" + left_out)]
        else:                                   # 続く割合で変わる分と、数量・材料・為替の前提を動かした分は、別の行にする
            going = [("続く分（続く割合を変えた分まで）", half["continued"], f"case_bridge.{c}.continued", "残りの月の、着地見込み（続く割合だけを変えたもの）−予算" + left_out), ("数量・材料の影響" if fx else "数量・材料・為替の影響", half["premise"], f"case_bridge.{c}.premise", "残りの月の、着地見込み（前提をすべて変えたもの）−（続く割合だけを変えたもの）" + ("。為替を除く" if fx else "") + ("。リベートと在庫の二つの差も除く" if more else ""))]
            left = page["derived"]["unexplained"][c]
            if abs(left) > 0.01:                # 分けた2つで説明できない分は、ほかの行に入れずに残す
                going.append(("説明できていない差", left, f"derived.unexplained.{c}", "残りの月の差から、上の2行を引いた残り"))
        if fx:
            going.append(("為替", b["fx"], B + "fx", "着地に入れた為替の全部。会社別・通貨別の内訳は、基本ケースだけ（「為替」のシート）"))
        going += [(ja, b[k], B + k, {"deal": "今までの一律の率との差。プラスでも、リベートを払わないという意味ではない", "stock": "在庫の増減の額ではない。多くは、為替が効く時期と、会社ごとの予算のレートの違い"}[k]) for k, ja in more]
        first, r = bridge(f"予算まで（{c}）", [("予算", b["budget"], B + "budget", "年間予算"), ("既に出た差", b["gap"], B + "gap", f"締めた月（第1〜{n}期）の、実績−予算"), *going], "着地", b["landing"], B + "landing", "締めた月の実績＋残りの月の着地見込み")
        book.row -= 1
        i = book.row
        whole = _sum((b["budget"], -b["landing"]))
        book.add([f"予算まで（{c}）", "予算に足りない額（マイナスは上回る額）", b["short"], Formula(f"=C{first}-C{r}", whole), Formula(f"=D{i}-C{i}", _sum((whole, -b["short"]))), "年間予算−着地"], items=[B + "short"])
        checks.append(f"E{i}")
        book.row += 1
    of, tc, previous = page["bridge"].get("official"), page["bridge"].get("to_common"), page.get("previous") or {}
    if of:
        O = "bridge.official."
        bridge(f"予算から{FORECAST}", [("予算", of["budget"], O + "budget", "年間予算"), ("締めた月の差", of["closed"], O + "closed", f"締めた月の、{official}−予算"), ("残りの月の差", of["rest"], O + "rest", f"残りの月の、{official}−予算")], FORECAST, of["official"], O + "official", official)
    if tc:
        T, versions = "bridge.to_common.", {"deal": "残りの月の、今までの一律の率との差", "stock": "残りの月の、在庫の表で計算し直した差。在庫の増減の額ではない", "fx": "着地に入れた為替の全部。公式フォーキャストの中の為替は、分けていない", "actualize": f"締めた月の、最新の実績−{official}", "carry": f"残りの月の、月平均で{new}続くとした見込み−{official}（どちらも予算との差）", "once": "残りの月に続けない分。一度だけの費用の月平均に、残りの月数と続く割合を掛け、プラスとマイナスを反対にした額",
                                            **{k: f"残りの月の、{w}の差（共通の式−月平均で{new}続くとした見込み）" for k, w in (("volume", "数量"), ("price", "単価"), ("rebate", "リベート"))}}
        bridge(f"{FORECAST}から着地見込み", [(FORECAST, tc["official"], T + "official", official)] + [(ja, tc[k], T + k, versions[k]) for k, ja in _have(BRIDGE, tc)], "着地見込み（基本）", tc["landing"], T + "landing", "締めた月の実績＋残りの月の着地見込み（共通の式）")
    if previous:
        for key, ja in (("common", "共通の式"), ("now", f"今の式。続く割合{old}")):
            q, Q, more = previous[key], f"previous.{key}.", ".total" if key == "common" else ""
            pick = (lambda x: x["total"]) if key == "common" else (lambda x: x)
            bridge(f"前回から（{ja}）", [("前回", q["before"], Q + "before", "前回の締めで作った、年間の試算"), ("新しく締めた月", pick(q["closed"]), Q + "closed" + more, "新しく締めた月の、今回の実績−前回の見込み"), ("残りの月", pick(q["rest"]), Q + "rest" + more, "残りの月の、今回の見込み−前回の見込み")], "今回", q["after"], Q + "after", "今回の締めで作った、年間の試算")
        for key, ja in (("closed", "新しく締めた月"), ("rest", "残りの月")):
            q, Q = previous["common"][key], f"previous.common.{key}."
            how = {"volume": "（今回の数量−前回の数量）×（前回の単価−前回の1個あたり変動費）", "price": "今回の数量×（今回の単価−前回の単価）", "rebate": "前回見込んだ値引・リベート−今回の値引・リベート", "varcost": "−（今回の数量−予算の数量）×（今回の1個あたり変動費−前回）", "fx": "実績に入った為替−前回見込んだ為替" if key == "closed" else "今回見込んだ為替−前回見込んだ為替", **{k: "前回その月に見込んだ差の、反対の符号の額（実績は、ほかの行に入っている）" if key == "closed" else "今回見込んだ差−前回見込んだ差" for k, _ in ADDED}, "other": "合計から、上の行をすべて引いた残り"}
            bridge(f"前回からの内訳（{ja}）", [(name, q[k], Q + k, how[k]) for k, name in _have(SPLIT, q) if k != "total"], "合計", q["total"], Q + "total", f"{ja}の、" + ("今回の実績−前回の見込み" if key == "closed" else "今回の見込み−前回の見込み"))
    rules = page.get("rules") or {}
    beside = [*([("今年度のリベートの総額（計上済み＋これから）", rules["deal"]["year_total"], "rules.deal.year_total", "リベートの額そのもの。上の「計算し直した差」とは別")] if rules.get("deal") else []),
              *([("消去だけの額（在庫に残る内部の利益の増減）", rules["stock"]["elimination"], "rules.stock.elimination", "プラスは利益が増える。在庫の表の差の中に入っている"), ("決算の月のずれの分", rules["stock"]["lag"], "rules.stock.lag", "在庫の表の差の中に入っている。足し直さない")] if rules.get("stock") else [])]
    if beside:
        book.head(["参考", "項目", "金額", "", "", "説明"])
        for ja, v, item, why in beside:
            book.add(["橋の行ではない", ja, v, None, None, why], items=[item])
    book.close(checks)

    _ro_sheet(book, notes, names, page)
    if fx:
        _fx_sheet(book, notes, names, fx)
    _rules_sheets(book, names, page)

    book.sheet("指標", f"第1〜{n}期の累計", ["指標", "実績", "予算", "前年", "実績−予算", "実績−前年", "検算：実績−予算との差", "検算：実績−前年との差"], "単位：百万円（材料費率は%、差はポイント。回転日数は日）。画面と会議資料は億円")
    top = book.row
    for k, ja in KPI:
        r, i = page["kpi"][k], book.row
        a, b, p = r["actual"], r.get("budget"), r.get("prior")
        missing = lambda v, word="データなし": word if v is None else v  # noqa: E731
        d1, d2 = page["derived"]["kpi_vs_budget"][k], page["derived"]["kpi_vs_prior"][k]
        book.add([ja, missing(a, "計算できない"), missing(b, "予算なし"), missing(p), missing(d1, "予算なし"), missing(d2), None if d1 is None else Formula(f"=B{i}-C{i}-E{i}", _sum((a, -b, -d1))), None if d2 is None else Formula(f"=B{i}-D{i}-F{i}", _sum((a, -p, -d2)))],
                 fmt=RATE if k in ("material_rate", "dso") else MONEY, items=[x for x, v in ((f"kpi.{k}.actual", a), (f"kpi.{k}.budget", b), (f"kpi.{k}.prior", p), (f"derived.kpi_vs_budget.{k}", d1), (f"derived.kpi_vs_prior.{k}", d2)) if v is not None])
    book.close([f"G{top}:H{book.row - 1}"])

    keys = ["1000", "2000", "3000", "4000", "ADJ"]
    book.sheet("要因×会社", "営業利益の差（実績−予算。要因×会社）", ["要因"] + [names[k] for k in keys] + ["合計", "検算：会社の合計", "検算：差（合計の列との差）", "", "検算の対象", "検算：7要因の合計", "検算：営業利益の差（実績−予算）", "検算：差（合計の行か、営業利益の差との差）"])
    first, last = book.row, book.row + len(page["factors"]) - 1
    known = [f for f in page["factors"] if f["total"] is not None]
    proof = [(names[k], c, _sum(f["by"][k] for f in known)) for k, c in zip(keys, "BCDEF")] + [("合計", "G", _sum(f["total"] for f in known))]
    gap = page["derived"]["kpi_vs_budget"]["op"]
    for i, f in enumerate(page["factors"]):
        r = book.row
        name, column, whole = proof[i] if i < len(proof) else (None, None, None)       # 右の検算の表の1行（会社ごとの縦の合計。最後の行だけ、営業利益の差と比べる）
        right = [None, name, None if name is None else Formula(f"=SUM({column}{first}:{column}{last})", whole)] + ([gap, Formula(f"=L{r}-M{r}", _sum((whole, -gap)))] if name == "合計" else [] if name is None else [None, Formula(f"=L{r}-{column}{last + 1}", _sum((whole, -page["derived"]["op_by"][keys[i]])))])
        if f["total"] is None:
            book.add([f["label"]] + ["内訳が未提出"] * 6 + [None, None] + right, items=["derived.kpi_vs_budget.op"] if name == "合計" else [])
        else:
            mine = _sum(f["by"][k] for k in keys)
            book.add([f["label"]] + [f["by"][k] for k in keys] + [f["total"], Formula(f"=SUM(B{r}:F{r})", mine), Formula(f"=H{r}-G{r}", _sum((mine, -f["total"])))] + right,
                     items=[*(f"factors[{i}].by.{k}" for k in keys), f"factors[{i}].total", *(["derived.kpi_vs_budget.op"] if name == "合計" else [])])
    r, cells = book.row, [page["derived"]["op_by"][k] for k in keys]
    book.add(["合計", *cells, gap, Formula(f"=SUM(B{r}:F{r})", _sum(cells)), Formula(f"=H{r}-G{r}", _sum((*cells, -gap)))], True, items=[*(f"derived.op_by.{k}" for k in keys), "derived.kpi_vs_budget.op"])
    checks = [f"I{first}:I{r}", f"N{first}:N{last}"]
    at = next((i for i, f in enumerate(page["factors"]) if f["key"] == "plant"), None)
    if at is not None and page["factors"][at]["total"] is not None:
        checks.append(_plant_rows(book, page, names, at, first + at))
    book.close(checks)

    book.sheet("取引先と製品", "売価の差（実績−予算。取引先と製品）", ["行の種類", "会社", "取引先", "製品", "売価の差", "検算：内訳の合計", "検算：差（この行との差）"])
    price, rows = next(i for i, f in enumerate(page["factors"]) if f["key"] == "price"), []
    by, customers, products = page["factors"][price]["by"], list(enumerate(page["drill"]["customer"])), list(enumerate(page["drill"]["product"]))
    for e in keys[:4]:
        mine = [(i, r) for i, r in customers if r[0] == e]
        if by is not None:
            whole = by[e]
            rebate = page["derived"]["rebate"][e]
            rows += [("会社の合計", e, "", "", whole, _sum([rebate] + [r[2] for _, r in mine]), f"factors[{price}].by.{e}"), ("値引・リベート", e, "取引先に分けていない", "", rebate, None, f"derived.rebate.{e}")]
        for i, (_, c, v) in mine:
            items = [(j, r) for j, r in products if r[0] == e and r[1] == c]
            rows += [("取引先", e, c, "", v, _sum(r[3] for _, r in items), f"drill.customer[{i}][2]")] + [("製品", e, c, r[2], r[3], None, f"drill.product[{j}][3]") for j, r in items]
    first, last = book.row, book.row + len(rows) - 1
    area = lambda c: f"${c}${first}:${c}${last}"  # noqa: E731
    pick = lambda kind, r, more="": f'SUMIFS({area("E")},{area("A")},"{kind}",{area("B")},B{r}{more})'  # noqa: E731
    for kind, e, c, item, v, whole, where in rows:
        r = book.row
        text = "=" + (pick("取引先", r) + "+" + pick("値引・リベート", r) if kind == "会社の合計" else pick("製品", r, f',{area("C")},C{r}'))
        book.add([kind, names[e], c, item, v] + ([] if whole is None else [Formula(text, whole), Formula(f"=F{r}-E{r}", _sum((whole, -v)))]), kind == "会社の合計", items=[where])
    book.ws.auto_filter.ref = f"A5:G{last}"
    book.close([f"G{first}:G{last}"])

    talks = page["talks"]
    by_deal = {(x[0], x[1]): (i, x) for i, x in enumerate(talks.get("by_deal") or [])}      # [会社, 取引先, 増える売上, リベートの差, 効果, 段階が変わるか]
    book.sheet("価格交渉の試算", "価格の再交渉の試算（未合意、基本ケース）", ["会社", "取引先", "効果（未合意）", "検算：明細からの再計算額", "検算：差（この行との差）", *(["増える売上", "増えるリベート（差し引く）", "段階が変わるか"] if by_deal else [])])
    n = page["meta"]["closed_months"]
    notes.file, notes.where = "xlsx", "価格交渉の試算!A4"
    book.lead(f"前提：未合意の試算。全取引先と合意し、これから交渉できる期間の売価不足の{notes.percent('talks.recover', talks['recover'])}を取り戻す（仮定）。{_talks_from(page, n, True)}。値上げで注文の数量が減る影響は入れていない。交渉にかかる費用も入れていない（未算定）。" + ("値引・リベートは、取引先ごとの契約（架空）の段階と率で計算し直し、値上げで増える分を差し引いた（効果＝増える売上−増えるリベート）。金額は予算のレートの円。" if by_deal else "値引・リベートは、会社の平均の率による推計。") + "着地には足していない。")
    first = book.row
    for i, (e, c, v) in sorted(enumerate(talks["by_customer"]), key=lambda r: -r[1][2]):
        row = book.row
        if by_deal:
            k, x = by_deal[e, c]
            book.add([names[e], c, v, Formula(f"=F{row}-G{row}", _sum((x[2], -x[3]))), Formula(f"=D{row}-C{row}", _sum((x[2], -x[3], -v))), x[2], x[3], "変わる" if x[5] else "変わらない"], items=[f"talks.by_customer[{i}][2]", f"talks.by_deal[{k}][2]", f"talks.by_deal[{k}][3]"])
        else:
            book.add([names[e], c, v], items=[f"talks.by_customer[{i}][2]"])
    r, whole = book.row, _sum(x[2] for x in talks["by_customer"])
    total = ["全件の合計", "", talks["effect"], Formula(f"=SUM(C{first}:C{r - 1})" if r > first else "=0", whole), Formula(f"=D{r}-C{r}", _sum((whole, -talks["effect"])))]
    if by_deal:
        both = [_sum(x[k] for _, x in by_deal.values()) for k in (2, 3)]
        if abs(both[1] - talks["deal_cost"]) > 1e-6:
            raise ValueError("取引先ごとの増えるリベートの合計が、画面の値と合いません")
        total += [Formula(f"=SUM({c}{first}:{c}{r - 1})" if r > first else "=0", v) for c, v in zip("FG", both)]
    book.add(total, True, items=["talks.effect"])
    each = [f"E{first}:E{r - 1}"] if by_deal and r > first else []
    book.head(["項目", "", "金額", "検算：上の行からの再計算額", "検算：差（この行との差）"])
    s = book.row                                    # 着地、試算どおりの着地、予算、足りない額の順に並べ、上の行から検算する
    before, after, plan, short = talks["landing_before"], talks["landing_after"], budget["基本"]["budget"], talks["short_after"]
    book.add(["着地（対策なし）", "", before], items=["talks.landing_before"])
    book.add(["試算どおりの着地（予算のレートで見た、交渉後の参考の着地＝着地＋効果）", "", after, Formula(f"=C{s}+C{r}", _sum((before, talks["effect"]))), Formula(f"=D{s + 1}-C{s + 1}", _sum((before, talks["effect"], -after)))], items=["talks.landing_after"])
    book.add(["年間予算", "", plan], items=["bridge.budget.基本.budget"])
    book.add(["予算に足りない額（予算−試算どおりの着地。マイナスは上回る額）", "", short, Formula(f"=C{s + 2}-C{s + 1}", _sum((plan, -after))), Formula(f"=D{s + 3}-C{s + 3}", _sum((plan, -after, -short)))], items=["talks.short_after"])
    goal = (page["derived"].get("official_short") or {}).get("effect")
    if goal is not None:
        aim, i = page["bridge"]["official"]["official"], book.row
        book.add([FORECAST, "", aim], items=["bridge.official.official"])
        book.add([f"{FORECAST}に足りない額（{FORECAST}−試算どおりの着地。マイナスは上回る額）", "", goal, Formula(f"=C{i}-C{s + 1}", _sum((aim, -after))), Formula(f"=D{i + 1}-C{i + 1}", _sum((aim, -after, -goal)))], items=["derived.official_short.effect"])
    if talks.get("landing_outlook") is not None:
        i = book.row
        book.add(["参考：見通しのレートで測った、価格の再交渉の効果", "", talks["effect_outlook"]], items=["talks.effect_outlook"])
        book.add(["参考：見通しのレートで見た、交渉後の着地（着地＋上の効果）", "", talks["landing_outlook"], Formula(f"=C{s}+C{i}", _sum((before, talks["effect_outlook"]))), Formula(f"=D{i + 1}-C{i + 1}", _sum((before, talks["effect_outlook"], -talks["landing_outlook"])))], items=["talks.landing_outlook"])
    late = talks.get("late")
    book.add(["日本・米国の開始が遅れた場合の効果" + ("" if late is None else f"（日本・米国は現地{talks['late_month']}月から、中国・メキシコは現地{talks['start_month']}月のまま）"), "", "この締めでは出さない" if late is None else late], items=[] if late is None else ["talks.late"])
    notes.file, notes.where = "xlsx", f"価格交渉の試算!A{book.row}"
    book.add([f"これから交渉できる期間の売価不足を{notes.percent('取り戻す割合の上限', 1.0)}取り戻した場合の効果（開始の月など、ほかの前提は同じ）", "", talks["full"]], items=["talks.full"])
    if talks.get("effect_outlook") is not None:
        book.add(["参考：見通しのレートで計算した場合の効果（上の効果の額は、予算のレートで計算）", "", talks["effect_outlook"]], items=["talks.effect_outlook"])
    if talks.get("below_zero"):
        book.add(["リベートの段階を超えて、効果がマイナスになる取引先：" + "、".join(f"{names[x[0]]}の取引先 {x[1]}" for x in talks["below_zero"])])
    only = ((page.get("rules") or {}).get("shortfall") or {}).get("outlook_only")
    if only:
        book.add(["見通しのレートだけで不足になる取引先は、効果に入っていない：" + "、".join(f"{names[x[0]]}の取引先 {x[1]}" for x in only)])
    book.close([f"E{r}", f"E{s + 1}", f"E{s + 3}", *([f"E{i + 1}"] if goal is not None else []), *each])

    _same_sheet(book, page)

    book.sheet("事実カード", "事実カード（資料と画面の文のもと）", ["番号", "指標", "対象", "期間", "比較相手", "値", "単位", "向き", "計算方法", "状態", "元の仕訳との照合"], "単位：カードごとの「単位」の列。画面と会議資料の金額は億円（もとは百万円）")
    book.lead("「データ確認済み」は、提出のもれと、勘定の合計を確かめた印。元の仕訳との照合とは別。照合していないもの：" + "、".join(page["meta"].get("unchecked", [])) + "。これを使う数字は、右端の列に書いた。")
    for c in kit["cards"]:
        if "異常" in c:
            book.add([c["id"] or "番号なし", "異常（要点には使わない）"])
            continue
        book.add([c["id"], c["metric"], c["subject"], c["period"], c["compare"] or "なし", c["value"], c["unit"], {"up": "プラス", "down": "マイナス", "flat": "横ばい"}.get(c["direction"], ""), c["method"], c["state"], "照合済み" if not page["unchecked_by"].get(c["key"]["metric"]) else "一部は未照合：" + "、".join(page["unchecked_by"][c["key"]["metric"]])], fmt=RATE if c["unit"] in ("%", "ポイント", "日", "円") else MONEY, items=[] if c["value"] is None else [f"calc:事実カード {c['id']}"])
    book.close()
    return book


# ---------------------------------------------------------------- 算定保留
def _hold(kit, notes):
    names = _names(kit)
    version = lambda v: {"ACT": "実績", "PLN": "予算"}.get(v, f"{FORECAST}（第{v[3:]}四半期の版）")  # noqa: E731
    missing = [f"{names.get(m['entity'], m['entity'])}・第{m['period']}期・{version(m['version'])}・{ACCOUNT.get(m['account'], m['account'])}" for m in kit["page"]["status"]["missing"]]
    rates = [x["why"] for x in kit["page"]["status"].get("rates") or []]      # 理由の文は、画面と同じもの
    lack = "と、".join(x for x, any_ in (("足りない勘定", missing), ("足りない・合わない為替レート", rates)) if any_)
    deck = Deck(kit, notes)
    deck.page(f"算定保留：{lack}があるため、資料を作っていません")

    head = lambda x: [[x, 14, TEXT, True]]  # noqa: E731
    lines = [*([head("足りない・合わない為替レート（これを直すと計算できる）"), *("・" + x for x in rates)] if rates else []), *([head("足りない勘定")] if rates and missing else []), *("・" + x for x in missing)]
    if rates:                                               # 着地を0や古いレートで埋めず、何を直せば計算できるかだけを書く
        lines.append("着地、為替の影響、予算との差は、金額を1つも出していない。")
    wide = lambda x: 14 if not isinstance(x, str) else sum(1 if ord(c) > 255 else 0.62 for c in x)  # noqa: E731
    size, columns = next(((s, c) for s, c in ((14, 1), (12, 1), (12, 2), (11, 2), (11, 3), (9, 3), (8, 4)) if sum(-(-wide(x) // ((12.33 - 0.3 * (c - 1)) / c * 72 / s)) for x in lines) * s * (PITCH + 0.15) <= 5.2 * 72 * c * 0.93), (7, 5))      # 理由は切らずに全部並べる。入らないときは、字を小さくして列を分ける
    each, width = -(-len(lines) // columns), (12.33 - 0.3 * (columns - 1)) / columns
    for i in range(columns):
        deck.text(0.5 + i * (width + 0.3), 1.6, width, 5.2, lines[i * each:(i + 1) * each] or [""], size, space=1 if size < 14 else 2)
    book = Book(kit, notes)
    book.sheet("算定保留", f"算定保留：{lack}", ["足りない勘定（会社・期・版・勘定）" if missing else "足りない・合わない為替レート（理由）"], "金額は出していない")
    for x in missing or rates:
        book.add([x])
    if missing and rates:
        book.head(["足りない・合わない為替レート（理由）"])
        for x in rates:
            book.add([x])
    book.close()
    return deck.prs, book


# 数字の照合で除くのは、日付・期間・番号・枚数だけ（設計書 付録D3）
MONTH = re.compile(r"(\d{4})年(\d{1,2})月")
SKIP = re.compile(r"\d{4}年度|第\d+(?:〜\d+)?(?:期|四半期)|(?<!\d)翌?\d+(?:月)?〜翌?\d+月|(?<!\d)\d+月|(?<!\d)\d+か月|(?:取引先|製品) ?\d{6,8}(?!\d)|F\d{3}(?!\d)|資料の番号 [0-9a-f]{8}|(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)")
# 文の中の、会社の数・区分の数・式の定数など。［書き方, 項目の名前, 値］。書き方に合う数字だけを、決まりの値つきで一覧に載せる
CONSTANTS = [(re.compile(a), b, c) for a, b, c in (
    (r"(?<=過去)3年(?=の実績)", "判定の理由に書いた年数（架空）", 3),
    (r"(?<!\d)4社", "連結する会社の数", 4), (r"(?<!\d)7区分", "外部から買う材料の区分の数（設計書 付録A1）", 7), (r"(?<!\d)6要因", "連結調整ほかを除く要因の数（設計書 付録A2）", 6), (r"(?<!\d)7要因", "要因の数（設計書 付録A2）", 7),
    (r"× 365(?!\d)", "1年の日数（設計書 付録A1）", 365), (r"÷ 12(?!\d)", "1年の月数（設計書 付録A1）", 12), (r"× 100(?!\d)", "%に直す定数", 100), (r"(?<![\d.])1 −|(?<=− )1(?=）)", "割合の全体", 1), (r"(?<![\d.])1個", "1個あたりの単位", 1),
    (r"(?<![\d.])1(?=ドル|元(?!の)|ペソ|通貨)", "通貨の1単位", 1), (r"(?<![\d.])1円(?:の円安|(?=上がる))", "感応度の幅（円）", 1), (r"1つ(?=だけを動かした額)", "動かす前提の数", 1), (r"小数2桁", "表の表示の桁", 2), (r"小数1桁", "図とExcelの表示の桁", 1), (r"(?<!\d)4行", "合計から引く行の数", 4), (r"(?<!\d)2行", "残りの月の差から引く行の数", 2), (r"左端は0(?![\d.])", "棒の左端", 0), (r"縦の線が0円", "0円の位置", 0), (r"効果が0の", "効果のない取引先", 0), (r"連結調整は0", "連結調整がない要因", 0), (r"取引先は0", "不足がない取引先の効果", 0), (r"基本は0", "基本ケースの増減", 0))]
BAND_WORDS = {"short": "どれでも予算には届かない", "over": "どれでも予算を上回る", "mixed": "割合しだいで、予算に届くかどうかが変わる"}
MORE, RISE, SHORT = ("上回る", "下回る"), ("上がった", "下がった"), ("届かない", "上回る")
WAY = "安い|高い|低い|長い|短い|の円安|の円高|届かない|上回る|下回る|上がった|下がった|上げている|下げている"
WAYS = {"上回る": MORE, "下回る": MORE, "届かない": SHORT, "高い": ("高い", "低い"), "低い": ("高い", "低い"), "長い": ("長い", "短い"), "短い": ("長い", "短い")}      # 要点の文の言葉
TOKEN = re.compile(rf"([−＋]?)(ほぼ0|\d+(?:\.\d+)?)(億円|百万円|円|%|ポイント|日|割|件|つ|回|年月|年|社|区分|要因|個|桁|行)?({WAY})?")


def _tokens(text: str) -> list:
    """文の中の数字を、（符号, 数, 単位, 向きの言葉）の並びにする。日付・期間・番号は除く。"""
    return TOKEN.findall(SKIP.sub(" ", MONTH.sub(lambda m: f"{m[1]}{int(m[2]):02}年月", re.sub(r"^\d+　", "", text))))


def _said(text: str) -> list:
    """文の中の数字のうち、定数の書き方（1ドルなど）でないもの。定数は add_constants が載せる。"""
    for pattern, _, _ in CONSTANTS:
        text = pattern.sub("　", text)
    return _tokens(text)


def _decimals(size: str) -> int:
    return len(size.partition(".")[2])


def _rate_row(page: dict, rate: float) -> tuple:
    """続く割合の表の、その割合の行（番号, 行）。なければ、理由を付けて止める。"""
    for i, r in enumerate(page["keep"]["rows"]):
        if r["rate"] == rate:
            return i, r
    raise ValueError(f"続く割合{rate:.0%}の行が、画面のデータの表（keep.rows）にない")


def _keep_track(page: dict, rate: int) -> dict:
    """続く割合の過去の当たり方を、締めごとの外れ（画面のデータの根拠カード）から数え直す。rate は、比べる割合の keep.rows の番号。外れが同じ回は、どちらにも数えない。"""
    study, own = page["keep"], _rate_row(page, page["keep"]["rate"])[0]
    for i in (rate, own):
        if f"keep.rows[{i}].miss" not in page["basis"]:
            raise ValueError(f"続く割合{page['keep']['rows'][i]['rate']:.0%}の、締めごとの外れの根拠カード（keep.rows[{i}].miss）がない")
    miss = lambda i: {x["name"]: x["value"] for x in page["basis"][f"keep.rows[{i}].miss"]["inputs"]}  # noqa: E731
    theirs, mine, last = miss(rate), miss(own), f"の第{page['meta']['closed_months']}期締め"
    if not theirs or theirs.keys() != mine.keys() or len(theirs) != study["count"]:
        raise ValueError("過去の締めの数が合わない")
    gap = {k: theirs[k] - mine[k] for k in theirs}
    count = lambda rows: (sum(v < -1e-6 for v in rows), sum(v > 1e-6 for v in rows), sum(abs(v) <= 1e-6 for v in rows))  # noqa: E731     （割合のほうが近い、基本のほうが近い、同じ）
    return {"own": own, "all": count(gap.values()), "same": count([v for k, v in gap.items() if k.endswith(last)])}


def _keep_rate(page: dict, row: dict) -> int:
    """「未達が続く」の行が使った続く割合（keep.rows の番号）。着地が同じ割合を探す。文の中の数字からは決めない。"""
    for i, r in enumerate(page["keep"]["rows"]):
        if abs(r["landing"] - row["landing"]) <= 0.01:
            return i
    raise ValueError(f"「{row['name']}」の着地（{row['landing']:.1f}百万円）と同じ着地が、続く割合の表（keep.rows）にない。どちらかの値が違う")


def _keep_roles(page: dict, row: dict, text: str) -> dict:
    """「過去の締め○回で、…」の文の数字の、1つずつの役割 {文の中の位置: （元の場所, 値）}。どの数字が何かを文の形で決め、値は数え直す。"""
    k = _keep_rate(page, row)
    t, rows = _keep_track(page, k), page["keep"]["rows"]
    own, (a, z, tie), (x, w, _) = t["own"], t["all"], t["same"]
    percent = lambda i: (f"keep.rows[{i}].rate", rows[i]["rate"] * 100)  # noqa: E731
    mean = lambda i: (f"keep.rows[{i}].miss", rows[i]["miss"])  # noqa: E731
    count = lambda name, v: (f"過去の締めの外れを数えた回数（{name}）", v)  # noqa: E731
    month = count("同じ月の締め", x + w)
    shapes = [(r"過去の締め(\d+)回で", [("keep.count", page["keep"]["count"])]), (r"([\d.]+)%のほうが近かったのは(\d+)回、([\d.]+)%[もは](\d+)回", [percent(k), count("比べる割合が近い", a), percent(own), count("基本が近い", z)]),
              (r"同じが(\d+)回", [count("外れが同じ", tie)]), (r"外れの平均は([\d.]+)億円と([\d.]+)億円", [mean(k), mean(own)]),
              (r"締めでは、([\d.]+)%が近いのは(\d+)回、([\d.]+)%は(\d+)回", [percent(k), count("同じ月・比べる割合が近い", x), percent(own), count("同じ月・基本が近い", w)]),
              (r"締めでは、(\d+)回(?:とも|は)", [month]), (r"締めでは、(?:\d+回(?:とも|は))?([\d.]+)%のほうが近い", [percent(k if x else own)])]
    return {m.start(i): base for shape, bases in shapes for m in re.finditer(shape, text) for i, base in enumerate(bases, 1)}


def _said_from(page: dict, path: str, text: str) -> list:
    """文の中の数字の1つずつの、元の値［（場所, 値）］。値は、文と同じ単位（%・億円・回・ペソ）。決まった言い方の数字だけを扱い、分からないものは None にする（照合で止まる）。"""
    node = _at(page, path.rpartition(".")[0]) if "." in path else {}
    kind = node.get("id", "").partition("_")[0] if isinstance(node, dict) else ""
    study, move = page["keep"], page["assumptions"]["上振れ"]
    size = lambda k: (f"assumptions.上振れ.{k}", abs(move[k]) * 100)  # noqa: E731
    roles = _keep_roles(page, node, text) if kind == "keep" and "過去の締め" in text else None      # 数字の役割を、位置で決める文
    out, rate, clean = [], None, text
    for pattern, _, _ in CONSTANTS:
        clean = pattern.sub(lambda m: "　" * len(m[0]), clean)
    clean = SKIP.sub(lambda m: "　" * len(m[0]), clean)      # 「12月締めでは、2回とも」の2を、12月の中から拾わない
    spot = 0
    for j, (sign, number, unit, word) in enumerate(_said(text)):
        spot = clean.index(number, spot)
        before, spot, base = clean[:spot], spot + len(number), None
        value = None if number == "ほぼ0" else float(number)
        if roles is not None:
            out.append(roles.get(spot - len(number)))
            continue
        if unit == "%":
            key = {"material": "material", "volume": "volume", "yen": "usd"}.get(kind) or next((k for w, k in (("材料", "material"), ("数量", "volume"), ("為替", "usd")) if before.endswith(w)), None)
            if kind == "material" and before.endswith(("値上がりの", "値下がりの")):      # 売価に反映できると仮定した割合
                import calc
                base = ("calc.PASS_THROUGH", calc.PASS_THROUGH * 100)
            elif key:
                base = size(key)
            elif kind == "talks":
                base = ("talks.recover", page["talks"]["recover"] * 100)
            elif kind == "keep" or before.endswith("続く割合"):      # 続く割合は、過去の外れを調べた割合の中から。次の「○億円」は、その割合の外れ
                rate = next((i for i, r in enumerate(study["rows"]) if abs(r["rate"] * 100 - value) < 1e-9), None)
                base = None if rate is None else (f"keep.rows[{rate}].rate", study["rows"][rate]["rate"] * 100)
        elif unit == "億円" and rate is not None and "外れ" in before:
            base = (f"keep.rows[{rate}].miss", study["rows"][rate]["miss"])
        elif kind == "peso":
            now = page["fx_in"]["per_usd"]["MXN"]["rate"]
            base = ("fx_in.per_usd.MXN.rate", now) if j == 0 else ("fx_in.per_usd.MXN.rate−1ペソ", now - 1) if j == 1 else None
        out.append(base)
    return out


def _amount(token: tuple) -> float:
    sign, size, _, _ = token
    return 0.0 if size == "ほぼ0" else float(size) * (-1 if sign == "−" else 1)


def _again(x: dict) -> tuple:
    """一覧の元の値から、表示を作り直す（符号, 数, 単位, 向きの言葉）。金額の単位と桁は、kind の決まりで決める。"""
    raw, kind = x["raw"], x["kind"]
    if kind == "said":                                      # 画面のデータの文そのまま。丸め直さない
        sign, size, unit, word = _tokens(x["text"])[0]
        return sign, size if size == "ほぼ0" else Decimal(size), unit, word
    unit, shift, digits = {"oku1": ("億円", 2, 1), "mil1": ("百万円", 0, 1), "oku2": (x["unit"], 2, 2), "num2": (x["unit"], 0, 2), "pct1": ("%", 0, 1), "days1": ("日", 0, 1), "wari": ("割", 1, 0), "count": (x["unit"], 0, 0), "month": ("年月", 0, 0)}[kind]
    if kind == "pct1" and x["unit"] == "ポイント":
        unit = "ポイント"
    if "cell" in x:                                          # Excelの数字のます目には、単位を書かない
        unit = ""
    digits = x.get("digits", digits)
    word = x["way"][0 if raw > 0 else 1] if x.get("way") else ""
    size = _q(raw, shift, digits)
    if kind == "oku2" and size == 0 and x["text"].endswith("、ほぼ0"):       # 文の中の「試算は、ほぼ0」
        return "", "ほぼ0", "", word
    if raw == 0 and kind == "oku1" and x["text"] == "0円":
        return "", Decimal(0), "円", word
    if size == 0 and raw and x["file"] == "pptx" and kind in ("mil1", "oku2", "num2", "pct1"):
        return "", "ほぼ0", "円" if kind == "mil1" else x["unit"], word
    sign = "−" if size < 0 else "＋" if size > 0 and x["sign"] == "signed" else ""
    return "" if x["sign"] == "absolute" else sign, abs(size), unit, word


def _same_as_list(token: tuple, x: dict) -> bool:
    sign, size, unit, word = _again(x)
    return token[0] == sign and token[2] == unit and token[3] == word and (token[1] == size if isinstance(size, str) or token[1] == "ほぼ0" else Decimal(token[1]) == size)


def _places(prs) -> list:
    """［（枚, 場所の名前, 文字）］。段落と、表の1つのます目ごと。発表者ノートの段落も入れる。"""
    out = []
    for number, slide in enumerate(prs.slides, 1):
        for i, shape in enumerate(slide.shapes, 1):
            if shape.has_text_frame:
                out += [(number, f"図形{i}・段落{j}", p.text) for j, p in enumerate(shape.text_frame.paragraphs, 1)]
            if shape.has_table:
                out += [(number, f"図形{i}・表{r}行{c}列", cell.text) for r, line in enumerate(shape.table.rows, 1) for c, cell in enumerate(line.cells, 1)]
        if slide.has_notes_slide:
            out += [(number, f"ノート・段落{j}", p.text) for j, p in enumerate(slide.notes_slide.notes_text_frame.paragraphs, 1)]
    return out


def _plain(kit: dict, number: int, text: str) -> bool:
    """数字を照合しない段落：枚の番号、要点の出どころの説明、取引先や年度の番号だけのます目。"""
    return text == str(number) or bool(kit["points"]["label"]) and kit["points"]["label"] in text or bool(re.fullmatch(r"\d{4}|\d{6,8}", text))


RATE_WORDS = re.compile(r"(?:続く割合|月平均で)(\d+(?:\.\d+)?%)")


def _constants(text: str) -> list:
    """文の中の定数の行（項目, 値, 書き方）。CONSTANTS にない書き方の数字は載らないので、照合で止まる。"""
    return [("calc:定数（" + name + "）", value, m[0]) for pattern, name, value in CONSTANTS for m in pattern.finditer(text)]


def _way(shown: str) -> dict:
    """定数のすぐ後ろに向きの言葉（1円の円安など）があるとき、照合に使う言葉。"""
    word = _tokens(shown)[0][3]
    return {"way": [word, word]} if word else {}


def add_constants(kit: dict, notes, prs, book) -> None:
    """会社の数や式の定数も、値と載せた場所を一覧に残す。"""
    for number, place, text in _places(prs):
        if not _plain(kit, number, text):
            for item, value, shown in _constants(text):
                notes.rows.append({"file": "pptx", "where": f"スライド{number}", "item": item, "raw": value, "kind": "count", "text": shown, "sign": "level", "unit": _tokens(shown)[0][2], **_way(shown), "place": place})
    for sheet in book:
        for line in sheet.iter_rows():
            for c in line:
                for item, value, shown in _constants(c.value) if isinstance(c.value, str) and c.data_type != "f" else ():
                    notes.rows.append({"file": "xlsx", "where": f"{sheet.title}!{c.coordinate}", "item": item, "raw": value, "kind": "count", "text": shown, "sign": "level", "unit": _tokens(shown)[0][2], **_way(shown)})


def set_places(kit: dict, rows: list, prs) -> None:
    """一覧の1つずつに、載せた場所（図形と段落、表のます目）を書く。元の値から作り直した表示と同じものを、同じ枚の中で順に割り当てる。"""
    left = [x for x in rows if x["file"] == "pptx" and "place" not in x]      # ノートと定数は、載せるときに場所が決まっている
    for number, place, text in _places(prs):
        if _plain(kit, number, text) or place.startswith("ノート"):
            continue
        for token in _tokens(text):
            hit = next((x for x in left if x["where"] == f"スライド{number}" and x["raw"] is not None and _tokens(x["text"])[0][:3] == token[:3]), None)
            if hit:
                hit["place"] = place
                left.remove(hit)


def _at(page: dict, path: str):
    """画面のデータの場所（landing.common.基本.landing、factors[0].total など）の値。"""
    node = page
    for part in re.findall(r"[^.\[\]]+", path):
        node = node[int(part)] if isinstance(node, list) else node[part]
    return node


def _lines(kit: dict, first: str) -> list:
    """要点の内訳の行（1つ目のカードが first で、残りがその子）に出したカード。"""
    cards = {c["id"]: c for c in kit["cards"]}
    return next(line["cards"][1:] for line in kit["points"]["lines"] if line["cards"][:1] == [first] and any(cards.get(i, {}).get("parent") == first for i in line["cards"][1:]))


def _source(kit: dict, item: str):
    """一覧の項目名が指す値を、画面のデータから取り直す。派生の値は、画面のデータから計算し直す。読めない項目名は例外になる。"""
    import facts
    import payload
    page = kit["page"]
    if not item.startswith("calc:"):
        return _at(page, item)
    name = item[5:]
    if m := re.fullmatch(r"(?:要点（|事実カード )(F\d{3})）?", name):       # カードは、控えの値ではなく、元の場所から
        return facts._meaning(page, next(c for c in kit["cards"] if c["id"] == m[1])["source"])[1]
    if m := re.fullmatch(r"要点（(F\d{3})−示した内訳）", name):
        whole = _source(kit, f"calc:事実カード {m[1]}")
        unknown = [c["id"] for c in kit["cards"] if c.get("parent") == m[1] and c["key"]["metric"] == "unknown"]
        return whole - sum(_source(kit, f"calc:事実カード {i}") for i in {*_lines(kit, m[1]), *unknown})
    if m := re.fullmatch(r"要点（(一度だけを除いた工場の費用（\w+）)）", name):
        return _source(kit, "calc:" + m[1])
    if m := re.fullmatch(r"要点（(.+)）", name):
        return _source(kit, ("calc:" if "×100" in m[1] else "") + m[1].removeprefix("page."))
    if m := re.fullmatch(r"(.+)×100(?:（億円を百万円に直す）)?", name):
        return 100.0 if m[1] == "取り戻す割合の上限" else _at(page, m[1]) * 100
    if m := re.fullmatch(r"文の中の数（(.+)・(\d+)）", name):
        return _amount(_said(_at(page, m[1]))[int(m[2])])
    if m := re.fullmatch(r"知らせの数（(\d+)・(\d+)）", name):
        return int(_tokens(page["fx_in"]["notices"][int(m[1])]["why"])[int(m[2])][1])
    if m := re.fullmatch(r"年月（(.+)）", name):
        return _ym(_at(page, m[1]))
    if m := re.fullmatch(r"予算のレートとの差（(\d{4})・([A-Z]{3})）", name):
        return _rate_gap(page, m[1], m[2])
    if m := re.fullmatch(r"取引のレートの内訳の合計（(\w+)）", name):
        return _split_total(page, m[1])
    if m := re.fullmatch(r"照合していないレートの年月（(\d+)・(\d+)）", name):
        return _ym(MONTH.findall(page["fx_in"]["checked"]["unconfirmed"][int(m[1])]["why"])[int(m[2])])
    if m := re.fullmatch(r"一度だけを除いた工場の費用（(\w+)）", name):
        plant = next(f for f in page["factors"] if f["key"] == "plant")
        return plant["total"] - page["once"]["total"] if m[1] == "計" else plant["by"][m[1]] - page["once"]["by"].get(m[1], 0.0)
    if m := re.fullmatch(r"対象の会社の額（(\w+)・(\d{4})）", name):
        return _burden(page, m[1])[m[2]]
    if m := re.fullmatch(r"定数（(.+)）", name):
        return next(value for _, label, value in CONSTANTS if label == m[1])
    if m := re.fullmatch(r"derived\.share\[(.+)\]", name):
        return page["derived"]["share"][m[1]]
    if m := re.fullmatch(r"少額の件数（(.+)）", name):
        return sum(1 for x in m[1].split("、") if _at(page, x) and small(_at(page, x)))
    if m := re.fullmatch(r"同じ大きさの数（(.+)）", name):
        sizes = [abs(_at(page, x)) for x in m[1].split("、")]
        return sum(1 for v in sizes if max(sizes) - v < 0.5 + 1e-9)
    if m := re.fullmatch(r"(予算との差|decisions\.rest)（(.+)）", name):
        return next(d for d in payload.decisions(page) if d["title"] == m[2])["amount" if m[1] == "予算との差" else "rest"]
    if name == "棒の左端":
        tc = page["bridge"]["to_common"]
        run = [tc["official"]]
        for k, _ in _have(BRIDGE, tc):
            run.append(run[-1] + tc[k])
        return float(int(min(run) / 1000 - 0.2) * 1000) if min(run) > 2000 else min(0.0, *run, tc["landing"])
    if name == "決めることの件数":
        return len(payload.decisions(page))
    if name == "締め月の数":
        return len(payload.CLOSES)
    if name == "keep.years（年の数）":
        return len(page["keep"]["years"])
    return _at(page, name)


def _judged(ws, ref: str) -> str:
    """文字を返す式（IF）を、ます目の値から決め直す。知らない式は例外になる。"""
    text = ws[ref].value
    if m := re.fullmatch(r'=IF\(([A-Z]+\d+)>([\d.]+),"([^"]*)","([^"]*)"\)', text):
        return m[3] if _worked(ws, m[1]) > float(m[2]) else m[4]
    if m := re.fullmatch(r'=IF\(([A-Z]+\d+)=([A-Z]+\d+),"([^"]*)","([^"]*)"\)', text):
        return m[3] if _judged(ws, m[1]) == _judged(ws, m[2]) else m[4]
    raise ValueError(text)


def _worked(ws, ref: str):
    """検算の式を、ます目の値から計算し直す。使うのは、足し算・引き算・SUM・SUMIFS だけ。ほかの式は例外になる。"""
    value = ws[ref].value
    if not (isinstance(value, str) and ws[ref].data_type == "f"):
        return value if isinstance(value, (int, float)) else 0
    text, total = value[1:].replace("$", ""), 0.0
    if text == "0":                                          # 足す行が1つもないとき
        return total
    cells = lambda area: [c for line in ws[area] for c in line]  # noqa: E731
    term = re.compile(r'([+-]?)(?:SUM\(([A-Z]+\d+:[A-Z]+\d+)\)|SUMIFS\(([^()]*)\)|COUNTIF\(([^()]*)\)|\x27([^\x27]+)\x27!([A-Z]+\d+)|([A-Z]+\d+))')
    if "".join(m[0] for m in term.finditer(text)) != text:
        raise ValueError(value)
    said = lambda c: _judged(ws, c.coordinate) if c.data_type == "f" else c.value  # noqa: E731
    for sign, area, picked, counted, other, there, one in term.findall(text):
        if area:
            part = math.fsum(_worked(ws, c.coordinate) for c in cells(area))
        elif picked:
            target, *rules = picked.split(",")
            rules = [(cells(area), want[1:-1] if want[0] == '"' else ws[want].value) for area, want in zip(rules[::2], rules[1::2])]
            fits = lambda c, want: _worked(ws, c.coordinate) > float(want[1:]) if isinstance(want, str) and want[:1] == ">" else said(c) == want  # noqa: E731
            keep = [all(fits(marks[i], want) for marks, want in rules) for i in range(len(cells(target)))]
            part = math.fsum(_worked(ws, c.coordinate) for c, ok in zip(cells(target), keep) if ok)
        elif counted:
            area, want = counted.split(",")
            part = sum(said(c) == want[1:-1] for c in cells(area))
        elif other:                                          # ほかのシートのます目
            part = _worked(ws.parent[other], there)
        else:
            part = _worked(ws, one)
        total += -part if sign == "-" else part
    return total


def _limit(x: dict) -> float:
    """元の値の照合の許容差（設計書 付録D3）：金額0.01百万円、率0.001ポイント、日数0.01日。件数は完全に一致。"""
    if x["kind"] in ("count", "month"):
        return 0.0
    if x["item"].startswith(("backtest.", "fx_in.miss.")) and x["kind"] == "num2" or x["kind"] == "num2" and x["item"].endswith(".miss"):
        return 0.0001                                       # 億円で持つ値。0.01百万円と同じ
    return 0.01 if x["kind"] in ("oku1", "oku2", "mil1", "days1") else 0.001


def _fx_sums(page: dict) -> list:
    """着地に入れた為替の足し算を、画面のデータの中で確かめる。1つだけ変わった値を、資料に写す前に見つけるため。"""
    f = page.get("fx_in")
    if not f:
        return []
    base, line = f["total"]["基本"], page["bridge"]["budget"]
    rows = [("会社の合計", f["by"].values(), base)]
    for k, total in (("parts", "part_total"), ("currency", "currency_total")):
        rows += [(f"{k}.{x}の会社の合計", v.values(), f[total][x]) for x, v in f[k].items()] + [(f"{k}の{e}の合計", [v[e] for v in f[k].values()], f["by"][e]) for e in f["by"]]
    rows += [(f"取引のレートの中身（{e}）", v.values(), f["parts"]["tx"][e]) for e, v in f["tx_split"].items()]
    put = lambda c: [page["landing"]["common"][c].get(k, 0.0) for k in ("deal_in", "stock_in", "more_in")]  # noqa: E731     着地に入る二つの差（と、製品の付かない売上）
    rows += [(f"{c}の、入れる前＋為替＋二つの差", (f["before"][c], f["total"][c], *put(c)), f["after"][c]) for c in CASES] + [(f"{c}の、予算までの橋の為替", (line[c]["fx"],), f["total"][c]) for c in CASES]
    rows += [(f"1ドルあたりの{c}が、予算より何%高いか", ((x["budget"] / x["rate"] - 1) * 100,), x["stronger"] * 100) for c, x in f["per_usd"].items()]
    rows += [(f"感応度（{k}）の会社の合計", f["sensitivity_by"][k].values(), v) for k, v in f["sensitivity"].items()]
    rows += [(f"前回からの差（{x}）の内訳", [v for k, v in line_.items() if k != "total"], line_["total"]) for x in ("closed", "rest") for line_ in [((page.get("previous") or {}).get("common") or {}).get(x)] if line_]
    first = next(iter(f["rates"].values()), None)
    wrong = [f"レートの年月が、説明の文と違う：{first['month']}と「{f['label']}」"] if first and first["source"] == "market" and "{}年{}月".format(*first["month"]) not in f["label"] else []
    n = page["meta"]["closed_months"]
    here = [page["meta"]["year"] + (n > 9), (n + 2) % 12 + 1]             # 締めの暦の月。代用でない市場のレートは、この月のもののはず
    wrong += [f"レートの年月が、締めの月と違う：{c}（{x['month']}と{here}）" for c, x in f["rates"].items() if x["source"] == "market" and not x["estimated"] and list(x["month"]) != here]
    return wrong + [f"為替の足し算が合わない：{name}（{_sum(v):.4f}と{want:.4f}）" for name, v, want in rows if not abs(_sum(v) - want) <= 0.01]


def _ro_sums(page: dict) -> list:
    """リスクと機会の足し算を、画面のデータの中で確かめる。基本の着地＋影響＝そのときの着地。ケースの着地と予算は、1枚目と同じ値。"""
    ro = page.get("ro")
    if not ro:
        return []
    common = page["landing"]["common"]
    rows = [("基本の着地", (common["基本"]["landing"],), ro["base"]), ("悪いほう", (common["下振れ"]["landing"],), ro["down"]), ("良いほう", (common["上振れ"]["landing"],), ro["up"]), ("予算", (page["bridge"]["budget"]["基本"]["budget"],), ro["budget"])]
    rows += [("固定費の回収の差の会社の合計", ro["baked"]["by"].values(), ro["baked"]["total"])] if ro.get("baked") else []
    rows += [(f"{x['name']}の着地", (ro["base"], x["effect"]), x["landing"]) for x in ro["risks"] + ro["chances"]]
    lack = [] if bool(ro.get("baked")) == bool(page["breakdown"]["plant"]) else ["すでに起きていることの有無が、工場の費用の内訳の有無と違う"]
    side = lack + [f"リスクと機会の側が逆：{x['name']}（{x['effect']}）" for x, minus in [*((x, True) for x in ro["risks"]), *((x, False) for x in ro["chances"])] if (x["effect"] < 0) != minus]
    keep = next((x for x in ro["risks"] + ro["chances"] if x["id"] == "keep"), None)
    if keep and "過去の締め" in keep["why"]:
        try:
            a, z, _ = _keep_track(page, _keep_rate(page, keep))["all"]
        except (KeyError, ValueError) as error:              # 照合では落とさず、合わない所として返す
            return side + [f"続く割合の行を、過去の外れと突き合わせられない：{error}"]
        told = re.search(r"のほうが近かったのは(\d+)回、\d+%[もは](\d+)回", keep["why"])      # 起こりやすさは「未確認」とし、過去の比べは回数だけを書く
        if keep["odds"] != "未確認" or not told or (int(told[1]), int(told[2])) != (a, z):
            side.append(f"起こりやすさの言葉か、過去の回数が違う：「{keep['odds']}」（近かった回は{a}、基本が近かった回は{z}）")
    return side + [f"リスクと機会の足し算が合わない：{name}（{_sum(v):.4f}と{want:.4f}）" for name, v, want in rows if not abs(_sum(v) - want) <= 0.01]


def _against_page(kit: dict, rows: list, book) -> list:
    """一覧の元の値・事実カード・派生の値を、画面のデータと比べる（設計書 付録D3「元の値の照合」）。"""
    import facts
    import payload
    found = _fx_sums(kit["page"]) + _ro_sums(kit["page"])
    for x in rows:
        if x["raw"] is None:
            continue
        try:
            now = _worked(book[x["sheet"]], x["cell"]) if x["item"] == "calc:検算の式" else _source(kit, x["item"])
            if not abs(now - x["raw"]) <= _limit(x):
                found.append(f"画面のデータと違う：{x['where']}「{x['text']}」（{x['item']}。一覧は{x['raw']}、画面は{now}）")
        except (KeyError, IndexError, StopIteration, TypeError, ValueError):
            found.append(f"画面のデータの場所が分からない：{x['where']}「{x['text']}」（{x['item']}）")
    for x in rows:                                          # 文の中の数字は、文どうしの一致だけでは通さない。元の値を取り直して、丸めた数と比べる
        if x["kind"] == "said":
            m = re.fullmatch(r"calc:文の中の数（(.+)・(\d+)）", x["item"])
            try:
                base = _said_from(kit["page"], m[1], _at(kit["page"], m[1]))[int(m[2])]
                size = _tokens(x["text"])[0][1]
                if base is None or base[0] != x["from"] or base[1] is None or abs(base[1] - x["base"]) > 1e-6 or _q(base[1], 0, _decimals(size)) != Decimal(size):
                    found.append(f"文の中の数字が、元の値と合わない：{x['where']}・{x.get('place', '')}「{x['text']}」（{x['item']}。元の値は{base}）")
            except (KeyError, IndexError, TypeError, ValueError, ArithmeticError):
                found.append(f"文の中の数字の、元の値が分からない：{x['where']}「{x['text']}」（{x['item']}）")
    for c in kit["cards"]:
        if isinstance(c.get("value"), (int, float)) and "異常" not in c:
            now = facts._meaning(kit["page"], c["source"])[1]
            if not abs(now - c["value"]) <= (0.01 if c["unit"] in ("百万円", "日") else 0.001):
                found.append(f"事実カードが画面のデータと違う：{c['id']}（カードは{c['value']}、画面は{now}）")

    def walk(a, b, path):
        if isinstance(a, dict) and isinstance(b, dict) and a.keys() == b.keys():
            for k in a:
                walk(a[k], b[k], f"{path}.{k}")
        elif isinstance(a, list) and isinstance(b, (list, tuple)) and len(a) == len(b):
            for i, (u, v) in enumerate(zip(a, b)):
                walk(u, v, f"{path}[{i}]")
        elif isinstance(a, float) and isinstance(b, (int, float)):
            if not abs(a - b) <= (0.001 if ".share." in path or path.endswith("material_rate") else 0.01):
                found.append(f"派生の値が、画面のデータから計算し直した値と違う：{path}（{a}、計算し直すと{b}）")
        elif a != b:
            found.append(f"派生の値が、画面のデータから計算し直した値と違う：{path}")
    walk(kit["page"]["derived"], payload.derived(kit["page"]), "derived")
    return found


def _who(kit: dict, prs, book) -> list:
    """取引先の番号の照合。番号は金額ではないので、画面のデータの並びと、会社・番号・金額の組で比べる。"""
    page, names, found = kit["page"], _names(kit), []
    talks, extra, rules = page.get("talks") or {}, page["derived"], page.get("rules") or {}
    tag = re.compile(r"取引先\s*(\d{6})")
    if talks.get("by_customer"):
        want = [f"{names[talks['by_customer'][i][0]]}・取引先{talks['by_customer'][i][1]}" for i in extra["talks_top"]]
        tables = [[r.cells[0].text for r in s.table.rows] for slide in prs.slides for s in slide.shapes if s.has_table and s.table.cell(0, 0).text.startswith("取引先（効果")]
        if [[x for x in t if tag.search(x)] for t in tables] != [want]:
            found.append("価格の再交渉の枚の、取引先の並びが、画面のデータと違う")
    firms = {c: names[e] for e, c, *_ in talks.get("by_customer") or []}
    if firms:
        for number, place, text in _places(prs):
            for m in re.finditer(r"([^\s、。・（：]+?)の?(?:・|、)?取引先\s*(\d{6})", text):
                if m[2] not in firms or not (m[1].endswith(firms[m[2]]) or not any(m[1].endswith(n) for n in names.values())):
                    found.append(f"スライド{number}・{place}：会社と取引先の番号が合わない「{m[0]}」")
    big = (page.get("ro") or {}).get("big")
    if big and not any(big["name"] in text for number, place, text in _places(prs) if not place.startswith("ノート")):
        found.append("打撃が大きい取引先の名前が、画面のデータと違う")
    lines = [x["text"] for x in kit["points"]["lines"]]
    tail = re.compile(r"（F\d{3}(?:・F\d{3})*）$")
    said = [(place.startswith("ノート"), tail.sub("", text.replace("\v", "").replace("\n", ""))) for number, place, text in _places(prs) if number == 1 and tail.search(text)]
    shown, rest = [x[1:] for noted, x in said if not noted], [x for noted, x in said if noted]      # 枚に載せた行と、入りきらずにノートへ回した行。つなぐと、画面の要点の全部になる
    if shown + rest != lines or len(shown) < min(4, len(lines)):
        found.append("1枚目の要点の文が、画面のデータと違う")
    rank = [(names[e], c) for e, c, _ in sorted(talks.get("by_customer") or [], key=lambda r: -r[2])]
    for sheet, rows in (("価格交渉の試算", rank), ("契約ごとの明細", [(names[x["entity"]], x["customer"]) for x in (rules.get("deal") or {}).get("rows") or []]),
                        ("二通りのレートの不足額", [(names[x["entity"]], x["customer"]) for x in (rules.get("shortfall") or {}).get("rows") or []])):
        if rows and sheet in book.sheetnames:
            if [(book[sheet].cell(6 + i, 1).value, book[sheet].cell(6 + i, 2).value) for i in range(len(rows))] != rows:
                found.append(f"{sheet}：会社と取引先の並びが、画面のデータと違う")
    return found


def mismatches(kit: dict, rows: list, pptx_path: str, xlsx_path: str) -> list:
    """保存した2つのファイルを読み直し、一覧と違う所をすべて返す。場所・符号・単位・数・出てくる回数を、元の値から作り直した表示と比べる。一覧の元の値は、画面のデータとも比べる。"""
    found, listed, cells, words = [], {}, {}, {}
    for x in rows:
        if x["raw"] is None:
            found.append(f"元の値がない：{x['where']}「{x['text']}」")
        elif x["file"] == "pptx":
            if "place" not in x:
                found.append(f"一覧にあるのに、資料にない：{x['where']}「{x['text']}」")
            listed.setdefault((x["where"], x.get("place")), []).append(x)
        elif "cell" in x:
            cells[x["sheet"], x["cell"]] = x
        else:
            words.setdefault(tuple(x["where"].split("!")), []).append(x)

    def compare(where, text, want):
        want = list(want)
        for token in _tokens(text):
            hit = next((x for x in want if _same_as_list(token, x)), None)
            if hit:
                want.remove(hit)
            else:
                found.append(f"{where}「{text[:30]}」の{''.join(token)}")
        found.extend(f"{where}：一覧の「{x['text']}」が、資料にない" for x in want)

    for number, place, text in _places(Presentation(pptx_path)):
        if not _plain(kit, number, text):
            compare(f"スライド{number}・{place}", text, listed.pop((f"スライド{number}", place), []))
    want = _ro_note(kit["page"])
    if want and not any(slide.has_notes_slide and slide.notes_slide.notes_text_frame.text == "\n".join(want) for slide in Presentation(pptx_path).slides):
        found.append("リスクと機会のノートが、画面のデータの文と違う")
    none = int(bool(kit["page"].get("ro")) and not kit["page"]["ro"].get("baked"))      # 「未提出のため、出していない」は、内訳がないときだけ、2枚目とExcelに1回ずつ
    if sum(text == NO_BAKED for _, place, text in _places(Presentation(pptx_path)) if not place.startswith("ノート")) != none:
        found.append("すでに起きていることの「未提出」の文が、2枚目と画面のデータで合わない")
    found += [f"{where}・{place}：一覧の「{x['text']}」が、資料にない" for (where, place), more in listed.items() if place for x in more]
    book, values = load_workbook(xlsx_path), load_workbook(xlsx_path, data_only=True)
    found += _who(kit, Presentation(pptx_path), book)
    if sum(c.value == NO_BAKED for sheet in book for line in sheet.iter_rows() for c in line) != none:
        found.append("すでに起きていることの「未提出」の文が、Excelと画面のデータで合わない")
    for sheet in book:
        for line in sheet.iter_rows():
            for c in line:
                key = (sheet.title, c.coordinate)
                if c.data_type == "f" and str(c.value).startswith("=IF("):
                    if values[sheet.title][c.coordinate].value != _judged(sheet, c.coordinate):
                        found.append(f"{sheet.title}!{c.coordinate}")
                elif c.data_type in ("n", "f") and c.value is not None:
                    x, v = cells.pop(key, None), values[sheet.title][c.coordinate].value
                    if x is None or not isinstance(v, (int, float)) or abs(v - x["raw"]) > 1e-6 or c.number_format != x["format"] or (c.value if c.data_type == "f" else None) != x.get("formula") or not _same_as_list(TOKEN.findall(x["text"])[0], x):
                        found.append(f"{sheet.title}!{c.coordinate}")
                elif isinstance(c.value, str) and not re.fullmatch(r"\d{4}|\d{6,8}", c.value):
                    compare(f"{sheet.title}!{c.coordinate}", c.value, words.pop(key, []))
    found += [f"一覧にあるのに、Excelにない：{'!'.join(key)}" for key in [*cells, *words]]
    return found + _against_page(kit, rows, book)


def build(kit: dict, pptx_path: str, xlsx_path: str, list_path: str) -> None:
    """3つのファイル（PowerPoint、Excel、載せた数字の一覧）を書く。"""
    notes = Notes()
    try:
        if kit["page"]["status"]["state"] == "hold":
            prs, book = _hold(kit, notes)
        else:
            prs, book = _slides(kit, notes), _book(kit, notes)
    except StopIteration as error:                           # 要る行が見つからないとき、理由のない落ち方をさせない
        raise ValueError("資料に要る行が、画面のデータに見つからない。どこかの値が、ほかの値と合っていない") from error
    set_places(kit, notes.rows, prs)
    add_constants(kit, notes, prs, book.wb)
    finals, rooms = [os.path.abspath(p) for p in (pptx_path, xlsx_path, list_path)], []
    try:                                                     # 一時の名前で書き、照合に通ってから正式な名前にする
        for path in finals:
            rooms.append(tempfile.mkdtemp(prefix=".作成中_", dir=os.path.dirname(path)))
        drafts = [os.path.join(room, os.path.basename(path)) for room, path in zip(rooms, finals)]
        prs.save(drafts[0])
        book.save(drafts[1])
        if kit["page"]["status"]["state"] != "hold":
            lost = mismatches(kit, notes.rows, drafts[0], drafts[1])
            if lost:
                raise ValueError("数字の一覧と、保存した資料が合いません：" + "、".join(lost[:5]))
        with open(drafts[2], "w", encoding="utf-8") as f:
            json.dump(notes.rows, f, ensure_ascii=False, indent=1)
        _publish(drafts, finals)
    finally:
        for room in rooms:
            shutil.rmtree(room, ignore_errors=True)


def _publish(drafts: list, finals: list) -> None:
    """一時の名前のファイルを正式な名前にする。途中で1つでも替えられなければ、前のファイルに戻して止まる。"""
    done = []                                                # ［正式な名前, 前のファイルの控え（なければ None）］
    try:
        for draft, final in zip(drafts, finals):
            old = draft + ".前" if os.path.exists(final) else None
            if old:
                os.replace(final, old)
            done.append((final, old))
            os.replace(draft, final)
    except BaseException:
        for final, old in reversed(done):
            if old:
                os.replace(old, final)
            elif os.path.exists(final):
                os.remove(final)
        raise
