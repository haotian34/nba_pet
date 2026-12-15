"""NBA 实时比分极简桌宠（每秒刷新 · 单连接低内存 · 比分 + 两队球员得分下拉切换）"""

import ctypes
import json
import os
import threading
import time
import tkinter as tk
from typing import Dict, List, Optional, Tuple

from nba_api_client import GameInfo, NBADataClient, PlayerStat

# Windows 高分屏 DPI 适配，保证小字清晰不发虚
try:
    ctypes.windll.shcore.SetProcessDpiAwareness(1)
except Exception:
    pass

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(APP_DIR, "config.json")

# 极简深色主题配色
BG_OUTER = "#16181F"
BORDER_OUTER = "#2B3040"
BG_SCOREBOX = "#212531"
BORDER_SCOREBOX = "#313749"
BG_PILL = "#1B1F2A"
BG_PILL_HOVER = "#282E3F"
TEXT_PRIMARY = "#F3F5F9"
TEXT_LEAD = "#FFB74D"
TEXT_MUTED = "#8E96A8"
TEXT_LIVE = "#4ADE80"
TEXT_ACCENT = "#FF8A3D"
FONT_FAMILY = "Microsoft YaHei UI"

REFRESH_INTERVAL_SEC = 1.0  # 每 1 秒刷新一次


class NBADesktopPet:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.overrideredirect(True)
        self.root.configure(bg=BORDER_OUTER)

        self.config = self._load_config()
        self.always_on_top = bool(self.config.get("topmost", True))
        self.alpha = float(self.config.get("alpha", 0.94))
        self.root.attributes("-topmost", self.always_on_top)
        self.root.attributes("-alpha", self.alpha)

        # 数据状态（按当日 game_id 自动清理，避免内存堆积）
        self.games: List[GameInfo] = []
        self.current_game_idx: int = 0
        self.current_game_id: Optional[str] = None
        self.players_cache: Dict[str, Dict[str, List[PlayerStat]]] = {}
        self.selected_player: Dict[Tuple[str, str], str] = {}

        # 单一后台线程 + 唤醒事件，避免每秒创建新线程
        self._stop_event = threading.Event()
        self._wake_event = threading.Event()
        self._state_lock = threading.Lock()
        self._active_menu: Optional[tk.Menu] = None
        self._pet_phase = 0

        # 拖拽状态
        self._drag_x = 0
        self._drag_y = 0

        self._build_ui()
        self._restore_position()

        # 启动唯一后台轮询线程 & 桌宠呼吸微动画
        self._poll_thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._poll_thread.start()
        self._animate_pet()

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
        self.root.update_idletasks()
        w = self.root.winfo_reqwidth()
        h = self.root.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()

        # 默认放在屏幕右上角醒目位置，避免被任务栏遮挡
        x = self.config.get("x", sw - w - 36)
        y = self.config.get("y", 60)
        x = max(0, min(x, sw - w))
        y = max(0, min(y, sh - h))
        self.root.geometry(f"+{x}+{y}")

    # -------------------- 构建极简 UI --------------------
    def _build_ui(self):
        self.card = tk.Frame(self.root, bg=BG_OUTER, padx=8, pady=6)
        self.card.pack(fill="both", expand=True, padx=1, pady=1)

        # 1) 顶部极细控制栏：🏀桌宠图标 + < 比赛状态/切换 > + ×
        top_bar = tk.Frame(self.card, bg=BG_OUTER)
        top_bar.pack(fill="x", pady=(0, 4))

        self.pet_lbl = tk.Label(
            top_bar,
            text="🏀",
            bg=BG_OUTER,
            fg=TEXT_ACCENT,
            font=(FONT_FAMILY, 8),
            cursor="fleur",
        )
        self.pet_lbl.pack(side="left", padx=(0, 2))

        self.prev_btn = tk.Label(
            top_bar,
            text="‹",
            bg=BG_OUTER,
            fg=TEXT_MUTED,
            font=(FONT_FAMILY, 10, "bold"),
            cursor="hand2",
            padx=3,
        )
        self.prev_btn.pack(side="left")
        self.prev_btn.bind("<Button-1>", lambda e: self._switch_game(-1))
        self._bind_hover(self.prev_btn, BG_OUTER, TEXT_MUTED, BG_OUTER, TEXT_PRIMARY)

        self.status_lbl = tk.Label(
            top_bar,
            text="加载中...",
            bg=BG_OUTER,
            fg=TEXT_MUTED,
            font=(FONT_FAMILY, 8),
            cursor="hand2",
            padx=2,
        )
        self.status_lbl.pack(side="left", expand=True)
        self.status_lbl.bind("<Button-1>", self._open_game_menu)
        self.status_lbl.bind("<Enter>", lambda e: self.status_lbl.config(fg=TEXT_PRIMARY))
        self.status_lbl.bind("<Leave>", lambda e: self._restore_status_color())

        self.next_btn = tk.Label(
            top_bar,
            text="›",
            bg=BG_OUTER,
            fg=TEXT_MUTED,
            font=(FONT_FAMILY, 10, "bold"),
            cursor="hand2",
            padx=3,
        )
        self.next_btn.pack(side="left")
        self.next_btn.bind("<Button-1>", lambda e: self._switch_game(1))
        self._bind_hover(self.next_btn, BG_OUTER, TEXT_MUTED, BG_OUTER, TEXT_PRIMARY)

        self.close_btn = tk.Label(
            top_bar,
            text="×",
            bg=BG_OUTER,
            fg=TEXT_MUTED,
            font=(FONT_FAMILY, 9),
            cursor="hand2",
            padx=2,
        )
        self.close_btn.pack(side="right", padx=(2, 0))
        self.close_btn.bind("<Button-1>", lambda e: self._quit())
        self._bind_hover(self.close_btn, BG_OUTER, TEXT_MUTED, BG_OUTER, "#F87171")

        # 2) 中间比分小框
        score_border = tk.Frame(self.card, bg=BORDER_SCOREBOX, padx=1, pady=1)
        score_border.pack(fill="x")

        self.score_box = tk.Frame(score_border, bg=BG_SCOREBOX, padx=8, pady=5)
        self.score_box.pack(fill="x")
        self.score_box.columnconfigure(0, weight=1, uniform="team")
        self.score_box.columnconfigure(1, weight=0)
        self.score_box.columnconfigure(2, weight=1, uniform="team")

        # 客队（左）
        away_frame = tk.Frame(self.score_box, bg=BG_SCOREBOX)
        away_frame.grid(row=0, column=0, sticky="ew")

        self.away_name_lbl = tk.Label(
            away_frame,
            text="---",
            bg=BG_SCOREBOX,
            fg=TEXT_PRIMARY,
            font=(FONT_FAMILY, 9, "bold"),
            anchor="w",
        )
        self.away_name_lbl.pack(side="left")

        self.away_score_lbl = tk.Label(
            away_frame,
            text="-",
            bg=BG_SCOREBOX,
            fg=TEXT_PRIMARY,
            font=(FONT_FAMILY, 12, "bold"),
            anchor="e",
        )
        self.away_score_lbl.pack(side="right", padx=(4, 0))

        # 中间冒号
        self.colon_lbl = tk.Label(
            self.score_box,
            text=":",
            bg=BG_SCOREBOX,
            fg=TEXT_MUTED,
            font=(FONT_FAMILY, 11, "bold"),
            padx=6,
        )
        self.colon_lbl.grid(row=0, column=1)

        # 主队（右）
        home_frame = tk.Frame(self.score_box, bg=BG_SCOREBOX)
        home_frame.grid(row=0, column=2, sticky="ew")

        self.home_score_lbl = tk.Label(
            home_frame,
            text="-",
            bg=BG_SCOREBOX,
            fg=TEXT_PRIMARY,
            font=(FONT_FAMILY, 12, "bold"),
            anchor="w",
        )
        self.home_score_lbl.pack(side="left", padx=(0, 4))

        self.home_name_lbl = tk.Label(
            home_frame,
            text="---",
            bg=BG_SCOREBOX,
            fg=TEXT_PRIMARY,
            font=(FONT_FAMILY, 9, "bold"),
            anchor="e",
        )
        self.home_name_lbl.pack(side="right")

        # 3) 底部小字：两队各自一名球员得分 + 下拉切换
        player_row = tk.Frame(self.card, bg=BG_OUTER)
        player_row.pack(fill="x", pady=(5, 0))
        player_row.columnconfigure(0, weight=1, uniform="pcol")
        player_row.columnconfigure(1, weight=1, uniform="pcol")

        self.away_player_btn = tk.Label(
            player_row,
            text="-- ▾",
            bg=BG_PILL,
            fg=TEXT_PRIMARY,
            font=(FONT_FAMILY, 8),
            cursor="hand2",
            padx=5,
            pady=2,
            width=14,
            anchor="center",
        )
        self.away_player_btn.grid(row=0, column=0, sticky="ew", padx=(0, 3))
        self.away_player_btn.bind("<Button-1>", lambda e: self._open_player_menu("away", e))
        self._bind_hover(self.away_player_btn, BG_PILL, TEXT_PRIMARY, BG_PILL_HOVER, TEXT_PRIMARY)

        self.home_player_btn = tk.Label(
            player_row,
            text="-- ▾",
            bg=BG_PILL,
            fg=TEXT_PRIMARY,
            font=(FONT_FAMILY, 8),
            cursor="hand2",
            padx=5,
            pady=2,
            width=14,
            anchor="center",
        )
        self.home_player_btn.grid(row=0, column=1, sticky="ew", padx=(3, 0))
        self.home_player_btn.bind("<Button-1>", lambda e: self._open_player_menu("home", e))
        self._bind_hover(self.home_player_btn, BG_PILL, TEXT_PRIMARY, BG_PILL_HOVER, TEXT_PRIMARY)

        # 绑定拖拽与右键菜单
        draggable_widgets = [
            self.card,
            top_bar,
            self.pet_lbl,
            score_border,
            self.score_box,
            away_frame,
            home_frame,
            self.away_name_lbl,
            self.away_score_lbl,
            self.colon_lbl,
            self.home_score_lbl,
            self.home_name_lbl,
            player_row,
        ]
        for w in draggable_widgets:
            w.bind("<ButtonPress-1>", self._start_drag)
            w.bind("<B1-Motion>", self._on_drag)
            w.bind("<ButtonRelease-1>", self._end_drag)

        self.root.bind("<Button-3>", self._open_context_menu)

    def _bind_hover(self, widget, bg_normal, fg_normal, bg_hover, fg_hover):
        widget.bind("<Enter>", lambda e: widget.config(bg=bg_hover, fg=fg_hover))
        widget.bind("<Leave>", lambda e: widget.config(bg=bg_normal, fg=fg_normal))

    def _restore_status_color(self):
        game = self._get_current_game()
        fg = TEXT_LIVE if (game and game.state == "in") else TEXT_MUTED
        self.status_lbl.config(fg=fg)

    # -------------------- 拖拽逻辑 --------------------
    def _start_drag(self, event):
        self._drag_x = event.x_root - self.root.winfo_x()
        self._drag_y = event.y_root - self.root.winfo_y()

    def _on_drag(self, event):
        x = event.x_root - self._drag_x
        y = event.y_root - self._drag_y
        self.root.geometry(f"+{x}+{y}")

    def _end_drag(self, _event):
        self._save_config()

    # -------------------- 单线程每秒轮询（低内存、不叠加请求） --------------------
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
                    if selected_game and selected_game.state != "pre":
                        players_map = client.fetch_game_players(selected_game)

                    if not self._stop_event.is_set():
                        self.root.after(
                            0,
                            lambda g=games, sg=selected_game, pm=players_map: self._on_refresh_done(
                                g, sg, pm, None
                            ),
                        )
                except Exception as exc:
                    if not self._stop_event.is_set():
                        err_msg = str(exc)
                        self.root.after(
                            0, lambda m=err_msg: self._on_refresh_done(None, None, None, m)
                        )

                elapsed = time.monotonic() - t0
                wait_sec = max(0.2, REFRESH_INTERVAL_SEC - elapsed)
                # 等待到下一秒，如果用户切了比赛则立刻唤醒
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
        error: Optional[str],
    ):
        if self._stop_event.is_set():
            return
        if error:
            if not self.games:
                self._set_label(self.status_lbl, "网络异常 · 点击重试", "#F87171")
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
            self._set_label(self.status_lbl, "今日暂无比赛", TEXT_MUTED)
            self._set_label(self.away_name_lbl, "---", TEXT_PRIMARY)
            self._set_label(self.home_name_lbl, "---", TEXT_PRIMARY)
            self._set_label(self.away_score_lbl, "-", TEXT_PRIMARY)
            self._set_label(self.home_score_lbl, "-", TEXT_PRIMARY)
            self._set_label(self.away_player_btn, "-- ▾", TEXT_MUTED)
            self._set_label(self.home_player_btn, "-- ▾", TEXT_MUTED)
            return

        if selected_game:
            with self._state_lock:
                # 若用户在拉取期间手动切了别的比赛，不覆盖用户的选择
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

    @staticmethod
    def _set_label(lbl: tk.Label, text: str, fg: Optional[str] = None):
        """仅在文本或颜色变化时才更新 Tk 控件，减少重绘开销。"""
        if lbl.cget("text") != text:
            lbl.config(text=text)
        if fg is not None and lbl.cget("fg") != fg:
            lbl.config(fg=fg)

    def _get_current_game(self) -> Optional[GameInfo]:
        if not self.games or self.current_game_idx >= len(self.games):
            return None
        return self.games[self.current_game_idx]

    def _render_current_game(self):
        game = self._get_current_game()
        if not game:
            return

        total = len(self.games)
        idx_str = f"{self.current_game_idx + 1}/{total}"
        status_fg = TEXT_LIVE if game.state == "in" else TEXT_MUTED
        self._set_label(self.status_lbl, f"{game.status_text} · {idx_str}", status_fg)

        self._set_label(self.away_name_lbl, game.away.name_cn, TEXT_PRIMARY)
        self._set_label(self.home_name_lbl, game.home.name_cn, TEXT_PRIMARY)

        if game.state == "pre":
            self._set_label(self.away_score_lbl, "-", TEXT_MUTED)
            self._set_label(self.home_score_lbl, "-", TEXT_MUTED)
        else:
            away_fg = TEXT_LEAD if game.away.score > game.home.score else TEXT_PRIMARY
            home_fg = TEXT_LEAD if game.home.score > game.away.score else TEXT_PRIMARY
            self._set_label(self.away_score_lbl, str(game.away.score), away_fg)
            self._set_label(self.home_score_lbl, str(game.home.score), home_fg)

        self._render_player_pill("away", game)
        self._render_player_pill("home", game)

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

    def _render_player_pill(self, side: str, game: GameInfo):
        btn = self.away_player_btn if side == "away" else self.home_player_btn
        if game.state == "pre":
            self._set_label(btn, "未开赛 ▾", TEXT_MUTED)
            return

        player = self._get_active_player(game, side)
        if not player:
            self._set_label(btn, "加载中 ▾", TEXT_MUTED)
            return

        name = player.name
        if len(name) > 7:
            name = name[:6] + "…"
        self._set_label(btn, f"{name}：{player.points}分 ▾", TEXT_PRIMARY)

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
            bg=BG_SCOREBOX,
            fg=TEXT_PRIMARY,
            activebackground="#353C52",
            activeforeground=TEXT_LEAD,
            bd=0,
            font=(FONT_FAMILY, 8),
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

    def _open_player_menu(self, side: str, _event):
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
            if p.dnp:
                label = f"{prefix}{p.name}（未出场）"
            else:
                label = f"{prefix}{p.name}：{p.points}分"
            menu.add_command(
                label=label,
                command=lambda gid=game.game_id, a=abbr, pid=p.player_id: self._select_player(
                    gid, a, pid
                ),
            )

        btn = self.away_player_btn if side == "away" else self.home_player_btn
        x = btn.winfo_rootx()
        y = btn.winfo_rooty() + btn.winfo_height()
        menu.tk_popup(x, y)

    def _select_player(self, game_id: str, abbr: str, player_id: str):
        self.selected_player[(game_id, abbr)] = player_id
        self._render_current_game()

    # -------------------- 右键菜单 & 桌宠微动画 --------------------
    def _open_context_menu(self, event):
        self._destroy_active_menu()
        menu = self._create_dark_menu()
        self._active_menu = menu
        menu.add_command(label="立即刷新", command=self._wake_poll_now)

        top_label = "✓ 窗口置顶" if self.always_on_top else "   窗口置顶"
        menu.add_command(label=top_label, command=self._toggle_topmost)

        alpha_menu = self._create_dark_menu(parent=menu)
        for pct in (100, 94, 82, 68):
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

    def _animate_pet(self):
        if self._stop_event.is_set():
            return
        game = self._get_current_game()
        if game and game.state == "in":
            colors = (TEXT_ACCENT, "#FFB74D", "#FFD180", "#FFB74D")
            self.pet_lbl.config(fg=colors[self._pet_phase % len(colors)])
            self._pet_phase += 1
        else:
            self.pet_lbl.config(fg=TEXT_MUTED)
        self.root.after(900, self._animate_pet)

    def _quit(self):
        self._stop_event.set()
        self._wake_event.set()
        self._destroy_active_menu()
        self._save_config()
        self.root.destroy()


def main():
    root = tk.Tk()
    NBADesktopPet(root)
    root.mainloop()


if __name__ == "__main__":
    main()
