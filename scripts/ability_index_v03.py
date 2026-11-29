#!/usr/bin/env python3
"""Course standard times + ability index v0.3 (standard-corrected).

Method:
- Group accumulated result races by (track, surface, distance).
- Standard time = median of winning times in the group.
- Race level shift = (standard - race winning time) * 10 points
  (the index time score is 0.1s = 1pt, i.e. 10pt per second).
- Groups with n == 1: standard is that race itself, shift = 0,
  flagged provisional (基準未確立・暫定).
- Corrected index (v0.3) = v0.2 index + the race's level shift.
- Races whose result JSON has no course (course is null) cannot be
  grouped, so they are excluded from the standards aggregation and
  get shift = 0 in v0.3.
Original v0.1/v0.2 files are never modified.

Inputs : data/results/*.json, data/index/ability_index_v02.json,
         data/entry_index/202605050812.json (Japan Cup entry table,
         optional; used only for the prev-race ranking section)
Outputs: data/index/course_standards.json,
         data/index/ability_index_v03.json
"""
import json, glob, statistics, re, os
from collections import Counter

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESULTS_DIR = os.path.join(ROOT, 'data', 'results')
INDEX_DIR = os.path.join(ROOT, 'data', 'index')
JC_ENTRY_PATH = os.path.join(ROOT, 'data', 'entry_index', '202605050812.json')

def parse_time(s):
    m = re.match(r'(?:(\d+):)?(\d+)\.(\d)', s)
    return int(m.group(1) or 0) * 60 + int(m.group(2)) + int(m.group(3)) / 10.0

def fmt_time(sec):
    sec = round(sec, 2)
    m = int(sec // 60); s = sec - m * 60
    return f"{m}:{s:04.1f}" if m else f"{s:.1f}"

def split_course(course):
    m = re.match(r'(芝|ダート)(\d+)m', course)
    return m.group(1), int(m.group(2))

# ---- load results ----
races = {}
excluded = []
for f in sorted(glob.glob(os.path.join(RESULTS_DIR, '*.json'))):
    if f.endswith('index.json'):
        continue
    d = json.load(open(f))
    if not d.get('course'):
        excluded.append({'race_id': d['race_id'], 'race_name': d.get('race_name'),
                         'reason': 'course が null のため基準集計から除外'})
        continue
    winner = next(r for r in d['runners'] if r.get('rank') == 1)
    surface, dist = split_course(d['course'])
    races[d['race_id']] = {
        'race_id': d['race_id'], 'race_name': d['race_name'], 'date': d['date'],
        'track': d['track'], 'surface': surface, 'distance': dist,
        'course': d['course'], 'going': d.get('going'),
        'win_time_str': winner['time'], 'win_time': parse_time(winner['time']),
        'winner': winner['name'],
    }

# ---- course standards ----
groups = {}
for r in races.values():
    groups.setdefault((r['track'], r['surface'], r['distance']), []).append(r)

standards = {}
for key, rs in groups.items():
    times = [r['win_time'] for r in rs]
    std = statistics.median(times)
    n = len(rs)
    if n == 1:
        note = '基準未確立（暫定）: この組み合わせの結果が1レースしかないため、基準タイムはそのレース自身の勝ち時計であり、水準シフトは0。'
    elif n <= 3:
        note = '参考値: レース数が少なく、基準タイムは個々のレースの時計に大きく左右される。水準シフトも過大・過小になりうる。'
    else:
        note = None
    standards[key] = {
        'track': key[0], 'surface': key[1], 'distance_m': key[2],
        'standard_time_sec': round(std, 2), 'standard_time': fmt_time(std),
        'n_races': n, 'race_ids': sorted(r['race_id'] for r in rs),
        'going_breakdown': dict(Counter(r['going'] or '不明' for r in rs)),
        'winning_times': {r['race_id']: r['win_time_str'] for r in rs},
        'provisional': n == 1,
        'note': note,
    }
    for r in rs:
        r['standard'] = std
        r['shift'] = 0.0 if n == 1 else round((std - r['win_time']) * 10, 2)
        r['provisional'] = n == 1

n_combos = len(standards)
n_ge2 = sum(1 for s in standards.values() if s['n_races'] >= 2)

# Largest winning-time spread among n>=2 groups (for the limitations note).
spread_info = None
for key, rs in groups.items():
    if len(rs) >= 2:
        times = [r['win_time'] for r in rs]
        spread = max(times) - min(times)
        if spread_info is None or spread > spread_info['spread']:
            spread_info = {'key': key, 'spread': spread, 'n': len(rs),
                           'times': sorted(r['win_time_str'] for r in rs)}
if spread_info:
    k = spread_info['key']
    spread_note = (
        f"実例: {k[0]}・{k[1]}{k[2]}m は n={spread_info['n']} で、勝ち時計の最大差が"
        f"{spread_info['spread']:.1f}秒（{', '.join(spread_info['times'])}）あるため、"
        f"水準シフトが最大で ±{spread_info['spread'] * 5:.0f}点程度振れる。"
        "レース数の少ない組み合わせの補正値は割り引いて読むこと。"
    )
else:
    spread_note = 'n>=2 の組み合わせがまだないため、水準シフトの実例は示せない。'

course_standards = {
    'version': '1.0',
    'generated_from': f'data/results/*.json ({len(races)} races used, {len(excluded)} excluded) + data/index/ability_index_v02.json',
    'method': (
        '基準タイム = 同一（競馬場・芝/ダート・距離）の組み合わせにおける勝ち時計の中央値。'
        'レースの水準シフト = (基準タイム - そのレースの勝ち時計) x 10点（指数の時計スコアが0.1秒=1点のため）。'
        '補正指数(v0.3) = v0.2指数 + 水準シフト。'
        'n=1の組み合わせは基準未確立（暫定）としてフラグを付け、水準シフトは0（補正なし）。'
        'course が null のレースは組み合わせを特定できないため基準集計から除外し、v0.3でもシフト0とする。'
        '馬場状態別の基準を作るにはデータが不足しているため、基準は馬場を分けずに算出している。'
    ),
    'limitations': [
        f'全{n_combos}組み合わせのうち n>=2 は{n_ge2}組み合わせ。n が小さい組み合わせでは中央値が1〜2レースの時計に大きく左右される。',
        spread_note,
        '馬場状態（良/稍重/重）を分けた基準にはデータ不足。重馬場のレースは勝ち時計が遅くなるため、馬場を混ぜた基準では水準シフトに馬場の影響が混入する。',
        '蓄積レースには重賞だけでなく条件戦・新馬・未勝利も含まれるため、基準タイムにはクラス差の影響も混入しうる。',
        '勝ち時計のみを使うため、ペース（前半の速さ）や出走頭数は反映されない。',
        '指数は比較の目安であり、買い目や金額を示すものではない。',
    ],
    'excluded_races': excluded,
    'combinations': sorted(standards.values(), key=lambda s: (s['track'], s['surface'], s['distance_m'])),
}
json.dump(course_standards, open(os.path.join(INDEX_DIR, 'course_standards.json'), 'w'), ensure_ascii=False, indent=2)

# ---- v0.3 corrected index ----
v02 = json.load(open(os.path.join(INDEX_DIR, 'ability_index_v02.json')))
v03_races = []
for race in v02['races']:
    info = races.get(race['race_id'])
    new_race = dict(race)
    if info is None:
        # No usable course info (e.g. course is null): no correction.
        new_race['standard_time'] = None
        new_race['standard_time_sec'] = None
        new_race['win_time'] = None
        new_race['level_shift'] = 0.0
        new_race['standard_n'] = 0
        new_race['standard_provisional'] = True
        shift = 0.0
    else:
        new_race['standard_time'] = fmt_time(info['standard'])
        new_race['standard_time_sec'] = round(info['standard'], 2)
        new_race['win_time'] = info['win_time_str']
        new_race['level_shift'] = info['shift']
        new_race['standard_n'] = len(groups[(info['track'], info['surface'], info['distance'])])
        new_race['standard_provisional'] = info['provisional']
        shift = info['shift']
    runners = []
    for rn in race['runners']:
        nr = dict(rn)
        nr['index_v02'] = rn['index']
        if rn.get('index') is None:
            nr['index'] = None; nr['index_v03'] = None
        else:
            corr = round(rn['index'] + shift, 1)
            nr['index'] = corr; nr['index_v03'] = corr
        runners.append(nr)
    scored = sorted([r for r in runners if r['index'] is not None], key=lambda r: -r['index'])
    for i, r in enumerate(scored, 1):
        r['index_rank_v03'] = i
    new_race['runners'] = runners
    v03_races.append(new_race)

v03 = {
    'version': '0.3-standard',
    'base_version': '0.2',
    'position_weight': v02.get('position_weight'),
    'method': (
        'v0.2指数に、コース基準タイムから求めたレース水準シフトを加えた補正版。'
        '水準シフト = (同一 競馬場・芝/ダート・距離 の勝ち時計中央値 - 当該レースの勝ち時計) x 10点。'
        'n=1の組み合わせは基準未確立（暫定）でシフト0。詳細は data/index/course_standards.json を参照。'
        '元の v0.1/v0.2 ファイルは変更していない。'
    ),
    'races': v03_races,
}

# ---- Japan Cup ranking: prev-race corrected index ----
if os.path.exists(JC_ENTRY_PATH):
    jc = json.load(open(JC_ENTRY_PATH))
    # index v03 races by id, horse name -> corrected index
    by_race = {r['race_id']: {rn['name']: rn for rn in r['runners']} for r in v03_races}
    v02_by_race = {r['race_id']: {rn['name']: rn for rn in r['runners']} for r in v02['races']}
    race_date = {r['race_id']: r['date'] for r in v02['races']}

    def last2_avg(idx_by_race, name, upto_ids):
        """Average of the horse's indices in its last 2 indexed races (by date)."""
        runs = []
        for rid, horses in idx_by_race.items():
            if name in horses and horses[name].get('index') is not None:
                runs.append((race_date[rid], rid, horses[name]['index']))
        runs.sort(reverse=True)
        last2 = runs[:2]
        if not last2:
            return None, []
        return round(sum(x[2] for x in last2) / len(last2), 1), [x[1] for x in last2]

    rows = []
    for h in jc['horses']:
        name = h['name']
        prev = h.get('prev_race')
        row = {'number': h['number'], 'name': name, 'jockey': h.get('jockey'),
               'v02_prev': h.get('index'), 'v02_avg2': h.get('index_avg2'),
               'prev_race_name': prev['race_name'] if prev else None}
        if prev and prev['race_id'] in by_race and name in by_race[prev['race_id']]:
            row['v03_prev'] = by_race[prev['race_id']][name]['index']
            row['prev_shift'] = next(r['level_shift'] for r in v03_races if r['race_id'] == prev['race_id'])
            row['prev_provisional'] = next(r['standard_provisional'] for r in v03_races if r['race_id'] == prev['race_id'])
        else:
            row['v03_prev'] = None; row['prev_shift'] = None; row['prev_provisional'] = None
        avg3, used3 = last2_avg(by_race, name, None)
        avg2v, used2 = last2_avg(v02_by_race, name, None)
        row['v03_avg2'] = avg3; row['avg2_races'] = used3
        row['v02_avg2_reconstructed'] = avg2v
        rows.append(row)

    for vkey, rkey in (('v02_prev', 'rank_v02'), ('v03_prev', 'rank_v03')):
        srt = sorted([r for r in rows if r[vkey] is not None], key=lambda r: -r[vkey])
        for i, r in enumerate(srt, 1):
            r[rkey] = i

    foreign_note = ''
    for nm in ('カランダガン', 'ゴリアット'):
        r = next((x for x in rows if x['name'] == nm), None)
        if r and r['prev_shift'] is not None:
            foreign_note += f"{nm}の前走シフトは{r['prev_shift']:+.1f}点。"
    v03['japan_cup_prev_ranking'] = {
        'race': 'ジャパンカップ (2026-11-29 東京12R)',
        'note': ('出馬表 data/entry_index/202605050812.json の各馬について、前走指数を v0.2 と v0.3（基準タイム補正）で並べたもの。'
                 '前2走平均も同じ補正で再計算した（v0.2の再構成値が出馬表の index_avg2 と全馬一致することを確認済み）。'
                 '指数なしの外国馬は推測で埋めず「指数なし」のまま。'
                 + (f'注意: {foreign_note}前走が東京・芝2400mの馬の補正値は、その組み合わせのレース数と時計差を踏まえて割り引いて読むこと。' if foreign_note else '')),
        'horses': sorted(rows, key=lambda r: (r.get('rank_v03') is None, r.get('rank_v03') or 99)),
    }
json.dump(v03, open(os.path.join(INDEX_DIR, 'ability_index_v03.json'), 'w'), ensure_ascii=False, indent=2)

print(f'races used: {len(races)}, excluded: {len(excluded)} {[e["race_id"] for e in excluded]}')
print('=== standards n>=2 ===')
for s in course_standards['combinations']:
    if s['n_races'] >= 2:
        print(f"{s['track']} {s['surface']}{s['distance_m']}m 基準 {s['standard_time']} n={s['n_races']} {s['race_ids']}")
print(f"n>=2 combos: {n_ge2} / {n_combos}")
print()
if 'japan_cup_prev_ranking' in v03:
    rows = v03['japan_cup_prev_ranking']['horses']
    print('=== JC ranking by v0.3 prev index ===')
    for r in sorted([r for r in rows if r['v03_prev'] is not None], key=lambda r: -r['v03_prev']):
        print(f"v03順位{r['rank_v03']} v0.2順位{r['rank_v02']} {r['name']} v02prev={r['v02_prev']} v03prev={r['v03_prev']} shift={r['prev_shift']} prov={r['prev_provisional']} avg2 v02={r['v02_avg2']}(再構成{r['v02_avg2_reconstructed']}) v03={r['v03_avg2']}")
    print('--- no index ---')
    for r in rows:
        if r['v03_prev'] is None:
            print(r['number'], r['name'], 'v02prev=', r['v02_prev'])
