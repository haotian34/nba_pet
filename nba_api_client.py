"""NBA 实时比分与球员得分数据客户端（仅依赖标准库）

双数据源架构（适合开源给国内外用户开箱即用）：
1. 主数据源：腾讯体育（matchweb.sports.qq.com）— 国内免代理直连，自带官方全员中文名与队徽
2. 备用数据源：ESPN（site.api.espn.com）— 腾讯不可用时自动降级，海外用户同样可用
"""

import datetime
import http.client
import json
import ssl
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from nba_names import get_player_cn, get_team_cn

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Connection": "keep-alive",
}


@dataclass
class PlayerStat:
    player_id: str
    name: str
    display_name: str
    points: int
    dnp: bool = False
    on_court: bool = False


@dataclass
class TeamInfo:
    abbr: str
    name_cn: str
    score: int
    logo_url: str = ""
    players: List[PlayerStat] = field(default_factory=list)


@dataclass
class GameInfo:
    game_id: str
    state: str  # "in" | "pre" | "post"
    status_text: str  # 单行简短状态（用于下拉菜单）
    status_line1: str  # 卡片中间第一行（如 "第4节" / "中场" / "已结束"）
    status_line2: str  # 卡片中间第二行（如 "08:23" / "11:00" / ""）
    match_desc: str  # 赛事标题（如 "NBA 常规赛"）
    away: TeamInfo
    home: TeamInfo
    source: str = "tencent"  # "tencent" | "espn"


class _KeepAliveHTTPS:
    """复用单条 HTTPS Keep-Alive 连接，降低高频轮询耗时与内存波动。"""

    def __init__(self, host: str, timeout: int = 6):
        self._host = host
        self._timeout = timeout
        self._ssl_ctx = ssl.create_default_context()
        self._conn: Optional[http.client.HTTPSConnection] = None

    def _ensure_conn(self) -> http.client.HTTPSConnection:
        if self._conn is None:
            self._conn = http.client.HTTPSConnection(
                self._host, timeout=self._timeout, context=self._ssl_ctx
            )
        return self._conn

    def close(self):
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def get_json(self, path: str) -> dict:
        last_err: Optional[Exception] = None
        for _ in range(2):
            try:
                conn = self._ensure_conn()
                conn.request("GET", path, headers=HEADERS)
                resp = conn.getresponse()
                raw = resp.read()
                if resp.status != 200:
                    raise RuntimeError(f"HTTP {resp.status}")
                return json.loads(raw.decode("utf-8"))
            except Exception as exc:
                last_err = exc
                self.close()
        raise last_err or RuntimeError("请求失败")


class TencentClient:
    """腾讯体育 NBA 实时接口（国内直连，全员官方中文名与队徽）。"""

    HOST = "matchweb.sports.qq.com"

    def __init__(self, timeout: int = 6):
        self._http = _KeepAliveHTTPS(self.HOST, timeout=timeout)

    def close(self):
        self._http.close()

    def fetch_scoreboard(self) -> List[GameInfo]:
        today = datetime.date.today().isoformat()
        path = (
            f"/matchUnion/list?today={today}&startTime={today}&endTime={today}"
            f"&columnId=100000&index=3&isip=1&timestamp=1&from=h5"
        )
        payload = self._http.get_json(path)
        matches = payload.get("data", {}).get(today, [])
        games: List[GameInfo] = []

        for m in matches:
            mid = str(m.get("mid", ""))
            if not mid.startswith("100000:"):
                continue
            left_name = str(m.get("leftName", "")).strip()
            right_name = str(m.get("rightName", "")).strip()
            if not left_name or not right_name:
                continue

            # matchPeriod 代表比赛本身状态（0未开赛/1进行中/2已结束）；
            # livePeriod 代表腾讯视频直播间状态（赛后演播室未关播时仍会是 1），必须以 matchPeriod 为准
            match_period = str(m.get("matchPeriod", "")).strip()
            live_period = str(m.get("livePeriod", "0")).strip()
            period_code = match_period if match_period in ("0", "1", "2") else live_period
            if period_code == "1":
                state = "in"
            elif period_code == "2":
                state = "post"
            else:
                state = "pre"

            quarter = str(m.get("quarter", "")).strip()
            q_time = str(m.get("quarterTime", "")).strip()
            match_desc = str(m.get("matchDesc", "NBA 常规赛")).strip() or "NBA 常规赛"
            if match_desc.startswith("NBA") and len(match_desc) > 3 and match_desc[3] != " ":
                match_desc = "NBA " + match_desc[3:]

            if state == "post":
                line1, line2 = "已结束", ""
                status_text = "已结束"
            elif state == "pre":
                start_t = str(m.get("startTime", "")).strip()
                hm = start_t.split(" ")[1][:5] if " " in start_t else ""
                line1, line2 = "未开赛", hm
                status_text = f"{hm} 未开赛" if hm else "未开赛"
            else:
                line1 = quarter or "进行中"
                line2 = q_time
                status_text = f"{line1} {line2}".strip()

            def _to_int(v) -> int:
                try:
                    return int(v)
                except (ValueError, TypeError):
                    return 0

            away = TeamInfo(
                abbr="left",
                name_cn=left_name,
                score=_to_int(m.get("leftGoal", 0)),
                logo_url=str(m.get("leftBadge", "")).strip(),
            )
            home = TeamInfo(
                abbr="right",
                name_cn=right_name,
                score=_to_int(m.get("rightGoal", 0)),
                logo_url=str(m.get("rightBadge", "")).strip(),
            )
            games.append(
                GameInfo(
                    game_id=mid,
                    state=state,
                    status_text=status_text,
                    status_line1=line1,
                    status_line2=line2,
                    match_desc=match_desc,
                    away=away,
                    home=home,
                    source="tencent",
                )
            )

        order = {"in": 0, "pre": 1, "post": 2}
        games.sort(key=lambda g: order.get(g.state, 3))
        return games

    def fetch_game_players(self, game_id: str) -> Dict[str, List[PlayerStat]]:
        path = f"/kbs/matchStat?mid={game_id}"
        payload = self._http.get_json(path)
        ps = payload.get("data", {}).get("playerStats", {})
        result: Dict[str, List[PlayerStat]] = {}

        for side in ("left", "right"):
            rows = ps.get(side, [])
            players: List[PlayerStat] = []
            for item in rows:
                if not isinstance(item, dict) or "row" not in item:
                    continue
                pid = str(item.get("playerId", "")).strip()
                row = item.get("row", [])
                if not pid or len(row) < 4:
                    continue
                cn_name = str(row[1]).strip()
                if not cn_name or cn_name == "统计":
                    continue
                mins = str(row[2]).strip()
                on_court = str(item.get("onCrt", "0")).strip() == "1"
                dnp = (not on_court) and (mins in ("", "-", "0", "0'0", "0'00"))
                try:
                    pts = int(row[3])
                except (ValueError, TypeError):
                    pts = 0
                en_name = str(item.get("enName", cn_name)).strip()
                players.append(
                    PlayerStat(
                        player_id=pid,
                        name=cn_name,
                        display_name=en_name,
                        points=pts,
                        dnp=dnp,
                        on_court=on_court,
                    )
                )

            players.sort(key=lambda p: (p.dnp, -p.points, p.name))
            result[side] = players

        return result


class ESPNClient:
    """ESPN 公开接口（备用数据源）。"""

    HOST = "site.api.espn.com"
    SCOREBOARD_PATH = "/apis/site/v2/sports/basketball/nba/scoreboard"
    SUMMARY_PATH = "/apis/site/v2/sports/basketball/nba/summary?event={event_id}"

    def __init__(self, timeout: int = 6):
        self._http = _KeepAliveHTTPS(self.HOST, timeout=timeout)

    def close(self):
        self._http.close()

    @staticmethod
    def _format_status(state: str, short_detail: str):
        if state == "post":
            return "已结束", "已结束", ""
        if state == "pre":
            return "未开赛", "未开赛", ""
        text = short_detail.strip()
        lower = text.lower()
        if "halftime" in lower:
            return "中场", "中场", ""
        if " - " in text:
            clock, period = text.split(" - ", 1)
            period_map = {
                "1st": "第1节",
                "2nd": "第2节",
                "3rd": "第3节",
                "4th": "第4节",
                "OT": "加时",
                "2OT": "双加时",
                "3OT": "三加时",
            }
            p_cn = period_map.get(period.strip(), period.strip())
            c_str = clock.strip()
            return f"{p_cn} {c_str}", p_cn, c_str
        return text or "进行中", text or "进行中", ""

    def fetch_scoreboard(self) -> List[GameInfo]:
        data = self._http.get_json(self.SCOREBOARD_PATH)
        games: List[GameInfo] = []

        for event in data.get("events", []):
            game_id = str(event.get("id", ""))
            comps = event.get("competitions", [])
            if not comps:
                continue
            comp = comps[0]
            st_type = event.get("status", {}).get("type", {})
            state = st_type.get("state", "pre")
            status_text, line1, line2 = self._format_status(state, st_type.get("shortDetail", ""))

            away_info: Optional[TeamInfo] = None
            home_info: Optional[TeamInfo] = None
            for c in comp.get("competitors", []):
                team = c.get("team", {})
                abbr = team.get("abbreviation", "")
                try:
                    score = int(c.get("score", "0"))
                except (ValueError, TypeError):
                    score = 0
                t_info = TeamInfo(
                    abbr=abbr,
                    name_cn=get_team_cn(abbr, team.get("shortDisplayName", abbr)),
                    score=score,
                    logo_url=str(team.get("logo", "")).strip(),
                )
                if c.get("homeAway") == "away":
                    away_info = t_info
                else:
                    home_info = t_info

            if away_info and home_info:
                games.append(
                    GameInfo(
                        game_id=game_id,
                        state=state,
                        status_text=status_text,
                        status_line1=line1,
                        status_line2=line2,
                        match_desc="NBA 常规赛",
                        away=away_info,
                        home=home_info,
                        source="espn",
                    )
                )

        order = {"in": 0, "pre": 1, "post": 2}
        games.sort(key=lambda g: order.get(g.state, 3))
        return games

    def fetch_game_players(self, game_id: str) -> Dict[str, List[PlayerStat]]:
        data = self._http.get_json(self.SUMMARY_PATH.format(event_id=game_id))
        result: Dict[str, List[PlayerStat]] = {}

        for team_block in data.get("boxscore", {}).get("players", []):
            abbr = team_block.get("team", {}).get("abbreviation", "")
            if not abbr:
                continue
            players: List[PlayerStat] = []
            stat_groups = team_block.get("statistics", [])
            if stat_groups:
                group = stat_groups[0]
                labels = group.get("labels", [])
                pts_idx = labels.index("PTS") if "PTS" in labels else 1
                for item in group.get("athletes", []):
                    ath = item.get("athlete", {})
                    pid = str(ath.get("id", ""))
                    disp = ath.get("displayName", "")
                    short = ath.get("shortName", "")
                    on_court = bool(item.get("active", False))
                    dnp = (not on_court) and bool(item.get("didNotPlay", False))
                    stats = item.get("stats", [])
                    pts = 0
                    if not dnp and len(stats) > pts_idx:
                        try:
                            pts = int(stats[pts_idx])
                        except (ValueError, TypeError):
                            pts = 0
                    if disp:
                        players.append(
                            PlayerStat(
                                player_id=pid or disp,
                                name=get_player_cn(disp, short),
                                display_name=disp,
                                points=pts,
                                dnp=dnp,
                                on_court=on_court,
                            )
                        )
            players.sort(key=lambda p: (p.dnp, -p.points, p.name))
            result[abbr] = players

        return result


class NBADataClient:
    """自动容灾客户端：优先腾讯体育（国内直连），失败时自动降级到 ESPN。"""

    def __init__(self, timeout: int = 6):
        self._tencent = TencentClient(timeout=timeout)
        self._espn = ESPNClient(timeout=timeout)
        self.active_source = "tencent"

    def close(self):
        self._tencent.close()
        self._espn.close()

    def fetch_scoreboard(self) -> List[GameInfo]:
        try:
            games = self._tencent.fetch_scoreboard()
            self.active_source = "tencent"
            return games
        except Exception:
            games = self._espn.fetch_scoreboard()
            self.active_source = "espn"
            return games

    def fetch_game_players(self, game: GameInfo) -> Dict[str, List[PlayerStat]]:
        if game.source == "tencent":
            return self._tencent.fetch_game_players(game.game_id)
        return self._espn.fetch_game_players(game.game_id)
