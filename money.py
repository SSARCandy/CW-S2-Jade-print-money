"""讀右下角「商店」上面的金幣數字。

先用金幣圖示定位，再辨識圖示右邊的數字（位數變多、版面位移時也跟得上）。
"""
from pathlib import Path

import cv2

import win

HERE = Path(__file__).resolve().parent
REGION_COIN = (1530, 875, 200, 240)  # 金幣圖示可能出現的範圍 (x, y, w, h)；畫面比 16:9 高時它會往下移，所以範圍留高一點
DIGITS_RIGHT = 1735                  # 數字最右邊不會超過這裡
COIN_THRESHOLD = 0.8


class MoneyReader:
    def __init__(self):
        # easyocr 很大，載入約 20 秒，所以只在真的要讀金額時才 import
        import easyocr
        self.ocr = easyocr.Reader(["en"], gpu=False, verbose=False)
        self.coin = win.read_image(HERE / "templates" / "coin.png")

    def digits_image(self, frame):
        """回傳金幣圖示右邊那一小塊（只有數字）；找不到圖示回傳 None。"""
        x, y, w, h = REGION_COIN
        result = cv2.matchTemplate(frame[y:y + h, x:x + w], self.coin, cv2.TM_CCOEFF_NORMED)
        _, score, _, loc = cv2.minMaxLoc(result)
        if score < COIN_THRESHOLD:
            return None
        ch, cw = self.coin.shape[:2]
        left, top = x + loc[0] + cw + 3, y + loc[1] - 4
        return frame[top:top + ch + 8, left:DIGITS_RIGHT]

    def read(self, frame):
        """回傳金幣數（int）；看不到或讀不出來回傳 None。"""
        crop = self.digits_image(frame)
        if crop is None or crop.size == 0:
            return None
        big = cv2.resize(crop, None, fx=3, fy=3, interpolation=cv2.INTER_CUBIC)
        found = [(box[0][0], text) for box, text, conf in self.ocr.readtext(big, allowlist="0123456789") if conf >= 0.3]
        text = "".join(text for _, text in sorted(found))
        return int(text) if text.isdigit() and len(text) <= 5 else None
