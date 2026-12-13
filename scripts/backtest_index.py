#!/usr/bin/env python3
"""能力指数バリアントのバックテスト（指数上位5頭の勝率・複勝率で比較）。

蓄積済みの結果JSON（data/results/*.json）だけを使い、過去の各レースを
「対象レース」として、出走前に分かっていた情報だけで指数上位5頭を選び、
実際の着順で採点する。指数改良案の採否を、感覚ではなく検証で決めるための基盤。

使い方:
  python3 scripts/backtest_index.py [--results-dir DIR] [--out FILE]
      [--min-pool 8] [--top5-record FILE] [--verify-figures FILE]

方法（リーク防止が最優先）:
- 対象レース T の各馬の事前指数は、T より前の日付のレースで記録した
  v0.2指数のみから作る（同日レースも使わない）。
- v0.3系の基準タイムも、T より前のレースだけで作る（expanding window）。
  基準は同一（競馬場・芝/ダート・距離）の勝ち時計の中央値で、
  水準シフト = (基準 - そのレースの勝ち時計) x 10点。
  基準プールのレース数が2未満の組み合わせと、course が null のレースは
  シフト0（補正なし）。本番 v0.3（ability_index_v03.py）の n=1 シフト0と同趣旨。
- 馬の同定は馬名の完全一致（結果JSONに horse_id が無いため）。
  同名の別馬がいた場合は区別できない（既知の限界）。
- 対象レースの条件: 事前指数のある馬（プール）が --min-pool 頭以上。
  プールには対象レースで取消・中止になった馬も含む（出馬表時点で順位付けし、
  着順が数値の馬だけを出走数に数える index_top5_record.py の方式に合わせる）。
- 上位5頭はスコア降順、同点は馬番の小さい順。
- 勝ち = 1着、複勝 = 3着以内。勝率・複勝率は出走数に対する割合。

比較するバリアント（事前指数の作り方）:
  v02_last    v0.2 前走指数
  v02_avg2    v0.2 近2走平均（ある分だけの平均。出馬表の index_avg2 と同定義）
  v02_avg5    v0.2 近5走平均（同 index_avg5）
  v02_wavg5   v0.2 近5走の加重平均（新しい順に重み 5,4,3,2,1。不足分は繰り上げて正規化）
  v03_last / v03_avg2
              v0.3（基準タイム補正・全レースで基準作成）の前走 / 近2走平均
  v03b_last / v03b_avg2
              基準を「レース名に新馬・未勝利・勝クラスの表記がないレース」
              （名前のあるステークス。グレード自体はデータに無いため代理指標）
              だけで作る版
  v03c_last / v03c_avg2
              基準を「レース名に２歳/３歳表記のあるレース」とそれ以外で分ける版。
              前走指数には、その前走自体の区分の基準を適用する。
              （日本ダービー等の年齢限定重賞は名前で判定できないため「その他」に入る）
  参考系列（指数ではない）:
  market      単勝オッズの低い順5頭（全出走馬から）
  market_pool 単勝オッズの低い順5頭（指数プール内から。同じ母集団での市場との比較）
  ランダム基準: 対象レースごとに 1/出走頭数（勝率）・3/出走頭数（複勝率）を平均した値。

出力: data/index/backtest_results.json（集計＋レース単位の上位5頭）＋標準出力の要約。
本番指数（v0.2）・出馬表・ダッシュボード表示は一切変更しない。
"""
import argparse
import json
import re
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def display_path(path):
    """メタデータ用に ROOT 相対パスで表示する（外にある場合はそのまま）。"""
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return str(path)
TOP_N = 5
POSITION_WEIGHT = 0.5  # ability_index_v02.py と同じ

VARIANTS = {
    "v02_last": "v0.2 前走指数",
    "v02_avg2": "v0.2 近2走平均",
    "v02_avg5": "v0.2 近5走平均",
    "v02_wavg5": "v0.2 近5走加重平均(5,4,3,2,1)",
    "v03_last": "v0.3 前走指数（基準補正・全レース基準）",
    "v03_avg2": "v0.3 近2走平均（基準補正・全レース基準）",
    "v03b_last": "v0.3b 前走指数（ステークス名レースのみで基準）",
    "v03b_avg2": "v0.3b 近2走平均（ステークス名レースのみで基準）",
    "v03c_last": "v0.3c 前走指数（２歳/３歳表記で基準を分割）",
    "v03c_avg2": "v0.3c 近2走平均（２歳/３歳表記で基準を分割）",
    "market": "参考: 単勝オッズ上位5頭（全出走馬）",
    "market_pool": "参考: 単勝オッズ上位5頭（指数プール内）",
}

DISTANCE_CATEGORIES = {
    "sprint": ("短距離", "1400m以下"),
    "mile": ("マイル", "1500〜1800m"),
    "middle": ("中距離", "1900〜2200m"),
    "long": ("長距離", "2300m以上"),
    "unknown": ("不明", "course不明"),
}
SURFACES = ("芝", "ダート", "unknown")

AGE_MARKED_RE = re.compile(r"^[２３23]歳")
CLASS_MARKERS = ("新馬", "未勝利", "勝クラス")


def parse_time(t):
    """ability_index.parse_time と同じ。"""
    if not t:
        return None
    m = re.fullmatch(r"(?:(\d+):)?(\d+(?:\.\d+)?)", str(t).strip())
    if not m:
        return None
    return (int(m.group(1)) * 60 if m.group(1) else 0) + float(m.group(2))


def compute_figures_v02(data):
    """1レース分の v0.2指数を {馬名: 指数} で返す。

    ability_index.compute_race（v0.1）＋ ability_index_v02.compute_race_v02
    の位置取り補正と、丸めの位置まで含めて同一の計算を再現する。
    タイム・上がり3F・負担重量のいずれかが無い馬（取消・中止・除外）は対象外。
    """
    runners = []
    for r in data["runners"]:
        sec = parse_time(r.get("time"))
        if sec is None or r.get("last3f") is None or r.get("burden") is None:
            continue
        runners.append({**r, "_sec": sec})
    if not runners:
        return {}
    avg_time = sum(r["_sec"] for r in runners) / len(runners)
    avg_3f = sum(r["last3f"] for r in runners) / len(runners)
    avg_burden = sum(r["burden"] for r in runners) / len(runners)
    figures = {}
    for r in runners:
        time_score = (avg_time - r["_sec"]) * 10
        f3_score = (avg_3f - r["last3f"]) * 10 * 0.5
        burden_score = (r["burden"] - avg_burden) * 2
        figures[r["name"]] = round(100 + time_score + f3_score + burden_score, 1)
    # 位置取り補正（平均位置は全出走馬の final_corner_pos から。v0.2実装通り）
    scored_pos = [r["final_corner_pos"] for r in data["runners"]
                  if r.get("final_corner_pos") is not None]
    avg_pos = sum(scored_pos) / len(scored_pos) if scored_pos else None
    by_name = {r["name"]: r for r in data["runners"]}
    for name in figures:
        pos = by_name.get(name, {}).get("final_corner_pos")
        if pos is None or avg_pos is None:
            p_score = 0.0
        else:
            p_score = round((avg_pos - pos) * POSITION_WEIGHT, 1)
        figures[name] = round(figures[name] + p_score, 1)
    return figures


def parse_course(course):
    """index_top5_record.parse_course と同じ判定。"""
    if not course or not isinstance(course, str):
        return None, None
    surface = None
    if "ダート" in course:
        surface = "ダート"
    elif "芝" in course:
        surface = "芝"
    m = re.search(r"(\d{3,4})\s*m", course)
    distance_m = int(m.group(1)) if m else None
    return surface, distance_m


def distance_category(distance_m):
    if not isinstance(distance_m, int):
        return "unknown"
    if distance_m <= 1400:
        return "sprint"
    if distance_m <= 1800:
        return "mile"
    if distance_m <= 2200:
        return "middle"
    return "long"


def is_named_stakes(race_name):
    return not any(marker in race_name for marker in CLASS_MARKERS)


def is_age_marked(race_name):
    return bool(AGE_MARKED_RE.match(race_name or ""))


def load_corpus(results_dir):
    races = []
    for fp in sorted(Path(results_dir).glob("*.json")):
        if fp.name == "index.json":
            continue
        data = json.loads(fp.read_text(encoding="utf-8"))
        surface, distance_m = parse_course(data.get("course"))
        win_times = [parse_time(r.get("time")) for r in data["runners"]
                     if r.get("rank") == 1]
        win_times = [t for t in win_times if t is not None]
        races.append({
            "race_id": data["race_id"],
            "race_name": data["race_name"],
            "date": data["date"],
            "track": data["track"],
            "course": data.get("course"),
            "surface": surface,
            "distance_m": distance_m,
            "distance_category": distance_category(distance_m),
            "named_stakes": is_named_stakes(data["race_name"]),
            "age_marked": is_age_marked(data["race_name"]),
            "win_time": min(win_times) if win_times else None,
            "runners": data["runners"],
            "figures": compute_figures_v02(data),
            "starters": sum(1 for r in data["runners"] if isinstance(r.get("rank"), int)),
        })
    races.sort(key=lambda r: (r["date"], r["race_id"]))
    return races


def build_standards(prior_races, mode):
    """基準タイム表を作る。mode: pooled / stakes / age_split。

    戻り値: {キー: (基準秒, プールレース数)}。
    キーは pooled/stakes が (競馬場, 馬場, 距離)、age_split が
    (競馬場, 馬場, 距離, 年齢表記ありか)。
    """
    groups = defaultdict(list)
    for r in prior_races:
        if r["surface"] is None or r["distance_m"] is None or r["win_time"] is None:
            continue
        if mode == "stakes" and not r["named_stakes"]:
            continue
        key = (r["track"], r["surface"], r["distance_m"])
        if mode == "age_split":
            key = key + (r["age_marked"],)
        groups[key].append(r["win_time"])
    return {key: (statistics.median(times), len(times)) for key, times in groups.items()}


def shift_for(race, standards, mode):
    """過去レース1件の水準シフト。基準が作れない場合は0。"""
    if race["surface"] is None or race["distance_m"] is None or race["win_time"] is None:
        return 0.0
    key = (race["track"], race["surface"], race["distance_m"])
    if mode == "age_split":
        key = key + (race["age_marked"],)
    entry = standards.get(key)
    if entry is None or entry[1] < 2:
        return 0.0
    return round((entry[0] - race["win_time"]) * 10, 2)


def aggregate(figures_newest_first, kind):
    """事前指数リスト（新しい順）からバリアントのスコアを作る。"""
    if kind == "last":
        return figures_newest_first[0]
    if kind == "avg2":
        vals = figures_newest_first[:2]
        return sum(vals) / len(vals)
    if kind == "avg5":
        vals = figures_newest_first[:5]
        return sum(vals) / len(vals)
    if kind == "wavg5":
        vals = figures_newest_first[:5]
        weights = [5, 4, 3, 2, 1][:len(vals)]
        return sum(v * w for v, w in zip(vals, weights)) / sum(weights)
    raise ValueError(kind)


def empty_summary():
    return {"races": 0, "starts": 0, "wins": 0, "places": 0,
            "win_rate": 0.0, "place_rate": 0.0,
            "win_odds_return_sum": 0.0, "win_return_rate": 0.0}


def finalize(s):
    s["win_rate"] = round(100.0 * s["wins"] / s["starts"], 1) if s["starts"] else 0.0
    s["place_rate"] = round(100.0 * s["places"] / s["starts"], 1) if s["starts"] else 0.0
    # 単勝回収率: 上位5頭全頭に単勝を同額買った場合の払戻/投資（確定オッズ使用）
    s["win_odds_return_sum"] = round(s["win_odds_return_sum"], 1)
    s["win_return_rate"] = (round(100.0 * s["win_odds_return_sum"] / s["starts"], 1)
                            if s["starts"] else 0.0)
    return s


def run_backtest(races, min_pool):
    # 馬ごとの指数履歴: 名前 -> [(日付, race_id, v02指数, レースdict)] 日付昇順
    history = defaultdict(list)
    for race in races:
        for name, fig in race["figures"].items():
            history[name].append((race["date"], race["race_id"], fig, race))

    summaries = {}
    for key in VARIANTS:
        summaries[key] = {
            "overall": empty_summary(),
            "by_distance_category": {c: empty_summary() for c in DISTANCE_CATEGORIES},
            "by_surface": {s: empty_summary() for s in SURFACES},
            "named_stakes_targets": empty_summary(),
        }

    per_race = []
    coverage = {
        "target_races": 0,
        "pool_share_sum": 0.0,
        "prior_count_buckets": Counter(),  # プール馬の事前指数の本数
        "v03_shift_total": 0,
        "v03_shift_nonzero": 0,
        "random_win_rate_sum": 0.0,
        "random_place_rate_sum": 0.0,
    }

    # 基準タイムは対象日ごとに作り直す（expanding window）。同日レースは互いに使わない。
    dates = sorted({r["date"] for r in races})
    standards_by_date = {}
    for date in dates:
        prior = [r for r in races if r["date"] < date]
        standards_by_date[date] = {
            "pooled": build_standards(prior, "pooled"),
            "stakes": build_standards(prior, "stakes"),
            "age_split": build_standards(prior, "age_split"),
        }

    for race in races:
        # プール: 事前指数のある出走馬
        pool = []  # (runner, [(日付, race_id, v02指数, レース)] 新しい順)
        for runner in race["runners"]:
            priors = [h for h in history.get(runner["name"], []) if h[0] < race["date"]]
            if priors:
                pool.append((runner, list(reversed(priors))))
        if len(pool) < min_pool:
            continue

        coverage["target_races"] += 1
        if race["starters"]:
            coverage["pool_share_sum"] += sum(
                1 for runner, _ in pool if isinstance(runner.get("rank"), int)
            ) / race["starters"]
            coverage["random_win_rate_sum"] += 1.0 / race["starters"]
            coverage["random_place_rate_sum"] += 3.0 / race["starters"]
        for _runner, priors in pool:
            coverage["prior_count_buckets"][min(len(priors), 5)] += 1

        standards = standards_by_date[race["date"]]

        # バリアントごとのスコア表 {馬名: スコア}
        scores = {key: {} for key in VARIANTS}
        for runner, priors in pool:
            name = runner["name"]
            v02_figs = [p[2] for p in priors]
            scores["v02_last"][name] = aggregate(v02_figs, "last")
            scores["v02_avg2"][name] = aggregate(v02_figs, "avg2")
            scores["v02_avg5"][name] = aggregate(v02_figs, "avg5")
            scores["v02_wavg5"][name] = aggregate(v02_figs, "wavg5")
            for prefix, mode in (("v03", "pooled"), ("v03b", "stakes"), ("v03c", "age_split")):
                corrected = []
                for _date, _rid, fig, prior_race in priors:
                    shift = shift_for(prior_race, standards[mode], mode)
                    if prefix == "v03":
                        coverage["v03_shift_total"] += 1
                        if shift != 0.0:
                            coverage["v03_shift_nonzero"] += 1
                    corrected.append(fig + shift)
                scores[f"{prefix}_last"][name] = aggregate(corrected, "last")
                scores[f"{prefix}_avg2"][name] = aggregate(corrected, "avg2")
        # 参考: 市場
        for runner in race["runners"]:
            if runner.get("win_odds") is not None:
                scores["market"][runner["name"]] = -runner["win_odds"]
        for runner, _priors in pool:
            if runner.get("win_odds") is not None:
                scores["market_pool"][runner["name"]] = -runner["win_odds"]

        by_name = {r["name"]: r for r in race["runners"]}
        race_record = {
            "race_id": race["race_id"],
            "date": race["date"],
            "race_name": race["race_name"],
            "track": race["track"],
            "course": race["course"],
            "distance_category": race["distance_category"],
            "surface": race["surface"] or "unknown",
            "named_stakes": race["named_stakes"],
            "starters": race["starters"],
            "pool": len(pool),
            "variants": {},
        }
        for key in VARIANTS:
            ranked = sorted(scores[key].items(),
                            key=lambda kv: (-kv[1], by_name[kv[0]]["number"]))
            top = ranked[:TOP_N]
            rows = []
            starts = wins = places = 0
            win_return = 0.0
            for name, score in top:
                finish = by_name[name].get("rank")
                odds = by_name[name].get("win_odds")
                if isinstance(finish, int):
                    starts += 1
                    if finish == 1:
                        wins += 1
                        if odds is not None:
                            win_return += odds
                    if finish <= 3:
                        places += 1
                else:
                    finish = None
                rows.append({"name": name, "score": round(score, 1),
                             "finish": finish, "win_odds": odds})
            race_record["variants"][key] = {
                "top5": rows, "starts": starts, "wins": wins, "places": places,
            }
            buckets = [summaries[key]["overall"],
                       summaries[key]["by_distance_category"][race["distance_category"]],
                       summaries[key]["by_surface"][race["surface"] or "unknown"]]
            if race["named_stakes"]:
                buckets.append(summaries[key]["named_stakes_targets"])
            for bucket in buckets:
                bucket["races"] += 1
                bucket["starts"] += starts
                bucket["wins"] += wins
                bucket["places"] += places
                bucket["win_odds_return_sum"] += win_return
        per_race.append(race_record)

    for key in VARIANTS:
        finalize(summaries[key]["overall"])
        finalize(summaries[key]["named_stakes_targets"])
        for bucket in summaries[key]["by_distance_category"].values():
            finalize(bucket)
        for bucket in summaries[key]["by_surface"].values():
            finalize(bucket)

    n_targets = coverage["target_races"]
    prior_total = sum(coverage["prior_count_buckets"].values())
    coverage_out = {
        "target_races": n_targets,
        "min_pool": min_pool,
        "target_date_min": min((r["date"] for r in per_race), default=None),
        "target_date_max": max((r["date"] for r in per_race), default=None),
        "targets_by_year": dict(sorted(Counter(r["date"][:4] for r in per_race).items())),
        "avg_pool_share_of_starters": round(coverage["pool_share_sum"] / n_targets, 3) if n_targets else None,
        "pool_prior_count_distribution": {
            str(k): {"horses": coverage["prior_count_buckets"].get(k, 0),
                     "share": round(coverage["prior_count_buckets"].get(k, 0) / prior_total, 3) if prior_total else None}
            for k in (1, 2, 3, 4, 5)
        },
        "pool_prior_count_note": "5 は5本以上。プール馬1頭につき対象レースごとに数えた延べ頭数。",
        "v03_nonzero_shift_share": (
            round(coverage["v03_shift_nonzero"] / coverage["v03_shift_total"], 3)
            if coverage["v03_shift_total"] else None
        ),
        "v03_shift_note": "対象レースのプール馬の全事前指数のうち、v0.3水準シフトが0でなかった割合。",
    }
    random_baseline = {
        "win_rate": round(100.0 * coverage["random_win_rate_sum"] / n_targets, 1) if n_targets else None,
        "place_rate": round(100.0 * coverage["random_place_rate_sum"] / n_targets, 1) if n_targets else None,
        "note": "対象レースごとに 1/出走頭数・3/出走頭数 を平均した、ランダムに選んだ場合の期待値。",
    }
    return summaries, per_race, coverage_out, random_baseline


def sanity_check(per_race, top5_record_path):
    """ライブ記録（top5_record.json）とバックテストの上位5頭の一致率。"""
    path = Path(top5_record_path)
    if not path.exists():
        return None
    store = json.loads(path.read_text(encoding="utf-8"))
    bt = {r["race_id"]: r for r in per_race}
    series_map = {"last_index": "v02_last", "avg2": "v02_avg2"}
    out = {"record_file": display_path(path), "races": []}
    totals = {k: {"recorded": 0, "matched": 0} for k in series_map}
    for rec in store.get("races", []):
        race_id = rec["race_id"]
        entry = {"race_id": race_id, "race_name": rec.get("race_name"),
                 "date": rec.get("date"), "in_backtest_targets": race_id in bt}
        for series_key, variant_key in series_map.items():
            recorded = [t["name"] for t in rec["series"][series_key]["top"]]
            if race_id in bt:
                backtest = [t["name"] for t in bt[race_id]["variants"][variant_key]["top5"]]
                matched = len(set(recorded) & set(backtest))
                totals[series_key]["recorded"] += len(recorded)
                totals[series_key]["matched"] += matched
                entry[series_key] = {"recorded_top5": recorded,
                                     "backtest_top5": backtest,
                                     "matched": matched}
            else:
                entry[series_key] = {"recorded_top5": recorded, "backtest_top5": None,
                                     "matched": None}
        out["races"].append(entry)
    out["agreement"] = {
        k: {"matched": v["matched"], "recorded": v["recorded"],
            "rate": round(v["matched"] / v["recorded"], 3) if v["recorded"] else None}
        for k, v in totals.items()
    }
    out["note"] = ("ライブ出馬表はコーパス外の過去走も取得して指数を作る場合があるため、"
                   "完全一致は期待しない。一致率が低い場合はその差分が理由になる。")
    return out


def verify_figures(races, v02_index_path):
    """再現した v0.2指数が ability_index_v02.json と一致するか確認する。"""
    path = Path(v02_index_path)
    if not path.exists():
        return None
    stored = json.loads(path.read_text(encoding="utf-8"))
    mine = {r["race_id"]: r["figures"] for r in races}
    checked = mismatched = missing = 0
    examples = []
    for race in stored.get("races", []):
        my_figs = mine.get(race["race_id"])
        if my_figs is None:
            missing += 1
            continue
        for runner in race["runners"]:
            checked += 1
            if my_figs.get(runner["name"]) != runner["index"]:
                mismatched += 1
                if len(examples) < 5:
                    examples.append({"race_id": race["race_id"], "name": runner["name"],
                                     "stored": runner["index"],
                                     "computed": my_figs.get(runner["name"])})
    return {"file": display_path(path), "races_in_file": len(stored.get("races", [])),
            "races_missing_from_corpus": missing, "figures_checked": checked,
            "mismatched": mismatched, "examples": examples}


def main():
    ap = argparse.ArgumentParser(description="能力指数バリアントのバックテスト")
    ap.add_argument("--results-dir", default=str(ROOT / "data" / "results"))
    ap.add_argument("--out", default=str(ROOT / "data" / "index" / "backtest_results.json"))
    ap.add_argument("--min-pool", type=int, default=8,
                    help="対象レースの条件: 事前指数のある馬の最低頭数（既定8）")
    ap.add_argument("--top5-record", default=str(ROOT / "data" / "index" / "top5_record.json"),
                    help="ライブ記録との一致率確認に使う top5_record.json（無ければ省略）")
    ap.add_argument("--verify-figures", default=None,
                    help="ability_index_v02.json を指定すると指数再現の一致を確認する")
    args = ap.parse_args()

    races = load_corpus(args.results_dir)
    summaries, per_race, coverage, random_baseline = run_backtest(races, args.min_pool)

    now = datetime.now(timezone(timedelta(hours=9))).isoformat(timespec="seconds")
    result = {
        "version": 1,
        "generated_at": now,
        "corpus": {
            "results_dir": display_path(args.results_dir),
            "races": len(races),
            "date_min": min(r["date"] for r in races),
            "date_max": max(r["date"] for r in races),
            "course_known_races": sum(1 for r in races if r["course"]),
            "named_stakes_races": sum(1 for r in races if r["named_stakes"]),
            "age_marked_races": sum(1 for r in races if r["age_marked"]),
            "note": ("コーパスは重賞出走馬の過去走を中心に蓄積したもので、"
                     "全レースの無作為標本ではない。course が null のレースは"
                     "基準タイム集計と距離・馬場区分から外れる。"),
        },
        "method": {
            "no_lookahead": "事前指数・基準タイムとも対象レースより前の日付のレースのみ使用（同日も除外）",
            "horse_identity": "馬名の完全一致（horse_id がデータに無いため）",
            "min_pool": args.min_pool,
            "top_n": TOP_N,
            "tie_break": "スコア同点は馬番の小さい順",
            "starts_definition": "上位5頭のうち着順が数値の頭数（index_top5_record.py と同じ）",
            "win_return_rate": "上位5頭全頭に単勝を同額買った場合の回収率（確定単勝オッズ、%）。複勝払戻はデータに無いため複勝回収率は出さない",
            "standards": "同一（競馬場・芝/ダート・距離）の勝ち時計中央値。プール2レース未満と course 不明はシフト0",
            "grade_note": ("グレード（G1/G2/G3）は結果JSONに無く判定できないため、"
                           "重賞のみの部分集計は行わない。代わりにレース名表記による"
                           "代理区分（named_stakes）を示す。"),
        },
        "coverage": coverage,
        "random_baseline": random_baseline,
        "variants": {
            key: {"label": VARIANTS[key], **summaries[key]} for key in VARIANTS
        },
        "sanity_check": sanity_check(per_race, args.top5_record),
        "figure_verification": verify_figures(races, args.verify_figures) if args.verify_figures else None,
        "per_race": per_race,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"コーパス {len(races)}レース（{result['corpus']['date_min']}〜{result['corpus']['date_max']}）、"
          f"対象 {coverage['target_races']}レース（プール{args.min_pool}頭以上、"
          f"{coverage['target_date_min']}〜{coverage['target_date_max']}）")
    print(f"プールの出走馬カバー率 平均 {coverage['avg_pool_share_of_starters']:.1%}、"
          f"v0.3シフト非ゼロ率 {coverage['v03_nonzero_shift_share']:.1%}")
    print(f"ランダム基準: 勝率 {random_baseline['win_rate']}% / 複勝率 {random_baseline['place_rate']}%")
    print()
    print(f"{'バリアント':<44} {'対象':>4} {'出走':>5} {'勝ち':>4} {'複勝':>4} {'勝率':>7} {'複勝率':>7} {'単勝回収率':>9}")
    for key, label in VARIANTS.items():
        s = summaries[key]["overall"]
        print(f"{label:<44} {s['races']:>4} {s['starts']:>5} {s['wins']:>4} {s['places']:>4} "
              f"{s['win_rate']:>6.1f}% {s['place_rate']:>6.1f}% {s['win_return_rate']:>8.1f}%")
    sc = result["sanity_check"]
    if sc:
        print()
        for series_key, agg in sc["agreement"].items():
            print(f"ライブ記録との一致率 {series_key}: {agg['matched']}/{agg['recorded']} = {agg['rate']:.1%}")
    fv = result["figure_verification"]
    if fv:
        print(f"指数再現確認: {fv['figures_checked']}頭中 不一致 {fv['mismatched']}頭")
    print(f"\nsaved {out_path}")


if __name__ == "__main__":
    main()
