"""외부 통신과 측정이 없는 데스크톱 추천 앱."""
import platform
import sys
try:
    import tkinter as tk
    from tkinter import ttk
except ImportError:
    tk = ttk = None

from thread_hardware import detect_hardware
from thread_recommend import recommend

NOTICE = ("자동으로 읽기를 선택하면 이 기기의 CPU 모델, 물리 P코어와 E코어 수, "
          "추가 하이퍼스레드 수를 읽습니다.\n\n"
          "정보는 이 창의 추천 계산에만 사용합니다. 파일로 저장하거나 외부로 전송하지 않습니다. "
          "벤치마크 실행과 시스템 설정 변경도 하지 않습니다.\n\n"
          "정보를 읽고 싶지 않으면 직접 입력하기를 선택하세요. "
          "선택은 저장하지 않으며 앱을 다시 실행하면 이 안내를 보여줍니다.")


class Session:
    def __init__(self, detector=detect_hardware):
        self.detector = detector
        self.reset()

    def reset(self):
        self.mode = None
        self.hardware = None

    def choose(self, mode):
        if mode not in ("auto", "manual"):
            raise ValueError("입력 방식을 선택하세요.")
        self.reset()
        self.mode = mode
        if mode == "auto":
            self.hardware = self.detector()
        return self.hardware

    def calculate(self, p, e, h, q):
        if self.mode is None:
            raise ValueError("정보 사용 방식을 먼저 선택하세요.")
        if self.mode == "auto":
            if not self.hardware or not self.hardware["supported"]:
                raise ValueError("자동 탐지가 실패했습니다. 직접 입력하기를 선택하세요.")
            counts = [self.hardware[k] for k in ("p", "e", "h")]
        else:
            try:
                counts = [int(value) for value in (p, e, h)]
            except (ValueError, TypeError):
                raise ValueError("코어 수는 정수로 입력하세요.") from None
        try:
            ratio = float(q)
        except (ValueError, TypeError):
            raise ValueError("성능 비율은 숫자로 입력하세요.") from None
        return {**recommend(*counts, ratio), "input_source": self.mode}


class DesktopApp:
    def __init__(self, root, session=None):
        self.root = root
        self.session = session if session is not None else Session()
        self.family = "맑은 고딕" if platform.system() == "Windows" else "Helvetica"
        root.title("Thread Guide | 스레드 추천")
        root.geometry("920x700")
        root.minsize(860, 680)
        root.configure(bg="#fafafa")
        style = ttk.Style(root)
        style.theme_use("clam")
        style.configure("TEntry", padding=8, fieldbackground="#ffffff", foreground="#171717",
                        bordercolor="#d4d4d4", lightcolor="#d4d4d4", darkcolor="#d4d4d4")
        style.map("TEntry", fieldbackground=[("readonly", "#fafafa")])
        self.frame = tk.Frame(root, bg="#fafafa", padx=28, pady=22)
        self.frame.pack(fill="both", expand=True)
        self.show_notice()

    def clear(self):
        for widget in self.frame.winfo_children():
            widget.destroy()

    def text(self, parent, text=None, size=11, bold=False, muted=False, **kwargs):
        return tk.Label(parent, text=text, bg=parent.cget("bg"),
                        fg="#666666" if muted else "#171717",
                        font=(self.family, size, "bold" if bold else "normal"),
                        justify="left", anchor="w", **kwargs)

    def button(self, parent, text, command, primary=False):
        return tk.Button(parent, text=text, command=command,
                         font=(self.family, 11, "bold"), padx=18, pady=10,
                         bg="#171717" if primary else "#ffffff",
                         fg="#ffffff" if primary else "#171717",
                         activebackground="#333333" if primary else "#f2f2f2",
                         activeforeground="#ffffff" if primary else "#171717",
                         relief="flat", borderwidth=0, highlightthickness=1,
                         highlightbackground="#171717" if primary else "#d4d4d4",
                         cursor="hand2", takefocus=True)

    def card(self, parent):
        return tk.Frame(parent, bg="#ffffff", highlightbackground="#ebebeb",
                        highlightthickness=1, padx=20, pady=16)

    def header(self, subtitle):
        row = tk.Frame(self.frame, bg="#fafafa")
        row.pack(fill="x", pady=(0, 18))
        self.text(row, "▲  THREAD GUIDE", size=13, bold=True).pack(side="left")
        self.text(row, "P-PROJECT8", size=9, muted=True).pack(side="right")
        self.text(self.frame, subtitle, size=23, bold=True).pack(anchor="w", pady=(0, 16))

    def show_notice(self):
        self.session.reset()
        self.clear()
        self.header("내 CPU에 맞는 스레드 찾기")
        panel = self.card(self.frame)
        panel.pack(fill="x", pady=(4, 20))
        self.text(panel, "시작하기 전에", size=16, bold=True).pack(anchor="w", pady=(0, 12))
        self.text(panel, "CPU 정보 사용 안내", size=11, bold=True).pack(anchor="w", pady=(0, 8))
        self.text(panel, NOTICE, wraplength=750, muted=True).pack(fill="x")
        actions = tk.Frame(panel, bg="#ffffff")
        actions.pack(fill="x", pady=(22, 4))
        self.auto_button = self.button(actions, "자동으로 읽기  →", lambda: self.show_calculator("auto"), True)
        self.auto_button.pack(side="left", padx=(0, 12))
        self.manual_button = self.button(actions, "직접 입력하기", lambda: self.show_calculator("manual"))
        self.manual_button.pack(side="left")
        self.text(self.frame, "기기 안에서 계산 · 외부 전송 없음 · 실제 측정 없음", size=10, muted=True).pack(anchor="w")
        self.auto_button.focus_set()

    def show_calculator(self, mode):
        hardware = self.session.choose(mode)
        self.clear()
        self.header("스레드 추천")
        if mode == "auto" and not hardware["supported"]:
            panel = self.card(self.frame)
            panel.pack(fill="x")
            self.text(panel, "자동 탐지를 사용할 수 없습니다.", size=16, bold=True).pack(anchor="w")
            self.text(panel, hardware["reason"], wraplength=750, muted=True).pack(anchor="w", pady=14)
            self.button(panel, "직접 입력하기", lambda: self.show_calculator("manual"), True).pack(anchor="w")
            self.button(self.frame, "처음으로", self.show_notice).pack(anchor="w", pady=16)
            return
        cpu = self.card(self.frame)
        cpu.pack(fill="x", pady=(0, 16))
        heading = tk.Frame(cpu, bg="#ffffff")
        heading.pack(fill="x")
        self.text(heading, "01  CPU 정보", size=12, bold=True).pack(side="left")
        self.text(heading, "자동 탐지" if mode == "auto" else "직접 입력", size=10, muted=True).pack(side="right")
        model = hardware["model"] if mode == "auto" else "실제 기기 정보는 읽지 않습니다. CPU 구성을 입력하세요."
        if mode == "auto" and hardware.get("system") == "Darwin":
            model += " · Intel 경험식 적용 (Mac 성능 미검증)"
        self.text(cpu, model, muted=True, wraplength=750).pack(anchor="w", pady=(6, 10))
        row = tk.Frame(cpu, bg="#ffffff")
        row.pack(fill="x")
        self.fields = {}
        for index, (key, title) in enumerate((("p", "물리 P코어"), ("e", "물리 E코어"), ("h", "추가 HT"))):
            row.columnconfigure(index, weight=1, uniform="counts")
            cell = tk.Frame(row, bg="#ffffff")
            cell.grid(row=0, column=index, sticky="ew", padx=(0, 12 if index < 2 else 0))
            self.text(cell, title, size=10, muted=True).pack(anchor="w", pady=(0, 4))
            variable = tk.StringVar(value=str(hardware[key]) if mode == "auto" else "")
            entry = ttk.Entry(cell, textvariable=variable, width=8, font=(self.family, 13))
            entry.pack(fill="x")
            if mode == "auto":
                entry.configure(state="readonly")
            self.fields[key] = variable
        self.text(cpu, "추가 HT: 첫 스레드를 제외한 논리 CPU 수 · 0 이상 P코어 수 이하", size=9, muted=True).pack(anchor="w", pady=(9, 0))
        columns = tk.Frame(self.frame, bg="#fafafa")
        columns.pack(fill="both", expand=True)
        columns.columnconfigure(0, weight=4, uniform="panels")
        columns.columnconfigure(1, weight=6, uniform="panels")
        columns.rowconfigure(0, weight=1)
        inputs = self.card(columns)
        inputs.grid(row=0, column=0, sticky="nsew", padx=(0, 14))
        results = self.card(columns)
        results.grid(row=0, column=1, sticky="nsew")
        self.text(inputs, "02  성능 비율 입력", size=12, bold=True).pack(anchor="w")
        self.text(inputs, "최고 성능 대비 원하는 비율", size=10, muted=True).pack(anchor="w", pady=(16, 8))
        self.q = tk.StringVar(value="90")
        qrow = tk.Frame(inputs, bg="#ffffff")
        qrow.pack(fill="x")
        self.q_entry = ttk.Entry(qrow, textvariable=self.q, width=7, font=(self.family, 19))
        self.q_entry.pack(side="left")
        self.q_entry.bind("<Return>", lambda event: self.calculate())
        self.q_entry.bind("<KP_Enter>", lambda event: self.calculate())
        self.text(qrow, "%", size=16, muted=True).pack(side="left", padx=8)
        self.text(inputs, "50~100% 범위로 입력하세요.", size=9, muted=True).pack(anchor="w", pady=(7, 14))
        self.calculate_button = self.button(inputs, "추천 계산  →", self.calculate, True)
        self.calculate_button.pack(fill="x")
        self.text(results, "03  추천 결과", size=12, bold=True).pack(anchor="w")
        self.answer = tk.StringVar()
        self.detail = tk.StringVar()
        self.text(results, textvariable=self.answer, size=34, bold=True).pack(anchor="w", pady=(8, 6))
        self.text(results, textvariable=self.detail, size=10, wraplength=420).pack(anchor="w")
        footer = tk.Frame(self.frame, bg="#fafafa")
        footer.pack(fill="x", pady=(14, 0))
        self.text(footer, "입력 512 / 출력 128의 경험식입니다. 다른 CPU는 추정값이며 실제 성능과 목표 이상을 보장하지 않습니다.", size=9, muted=True, wraplength=800).pack(anchor="w")
        self.button(footer, "← 입력 방식 변경", self.show_notice).pack(anchor="w", pady=(8, 0))
        if mode == "auto":
            self.calculate()
        else:
            self.answer.set("—")
            self.detail.set("CPU 구성과 성능 비율을 입력한 뒤 계산하세요.")

    def calculate(self):
        self.answer.set("")
        self.detail.set("")
        try:
            result = self.session.calculate(*(self.fields[k].get() for k in ("p", "e", "h")), self.q.get())
            self.answer.set(f"{result['threads']}스레드")
            c = result["configuration"]
            source = "자동 탐지한 구성" if result["input_source"] == "auto" else "직접 입력한 구성 (실장비 검증 안 함)"
            self.detail.set(f"P코어 {c['p']} + E코어 {c['e']} + 추가 HT {c['h']}\n\n"
                            f"입력 비율   {result['requested_percent']:g}%     예상 비율   {result['estimated_percent']:.1f}%\n"
                            f"반올림 전   {result['continuous']:.2f}스레드 · {source}\n\n" +
                            ("반올림으로 예상 비율이 입력 비율보다 낮습니다." if result["below_target"] else "근사식 기반 예상값입니다."))
        except ValueError as exc:
            self.detail.set(str(exc))


def main():
    if tk is None:
        raise RuntimeError("데스크톱 창을 실행하려면 Tk가 포함된 Python이 필요합니다.")
    root = tk.Tk()
    if sys.argv[1:] == ['--smoke-test']:
        root.withdraw()
        def forbidden_read():
            raise AssertionError('선택 전 CPU 읽기')
        app = DesktopApp(root, Session(forbidden_read))
        app.manual_button.invoke()
        for key, value in [('p', '4'), ('e', '8'), ('h', '4')]:
            app.fields[key].set(value)
        app.calculate_button.invoke()
        root.update_idletasks()
        if app.answer.get() != '10스레드':
            raise AssertionError('패키지 계산 검증 실패')
        root.destroy()
        return
    DesktopApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
