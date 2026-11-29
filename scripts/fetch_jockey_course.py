#!/usr/bin/env python3
"""出馬表の各騎手について「そのレースの競馬場での通算成績」を付ける。

db.netkeiba の騎手ページは競馬場別成績がプレミアム表示でマスクされるため、
公開されている騎乗一覧（jockey/race.html）の絞り込み件数を数えて集計する。
- mode=r1/r2/r3/r4 がそれぞれ 1着/2着/3着/4着以下 の騎乗一覧
  （プロフィールの年度別成績「累計」と一致することを検証済み）
- cross=jyo&cross_id=<競馬場コード> で競馬場を絞り込み、year=0000 で通算
- 1ページ20件。最終ページ番号と最終ページの行数から総件数を出す

騎手IDは出馬表ページ（race.netkeiba.com/race/shutuba.html）の騎手リンクから
解決する（fetch_history5.py の馬ID解決と同じ方式）。同一騎手×競馬場は
1回だけ取得して使い回す。

使い方: python3 scripts/fetch_jockey_course.py <entry_indexのslug> [--race-id <race_id>]

- slug が12桁の数字ならそれを race_id とみなす。違う場合は --race-id が必要。
- 対象ファイルは data/entry_index/<slug>.json。各 horse に jockey_course を付与する。
  既存フィールド（agyo 等）はそのまま保持する。
- 取得は低頻度（リクエスト間隔 1.5 秒）。
"""
import json
import re
import sys
import time
from pathlib import Path

import requests
from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
ENTRY_INDEX_DIR = ROOT / "data" / "entry_index"
ENTRIES_DIR = ROOT / "data" / "entries"
SLEEP = 1.5
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36",
      "Accept-Language": "ja,en;q=0.8"}

# netkeiba の競馬場コード
JYO_CODES = {
    "札幌": "01", "函館": "02", "福島": "03", "新潟": "04", "東京": "05",
    "中山": "06", "中京": "07", "京都": "08", "阪神": "09", "小倉": "10",
}
PER_PAGE = 20


def get_shutuba_jockey_map(session, race_id):
    """出馬表ページから {騎手表示名: 騎手ID} を作る。"""
    url = f"https://race.netkeiba.com/race/shutuba.html?race_id={race_id}"
    res = None
    last_err = None
    for _ in range(3):  # 一時的な 400/403 があるのでリトライする
        try:
            res = session.get(url, headers=UA, timeout=30)
            res.raise_for_status()
            break
        except Exception as e:
            last_err = e
            res = None
            time.sleep(SLEEP * 2)
    if res is None:
        raise last_err
    res.encoding = "utf-8"
    soup = BeautifulSoup(res.text, "html.parser")
    mapping = {}
    for a in soup.find_all("a", href=re.compile(r"/jockey/result/recent/\d+")):
        jid = re.search(r"/jockey/result/recent/(\d+)", a["href"]).group(1)
        name = a.get_text(strip=True)
        if name:
            mapping[name] = jid
    return mapping


def _fetch_soup(session, url, referer):
    hdr = dict(UA)
    hdr["Referer"] = referer
    last_err = None
    for _ in range(2):
        try:
            res = session.get(url, headers=hdr, timeout=60)
            res.raise_for_status()
            return BeautifulSoup(res.content.decode("utf-8", errors="replace"),
                                 "html.parser")
        except Exception as e:
            last_err = e
            time.sleep(SLEEP * 2)
    raise last_err


def count_rides(session, jockey_id, mode, jyo_code, referer):
    """race.html の絞り込み一覧の総件数を返す。"""
    base = (f"https://db.netkeiba.com/jockey/race.html?id={jockey_id}"
            f"&mode={mode}&year=0000&cross=jyo&cross_id={jyo_code}")
    soup = _fetch_soup(session, base, referer)
    tbl = soup.find("table", class_="race_table_01")
    if not tbl:
        return 0
    rows = len(tbl.find_all("tr")) - 1
    if rows <= 0:
        return 0
    pages = [int(m.group(1)) for a in soup.find_all("a", href=True)
             for m in [re.search(r"[?&]page=(\d+)", a["href"])] if m]
    last = max(pages) if pages else 1
    if last == 1:
        return rows
    time.sleep(SLEEP)
    soup_last = _fetch_soup(session, f"{base}&page={last}", referer)
    tbl_last = soup_last.find("table", class_="race_table_01")
    last_rows = len(tbl_last.find_all("tr")) - 1 if tbl_last else 0
    return (last - 1) * PER_PAGE + last_rows


def get_jockey_course(session, jockey_id, track, jyo_code):
    """騎手×競馬場の通算成績を集計する。"""
    top = f"https://db.netkeiba.com/jockey/{jockey_id}/"
    session.get(top, headers=UA, timeout=60)  # ウォームアップ
    time.sleep(SLEEP)
    counts = {}
    for mode in ("r1", "r2", "r3", "r4"):
        counts[mode] = count_rides(session, jockey_id, mode, jyo_code, top)
        time.sleep(SLEEP)
    starts = sum(counts.values())
    wins, seconds, thirds = counts["r1"], counts["r2"], counts["r3"]
    if starts == 0:
        return {"track": track, "jyo_code": jyo_code, "starts": 0, "wins": 0,
                "seconds": 0, "thirds": 0, "win_rate": None, "place_rate": None,
                "period": "通算"}
    return {
        "track": track,
        "jyo_code": jyo_code,
        "starts": starts,
        "wins": wins,
        "seconds": seconds,
        "thirds": thirds,
        "win_rate": round(wins / starts * 100, 1),
        "place_rate": round((wins + seconds + thirds) / starts * 100, 1),
        "period": "通算",
    }


def resolve_track(slug, race_id):
    """対象レースの競馬場名を index.json / entries から引く。"""
    idx_path = ENTRY_INDEX_DIR / "index.json"
    if idx_path.exists():
        idx = json.loads(idx_path.read_text(encoding="utf-8"))
        for item in idx:
            if item.get("slug") == slug and item.get("track"):
                return item["track"]
    if race_id:
        entry_path = ENTRIES_DIR / f"{race_id}.json"
        if entry_path.exists():
            entry = json.loads(entry_path.read_text(encoding="utf-8"))
            if entry.get("track"):
                return entry["track"]
    return None


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    race_id = None
    if "--race-id" in sys.argv:
        race_id = sys.argv[sys.argv.index("--race-id") + 1]
    if len(args) != 1:
        sys.exit("使い方: python3 scripts/fetch_jockey_course.py <slug> [--race-id <race_id>]")
    slug = args[0]
    if race_id is None and re.fullmatch(r"\d{12}", slug):
        race_id = slug
    if not race_id:
        sys.exit("race_id が特定できません（slug が12桁でない場合は --race-id を指定）")

    path = ENTRY_INDEX_DIR / f"{slug}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    horses = data.get("horses") or []
    track = resolve_track(slug, race_id)
    if not track or track not in JYO_CODES:
        sys.exit(f"競馬場が特定できないか未対応です: track={track}")
    jyo_code = JYO_CODES[track]
    print(f"対象: {data.get('race_name')}（{track}・{len(horses)}頭）")

    session = requests.Session()
    jockey_map = get_shutuba_jockey_map(session, race_id)
    print(f"騎手ID取得: {len(jockey_map)}名")
    time.sleep(SLEEP)

    cache = {}
    attached, missing = 0, []
    for h in horses:
        jname = h.get("jockey")
        jid = jockey_map.get(jname)
        if not jid:
            h["jockey_course"] = None
            missing.append(jname)
            print(f"  {h.get('name')}: 騎手IDなし（{jname}）")
            continue
        if jid not in cache:
            try:
                cache[jid] = get_jockey_course(session, jid, track, jyo_code)
                jc = cache[jid]
                print(f"  {jname}: {track}通算 {jc['starts']}騎乗 {jc['wins']}勝 "
                      f"勝率{jc['win_rate']}% 複勝率{jc['place_rate']}%")
            except Exception as e:
                cache[jid] = None
                print(f"  {jname}: 取得失敗 ({e})")
        h["jockey_course"] = cache[jid]
        if cache[jid]:
            attached += 1

    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"saved {path}（jockey_course 付与 {attached}/{len(horses)}頭"
          + (f" / 騎手IDなし: {', '.join(str(m) for m in missing)}" if missing else "") + "）")


if __name__ == "__main__":
    main()
