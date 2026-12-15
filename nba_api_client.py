"""NBA 实时比分与球员得分数据客户端（仅依赖标准库）

双数据源架构（适合开源给国内外用户开箱即用）：
1. 主数据源：腾讯体育（matchweb.sports.qq.com）— 国内免代理直连，自带官方全员中文名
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


@dataclass
class TeamInfo:
    abbr: str
    name_cn: str
    score: int
    players: List[PlayerStat] = field(default_factory=list)


@dataclass
class GameInfo:
    game_id: str
    state: str  # "in" | "pre" | "post"
    status_text: str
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
    """腾讯体育 NBA 实时接口（国内直连，全员官方中文名）。"""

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
            # 只保留 NBA 正式比赛（100000:开头），过滤掉节目和精彩回顾（100002:）
            if not mid.startswith("100000:"):
                continue
            left_name = str(m.get("leftName", "")).strip()
            right_name = str(m.get("rightName", "")).strip()
            if not left_name or not right_name:
                continue

            live_period = str(m.get("livePeriod", "0"))
            if live_period == "1":
                state = "in"
            elif live_period == "2":
                state = "post"
            else:
                state = "pre"

            quarter = str(m.get("quarter", "")).strip()
            q_time = str(m.get("quarterTime", "")).strip()
            if state == "post":
                status_text = "已结束"
            elif state == "pre":
                start_t = str(m.get("startTime", "")).strip()
                # 例如 "2026-12-15 11:00:00" -> "11:00"
                hm = start_t.split(" ")[1][:5] if " " in start_t else ""
                status_text = f"{hm} 未开赛" if hm else "未开赛"
            else:
                # 简短显示：第3节 03:26 -> Q3 03:26
                q_short = (
                    quarter.replace("第1节", "Q1")
                    .replace("第2节", "Q2")
                    .replace("第3节", "Q3")
                    .replace("第4节", "Q4")
                    .replace("加时", "OT")
                )
                status_text = f"{q_short} {q_time}".strip() if (q_short or q_time) else "进行中"

            def _to_int(v) -> int:
                try:
                    return int(v)
                except (ValueError, TypeError):
                    return 0

            # 腾讯接口 left 为客队、right 为主队
            away = TeamInfo(
                abbr="left",
                name_cn=left_name,
                score=_to_int(m.get("leftGoal", 0)),
            )
            home = TeamInfo(
                abbr="right",
                name_cn=right_name,
                score=_to_int(m.get("rightGoal", 0)),
            )
            games.append(
                GameInfo(
                    game_id=mid,
                    state=state,
                    status_text=status_text,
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
                # row 格式: [号码, 中文名, 上场时间, 得分, 篮板, 助攻, ...]
                if not pid or len(row) < 4:
                    continue
                cn_name = str(row[1]).strip()
                if not cn_name or cn_name == "统计":
                    continue
                mins = str(row[2]).strip()
                dnp = mins in ("", "-", "0", "0'0", "0'00")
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
    def _format_status(state: str, short_detail: str) -> str:
        if state == "post":
            return "已结束"
        if state == "pre":
            return "未开赛"
        text = short_detail.strip()
        lower = text.lower()
        if "halftime" in lower:
            return "中场"
        if "end of" in lower:
            return text.replace("End of ", "节末 ")
        if " - " in text:
            clock, period = text.split(" - ", 1)
            period_map = {
                "1st": "Q1",
                "2nd": "Q2",
                "3rd": "Q3",
                "4th": "Q4",
                "OT": "OT",
                "2OT": "2OT",
                "3OT": "3OT",
            }
            return f"{period_map.get(period.strip(), period.strip())} {clock.strip()}"
        return text or "进行中"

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
            status_text = self._format_status(state, st_type.get("shortDetail", ""))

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
                    dnp = bool(item.get("didNotPlay", False))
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
