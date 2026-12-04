"""貨幣戰爭：用冶金爐把道具欄裡的星徽重骰成目標組合。

做法：把右上角的「冶金爐」拖到一個星徽上，那個星徽會隨機變成另一種。
腳本每一輪重新看一次整個道具欄（重骰後星徽會換位置），數出每種星徽有幾個，
然後挑一個「多出來的」（不在目標裡的種類，或某種已經超過目標數量的）去重骰，
直到目標湊齊、或沒有多出來的星徽為止。冶金爐用完會自己去黑市買（招牌商品，一個 1 金幣）。目標裡已經夠數的星徽不會被動到。

目標數量寫在同一個資料夾的「星徽目標.json」，可以自己改；星徽的種類名稱就是
templates/emblems 資料夾裡的檔名。

用法（有介面的版本是 gui.py / run.bat 的「湊星徽」按鈕）：
  python emblem.py             開始重骰（會要求系統管理員權限）
  python emblem.py check       只印出腳本現在在道具欄看到哪些星徽，不動滑鼠
  python emblem.py check 圖檔   改成檢查存好的截圖
  python emblem.py --max 5     最多重骰 5 次就停

執行中：F8 暫停/繼續，F9 結束。
"""
import argparse
import json
import sys
import time
from collections import Counter, namedtuple

import cv2
import numpy as np

import jade
import win

HERE = jade.HERE
TARGET_FILE = HERE / "星徽目標.json"
DEFAULT_TARGET = {
    "仙舟艦隊": 4, "奇獸花園": 4, "星間旅人": 4, "開拓銀軌": 4, "千星商會": 3, "星核獵手": 4,
    "小小巨人": 3, "夢境交織": 3, "黃金大飯店": 3, "反擊": 1, "能量": 1, "治療": 1, "守護": 1,
}
OTHER = "其他"                              # 認不出是哪一種目標星徽的，都算這個

# ---- 位置與範圍（1920x1080）----
REGION_GRID = (560, 200, 1350, 510)        # 道具欄的格子區（星徽只會在這裡；道具變多時會往左長）
REGION_TOP_ROW = (560, 115, 1350, 110)     # 道具欄最上面那一排（冶金爐在這裡）
PARK = jade.OUTSIDE_SHOP                    # 拖完之後滑鼠停到這個空地（貼下緣），免得擋住道具欄

RING_THRESHOLD = 0.70                      # 「這一格是星徽」的門檻（比對所有星徽共通的金色圓框）
KIND_THRESHOLD = 0.75                      # 「是這一種星徽」的門檻（同種實測 0.89 以上，不同種 0.5 以下）
FURNACE_THRESHOLD = 0.85                   # 道具欄裡的冶金爐
SHOP_FURNACE_THRESHOLD = 0.85              # 黑市招牌商品裡的冶金爐（2560x1600 實測 0.985）
RING_SIZE, RING_INNER, RING_OUTER = 60, 20, 28   # 金色圓框：範本邊長、內半徑、外半徑
REGION_SIGNATURE = (1320, 180, 230, 270)   # 黑市最右邊「招牌商品」那一格（16:9 的位置；實際跟著面板移）
FURNACE_BATCH = 20                         # 冶金爐用完時，一趟去黑市買幾個（一個 1 金幣）
BUY_GAP = 0.35                             # 連續買的時候，每點一下之後等多久
CHANGE_TIMEOUT = 4.0                       # 拖完冶金爐後最多等幾秒看星徽有沒有變
SETTLE = 0.25                              # 星徽變了之後，再等多久確認畫面穩定（重新排序的動畫）

CELL_CHANGED = 25                          # 一格中間那一小塊平均差這麼多（0~255）就算「這格的星徽換了」
CELL_STILL = 6                             # 連續兩張畫面每一格都差不到這麼多，就算「畫面沒在動」

Emblem = namedtuple("Emblem", "kind score x y")


def patches(frame, emblems):
    """每個星徽中間那一小塊疊成一個陣列，拿來比「有沒有哪一格變了」。"""
    return np.stack([frame[e.y - 13:e.y + 14, e.x - 13:e.x + 14] for e in emblems]).astype(np.int16)


def differs(a, b):
    """兩組小塊裡，差最多的那一格平均差多少。"""
    return float(np.abs(a - b).mean(axis=(1, 2, 3)).max())


def load_target():
    """讀目標數量；檔案不存在就先寫一份預設的。"""
    if not TARGET_FILE.exists():
        TARGET_FILE.write_text(json.dumps(DEFAULT_TARGET, ensure_ascii=False, indent=2), encoding="utf-8")
    target = json.loads(TARGET_FILE.read_text(encoding="utf-8-sig"))
    return {name: int(count) for name, count in target.items() if int(count) > 0}


def ring_mask():
    """金色圓框那一圈的遮罩：只比這一圈，就不會被中間的圖案和底色影響。"""
    half = RING_SIZE / 2 - 0.5
    yy, xx = np.mgrid[0:RING_SIZE, 0:RING_SIZE]
    radius = np.hypot(xx - half, yy - half)
    return ((radius >= RING_INNER) & (radius <= RING_OUTER)).astype(np.uint8) * 255


class Scanner:
    """從一張遊戲畫面裡找出所有星徽和冶金爐。"""

    def __init__(self):
        folder = HERE / "templates"
        self.ring = win.read_image(folder / "emblem_ring.png")
        self.mask = cv2.merge([ring_mask()] * 3)
        self.furnace_tmpl = win.read_image(folder / "furnace.png")
        self.shop_furnace_tmpl = win.read_image(folder / "shop_furnace.png")   # 黑市招牌商品裡的冶金爐
        self.kinds = {path.stem: win.read_image(path) for path in sorted((folder / "emblems").glob("*.png"))}

    def emblems(self, frame, region=None):
        """回傳畫面上所有星徽 [Emblem(種類, 相似度, x, y)]，照位置排序。"""
        # 畫面比 16:9 高的時候（2560x1600）道具欄會多一兩列，找的範圍跟著加高
        x0, y0, w, h = region or jade.grow(REGION_GRID, frame.shape[0] - jade.REF_H)
        area = frame[y0:y0 + h, x0:x0 + w]
        result = cv2.matchTemplate(area, self.ring, cv2.TM_CCOEFF_NORMED, mask=self.mask)
        result = np.nan_to_num(result, nan=0.0, posinf=0.0, neginf=0.0)
        found = []
        while True:
            _, score, _, (px, py) = cv2.minMaxLoc(result)
            if score < RING_THRESHOLD:
                break
            cx, cy = x0 + px + RING_SIZE // 2, y0 + py + RING_SIZE // 2
            found.append((cx, cy))
            # 把這一格附近的分數清掉，免得同一個星徽被找到兩次
            result[max(0, py - 40):py + 40, max(0, px - 40):px + 40] = 0
        return sorted((self.classify(frame, cx, cy) for cx, cy in found), key=lambda e: (e.x, e.y))

    def classify(self, frame, cx, cy):
        """看 (cx, cy) 這個星徽中間的圖案是哪一種。"""
        cell = frame[cy - 20:cy + 20, cx - 20:cx + 20]
        best, best_score = OTHER, 0.0
        for name, tmpl in self.kinds.items():
            score = float(cv2.matchTemplate(cell, tmpl, cv2.TM_CCOEFF_NORMED).max())
            if score > best_score:
                best, best_score = name, score
        if best_score < KIND_THRESHOLD:
            best = OTHER
        return Emblem(best, best_score, cx, cy)

    def furnace(self, frame):
        """回傳冶金爐圖示的位置；找不到（用完了）回傳 None。"""
        score, x, y = jade.match(frame, self.furnace_tmpl, REGION_TOP_ROW)   # 貼上緣，最多往下移十幾點，範圍已經留了
        return (x, y) if score >= FURNACE_THRESHOLD else None


def plan(emblems, target):
    """回傳 (多出來可以重骰的星徽, 還缺的 {種類: 數量})。"""
    excess, seen = [], Counter()
    for emblem in emblems:
        seen[emblem.kind] += 1
        if seen[emblem.kind] > target.get(emblem.kind, 0):
            excess.append(emblem)
    missing = {name: count - seen[name] for name, count in target.items() if seen[name] < count}
    # 先骰認不出來的，再骰超過數量的
    excess.sort(key=lambda e: e.kind != OTHER)
    return excess, missing


def describe(emblems, target):
    counts = Counter(e.kind for e in emblems)
    parts = [f"{name} {counts.get(name, 0)}/{count}" for name, count in target.items()]
    extra = [f"{name} {count}" for name, count in counts.items() if name not in target]
    return "　".join(parts) + ("　｜　目標以外：" + "、".join(extra) if extra else "")


class EmblemBot(jade.Bot):
    def __init__(self, max_rerolls=0, on_log=print, on_status=None, stop_event=None, trace=False):
        super().__init__(on_log=on_log, on_status=None, stop_event=stop_event)
        self.on_emblem_status = on_status
        self.goal = load_target()
        self.scanner = Scanner()
        self.max_rerolls = max_rerolls
        self.rerolls = 0
        self.cached = None           # reroll() 最後那次掃描的結果，留給下一輪用
        self.trace = trace           # 測試用：把重骰後每一張畫面存到 debug/emblem-trace
        unknown = [name for name in self.goal if name not in self.scanner.kinds]
        if unknown:
            raise jade.Stop(f"「星徽目標.json」裡有腳本不認得的星徽：{'、'.join(unknown)}"
                            f"（認得的：{'、'.join(self.scanner.kinds)}）")

    def report(self, emblems):
        if self.on_emblem_status:
            counts = Counter(e.kind for e in emblems)
            have = sum(min(counts.get(name, 0), count) for name, count in self.goal.items())
            self.on_emblem_status({"have": have, "want": sum(self.goal.values()), "rerolls": self.rerolls,
                                   "emblems": len(emblems)})

    def scan(self, near=None):
        """看一次畫面，回傳 (畫面, 星徽清單)；不是備戰畫面時星徽清單是 None。

        near：上一次看到的星徽清單。有給的話只找它們那一帶（往外多留一格），比找整個道具欄快好幾倍。
        """
        screen = self.look()
        if not screen.on_board:
            return screen, None
        region = None
        if near:
            full = jade.grow(REGION_GRID, screen.frame.shape[0] - jade.REF_H)
            left = max(full[0], min(e.x for e in near) - 130)
            top = max(full[1], min(e.y for e in near) - 130)
            right = min(full[0] + full[2], max(e.x for e in near) + 130)
            bottom = min(full[1] + full[3], max(e.y for e in near) + 130)
            region = (left, top, right - left, bottom - top)
        return screen, self.scanner.emblems(screen.frame, region)

    def reroll(self, screen, emblems, pick):
        """把冶金爐拖到 pick 上，等它變成別的；回傳是否成功。

        不能只比「每種有幾個」：非目標的星徽常常骰成另一種非目標的，數量看起來沒變。
        所以改成盯著每個星徽中間那一小塊：先等到有一格跟原本不一樣，再等畫面不再動，
        最後確認「還是跟原本不一樣」（中途的發光特效會讓畫面暫時變、然後變回來，不能算）。
        """
        furnace = self.scanner.furnace(screen.frame)
        if not furnace:
            raise jade.Stop("道具欄最上面那排找不到冶金爐（用完了？）。")
        before = patches(screen.frame, emblems)
        start = time.time()
        self.game.drag(*furnace, pick.x, pick.y)
        self.game.move(*self.at(PARK, "bottom"))
        previous, still_since, shots = None, None, 0
        while time.time() - start < CHANGE_TIMEOUT:
            self.sleep(jade.POLL)
            screen = self.look()
            if self.trace and shots < 40:
                shots += 1
                win.write_image(HERE / "debug" / "emblem-trace" / f"{self.rerolls:03d}-{shots:02d}-"
                                f"{time.time() - start:.2f}.png", screen.frame)
            if not screen.on_board:
                previous, still_since = None, None
                continue
            now = patches(screen.frame, emblems)
            moving = previous is None or differs(previous, now) >= CELL_STILL
            previous = now
            if moving or differs(before, now) < CELL_CHANGED:
                still_since = None
                continue
            still_since = still_since or time.time()
            if time.time() - still_since < SETTLE:
                continue
            screen, result = self.scan(near=emblems)
            if result is None:
                continue
            self.cached = (screen, result)   # 下一輪直接用這次看到的，不用再掃一次
            gained = list((Counter(e.kind for e in result) - Counter(e.kind for e in emblems)).elements())
            self.rerolls += 1
            self.log(f"第 {self.rerolls} 次：{pick.kind} → {gained[0] if gained else '其他（另一種）'}")
            self.done("reroll", start)
            self.report(result)
            return True
        return False

    def buy_furnaces(self):
        """冶金爐用完了：開黑市，連點招牌商品的冶金爐 FURNACE_BATCH 下，再關掉。回傳道具欄裡有沒有冶金爐了。"""
        self.open_shop()
        screen = self.look()
        score, x, y = jade.match(screen.frame, self.scanner.shop_furnace_tmpl,
                                 jade.shift(REGION_SIGNATURE, screen.dy_shop))
        if not screen.shop_open or score < SHOP_FURNACE_THRESHOLD:
            if screen.shop_open:
                self.close_shop(expect_projector=False)
            self.fail(screen, "no-shop-furnace", f"冶金爐用完了，而黑市的招牌商品現在不是冶金爐（相似度 {score:.2f}），沒辦法自己買。")
        clicks = 0
        for _ in range(FURNACE_BATCH):
            self.game.click(x, y)
            clicks += 1
            self.sleep(BUY_GAP)
            screen = self.look()
            if self.trace:
                win.write_image(HERE / "debug" / "emblem-trace" / f"buy-{clicks:02d}.png", screen.frame)
            if not screen.shop_open:
                break
        if screen.shop_open:
            self.close_shop(expect_projector=False)
        found = self.wait_for(lambda s: s.on_board and self.scanner.furnace(s.frame), timeout=3.0)
        self.log(f"冶金爐用完了，去黑市點了 {clicks} 下招牌商品的冶金爐。")
        return bool(found)

    def run(self):
        self.log(f"開始湊星徽。目標：{'、'.join(f'{k}×{v}' for k, v in self.goal.items())}")
        try:
            self.game.focus()
        except win.NotForeground:
            pass
        unknown_since, tidied, failures = None, False, 0
        while True:
            self.sleep(jade.POLL)
            self.wait_foreground()
            try:
                screen, emblems = self.cached or self.scan()
                self.cached = None
                if emblems is None and screen.shop_open:
                    self.close_shop(expect_projector=False)   # 黑市開著：先關掉才看得到整個道具欄
                    continue
                if emblems is None:
                    unknown_since = unknown_since or time.time()
                    if time.time() - unknown_since > 8:
                        self.fail(screen, "emblem-unknown-screen",
                                  "畫面不是備戰畫面，超過 8 秒，先停下來。（黑市或角色商店開著的話請先關掉）")
                    continue
                unknown_since = None
                if not tidied:
                    tidied = True
                    self.game.click(*self.at(PARK, "bottom"))   # 關掉可能開著的說明小視窗
                    self.sleep(0.4)
                    continue
                excess, missing = plan(emblems, self.goal)
                self.report(emblems)
                if not self.rerolls and not failures:
                    self.log(f"道具欄有 {len(emblems)} 個星徽：{describe(emblems, self.goal)}")
                if not missing:
                    raise jade.Stop("目標星徽全部湊齊了！")
                if not excess:
                    lack = "、".join(f"{name}×{count}" for name, count in missing.items())
                    raise jade.Stop(f"手上的星徽都已經在目標裡了，沒有可以重骰的。還缺：{lack}（要再拿到更多星徽）")
                if self.max_rerolls and self.rerolls >= self.max_rerolls:
                    raise jade.Stop(f"已經重骰 {self.rerolls} 次（指定的上限）。")
                if not self.scanner.furnace(screen.frame):
                    if not self.buy_furnaces():
                        raise jade.Stop("冶金爐用完了，去黑市也沒買到（金幣不夠？）。")
                    continue
                if self.reroll(screen, emblems, excess[0]):
                    failures = 0
                    continue
                failures += 1
                self.retries += 1
                self.log(f"（冶金爐拖到星徽上沒有反應，重試第 {failures} 次）")
                if failures >= 3:
                    self.fail(self.look(), "reroll-failed", "冶金爐拖到星徽上，但星徽沒有變。")
            except win.NotForeground:
                continue

    def summary(self):
        return f"總計：重骰 {self.rerolls} 次、重試 {self.retries} 次。"


def main():
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(description="貨幣戰爭：用冶金爐把星徽重骰成目標組合")
    parser.add_argument("command", nargs="?", default="run", choices=["run", "check"])
    parser.add_argument("image", nargs="?", help="check 用：改成檢查這張存好的截圖")
    parser.add_argument("--max", type=int, default=0, help="最多重骰幾次（預設 0 = 不限）")
    args = parser.parse_args()

    if args.command == "check":
        frame = win.read_image(args.image) if args.image else win.Game(jade.TITLE).capture()
        if frame.shape[1] != win.REF_W:
            frame = cv2.resize(frame, (win.REF_W, round(frame.shape[0] * win.REF_W / frame.shape[1])),
                               interpolation=cv2.INTER_AREA)
        scanner, target = Scanner(), load_target()
        emblems = scanner.emblems(frame)
        for emblem in emblems:
            print(f"  ({emblem.x}, {emblem.y}) {emblem.kind}（{emblem.score:.2f}）")
        excess, missing = plan(emblems, target)
        print(f"星徽 {len(emblems)} 個：{describe(emblems, target)}")
        print(f"可以重骰的：{len(excess)} 個　還缺：{missing}")
        print(f"冶金爐：{scanner.furnace(frame)}")
        return

    jade.ensure_admin(__file__)
    bot = None
    try:
        bot = EmblemBot(max_rerolls=args.max)
        bot.run()
    except (jade.Stop, win.WindowGone) as stop:
        message = f"停止：{stop}"
        bot.log(message) if bot else print(message)
    except KeyboardInterrupt:
        pass
    if bot:
        bot.log(bot.summary())
    input("按 Enter 關閉視窗…")


if __name__ == "__main__":
    main()
