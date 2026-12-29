"""画面・PowerPoint・Excel・事実カードを、1回の操作で同時に作る。

  python make.py parts.json 提出の記録.json 出力フォルダ [年度 締めた月数 [要点の記録.json]]
要点の記録（approve.py で作る）がないか、承認が有効でなければ、要点は定型文になる。"""
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_page  # noqa: E402
import kit as kits  # noqa: E402


def main(parts, record_path, out, year="2025", n="6", chosen=None):
    if kits.payload.calc.trial():
        raise SystemExit(f"{kits.payload.calc.trial()}の設定では、本番の資料を作れません。calc.py の SETTINGS を元に戻してください。何も書いていません。")
    data, record = (json.loads(Path(p).read_text(encoding="utf-8-sig")) for p in (parts, record_path))
    picked = kits.points.read_record(chosen) if chosen and kits.points else None
    logs = kits.points.proof(chosen) if picked else None
    kit = kits.build(data, {int(y): s for y, s in record.items()}, int(year), int(n), picked, logs)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    name = kit["page"]["meta"]["close_label"].replace(" ", "_")
    for old in (out / f"{kind}_{name}{end}" for kind, end in (("経営の1画面", ".html"), ("事実カード", ".json"), ("会議資料", ".pptx"), ("会議資料", ".xlsx"), ("載せた数字の一覧", ".json"))):
        try:                            # 前のファイルを1つでも書き換えられなければ、画面と会議資料の番号がずれないよう、何も書かずに止まる
            if old.exists():
                old.open("ab").close()
        except OSError as error:
            raise SystemExit(f"前の「{old.name}」を書き換えられません。PowerPoint や Excel で開いていれば、閉じてからもう一度動かしてください。何も書いていません。（{error}）") from None
    (out / f"経営の1画面_{name}.html").write_text(build_page.render(kits.screen(kit, data)), encoding="utf-8")
    (out / f"事実カード_{name}.json").write_text(json.dumps(kit["cards"], ensure_ascii=False, indent=1), encoding="utf-8")
    try:
        import report
    except ImportError as error:
        print("会議資料は作っていません：", error)
    else:
        report.build(kit, str(out / f"会議資料_{name}.pptx"), str(out / f"会議資料_{name}.xlsx"), str(out / f"載せた数字の一覧_{name}.json"))
    print(f"{name}　状態 {kit['page']['status']['state']}　資料の番号 {kit['number']}　要点：{kit['points']['label']}{'（' + kit['points']['note'] + '）' if kit['points']['note'] else ''}")
    if chosen and not Path(chosen).exists():
        print(f"要点の記録が見つかりません：{chosen}　要点は、承認した文ではなく、定型文です。名前と場所を確かめてください。")
    return kit


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")      # 出せない文字がある端末でも、終わったあとの知らせで落ちない（終わったのに失敗に見えるのを防ぐ）
    main(*sys.argv[1:7])
