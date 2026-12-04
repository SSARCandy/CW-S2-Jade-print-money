"""貨幣戰爭 S2：完美投影儀印錢迴圈。

每一輪看一次遊戲畫面，照下面的順序決定要做什麼，所以從任何一步開始都接得上：
  1. 商店開著 → 有「完美投影儀」就買、買完點外面關掉；沒有就按「重置輪換商品」
  2. 右上角道具欄有完美投影儀 → 拖到場上的角色身上（複製一隻到底下那排）
  3. 底下那排有角色 → 拖到左下角賣掉
  4. 都沒有 → 一輪結束：金幣到目標就停，否則點「黑市主理人」旁的圖示開商店

為了快：
  - 所有等待都是「一看到畫面變了就做下一步」，不用固定秒數
  - 投影儀放下後數量會馬上扣，但複製品要 0.8 秒才出現；所以不等複製品就丟下一個
    （但沒賣掉的複製品最多同時 2 隻：3 隻一樣的會自動合成升星）
  - 場上那隻如果是「複製後直接變成錢」的（例如金色阿哈），底下那排不會出現複製品：
    腳本第一次等 2 秒沒等到就會記住，之後 3 個投影儀連續丟、不賣，丟完直接回商店
  - 重置後翻牌動畫還沒播完，名字就已經看得出來了，沒有「完美投影儀」就直接再按重置
  - 滑鼠每個動作的停留時間在 win.Timing

用法（有介面的版本是 gui.py / run.bat；這裡是命令列）：
  python jade.py --target 300   刷到 300 金幣就停（會要求系統管理員權限，因為遊戲是用管理員執行的）
  python jade.py                不限金額一直刷
  python jade.py check          只印出腳本現在看到什麼，不動滑鼠
  python jade.py shot           存一張腳本看到的畫面到 debug 資料夾

執行中：F8 暫停/繼續，F9 結束。
"""
import argparse
import ctypes
import subprocess
import sys
import time
from pathlib import Path

import cv2

import win

HERE = Path(__file__).resolve().parent
TITLE = "崩壞：星穹鐵道"

# ---- 位置（以 1920x1080 的遊戲畫面為準）----
FIELD_SLOTS = [(742, 405), (885, 405), (1028, 405), (1178, 405)]   # 場上區域的 4 格；要複製哪一格由 Bot(slot=…) 決定
SHOP_BUTTON_OFFSET = (82, 14)  # 從左邊「黑市主理人」四個字的中心，到它右邊圓形按鈕的距離（按鈕位置每次用找圖決定）
RESET_BUTTON = (900, 512)     # 重置輪換商品
OUTSIDE_SHOP = (1480, 785)    # 商店面板外的空地（後台區域下面、出戰按鈕左邊），點了會關商店
SELL_CORNER = (80, 930)       # 左下角，角色拖到這裡放開就賣掉
BENCH_SLOTS = [(round(439 + 124.75 * i), 910) for i in range(9)]  # 底下那排 9 格

# ---- 找圖的範圍 (x, y, w, h)；範圍越小找得越快 ----
REGION_SHOP_TITLE = (900, 40, 260, 70)
REGION_SHOP_GOODS = (520, 170, 760, 270)    # 三格輪換商品（不含右邊的招牌商品）
REGION_SHOP_ICON = (520, 225, 760, 110)     # 三格商品的圖示那一橫條
REGION_SHOP_NAME = (520, 378, 760, 55)      # 三格商品的名字那一橫條
REGION_INVENTORY = (560, 110, 1350, 580)    # 道具欄：道具變多時會一欄一欄往左長，所以範圍要夠寬
REGION_FIGHT = (1650, 700, 270, 100)
REGION_SHOP_LABEL = (1560, 940, 150, 80)    # 右下角金幣下面的「商店」兩個字
REGION_BONDS = (95, 215, 140, 620)          # 左邊羈絆列表的名字那一直條；羈絆變動時「黑市主理人」會換列

# ---- 不同長寬比 ----
# 上面的位置都是在 16:9（1920x1080）量的。視窗比 16:9 高的時候（例如 2560x1600，抓進來是 1920x1200），
# 介面元素各自貼著畫面的上緣、中間或下緣，所以多出來的高度要看是哪一類分別加上去：
#   top    貼上緣（左邊羈絆列表、道具欄）      center 置中（場上區域）
#   bottom 貼下緣（出戰、底下那排、金幣）      shop   黑市面板（跟著它的標題走）
# Screen 每張畫面都會量：貼下緣的量看「出戰」按鈕移了多少，黑市面板看標題移了多少。
REF_H = 1080
FIGHT_Y = 751                 # 16:9 時「出戰」按鈕範本中心的 y
TITLE_Y = 75                  # 16:9 時黑市標題範本中心的 y
TOP_SHARE = 0.1               # 看不到出戰按鈕時的估計：多出來的高度有一成在上面（實測 120 裡的 12）

THRESHOLD = 0.88
BOND_THRESHOLD = 0.70         # 羈絆名字後面的背景會隨位置變，所以門檻放寬一點（實測對的 0.84 以上，不對的 0.3 以下）
TITLE_THRESHOLD = 0.80        # 黑市標題（2560x1600 縮下來實測 0.91；沒開時 0.3）
NAME_THRESHOLD = 0.82         # 商店裡「完美投影儀」的名字（2560x1600 實測 0.93）；圖示另外要過 THRESHOLD，員工投影儀只有 0.46
BENCH_OCCUPIED_STD = 15       # 空格是一片暗色（變化量約 2），有角色時約 60
POLL = 0.005                  # 等畫面變化時，兩次看畫面之間休息幾秒（看一次本身約 0.04 秒）
ACTION_TIMEOUT = 2.5          # 做完動作後最多等幾秒，沒反應就重試

# ---- 遊戲動畫的時間（秒，實測）----
RESET_PEEK = 0.52            # 按下重置後多久，新商品的名字就已經看得出來
RESET_REVEAL = 0.90           # 按下重置後多久，新商品一定完全顯示了
NAME_MAYBE = 0.60             # RESET_PEEK 時名字相似度低於這個 → 確定沒有完美投影儀，直接再重置
OPEN_SETTLE = 0.30            # 商店標題出現後，再等多久面板才滑到定位
COPY_TIME = 2.0               # 投影儀放下後，複製品最慢多久會出現（實測約 0.85）
SELL_WINDOW = 0.30            # 丟完投影儀後這麼短的時間內開始賣，賣完時複製品還沒落地，不會互相干擾
MAX_COPIES = 2                # 同時最多幾隻還沒賣的複製品；3 隻一樣的會自動合成升星，錢就賺不到了
MAX_RESETS = 300              # 連續重置這麼多次都沒出現完美投影儀就停
BUY_PRICE = 9                 # 一次完美投影儀的價錢
MONEY_STEP = 300             # 兩次讀金幣之間最多合理增加多少；超過或變少就當成可能看錯（實測過 118 看成 18）


class Stop(Exception):
    """該停了；訊息就是原因。"""


def load_templates():
    names = ["shop_title", "shop_projector_icon", "shop_projector_name", "inv_projector", "fight_button", "shop_label",
             "bond_label"]
    return {name: win.read_image(HERE / "templates" / f"{name}.png") for name in names}


def match(frame, tmpl, region):
    """在 region 裡找 tmpl，回傳 (相似度, 中心 x, 中心 y)，座標是整張畫面的。"""
    x, y, w, h = region
    result = cv2.matchTemplate(frame[y:y + h, x:x + w], tmpl, cv2.TM_CCOEFF_NORMED)
    _, score, _, loc = cv2.minMaxLoc(result)
    th, tw = tmpl.shape[:2]
    return float(score), x + loc[0] + tw // 2, y + loc[1] + th // 2


def grow(region, extra):
    """把找圖範圍往下加高 extra（畫面比 16:9 高的時候，東西會往下移）。"""
    x, y, w, h = region
    return x, y, w, h + extra


def shift(region, dy):
    x, y, w, h = region
    return x, y + dy, w, h


def find_shop_button(frame, templates):
    """在左邊羈絆列表找「黑市主理人」，回傳 (相似度, 它右邊開商店按鈕的位置)；找不到時位置是 None。"""
    score, x, y = match(frame, templates["bond_label"], grow(REGION_BONDS, frame.shape[0] - REF_H))
    if score < BOND_THRESHOLD:
        return score, None
    return score, (x + SHOP_BUTTON_OFFSET[0], y + SHOP_BUTTON_OFFSET[1])


def count_changed(before, after, pos):
    """道具欄投影儀右下角的數量數字變了沒（pos 是圖示中心）。用掉一個投影儀時它會馬上變。"""
    x, y = pos[0] + 19, pos[1] + 18
    diff = cv2.absdiff(before[y:y + 30, x:x + 30], after[y:y + 30, x:x + 30]).max(axis=2)
    return float((diff > 60).mean()) > 0.04   # 實測：數字變了約 0.11~0.17，沒變是 0


class Screen:
    """一張畫面上，腳本關心的所有東西。inv_hint 是上次看到道具欄投影儀的位置，先看那裡比較快。"""

    def __init__(self, frame, templates, inv_hint=None):
        self.frame = frame
        extra = frame.shape[0] - REF_H     # 畫面比 16:9 多出來的高度（16:9 時是 0）
        self.title_score, _, title_y = match(frame, templates["shop_title"], grow(REGION_SHOP_TITLE, extra))
        self.fight_score, _, fight_y = match(frame, templates["fight_button"], grow(REGION_FIGHT, extra))
        self.label_score, _, _ = match(frame, templates["shop_label"], grow(REGION_SHOP_LABEL, extra))
        self.shop_open = self.title_score >= TITLE_THRESHOLD
        # 各類介面元素往下移了多少（見檔案開頭「不同長寬比」的說明）
        self.dy_bottom = fight_y - FIGHT_Y if self.fight_score >= THRESHOLD else round(extra * (1 - TOP_SHARE))
        self.dy_top = extra - self.dy_bottom
        self.dy_center = extra // 2
        self.dy_shop = title_y - TITLE_Y if self.shop_open else 0
        # 備戰畫面：看得到「出戰」，而且右下角寫的是「商店」（角色商店開著時會變成「收起」，那時不能動）
        self.on_board = min(self.fight_score, self.label_score) >= THRESHOLD and not self.shop_open

        self.icon_score = self.name_score = self.inv_score = 0.0
        self.shop_projector = self.inv_projector = None
        self.bench_std, self.bench = [], []
        if self.shop_open:
            # 商店裡的完美投影儀：圖示和名字都要對上，才不會買到長得很像的「員工投影儀」
            self.icon_score, ix, iy = match(frame, templates["shop_projector_icon"], shift(REGION_SHOP_ICON, self.dy_shop))
            self.name_score, nx, ny = match(frame, templates["shop_projector_name"], shift(REGION_SHOP_NAME, self.dy_shop))
            if self.icon_score >= THRESHOLD and self.name_score >= NAME_THRESHOLD and abs(ix - nx) < 90:
                self.shop_projector = (ix, iy)
        elif self.on_board:
            tmpl = templates["inv_projector"]
            if inv_hint:
                th, tw = tmpl.shape[:2]
                near = (inv_hint[0] - tw // 2 - 8, inv_hint[1] - th // 2 - 8, tw + 16, th + 16)
                self.inv_score, vx, vy = match(frame, tmpl, near)
            if self.inv_score < THRESHOLD:
                self.inv_score, vx, vy = match(frame, tmpl, REGION_INVENTORY)
            if self.inv_score >= THRESHOLD:
                self.inv_projector = (vx, vy)
            top = 870 + self.dy_bottom
            gray = cv2.cvtColor(frame[top:top + 80, 380:1500], cv2.COLOR_BGR2GRAY)
            self.bench_std = [float(gray[:, x - 380 - 35:x - 380 + 35].std()) for x, _ in BENCH_SLOTS]
            self.bench = [i for i, std in enumerate(self.bench_std) if std >= BENCH_OCCUPIED_STD]

    def describe(self):
        state = "商店開著" if self.shop_open else "備戰畫面" if self.on_board else "不認得的畫面"
        return "\n".join([
            f"狀態：{state}（黑市標題 {self.title_score:.2f}，出戰按鈕 {self.fight_score:.2f}，"
            f"「商店」字樣 {self.label_score:.2f}）",
            f"畫面 {self.frame.shape[1]}x{self.frame.shape[0]}，往下移的量：貼上緣 {self.dy_top}、置中 {self.dy_center}、"
            f"貼下緣 {self.dy_bottom}、黑市面板 {self.dy_shop}",
            f"商店的完美投影儀：{self.shop_projector}（圖示 {self.icon_score:.2f}，名字 {self.name_score:.2f}）",
            f"道具欄的完美投影儀：{self.inv_projector}（{self.inv_score:.2f}）",
            f"底下那排有角色的格子：{[i + 1 for i in self.bench]}",
            "  各格畫面變化量：" + " ".join(f"{std:.0f}" for std in self.bench_std),
        ])


class Bot:
    def __init__(self, target=0, max_buys=0, on_log=print, on_status=None, stop_event=None, fast=False, slot=4):
        """target：金幣刷到這個數字就停（0 = 不停）。fast：先用更短的滑鼠停留時間（win.Timing.FAST）。
        on_log / on_status / stop_event 是給介面用的。"""
        self.on_log, self.on_status, self.stop_event = on_log, on_status, stop_event
        self.log_file = open(HERE / "jade.log", "a", encoding="utf-8")
        self.templates = load_templates()
        self.game = win.Game(TITLE)
        self.keys = win.Hotkeys()
        self.target, self.max_buys = target, max_buys
        self.slot = min(max(int(slot), 1), len(FIELD_SLOTS))   # 複製場上區域第幾格的角色
        self.target_pos = FIELD_SLOTS[self.slot - 1]
        self.buys = self.used = self.sold = self.resets = 0
        self.checked_at = -3         # 上次看金幣時 used 是多少（-3：一開始就先看一次）
        self.copies_seen = False     # 這次執行有沒有看過複製品出現在底下那排（看過就不可能是「直接變錢」）
        self.buys_at_read = 0        # 上次採信金幣讀數時 buys 是多少（之後每買一次，金幣可以合理地少 BUY_PRICE）
        self.direct = False          # 場上那隻複製後直接變成錢、不會出現在底下那排（自動偵測）
        self.pending = 0             # 投影儀已經丟出去、但複製品還沒賣掉的數量
        self.pending_since = 0       # 最後一次丟投影儀的時間
        self.inv_pos = None          # 上次看到道具欄投影儀的位置
        self.dy = {"top": 0, "center": 0, "bottom": 0, "shop": 0}   # 畫面比 16:9 高時各類位置要往下加多少（look() 會更新）
        self.retries = 0             # 動作沒反應、重做了幾次（滑鼠停留時間太短時會變多）
        self.perf = {}               # 動作名稱 → 每次從動手到看到結果花了幾秒
        self.fast = fast
        if fast:
            for key, value in win.Timing.FAST.items():
                setattr(self.game.timing, key, value)
        self.money = None
        self.odd_money = None        # 上一次不被採信的金幣讀數
        self.unread = 0              # 連續幾次讀不到金幣
        self.reader = None
        if target:
            import money
            self.log("載入數字辨識（約 20 秒）…")
            self.reader = money.MoneyReader()

    # ---- 基本工具 ----

    def log(self, text):
        line = f"[{time.strftime('%H:%M:%S')}] {text}"
        self.on_log(line)
        self.log_file.write(line + "\n")
        self.log_file.flush()

    def status(self):
        if self.on_status:
            self.on_status({"money": self.money, "target": self.target, "buys": self.buys, "used": self.used,
                            "sold": self.sold})

    def sleep(self, seconds):
        """等待的同時顧熱鍵：F9 結束，F8 暫停到再按一次。"""
        end = time.time() + seconds
        paused = False
        while True:
            if self.stop_event and self.stop_event.is_set():
                raise Stop("你按了停止。")
            for vk in self.keys.pressed():
                if vk == win.VK_F9:
                    raise Stop("你按了 F9。")
                paused = not paused
                self.log("⏸ 已暫停（F8 繼續）" if paused else "▶ 繼續")
            remaining = end - time.time()
            if not paused and remaining <= 0:
                return
            time.sleep(0.03 if paused else min(0.03, max(remaining, 0)))

    def look(self):
        screen = Screen(self.game.capture(), self.templates, self.inv_pos)
        if screen.inv_projector:
            self.inv_pos = screen.inv_projector
        self.dy.update(top=screen.dy_top, center=screen.dy_center, bottom=screen.dy_bottom)
        if screen.shop_open:
            self.dy["shop"] = screen.dy_shop
        return screen

    def at(self, point, anchor):
        """把 16:9 量的位置換成現在畫面上的位置。anchor：top / center / bottom / shop。"""
        return point[0], point[1] + self.dy[anchor]

    def wait_for(self, condition, timeout=ACTION_TIMEOUT):
        """一直看畫面直到 condition(畫面) 成立，回傳那張畫面；逾時回傳 None。"""
        end = time.time() + timeout
        while time.time() < end:
            self.sleep(POLL)
            screen = self.look()
            if condition(screen):
                return screen
        return None

    def attempts(self, name):
        """每個動作最多做 3 次；第 2 次起算重試。用法：for start in self.attempts("賣角色")"""
        for attempt in range(3):
            if attempt:
                self.retries += 1
                self.log(f"（{name}沒反應，重試第 {attempt} 次）")
                if self.fast and self.retries >= 2:
                    self.fast = False
                    self.game.timing = win.Timing()
                    self.log("更快的滑鼠速度會漏動作，換回穩定的速度。")
            yield time.time()

    def done(self, name, start):
        self.perf.setdefault(name, []).append(time.time() - start)

    def fail(self, screen, name, reason):
        path = HERE / "debug" / f"{time.strftime('%Y%m%d-%H%M%S')}-{name}.png"
        win.write_image(path, screen.frame)
        raise Stop(f"{reason}\n  當時的畫面存在 {path}")

    # ---- 各個動作 ----

    def open_shop(self):
        for attempt, start in enumerate(self.attempts("開商店")):
            if attempt:
                # 上一次沒開成，可能是有說明視窗蓋住按鈕：先點一下空地把它關掉
                self.game.click(*self.at(OUTSIDE_SHOP, "bottom"))
                self.sleep(0.4)
            screen = self.look()
            if screen.shop_open:
                return
            _, button = find_shop_button(screen.frame, self.templates)
            if not button:
                self.fail(screen, "no-shop-button", "左邊的羈絆列表找不到「黑市主理人」（羈絆沒啟動，或被別的東西擋住了）。")
            self.game.click(*button)
            if self.wait_for(lambda s: s.shop_open):
                self.sleep(OPEN_SETTLE)
                self.done("open", start)
                return
        self.fail(self.look(), "open-failed", "點了黑市主理人旁邊的按鈕，但商店沒有打開。")

    def reset(self):
        """按重置，回傳看到新商品時的畫面（裡面有沒有完美投影儀由呼叫的人判斷）。"""
        start = time.time()
        self.game.click(*self.at(RESET_BUTTON, "shop"))
        clicked = time.time()
        self.resets += 1
        if self.resets > MAX_RESETS:
            self.fail(self.look(), "reset-stuck", f"連續重置 {MAX_RESETS} 次都沒出現完美投影儀（重置沒生效？）。")
        while True:
            self.sleep(POLL)
            screen = self.look()
            elapsed = time.time() - clicked
            if not screen.shop_open or screen.shop_projector or elapsed >= RESET_REVEAL:
                break
            if elapsed >= RESET_PEEK and screen.name_score < NAME_MAYBE:
                break  # 名字已經看得出來，而且沒有一個像「完美投影儀」
        self.done("reset", start)
        return screen

    def buy(self, screen):
        for start in self.attempts("買投影儀"):
            self.game.click(*screen.shop_projector)
            self.game.move(*self.at(OUTSIDE_SHOP, "bottom"))  # 滑鼠移開，免得卡片的滑鼠特效影響辨識
            if self.wait_for(lambda s: s.shop_open and not s.shop_projector):
                self.buys += 1
                self.log(f"買了完美投影儀（第 {self.buys} 次，這次重置了 {self.resets} 下）")
                self.resets = 0
                self.done("buy", start)
                self.status()
                self.close_shop()
                return
        self.fail(self.look(), "buy-failed", "點了完美投影儀但買不下來（金幣不夠？）。")

    def close_shop(self, expect_projector=True):
        for start in self.attempts("關商店"):
            self.game.click(*self.at(OUTSIDE_SHOP, "bottom"))
            if self.wait_for(lambda s: s.on_board):
                if expect_projector:
                    # 道具欄會比備戰畫面晚 0.9 秒左右才出現，等它出來，免得誤以為沒有投影儀
                    self.wait_for(lambda s: s.inv_projector, timeout=2.0)
                self.done("close", start)
                return
        self.fail(self.look(), "close-failed", "商店關不掉。")

    def use_projector(self, screen):
        """把投影儀拖到角色身上。只等「數量扣掉了」，不等複製品出現。"""
        pos = screen.inv_projector
        for start in self.attempts("用投影儀"):
            self.game.drag(*pos, *self.at(self.target_pos, "center"))
            used = self.wait_for(lambda s: s.on_board and (not s.inv_projector or count_changed(screen.frame, s.frame, pos)),
                                 timeout=1.0)
            if used:
                self.used += 1
                if not self.direct:
                    self.pending += 1
                self.pending_since = time.time()
                self.status()
                self.done("use", start)
                return
            screen = self.look()
            if not screen.inv_projector:
                return  # 投影儀不在原位了：不要再拖，回主迴圈重新判斷畫面
            pos = screen.inv_projector
        self.fail(self.look(), "use-failed", f"投影儀拖到場上區域第 {self.slot} 格沒有反應，請確認場上那格有角色。")

    def sell(self, screen):
        slot, before = screen.bench[0], len(screen.bench)
        for start in self.attempts("賣角色"):
            self.game.drag(*self.at(BENCH_SLOTS[slot], "bottom"), *self.at(SELL_CORNER, "bottom"))
            if self.wait_for(lambda s: s.on_board and len(s.bench) < before):
                self.sold += 1
                self.pending = max(0, self.pending - 1)
                self.log(f"賣掉 1 隻（累計 {self.sold} 隻）")
                self.done("sell", start)
                self.status()
                return
            # 可能其實賣掉了，只是剛好又有新的複製品補進同一格；重新看畫面再說
            screen = self.look()
            if not screen.bench:
                return
            slot, before = screen.bench[0], len(screen.bench)
        self.fail(self.look(), "sell-failed", f"底下第 {slot + 1} 格的角色賣不掉。")

    # ---- 金幣 ----

    def read_money(self, frame):
        """讀金幣並更新 self.money；回傳這次是否讀到可信的數字。

        數字辨識偶爾會看錯（實測過 42 看成 12）。一輪實際只會多 6 塊，所以比上次少、或一下多太多的讀數
        先不採信；要是下一次的讀數跟這個「可疑的」接得上（代表金幣真的變了，例如你中途花了錢），才採信。
        """
        value = self.reader.read(frame)
        if value is None:
            return False

        def follows(previous):
            spent = BUY_PRICE * (self.buys - self.buys_at_read)   # 上次讀數之後買投影儀花掉的
            return -spent <= value - previous <= MONEY_STEP

        if self.money is not None and not follows(self.money):
            odd, self.odd_money = self.odd_money, value
            if odd is None or not follows(odd):
                self.log(f"（金幣讀到 {value}，跟上次的 {self.money} 接不上，這次先不採信）")
                return False
        self.odd_money = None
        self.buys_at_read = self.buys
        if value != self.money:
            self.money = value
            self.status()
        return True

    def check_target(self):
        """一輪結束（投影儀用完、角色賣光）時讀一次金幣，到目標就停。"""
        if not self.reader:
            return
        if not self.read_money(self.game.capture()):
            self.unread += 1
            if self.unread >= 5:
                self.fail(self.look(), "money-unreadable", "一直讀不到右下角的金幣數字，沒辦法判斷是否達到目標。")
            return
        self.unread = 0
        self.log(f"金幣 {self.money}")
        if self.money >= self.target:
            self.sleep(0.3)
            if self.read_money(self.game.capture()) and self.money >= self.target:  # 再讀一次確認
                raise Stop(f"金幣 {self.money}，已達到目標 {self.target}。")

    # ---- 主迴圈 ----

    def wait_foreground(self):
        """遊戲不在最前面時不抓畫面也不動滑鼠，等使用者切回來。"""
        if self.game.is_foreground():
            return
        self.log("遊戲視窗不在最前面，先暫停；切回遊戲就會自動繼續。")
        while not self.game.is_foreground():
            self.sleep(0.3)
        self.log("回到遊戲了，繼續。")
        self.sleep(1.0)

    def step(self, screen):
        if screen.shop_open:
            if self.max_buys < 0:
                self.close_shop(expect_projector=False)
                return
            # 一直重置到出現完美投影儀為止（中途被切走或按 F9 會跳出去）
            while screen.shop_open and not screen.shop_projector:
                screen = self.reset()
            if screen.shop_projector:
                self.buy(screen)
                if self.max_buys and self.buys >= self.max_buys:
                    self.max_buys = -1  # 買夠了：把手上的用完、賣完就停
            return
        since_use = time.time() - self.pending_since
        in_flight = self.pending - len(screen.bench)   # 投影儀丟出去了、複製品還沒出現的數量
        if in_flight > 0 and since_use > COPY_TIME:
            if not screen.bench and not self.direct and not self.copies_seen:
                # 投影儀用掉了，底下那排卻什麼都沒出現：場上那隻是複製後直接變成錢的（例如金色阿哈）
                self.direct = True
                self.log("複製品沒有出現在底下那排（直接變成錢了），之後不等複製品、也不用賣，投影儀連續丟。")
            self.pending, in_flight = len(screen.bench), 0   # 等太久了，當作不會來了
        if self.direct and screen.bench:
            self.direct = False
            self.log("底下那排出現角色了，改回「複製 → 賣掉」的做法。")
        if screen.bench and self.pending:
            self.copies_seen = True
        if screen.inv_projector and self.used - self.checked_at >= 3:
            # 手上投影儀還很多時不會回商店（下面最後那個分支），所以每用掉 3 個就看一次金幣
            self.checked_at = self.used
            self.check_target()
        if screen.inv_projector and (self.direct or (self.pending < MAX_COPIES and len(screen.bench) < MAX_COPIES)):
            self.use_projector(screen)
        elif screen.bench and (in_flight <= 0 or since_use < SELL_WINDOW):
            # 賣的時候不能剛好有複製品落地（格子數會對不上），
            # 所以只在「都落地了」或「剛丟完投影儀、複製品還要一陣子才到」時賣
            self.sell(screen)
        elif self.pending:
            pass  # 等複製品落地
        else:
            self.checked_at = self.used
            self.check_target()
            if self.max_buys < 0:
                raise Stop("已達到指定的購買次數。")
            self.open_shop()

    def run(self):
        goal = f"刷到 {self.target} 金幣為止" if self.target else "不限金額"
        self.log(f"開始（{goal}）。F8 暫停/繼續，F9 結束。")
        try:
            self.game.focus()
        except win.NotForeground:
            pass  # 拉不上來就等使用者自己切過去
        unknown_since = None
        tidied = False
        while True:
            self.sleep(POLL)
            self.wait_foreground()
            screen = self.look()
            if not (screen.shop_open or screen.on_board):
                unknown_since = unknown_since or time.time()
                if time.time() - unknown_since > 8:
                    self.fail(screen, "unknown-screen", "畫面不是備戰畫面也不是黑市商店，超過 8 秒，先停下來。（角色商店開著的話請先收起）")
                continue
            unknown_since = None
            if not tidied and screen.on_board:
                # 開工前先點一下空地：羈絆說明之類的小視窗開著的話會蓋住按鈕和底下那排，先關掉
                tidied = True
                try:
                    self.game.click(*self.at(OUTSIDE_SHOP, "bottom"))
                except win.NotForeground:
                    pass
                self.sleep(0.4)
                continue
            if self.reader and self.money is None and not self.unread:
                self.unread = 0 if self.read_money(screen.frame) else 1  # 一開始先讀一次，介面才有數字
            try:
                self.step(screen)
            except win.NotForeground:
                continue  # 做到一半被切走：回到迴圈開頭等使用者切回來，再重新判斷畫面

    def summary(self):
        return f"總計：買 {self.buys} 次、用掉投影儀 {self.used} 個、賣出 {self.sold} 隻、重試 {self.retries} 次。"


def ensure_admin(script):
    """遊戲是用系統管理員執行的，一般權限送出的滑鼠點擊會被 Windows 擋掉；不是管理員就重開自己。"""
    if ctypes.windll.shell32.IsUserAnAdmin():
        return
    params = subprocess.list2cmdline([str(Path(script).resolve())] + sys.argv[1:])
    code = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(HERE), 1)
    sys.exit(0 if code > 32 else "需要系統管理員權限才能操作遊戲（UAC 被取消了）。")


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="貨幣戰爭 S2 完美投影儀印錢迴圈（有介面的版本請執行 gui.py）")
    parser.add_argument("command", nargs="?", default="run", choices=["run", "check", "shot"])
    parser.add_argument("image", nargs="?", help="check 用：改成檢查這張存好的截圖")
    parser.add_argument("--target", type=int, default=0, help="金幣刷到多少就停（預設 0 = 不停）")
    parser.add_argument("--max-buys", type=int, default=0, help="買幾次投影儀後就停（預設 0 = 不停）")
    parser.add_argument("--fast", action="store_true", help="先用更短的滑鼠停留時間（漏動作會自動換回穩定速度）")
    parser.add_argument("--slot", type=int, default=4, choices=[1, 2, 3, 4], help="複製場上區域第幾格的角色（預設 4）")
    args = parser.parse_args()

    if args.command == "check":
        frame = win.read_image(args.image) if args.image else win.Game(TITLE).capture()
        if frame.shape[1] != win.REF_W:   # 存檔的截圖可能是原始解析度，跟 capture() 一樣等比例縮到寬 1920
            frame = cv2.resize(frame, (win.REF_W, round(frame.shape[0] * win.REF_W / frame.shape[1])),
                               interpolation=cv2.INTER_AREA)
        templates = load_templates()
        print(Screen(frame, templates).describe())
        score, button = find_shop_button(frame, templates)
        print(f"開黑市的按鈕：{button}（「黑市主理人」字樣 {score:.2f}）")
        if args.target:
            import money
            print(f"金幣：{money.MoneyReader().read(frame)}")
        return
    if args.command == "shot":
        path = HERE / "debug" / f"{time.strftime('%Y%m%d-%H%M%S')}-shot.png"
        win.write_image(path, win.Game(TITLE).capture())
        print(f"已存 {path}")
        return

    ensure_admin(__file__)
    bot = None
    try:
        bot = Bot(target=args.target, max_buys=args.max_buys, fast=args.fast, slot=args.slot)
        bot.run()
    except (Stop, win.WindowGone) as stop:
        message = f"停止：{stop}"
        bot.log(message) if bot else print(message)
    except KeyboardInterrupt:
        pass
    if bot:
        bot.log(bot.summary())
    input("按 Enter 關閉視窗…")


if __name__ == "__main__":
    main()
