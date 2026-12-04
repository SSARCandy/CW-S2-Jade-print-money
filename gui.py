"""完美投影儀印錢：設定介面。設定要刷到多少金幣，按開始。

  pythonw gui.py                        開介面（會要求系統管理員權限）
  pythonw gui.py --target 500           預設目標改成 500
  pythonw gui.py --target 80 --autostart  開啟後直接開始
"""
import argparse
import os
import queue
import sys
import threading
import traceback

# 用 pythonw 執行時沒有主控台，補一個假的，免得有東西想 print 就當掉
if sys.stdout is None:
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")

import tkinter as tk
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText

import jade
import win

DEFAULT_TARGET = 300


class App:
    def __init__(self, root, target, autostart, fast=False, slot=4):
        self.root = root
        self.events = queue.Queue()   # 工作執行緒 → 介面
        self.stop_event = threading.Event()
        self.worker = None

        root.title("完美投影儀印錢")
        root.geometry("+40+40")       # 靠左上角，不擋右下角的金幣數字
        root.resizable(False, False)
        frame = ttk.Frame(root, padding=14)
        frame.grid()

        top = ttk.Frame(frame)
        top.grid(row=0, column=0, columnspan=3, sticky="w")
        goal = ttk.Frame(top)
        goal.grid(row=0, column=0, sticky="w")
        ttk.Label(goal, text="刷到多少金幣就停：").grid(row=0, column=0)
        self.target = tk.StringVar(value=str(target))
        self.target_box = ttk.Spinbox(goal, from_=0, to=99999, increment=50, width=8, textvariable=self.target)
        self.target_box.grid(row=0, column=1)
        ttk.Label(goal, text="（0 = 不停）").grid(row=0, column=2, padx=(6, 0))
        ttk.Label(goal, text="複製場上第").grid(row=0, column=3, padx=(18, 0))
        self.slot = tk.StringVar(value=str(slot))
        self.slot_box = ttk.Spinbox(goal, from_=1, to=4, width=3, textvariable=self.slot, state="readonly")
        self.slot_box.grid(row=0, column=4)
        ttk.Label(goal, text="格").grid(row=0, column=5)
        self.fast = tk.BooleanVar(value=fast)
        self.fast_box = ttk.Checkbutton(top, variable=self.fast,
                                        text="更快的滑鼠（實驗性；漏動作兩次會自動換回穩定速度）")
        self.fast_box.grid(row=1, column=0, sticky="w", pady=(6, 0))

        buttons = ttk.Frame(frame)
        buttons.grid(row=1, column=0, columnspan=3, sticky="w", pady=(10, 6))
        self.start_button = ttk.Button(buttons, text="開始刷錢", command=self.start)
        self.start_button.grid(row=0, column=0)
        self.emblem_button = ttk.Button(buttons, text="湊星徽", command=lambda: self.start(emblems=True))
        self.emblem_button.grid(row=0, column=1, padx=(8, 0))
        self.stop_button = ttk.Button(buttons, text="停止", command=self.stop, state="disabled")
        self.stop_button.grid(row=0, column=2, padx=(8, 0))

        self.money_text = tk.StringVar(value="目前金幣：—")
        ttk.Label(frame, textvariable=self.money_text, font=("Microsoft JhengHei UI", 16, "bold")).grid(
            row=2, column=0, columnspan=3, sticky="w")
        self.count_text = tk.StringVar(value="購買 0 次　用掉投影儀 0 個　賣出 0 隻")
        ttk.Label(frame, textvariable=self.count_text).grid(row=3, column=0, columnspan=3, sticky="w")
        self.state_text = tk.StringVar(value="還沒開始。請先讓遊戲停在備戰畫面。")
        if not jade.ctypes.windll.shell32.IsUserAnAdmin():
            self.state_text.set("注意：現在不是系統管理員權限，滑鼠點不到遊戲（只能看介面）。")
        state_label = ttk.Label(frame, textvariable=self.state_text, foreground="#0a5")
        state_label.grid(row=4, column=0, columnspan=3, sticky="w", pady=(6, 6))

        self.log_box = ScrolledText(frame, width=58, height=12, state="disabled", font=("Consolas", 9))
        self.log_box.grid(row=5, column=0, columnspan=3)
        hint_label = ttk.Label(frame, foreground="#666", justify="left",
                               text="F8 暫停/繼續　　F9 停止\n"
                                    "切到別的視窗會自動暫停，切回遊戲就繼續。\n"
                                    "刷錢：底下那排的角色會全部被賣掉；複製的是場上區域你選的那一格的角色。\n"
                                    "湊星徽：用冶金爐重骰多出來的星徽；目標數量寫在「星徽目標.json」。")
        hint_label.grid(row=6, column=0, columnspan=3, sticky="w", pady=(8, 0))
        root.update_idletasks()
        state_label["wraplength"] = hint_label["wraplength"] = self.log_box.winfo_reqwidth()

        root.protocol("WM_DELETE_WINDOW", self.close)
        root.after(100, self.pump)
        if autostart:
            root.after(300, self.start)

    # ---- 按鈕 ----

    def set_running(self, running):
        idle = "disabled" if running else "normal"
        for widget in (self.start_button, self.emblem_button, self.target_box, self.fast_box):
            widget["state"] = idle
        self.slot_box["state"] = "disabled" if running else "readonly"
        self.stop_button["state"] = "normal" if running else "disabled"

    def start(self, emblems=False):
        try:
            target = int(self.target.get())
            if target < 0:
                raise ValueError
        except ValueError:
            self.state_text.set("目標金幣請填 0 以上的整數。")
            return
        self.stop_event.clear()
        self.set_running(True)
        self.state_text.set("湊星徽中…" if emblems else "刷錢中…")
        self.worker = threading.Thread(target=self.work, daemon=True,
                                       args=(target, self.fast.get(), emblems, int(self.slot.get())))
        self.worker.start()

    def stop(self):
        self.stop_event.set()
        self.state_text.set("停止中…")

    def close(self):
        self.stop_event.set()
        self.root.destroy()

    # ---- 工作執行緒 ----

    def work(self, target, fast, emblems, slot):
        bot = None
        try:
            if emblems:
                import emblem
                bot = emblem.EmblemBot(stop_event=self.stop_event,
                                       on_log=lambda line: self.events.put(("log", line)),
                                       on_status=lambda status: self.events.put(("emblems", status)))
            else:
                bot = jade.Bot(target=target, fast=fast, slot=slot, stop_event=self.stop_event,
                               on_log=lambda line: self.events.put(("log", line)),
                               on_status=lambda status: self.events.put(("status", status)))
            bot.run()
        except (jade.Stop, win.WindowGone) as stop:
            reason = str(stop)
        except Exception:
            reason = "程式出錯：\n" + traceback.format_exc()
        if bot:
            bot.log(f"停止：{reason}")
            bot.log(bot.summary())
        self.events.put(("done", reason))

    # ---- 介面更新（只能在主執行緒做）----

    def pump(self):
        try:
            while True:
                kind, data = self.events.get_nowait()
                if kind == "log":
                    self.log_box["state"] = "normal"
                    self.log_box.insert("end", data + "\n")
                    self.log_box.see("end")
                    self.log_box["state"] = "disabled"
                elif kind == "status":
                    money = "—" if data["money"] is None else data["money"]
                    goal = f" / {data['target']}" if data["target"] else ""
                    self.money_text.set(f"目前金幣：{money}{goal}")
                    self.count_text.set(f"購買 {data['buys']} 次　用掉投影儀 {data['used']} 個　賣出 {data['sold']} 隻")
                elif kind == "emblems":
                    self.money_text.set(f"星徽：{data['have']} / {data['want']}")
                    self.count_text.set(f"道具欄有 {data['emblems']} 個星徽　重骰 {data['rerolls']} 次")
                elif kind == "done":
                    self.state_text.set(data)
                    self.set_running(False)
                    self.show()
        except queue.Empty:
            pass
        self.root.after(100, self.pump)

    def show(self):
        """停下來時把介面叫到最前面並響一聲。"""
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        self.root.lift()
        self.root.after(500, lambda: self.root.attributes("-topmost", False))
        self.root.bell()


def main():
    parser = argparse.ArgumentParser(description="完美投影儀印錢：設定介面")
    parser.add_argument("--target", type=int, default=DEFAULT_TARGET, help="預設的目標金幣")
    parser.add_argument("--autostart", action="store_true", help="開啟後直接開始")
    parser.add_argument("--fast", action="store_true", help="預設勾選「更快的滑鼠」")
    parser.add_argument("--slot", type=int, default=4, choices=[1, 2, 3, 4], help="預設複製場上區域第幾格的角色")
    parser.add_argument("--no-admin", action="store_true", help="不要求系統管理員權限（只用來看介面）")
    args = parser.parse_args()
    if not args.no_admin:
        jade.ensure_admin(__file__)
    root = tk.Tk()
    App(root, args.target, args.autostart, args.fast, args.slot)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        with open(jade.HERE / "jade.log", "a", encoding="utf-8") as log:
            log.write(traceback.format_exc())
        raise
