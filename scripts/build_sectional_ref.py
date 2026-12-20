#!/usr/bin/env python3
"""区間指数（参考指標）の馬別 avg2 を計算する。

2026-12-20 の検証（backtest-20261213/sectional_indices_20261220.md）で
「参考指標として採用、本番指数 v0.2 への追加は不採用」と判定された2指標を、
下調べシート・最終判断シートに参考表示するためだけに計算する。
マルの印付けや本番指数には一切使わない。

定義（検証時と同一）:
- 上がり3F指数 late = 100 + (出走馬平均の上がり3F − 自馬の上がり3F) × 10。
  平均の母集団は v0.2 と同じ適格条件（タイム・上がり3F・負担重量が揃う馬）。
  → シートでは「末脚の物差し」として表示する。
- 前半区間指数 early = 100 + (出走馬平均の前半600m換算秒 − 自馬の換算秒) × 10。
  前半区間 = 走破時計 − 上がり3F を (距離−600m) 区間の600mあたり秒数に換算した
  導出値であり、「最初の3F」そのものではない。距離不明のレースでは作れない。
  → シートでは「先行集団の顔ぶれ（先行力）」として表示し、導出値である旨を必ず添える。

集計は対象レースの日付より前のレースだけを使い（同日は使わない）、
直近2走の平均（avg2）を出す。前走しかない馬は1走分の値（n=1 と明示）。
過去走が無い馬は null（シートでは「データなし」と表示し、推測で埋めない）。

使い方:
  python3 build_sectional_ref.py --results-dir data/results \
      --entry data/entries/<race_id>.json --before 2026-12-26
  python3 build_sectional_ref.py --results-dir <dir> \
      --horses 馬名1 馬名2 --before 2026-12-26
出力: {"馬名": {"late_avg2": …, "early_avg2": …, "n_late": n, "n_early": n}, …}
（--out を付けるとファイルへ、無ければ標準出力）
"""
import argparse
import json
import re
import sys
from pathlib import Path


def parse_time(t):
    """ability_index.parse_time と同じ。"""
    if not t:
        return None
    m = re.fullmatch(r"(?:(\d+):)?(\d+(?:\.\d+)?)", str(t).strip())
    if not m:
        return None
    return (int(m.group(1)) * 60 if m.group(1) else 0) + float(m.group(2))


def parse_distance(course):
    """backtest_index.parse_course と同じ距離の取り出し方。"""
    if not course or not isinstance(course, str):
        return None
    m = re.search(r"(\d{3,4})\s*m", course)
    return int(m.group(1)) if m else None


def compute_sectionals(race):
    """1レース分: {馬名: {"late":…, "early":… or None}}。

    sectional_indices_20261220.py の compute_sectionals と同一計算
    （pos_comp は参考指標には不要なので除く）。
    """
    runners = []
    for r in race["runners"]:
        sec = parse_time(r.get("time"))
        if sec is None or r.get("last3f") is None or r.get("burden") is None:
            continue
        runners.append((r, sec))
    if not runners:
        return {}
    avg_3f = sum(r["last3f"] for r, _s in runners) / len(runners)
    dist = parse_distance(race.get("course"))
    paces = {}
    if dist is not None and dist > 600:
        for r, sec in runners:
            early_sec = sec - r["last3f"]
            if early_sec > 0:
                paces[r["name"]] = early_sec * 600.0 / (dist - 600)
    avg_pace = (sum(paces.values()) / len(paces)) if paces else None
    out = {}
    for r, _sec in runners:
        name = r["name"]
        late = round(100.0 + (avg_3f - r["last3f"]) * 10.0, 1)
        early = None
        if avg_pace is not None and name in paces:
            early = round(100.0 + (avg_pace - paces[name]) * 10.0, 1)
        out[name] = {"late": late, "early": early}
    return out


def load_races(results_dir):
    races = []
    for path in sorted(Path(results_dir).glob("*.json")):
        if path.name in ("index.json", "horse_index.json"):
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if not isinstance(data, dict) or "runners" not in data or "date" not in data:
            continue
        races.append(data)
    races.sort(key=lambda d: (d["date"], d.get("race_id", "")))
    return races


def avg2_for(names, races, before):
    """対象日より前のレースだけから各馬の late/early avg2 を作る。"""
    history = {n: {"late": [], "early": []} for n in names}
    for race in races:
        if race["date"] >= before:
            continue
        sec = compute_sectionals(race)
        for name, vals in sec.items():
            if name in history:
                history[name]["late"].append(vals["late"])
                if vals["early"] is not None:
                    history[name]["early"].append(vals["early"])
    out = {}
    for name in names:
        h = history[name]
        late2 = h["late"][-2:]
        early2 = h["early"][-2:]
        out[name] = {
            "late_avg2": round(sum(late2) / len(late2), 1) if late2 else None,
            "early_avg2": round(sum(early2) / len(early2), 1) if early2 else None,
            "n_late": len(late2),
            "n_early": len(early2),
        }
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--results-dir", required=True)
    ap.add_argument("--entry", help="出馬表JSON（runners の name を対象にする）")
    ap.add_argument("--horses", nargs="*", help="対象馬名（スペース区切り）")
    ap.add_argument("--before", required=True, help="対象レースの日付 YYYY-MM-DD（この日より前だけ使う）")
    ap.add_argument("--out")
    args = ap.parse_args()

    names = list(args.horses or [])
    if args.entry:
        entry = json.loads(Path(args.entry).read_text(encoding="utf-8"))
        for r in entry.get("runners", []):
            n = r.get("name")
            if n and n not in names:
                names.append(n)
    if not names:
        print("対象馬がありません", file=sys.stderr)
        return 1
    races = load_races(args.results_dir)
    result = avg2_for(names, races, args.before)
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if args.out:
        Path(args.out).write_text(text + "\n", encoding="utf-8")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
