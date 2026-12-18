"""NBA 实时比分极简桌宠（深黑圆角卡片 + 队徽 Logo + 每秒刷新 + 两队球员得分下拉切换）"""

import ctypes
import json
import math
import os
import threading
import time
import tkinter as tk
from typing import Dict, List, Optional, Tuple

from logo_loader import LogoCache
from nba_api_client import GameInfo, NBADataClient, PlayerStat

# Windows 高分屏 DPI 适配，保证文字与队徽清晰锐利
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

# 深黑灵动卡片配色（参考 iOS 实时活动风格）
CHROMA_KEY = "#FF00FE"  # 用于实现真圆角透明窗口的抠色键
BG_CARD = "#08090D"
BORDER_CARD = "#22252E"
DIVIDER_COLOR = "#191C25"
PILL_HOVER_BG = "#161922"
MENU_BG = "#14161D"
MENU_ACTIVE_BG = "#252A38"

TEXT_WHITE = "#FFFFFF"
TEXT_PRIMARY = "#ECEFF5"
TEXT_TRAIL = "#C8CFDC"
TEXT_SUB = "#98A0B2"
TEXT_MUTED = "#6D7486"
TEXT_CLOSE_HOVER = "#F87171"
TEXT_LIVE_DOT = "#4ADE80"
OFF_COURT_DOT = "#7A8296"

FONT_CN = "Microsoft YaHei UI"
FONT_NUM = "Segoe UI"

REFRESH_INTERVAL_SEC = 1.0  # 每 1 秒轮询刷新


def _rounded_rect_points(x1: float, y1: float, x2: float, y2: float, r: float, steps: int = 10) -> List[float]:
    """生成平滑圆角矩形的多边形顶点。"""
    r = min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0)
    pts: List[float] = []
    corners = [
        (x2 - r, y1 + r, -90, 0),
        (x2 - r, y2 - r, 0, 90),
        (x1 + r, y2 - r, 90, 180),
        (x1 + r, y1 + r, 180, 270),
    ]
    for cx, cy, start_deg, end_deg in corners:
        for i in range(steps + 1):
            ang = math.radians(start_deg + (end_deg - start_deg) * i / steps)
            pts.extend((cx + r * math.cos(ang), cy + r * math.sin(ang)))
    return pts


class NBADesktopPet:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("NBA_Desktop_Pet")
        self.root.overrideredirect(True)
        self.root.configure(bg=CHROMA_KEY)
        self.root.attributes("-transparentcolor", CHROMA_KEY)

        # 按系统 DPI 等比缩放画布坐标，兼容 100%/125%/150%/200% 缩放
        self.scale = max(1.0, self.root.winfo_fpixels("1i") / 96.0)
        self.w = self._s(256)
        self.h = self._s(114)
        self.logo_size = self._s(28)

        self.config = self._load_config()
        self.always_on_top = bool(self.config.get("topmost", True))
        self.alpha = float(self.config.get("alpha", 0.96))
        self.root.attributes("-topmost", self.always_on_top)
        self.root.attributes("-alpha", self.alpha)

        # 数据与缓存（受限大小，防止长时间运行内存增长）
        self.games: List[GameInfo] = []
        self.current_game_idx: int = 0
        self.current_game_id: Optional[str] = None
        self.players_cache: Dict[str, Dict[str, List[PlayerStat]]] = {}
        self.selected_player: Dict[Tuple[str, str], str] = {}
        self.logo_cache = LogoCache(size=self.logo_size, max_items=40)
        self.tk_logos: Dict[str, tk.PhotoImage] = {}
        self._last_away_logo_url: Optional[str] = None
        self._last_home_logo_url: Optional[str] = None

        # 单一后台线程 + 唤醒事件
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._state_lock = threading.Lock()
        self._active_menu: Optional[tk.Menu] = None
        self._live_blink = False

        # 拖拽状态
        self._drag_x = 0
        self._drag_y = 0
        self._dragging = False

        self._build_ui()
        self._restore_position()

        # 启动唯一后台轮询线程 & 实时小绿点呼吸动画
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        self._animate_live_dot()

    def _s(self, v: float) -> int:
        return int(round(v * self.scale))

    # -------------------- 配置持久化 --------------------
    def _load_config(self) -> dict:
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception:
                pass
        return {}

    def _save_config(self):
        try:
            self.config["x"] = self.root.winfo_x()
            self.config["y"] = self.root.winfo_y()
            self.config["topmost"] = self.always_on_top
            self.config["alpha"] = self.alpha
            with open(CONFIG_PATH, "w", encoding="utf-8") as f:
                json.dump(self.config, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _restore_position(self):
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        x = self.config.get("x", sw - self.w - self._s(36))
        y = self.config.get("y", self._s(60))
        x = max(0, min(x, sw - self.w))
        y = max(0, min(y, sh - self.h))
        self.root.geometry(f"{self.w}x{self.h}+{x}+{y}")

    # -------------------- 构建圆角卡片 UI --------------------
    def _build_ui(self):
        c = tk.Canvas(
            self.root,
            width=self.w,
            height=self.h,
            bg=CHROMA_KEY,
            highlightthickness=0,
            bd=0,
        )
        c.pack(fill="both", expand=True)
        self.canvas = c

        # 1) 真圆角纯黑卡片背景 + 极细暗色描边
        card_pts = _rounded_rect_points(1, 1, self.w - 2, self.h - 2, self._s(16), steps=12)
        c.create_polygon(card_pts, fill=BG_CARD, outline=BORDER_CARD, width=1, tags="drag")

        # 2) 顶部极细标题与切场次栏
        top_y = self._s(14)
        self.live_dot_id = c.create_oval(
            self._s(12),
            self._s(11),
            self._s(17),
            self._s(16),
            fill=BG_CARD,
            outline="",
            tags="drag",
        )

        self.prev_id = c.create_text(
            self._s(37),
            top_y,
            text="‹",
            fill=TEXT_MUTED,
            font=(FONT_CN, 10, "bold"),
            tags="btn_prev",
        )
        self.title_id = c.create_text(
            self._s(128),
            top_y,
            text="NBA 常规赛",
            fill=TEXT_SUB,
            font=(FONT_CN, 8),
            tags="btn_games",
        )
        self.next_id = c.create_text(
            self._s(219),
            top_y,
            text="›",
            fill=TEXT_MUTED,
            font=(FONT_CN, 10, "bold"),
            tags="btn_next",
        )
        self.close_id = c.create_text(
            self._s(240),
            top_y,
            text="×",
            fill=TEXT_MUTED,
            font=(FONT_CN, 9),
            tags="btn_close",
        )

        # 3) 中间主比分区域（左队徽+队名 | 大比分 | 两行节次时间 | 大比分 | 右队徽+队名）
        away_x = self._s(37)
        home_x = self._s(219)
        logo_y = self._s(44)
        name_y = self._s(69)
        score_y = self._s(50)

        # 队徽占位圆（Logo 加载完成前显示）
        r_ph = self._s(13)
        self.away_ph_id = c.create_oval(
            away_x - r_ph,
            logo_y - r_ph,
            away_x + r_ph,
            logo_y + r_ph,
            fill="#181B24",
            outline="#262A36",
            width=1,
            tags="drag",
        )
        self.home_ph_id = c.create_oval(
            home_x - r_ph,
            logo_y - r_ph,
            home_x + r_ph,
            logo_y + r_ph,
            fill="#181B24",
            outline="#262A36",
            width=1,
            tags="drag",
        )

        self.away_logo_id = c.create_image(away_x, logo_y, tags="drag")
        self.home_logo_id = c.create_image(home_x, logo_y, tags="drag")

        self.away_name_id = c.create_text(
            away_x,
            name_y,
            text="---",
            fill=TEXT_PRIMARY,
            font=(FONT_CN, 8, "bold"),
            tags="drag",
        )
        self.home_name_id = c.create_text(
            home_x,
            name_y,
            text="---",
            fill=TEXT_PRIMARY,
            font=(FONT_CN, 8, "bold"),
            tags="drag",
        )

        self.away_score_id = c.create_text(
            self._s(85),
            score_y,
            text="-",
            fill=TEXT_WHITE,
            font=(FONT_NUM, 18, "bold"),
            tags="drag",
        )
        self.home_score_id = c.create_text(
            self._s(171),
            score_y,
            text="-",
            fill=TEXT_WHITE,
            font=(FONT_NUM, 18, "bold"),
            tags="drag",
        )

        self.clock_l1_id = c.create_text(
            self._s(128),
            self._s(43),
            text="加载中",
            fill=TEXT_PRIMARY,
            font=(FONT_CN, 8),
            tags="drag",
        )
        self.clock_l2_id = c.create_text(
            self._s(128),
            self._s(58),
            text="",
            fill=TEXT_SUB,
            font=(FONT_NUM, 8),
            tags="drag",
        )

        # 4) 底部分割线 + 对称球员得分下拉条（左：● 巴恩斯 26分 ▾  |  右：▾ 21分 ● 米勒）
        c.create_line(
            self._s(14),
            self._s(84),
            self.w - self._s(14),
            self._s(84),
            fill=DIVIDER_COLOR,
            width=1,
            tags="drag",
        )

        away_pill_pts = _rounded_rect_points(
            self._s(10), self._s(88), self._s(124), self._s(108), self._s(7), steps=6
        )
        self.away_pill_bg = c.create_polygon(
            away_pill_pts, fill=BG_CARD, outline="", tags="btn_away_player"
        )
        self.away_dot_id = c.create_oval(
            0, 0, 0, 0, fill="", outline="", state="hidden", tags="btn_away_player"
        )
        self.away_player_id = c.create_text(
            self._s(16),
            self._s(98),
            text="-- ▾",
            anchor="w",
            fill=TEXT_PRIMARY,
            font=(FONT_CN, 8),
            tags="btn_away_player",
        )

        home_pill_pts = _rounded_rect_points(
            self._s(132), self._s(88), self._s(246), self._s(108), self._s(7), steps=6
        )
        self.home_pill_bg = c.create_polygon(
            home_pill_pts, fill=BG_CARD, outline="", tags="btn_home_player"
        )
        self.home_player_pts_id = c.create_text(
            self._s(240),
            self._s(98),
            text="▾ --",
            anchor="e",
            fill=TEXT_PRIMARY,
            font=(FONT_CN, 8),
            tags="btn_home_player",
        )
        self.home_dot_id = c.create_oval(
            0, 0, 0, 0, fill="", outline="", state="hidden", tags="btn_home_player"
        )
        self.home_player_name_id = c.create_text(
            self._s(240),
            self._s(98),
            text="",
            anchor="e",
            fill=TEXT_PRIMARY,
            font=(FONT_CN, 8),
            tags="btn_home_player",
        )

        # 交互绑定
        self._bind_item("btn_prev", lambda e: self._switch_game(-1), self.prev_id, TEXT_MUTED, TEXT_WHITE)
        self._bind_item("btn_next", lambda e: self._switch_game(1), self.next_id, TEXT_MUTED, TEXT_WHITE)
        self._bind_item("btn_games", self._open_game_menu, self.title_id, TEXT_SUB, TEXT_WHITE)
        self._bind_item("btn_close", lambda e: self._quit(), self.close_id, TEXT_MUTED, TEXT_CLOSE_HOVER)

        self._bind_pill("btn_away_player", self.away_pill_bg, lambda e: self._open_player_menu("away"))
        self._bind_pill("btn_home_player", self.home_pill_bg, lambda e: self._open_player_menu("home"))

        c.tag_bind("drag", "<ButtonPress-1>", self._start_drag)
        c.tag_bind("drag", "<B1-Motion>", self._on_drag)
        c.tag_bind("drag", "<ButtonRelease-1>", self._end_drag)

        c.bind("<Button-3>", self._open_context_menu)

    def _bind_item(self, tag: str, cmd, item_id: int, color_normal: str, color_hover: str):
        c = self.canvas
        c.tag_bind(tag, "<Button-1>", cmd)
        c.tag_bind(
            tag,
            "<Enter>",
            lambda e: (c.itemconfig(item_id, fill=color_hover), c.config(cursor="hand2")),
        )
        c.tag_bind(
            tag,
            "<Leave>",
            lambda e: (c.itemconfig(item_id, fill=color_normal), c.config(cursor="")),
        )

    def _bind_pill(self, tag: str, bg_id: int, cmd):
        c = self.canvas
        c.tag_bind(tag, "<Button-1>", cmd)
        c.tag_bind(
            tag,
            "<Enter>",
            lambda e: (c.itemconfig(bg_id, fill=PILL_HOVER_BG), c.config(cursor="hand2")),
        )
        c.tag_bind(
            tag,
            "<Leave>",
            lambda e: (c.itemconfig(bg_id, fill=BG_CARD), c.config(cursor="")),
        )

    # -------------------- 拖拽逻辑 --------------------
    def _start_drag(self, event):
        self._dragging = True
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _on_drag(self, event):
        if not self._dragging:
            return
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _end_drag(self, _event):
        if self._dragging:
            self._dragging = False
            self._save_config()

    # -------------------- 单线程每秒轮询（含队徽按需缓存） --------------------
    def _poll_loop(self):
        client = NBADataClient(timeout=6)
        try:
            while not self._stop_event.is_set():
                t0 = time.monotonic()
                self._wake_event.clear()
                try:
                    games = client.fetch_scoreboard()
                    with self._state_lock:
                        target_id = self.current_game_id

                    selected_game = None
                    if games:
                        for g in games:
                            if g.game_id == target_id:
                                selected_game = g
                                break
                        if selected_game is None:
                            selected_game = games[0]

                    players_map = None
                    away_logo_raw = None
                    home_logo_raw = None
                    if selected_game:
                        # 队徽仅首次拉取并内存缓存，后续毫秒命中
                        if selected_game.away.logo_url:
                            away_logo_raw = self.logo_cache.fetch(selected_game.away.logo_url)
                        if selected_game.home.logo_url:
                            home_logo_raw = self.logo_cache.fetch(selected_game.home.logo_url)
                        if selected_game.state != "pre":
                            players_map = client.fetch_game_players(selected_game)

                    if not self._stop_event.is_set():
                        self.root.after(
                            0,
                            lambda g=games, sg=selected_game, pm=players_map, al=away_logo_raw, hl=home_logo_raw: self._on_refresh_done(
                                g, sg, pm, al, hl, None
                            ),
                        )
                except Exception as exc:
                    if not self._stop_event.is_set():
                        err_msg = str(exc)
                        self.root.after(
                            0,
                            lambda m=err_msg: self._on_refresh_done(None, None, None, None, None, m),
                        )

                elapsed = time.monotonic() - t0
                wait_sec = max(0.2, REFRESH_INTERVAL_SEC - elapsed)
                self._wake_event.wait(timeout=wait_sec)
        finally:
            client.close()

    def _wake_poll_now(self):
        self._wake_event.set()

    def _on_refresh_done(
        self,
        games: Optional[List[GameInfo]],
        selected_game: Optional[GameInfo],
        players_map: Optional[Dict[str, List[PlayerStat]]],
        away_logo_raw: Optional[bytes],
        home_logo_raw: Optional[bytes],
        error: Optional[str],
    ):
        if self._stop_event.is_set():
            return
        if error:
            if not self.games:
                self._set_text(self.clock_l1_id, "网络异常", TEXT_CLOSE_HOVER)
                self._set_text(self.clock_l2_id, "点击顶部重试", TEXT_MUTED)
            return

        self.games = games or []
        valid_ids = {g.game_id for g in self.games}

        # 清理非当日比赛的缓存，防止长时间运行内存增长
        for stale_gid in [gid for gid in self.players_cache if gid not in valid_ids]:
            del self.players_cache[stale_gid]
        for stale_key in [k for k in self.selected_player if k[0] not in valid_ids]:
            del self.selected_player[stale_key]

        if not self.games:
            with self._state_lock:
                self.current_game_id = None
            self.current_game_idx = 0
            self._set_text(self.title_id, "NBA · 今日无赛")
            self._set_text(self.away_name_id, "---")
            self._set_text(self.home_name_id, "---")
            self._set_text(self.away_score_id, "-")
            self._set_text(self.home_score_id, "-")
            self._set_text(self.clock_l1_id, "暂无比赛", TEXT_SUB)
            self._set_text(self.clock_l2_id, "")
            self.canvas.itemconfig(self.away_dot_id, state="hidden")
            self.canvas.coords(self.away_player_id, self._s(16), self._s(98))
            self._set_text(self.away_player_id, "-- ▾", TEXT_MUTED)
            self.canvas.itemconfig(self.home_dot_id, state="hidden")
            self._set_text(self.home_player_name_id, "")
            self.canvas.coords(self.home_player_pts_id, self._s(240), self._s(98))
            self._set_text(self.home_player_pts_id, "▾ --", TEXT_MUTED)
            return

        if selected_game:
            # 注册队徽 PhotoImage（上限 40 个）
            if away_logo_raw and selected_game.away.logo_url:
                self._register_tk_logo(selected_game.away.logo_url, away_logo_raw)
            if home_logo_raw and selected_game.home.logo_url:
                self._register_tk_logo(selected_game.home.logo_url, home_logo_raw)

            with self._state_lock:
                if self.current_game_id is None or self.current_game_id == selected_game.game_id:
                    self.current_game_id = selected_game.game_id
                    for idx, g in enumerate(self.games):
                        if g.game_id == selected_game.game_id:
                            self.current_game_idx = idx
                            break
                else:
                    for idx, g in enumerate(self.games):
                        if g.game_id == self.current_game_id:
                            self.current_game_idx = idx
                            break

            if players_map is not None:
                self.players_cache[selected_game.game_id] = players_map

        self._render_current_game()

    def _register_tk_logo(self, url: str, png_bytes: bytes):
        if url in self.tk_logos:
            return
        try:
            if len(self.tk_logos) >= 40:
                oldest = next(iter(self.tk_logos))
                del self.tk_logos[oldest]
            self.tk_logos[url] = tk.PhotoImage(data=png_bytes)
        except Exception:
            pass

    def _set_text(self, item_id: int, text: str, fill: Optional[str] = None):
        c = self.canvas
        if c.itemcget(item_id, "text") != text:
            c.itemconfig(item_id, text=text)
        if fill is not None and c.itemcget(item_id, "fill") != fill:
            c.itemconfig(item_id, fill=fill)

    def _get_current_game(self) -> Optional[GameInfo]:
        if not self.games or self.current_game_idx >= len(self.games):
            return None
        return self.games[self.current_game_idx]

    def _render_current_game(self):
        game = self._get_current_game()
        if not game:
            return

        total = len(self.games)
        title_str = f"{game.match_desc} · {self.current_game_idx + 1}/{total}"
        self._set_text(self.title_id, title_str)

        self._set_text(self.away_name_id, game.away.name_cn)
        self._set_text(self.home_name_id, game.home.name_cn)

        # 队徽更新（仅在切换球队或刚加载完成时刷新）
        self._update_team_logo("away", game.away.logo_url)
        self._update_team_logo("home", game.home.logo_url)

        # 中间大比分
        if game.state == "pre":
            self._set_text(self.away_score_id, "-", TEXT_MUTED)
            self._set_text(self.home_score_id, "-", TEXT_MUTED)
        else:
            away_fg = TEXT_WHITE if game.away.score >= game.home.score else TEXT_TRAIL
            home_fg = TEXT_WHITE if game.home.score >= game.away.score else TEXT_TRAIL
            self._set_text(self.away_score_id, str(game.away.score), away_fg)
            self._set_text(self.home_score_id, str(game.home.score), home_fg)

        # 中间两行节次与时间（无第二行时垂直居中）
        c = self.canvas
        if game.status_line2:
            c.coords(self.clock_l1_id, self._s(128), self._s(43))
            self._set_text(self.clock_l1_id, game.status_line1, TEXT_PRIMARY)
            self._set_text(self.clock_l2_id, game.status_line2, TEXT_SUB)
        else:
            c.coords(self.clock_l1_id, self._s(128), self._s(50))
            self._set_text(self.clock_l1_id, game.status_line1, TEXT_SUB)
            self._set_text(self.clock_l2_id, "")

        # 底部两队球员得分
        self._render_player_label("away", game)
        self._render_player_label("home", game)

    def _update_team_logo(self, side: str, url: str):
        c = self.canvas
        img = self.tk_logos.get(url) if url else None
        if side == "away":
            if url == self._last_away_logo_url and (img is not None or not url):
                return
            if img is not None:
                c.itemconfig(self.away_logo_id, image=img)
                c.itemconfig(self.away_ph_id, state="hidden")
                self._last_away_logo_url = url
            else:
                c.itemconfig(self.away_logo_id, image="")
                c.itemconfig(self.away_ph_id, state="normal")
                self._last_away_logo_url = None
        else:
            if url == self._last_home_logo_url and (img is not None or not url):
                return
            if img is not None:
                c.itemconfig(self.home_logo_id, image=img)
                c.itemconfig(self.home_ph_id, state="hidden")
                self._last_home_logo_url = url
            else:
                c.itemconfig(self.home_logo_id, image="")
                c.itemconfig(self.home_ph_id, state="normal")
                self._last_home_logo_url = None

    def _get_team_players(self, game: GameInfo, side: str) -> List[PlayerStat]:
        abbr = game.away.abbr if side == "away" else game.home.abbr
        return self.players_cache.get(game.game_id, {}).get(abbr, [])

    def _get_active_player(self, game: GameInfo, side: str) -> Optional[PlayerStat]:
        players = self._get_team_players(game, side)
        if not players:
            return None
        abbr = game.away.abbr if side == "away" else game.home.abbr
        chosen_id = self.selected_player.get((game.game_id, abbr))
        if chosen_id:
            for p in players:
                if p.player_id == chosen_id:
                    return p
        return players[0]

    def _style_court_dot(self, dot_id: int, visible: bool, on_court: bool):
        c = self.canvas
        if not visible:
            if c.itemcget(dot_id, "state") != "hidden":
                c.itemconfig(dot_id, state="hidden")
            return
        if on_court:
            c.itemconfig(dot_id, state="normal", fill=TEXT_LIVE_DOT, outline="", width=0)
        else:
            stroke = max(1, int(round(self.scale)))
            c.itemconfig(dot_id, state="normal", fill="", outline=OFF_COURT_DOT, width=stroke)

    def _render_player_label(self, side: str, game: GameInfo):
        c = self.canvas
        row_y = self._s(98)
        dot_d = self._s(5)

        if game.state == "pre":
            if side == "away":
                self._style_court_dot(self.away_dot_id, False, False)
                c.coords(self.away_player_id, self._s(16), row_y)
                self._set_text(self.away_player_id, "未开赛 ▾", TEXT_MUTED)
            else:
                self._style_court_dot(self.home_dot_id, False, False)
                self._set_text(self.home_player_name_id, "")
                c.coords(self.home_player_pts_id, self._s(240), row_y)
                self._set_text(self.home_player_pts_id, "▾ 未开赛", TEXT_MUTED)
            return

        player = self._get_active_player(game, side)
        if not player:
            if side == "away":
                self._style_court_dot(self.away_dot_id, False, False)
                c.coords(self.away_player_id, self._s(16), row_y)
                self._set_text(self.away_player_id, "加载中 ▾", TEXT_MUTED)
            else:
                self._style_court_dot(self.home_dot_id, False, False)
                self._set_text(self.home_player_name_id, "")
                c.coords(self.home_player_pts_id, self._s(240), row_y)
                self._set_text(self.home_player_pts_id, "▾ 加载中", TEXT_MUTED)
            return

        name = player.name
        if len(name) > 5:
            name = name[:4] + "…"

        show_dot = game.state == "in"
        dot_y1 = row_y - dot_d / 2.0
        dot_y2 = dot_y1 + dot_d

        if side == "away":
            if show_dot:
                dot_x1 = self._s(15)
                dot_x2 = dot_x1 + dot_d
                c.coords(self.away_dot_id, dot_x1, dot_y1, dot_x2, dot_y2)
                self._style_court_dot(self.away_dot_id, True, player.on_court)
                c.coords(self.away_player_id, dot_x2 + self._s(4), row_y)
            else:
                self._style_court_dot(self.away_dot_id, False, False)
                c.coords(self.away_player_id, self._s(16), row_y)
            self._set_text(self.away_player_id, f"{name} {player.points}分 ▾", TEXT_PRIMARY)
        else:
            c.coords(self.home_player_name_id, self._s(240), row_y)
            self._set_text(self.home_player_name_id, name, TEXT_PRIMARY)
            bbox = c.bbox(self.home_player_name_id)
            name_left = bbox[0] if bbox else self._s(216)

            if show_dot:
                dot_x2 = name_left - self._s(3)
                dot_x1 = dot_x2 - dot_d
                c.coords(self.home_dot_id, dot_x1, dot_y1, dot_x2, dot_y2)
                self._style_court_dot(self.home_dot_id, True, player.on_court)
                pts_right = dot_x1 - self._s(4)
            else:
                self._style_court_dot(self.home_dot_id, False, False)
                pts_right = name_left - self._s(4)

            c.coords(self.home_player_pts_id, pts_right, row_y)
            self._set_text(self.home_player_pts_id, f"▾ {player.points}分", TEXT_PRIMARY)

    # -------------------- 切换比赛 & 切换球员 --------------------
    def _switch_game(self, delta: int):
        if not self.games:
            self._wake_poll_now()
            return
        self.current_game_idx = (self.current_game_idx + delta) % len(self.games)
        game = self.games[self.current_game_idx]
        with self._state_lock:
            self.current_game_id = game.game_id
        self._render_current_game()
        self._wake_poll_now()

    def _select_game_by_index(self, idx: int):
        if 0 <= idx < len(self.games):
            self.current_game_idx = idx
            game = self.games[idx]
            with self._state_lock:
                self.current_game_id = game.game_id
            self._render_current_game()
            self._wake_poll_now()

    def _destroy_active_menu(self):
        if self._active_menu is not None:
            try:
                self._active_menu.destroy()
            except Exception:
                pass
            self._active_menu = None

    def _create_dark_menu(self, parent=None) -> tk.Menu:
        return tk.Menu(
            parent or self.root,
            tearoff=0,
            bg=MENU_BG,
            fg=TEXT_PRIMARY,
            activebackground=MENU_ACTIVE_BG,
            activeforeground=TEXT_WHITE,
            bd=0,
            font=(FONT_CN, 8),
        )

    def _open_game_menu(self, event):
        if not self.games:
            self._wake_poll_now()
            return

        self._destroy_active_menu()
        menu = self._create_dark_menu()
        self._active_menu = menu
        for idx, g in enumerate(self.games):
            prefix = "● " if idx == self.current_game_idx else "   "
            score_part = f"{g.away.score}-{g.home.score}" if g.state != "pre" else "vs"
            label = f"{prefix}{g.away.name_cn} {score_part} {g.home.name_cn} ({g.status_text})"
            menu.add_command(label=label, command=lambda i=idx: self._select_game_by_index(i))

        menu.tk_popup(event.x_root, event.y_root)

    def _open_player_menu(self, side: str):
        game = self._get_current_game()
        if not game or game.state == "pre":
            return

        players = self._get_team_players(game, side)
        if not players:
            self._wake_poll_now()
            return

        abbr = game.away.abbr if side == "away" else game.home.abbr
        active = self._get_active_player(game, side)
        active_id = active.player_id if active else None

        self._destroy_active_menu()
        menu = self._create_dark_menu()
        self._active_menu = menu
        for p in players:
            prefix = "✓ " if p.player_id == active_id else "   "
            court_mark = ("● " if p.on_court else "○ ") if game.state == "in" else ""
            if p.dnp:
                label = f"{prefix}{court_mark}{p.name}（未出场）"
            else:
                label = f"{prefix}{court_mark}{p.name}  {p.points}分"
            menu.add_command(
                label=label,
                command=lambda gid=game.game_id, a=abbr, pid=p.player_id: self._select_player(
                    gid, a, pid
                ),
            )

        x = self.root.winfo_rootx() + (self._s(10) if side == "away" else self._s(132))
        y = self.root.winfo_rooty() + self.h - self._s(3)
        menu.tk_popup(x, y)

    def _select_player(self, game_id: str, abbr: str, player_id: str):
        self.selected_player[(game_id, abbr)] = player_id
        self._render_current_game()

    # -------------------- 右键菜单 & 实时状态点 --------------------
    def _open_context_menu(self, event):
        self._destroy_active_menu()
        menu = self._create_dark_menu()
        self._active_menu = menu
        menu.add_command(label="立即刷新", command=self._wake_poll_now)

        top_label = "✓ 窗口置顶" if self.always_on_top else "   窗口置顶"
        menu.add_command(label=top_label, command=self._toggle_topmost)

        alpha_menu = self._create_dark_menu(parent=menu)
        for pct in (100, 96, 85, 70):
            val = pct / 100.0
            mark = "✓ " if abs(self.alpha - val) < 0.03 else "   "
            alpha_menu.add_command(label=f"{mark}{pct}%", command=lambda v=val: self._set_alpha(v))
        menu.add_cascade(label="透明度", menu=alpha_menu)

        menu.add_separator()
        menu.add_command(label="退出", command=self._quit)
        menu.tk_popup(event.x_root, event.y_root)

    def _toggle_topmost(self):
        self.always_on_top = not self.always_on_top
        self.root.attributes("-topmost", self.always_on_top)
        self._save_config()

    def _set_alpha(self, val: float):
        self.alpha = val
        self.root.attributes("-alpha", self.alpha)
        self._save_config()

    def _animate_live_dot(self):
        if self._stop_event.is_set():
            return
        game = self._get_current_game()
        if game and game.state == "in":
            self._live_blink = not self._live_blink
            color = TEXT_LIVE_DOT if self._live_blink else "#1F6E3D"
            self.canvas.itemconfig(self.live_dot_id, fill=color)
        else:
            self.canvas.itemconfig(self.live_dot_id, fill=BG_CARD)
        self.root.after(900, self._animate_live_dot)

    def _quit(self):
        self._stop_event.set()
        self._wake_event.set()
        self._destroy_active_menu()
        self._save_config()
        self.root.destroy()


def _acquire_single_instance_mutex():
    """Windows 单实例互斥锁，避免重复双击启动多个重叠窗口。"""
    try:
        mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\NBADesktopPet_SingleInstance")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return None
        return mutex
    except Exception:
        return True


def _bring_existing_to_front():
    """若已有实例运行，将其窗口置前显示，避免双击时无任何反应。"""
    try:
        user32 = ctypes.windll.user32
        hwnd = user32.FindWindowW(None, "NBA_Desktop_Pet")
        if hwnd:
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
            user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x0001 | 0x0002)  # HWND_TOPMOST | NOSIZE | NOMOVE
            user32.SetForegroundWindow(hwnd)
    except Exception:
        pass


def main():
    mutex = _acquire_single_instance_mutex()
    if mutex is None:
        _bring_existing_to_front()
        return
    root = tk.Tk()
    NBADesktopPet(root)
    root.mainloop()


if __name__ == "__main__":
    main()
