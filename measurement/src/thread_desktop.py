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
        root.title("Thread Guide | 스레드 추천")
        root.geometry("780x760")
        root.minsize(620, 660)
        root.configure(bg="#edf3f6")
        style = ttk.Style(root)
        style.theme_use("clam")
        family = "맑은 고딕" if platform.system() == "Windows" else "Helvetica"
        style.configure("TFrame", background="#edf3f6")
        style.configure("TLabel", background="#edf3f6", foreground="#183346", font=(family, 11))
        style.configure("Title.TLabel", font=(family, 24, "bold"))
        style.configure("Result.TLabel", font=(family, 30, "bold"), foreground="#176478")
        style.configure("TButton", font=(family, 11), padding=(14, 10))
        self.family = family
        self.frame = ttk.Frame(root, padding=28)
        self.frame.pack(fill="both", expand=True)
        self.show_notice()

    def clear(self):
        for widget in self.frame.winfo_children():
            widget.destroy()

    def label(self, text, **kw):
        widget = ttk.Label(self.frame, text=text, wraplength=550, justify="left", **kw)
        widget.pack(anchor="w", pady=(0, 14))
        return widget

    def show_notice(self):
        self.session.reset()
        self.clear()
        self.label("P-PROJECT8 / THREAD GUIDE")
        self.label("CPU 정보 사용 안내", style="Title.TLabel")
        self.label(NOTICE)
        self.auto_button = ttk.Button(self.frame, text="자동으로 읽기", command=lambda: self.show_calculator("auto"))
        self.auto_button.pack(fill="x", pady=8)
        self.manual_button = ttk.Button(self.frame, text="직접 입력하기", command=lambda: self.show_calculator("manual"))
        self.manual_button.pack(fill="x", pady=8)
        self.auto_button.focus_set()

    def show_calculator(self, mode):
        hardware = self.session.choose(mode)
        self.clear()
        self.label("스레드 추천", style="Title.TLabel")
        if mode == "auto" and not hardware["supported"]:
            self.label("자동 탐지를 사용할 수 없습니다.")
            self.label(hardware["reason"])
            ttk.Button(self.frame, text="직접 입력하기", command=lambda: self.show_calculator("manual")).pack(fill="x", pady=8)
            ttk.Button(self.frame, text="처음으로", command=self.show_notice).pack(fill="x", pady=8)
            return
        text = hardware["model"] if mode == "auto" else "사용자 입력 구성 · 실제 기기 정보는 읽지 않습니다."
        if mode == "auto" and hardware.get('system') == 'Darwin':
            text += " · Intel 경험식 적용 (Mac 성능 미검증)"
        self.label(text)
        self.fields = {}
        row = ttk.Frame(self.frame)
        row.pack(fill="x", pady=(0, 14))
        for index, (key, title) in enumerate((("p", "물리 P코어"), ("e", "물리 E코어"), ("h", "추가 HT"))):
            cell = ttk.Frame(row)
            cell.grid(row=0, column=index, sticky="ew", padx=(0, 12))
            row.columnconfigure(index, weight=1)
            ttk.Label(cell, text=title).pack(anchor="w")
            value = str(hardware[key]) if mode == "auto" else ""
            variable = tk.StringVar(value=value)
            entry = ttk.Entry(cell, textvariable=variable, width=12, font=(self.family, 12))
            entry.pack(fill="x", pady=6)
            if mode == "auto":
                entry.configure(state="readonly")
            self.fields[key] = variable
        self.label("추가 HT는 첫 스레드를 제외한 논리 CPU 수입니다. 0 이상 P코어 수 이하로 입력하세요.")
        ttk.Label(self.frame, text="원하는 성능 비율 (50~100%)").pack(anchor="w")
        self.q = tk.StringVar(value="90")
        ttk.Entry(self.frame, textvariable=self.q, width=12, font=(self.family, 12)).pack(anchor="w", pady=8)
        self.calculate_button = ttk.Button(self.frame, text="추천 계산", command=self.calculate)
        self.calculate_button.pack(anchor="w", pady=4)
        self.answer = tk.StringVar()
        self.detail = tk.StringVar()
        ttk.Label(self.frame, textvariable=self.answer, style="Result.TLabel").pack(anchor="w", pady=8)
        ttk.Label(self.frame, textvariable=self.detail, wraplength=550, justify="left").pack(anchor="w")
        self.label("입력 512 / 출력 128의 경험식입니다. 다른 CPU는 추정값이며, 실제 성능과 목표 비율 이상을 보장하지 않습니다.")
        ttk.Button(self.frame, text="처음으로 / 입력 방식 변경", command=self.show_notice).pack(anchor="w", pady=8)
        if mode == "auto":
            self.calculate()

    def calculate(self):
        self.answer.set("")
        self.detail.set("")
        try:
            result = self.session.calculate(*(self.fields[k].get() for k in ("p", "e", "h")), self.q.get())
            self.answer.set(f"{result['threads']}스레드")
            c = result["configuration"]
            source = "자동 탐지한 구성" if result["input_source"] == "auto" else "직접 입력한 구성 (실장비 검증 안 함)"
            self.detail.set(f"{source}\nP {c['p']} + E {c['e']} + 추가 HT {c['h']}\n"
                            f"입력 {result['requested_percent']:g}% / 예상 {result['estimated_percent']:.1f}%\n"
                            f"반올림 전 {result['continuous']:.2f}스레드\n" +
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
