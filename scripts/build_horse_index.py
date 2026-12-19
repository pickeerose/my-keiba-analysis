#!/usr/bin/env python3
"""馬名検索用インデックス data/results/horse_index.json を再生成する。

data/results/index.json に載っている全レースについて、各レースの結果
ファイル data/results/<race_id>.json から勝ち馬名と全出走馬名を抽出し、
次の形式で data/results/horse_index.json を書き出す。

    {"generated_at": "YYYY-MM-DD", "count": N,
     "races": {"<race_id>": {"w": "<勝ち馬名>", "h": ["<出走馬名>", ...]}}}

- "w": 1着馬の馬名。同着の場合は「・」で連結する。
- "h": 全出走馬の馬名を結果ファイルの並び順（着順）のまま並べる。
  競走除外・取消などで着順のない馬も含む。
- "races" のキー順は index.json の並び順と一致させる。

月次コミットのたびに、リポジトリのルートで引数なしで実行し、生成された
horse_index.json も一緒にコミットすること。

    python scripts/build_horse_index.py

標準ライブラリのみで動作する。
"""

import json
import sys
from datetime import date
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
RESULTS_DIR = BASE_DIR / "data" / "results"
INDEX_PATH = RESULTS_DIR / "index.json"
OUTPUT_PATH = RESULTS_DIR / "horse_index.json"


def build_races(index_entries):
    """index.json の各エントリについて勝ち馬名と全出走馬名を抽出する。"""
    races = {}
    missing = []
    for entry in index_entries:
        race_id = entry["race_id"]
        result_path = RESULTS_DIR / f"{race_id}.json"
        if not result_path.exists():
            missing.append(race_id)
            continue
        with result_path.open(encoding="utf-8") as f:
            result = json.load(f)
        runners = result["runners"]
        winners = [r["name"] for r in runners if r.get("rank") == 1]
        races[race_id] = {
            "w": "・".join(winners),
            "h": [r["name"] for r in runners],
        }
    return races, missing


def main():
    with INDEX_PATH.open(encoding="utf-8") as f:
        index_entries = json.load(f)

    races, missing = build_races(index_entries)

    output = {
        "generated_at": date.today().isoformat(),
        "count": len(races),
        "races": races,
    }
    text = json.dumps(output, ensure_ascii=False, separators=(",", ":"))
    with OUTPUT_PATH.open("w", encoding="utf-8") as f:
        f.write(text)

    print(f"index.json: {len(index_entries)} 件")
    print(f"horse_index.json を生成しました: {len(races)} 件")
    if missing:
        print(
            f"警告: 結果ファイルが見つからなかったレースが {len(missing)} 件あります: "
            + ", ".join(missing),
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
