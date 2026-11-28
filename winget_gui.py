import base64
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
import unicodedata
from tkinter import messagebox, ttk

import customtkinter as ctk
from PIL import Image, ImageDraw, ImageFont

CREATE_NO_WINDOW = 0x08000000


def resource_path(name):
    """Caminho de um arquivo empacotado (funciona no .exe e rodando o .py)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)

# ---------------------------------------------------------------- cores ---
# Tons de cinza com fundo quente, no estilo do tema escuro do Claude
BG = "#262624"        # fundo da janela
FIELD = "#1f1e1d"     # fundo de campos, tabela e log
CARD = "#2d2d2b"      # painéis
BORDER = "#4b4a47"    # bordas
BTN = "#3a3a38"       # botões
BTN_HOVER = "#474745"
SEL = "#55544f"       # linha selecionada
GLOW = "#a8a6a0"      # borda da aba ativa
FG = "#e8e6e1"
MUTED = "#9b9a95"
BAR = "#bdbbb4"       # preenchimento da barra de progresso
TROUGH = "#3a3a38"


# ------------------------------------------------------------- ícones ---
def _icon_font_path():
    fonts = os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts")
    for name in ("segoeicons.ttf", "segmdl2.ttf"):
        p = os.path.join(fonts, name)
        if os.path.exists(p):
            return p
    return None


ICON_FONT = _icon_font_path()


def icon(glyph, size=18, color=FG):
    """Ícone (Segoe Fluent Icons / MDL2) como imagem. None se a fonte não existir."""
    if not ICON_FONT:
        return None
    try:
        s = size * 4
        font = ImageFont.truetype(ICON_FONT, s)
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        ImageDraw.Draw(img).text((s / 2, s / 2), glyph, font=font, fill=color, anchor="mm")
        return ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))
    except Exception:  # noqa: BLE001
        return None


def spinner_frames(n=24, size=26):
    frames = []
    s = size * 4
    for i in range(n):
        img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
        a = i * 360 / n
        ImageDraw.Draw(img).arc((s * .12, s * .12, s * .88, s * .88), start=a, end=a + 270,
                                fill=BAR, width=int(s * .1))
        frames.append(ctk.CTkImage(light_image=img, dark_image=img, size=(size, size)))
    return frames


def idle_ring(size=26):
    s = size * 4
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    ImageDraw.Draw(img).ellipse((s * .12, s * .12, s * .88, s * .88), outline="#55544f",
                                width=int(s * .08))
    return ctk.CTkImage(light_image=img, dark_image=img, size=(size, size))


# ----------------------------------------------------------------- winget ---
def expand(s):
    """Caracteres largos (CJK) ocupam 2 colunas; marca com \\0 para alinhar."""
    return "".join(
        c + ("\0" if unicodedata.east_asian_width(c) in ("W", "F") else "")
        for c in s
    )


def parse_table(text):
    """Converte a tabela de texto do winget em linhas de colunas."""
    lines = text.splitlines()
    sep = None
    for i, line in enumerate(lines):
        t = line.strip()
        if i > 0 and len(t) >= 10 and set(t) == {"-"}:
            sep = i
            break
    if sep is None:
        return []

    header = expand(lines[sep - 1])
    starts = [m.start() for m in re.finditer(r"\S+(?: \S+)*", header)]
    if len(starts) < 3:
        return []
    header_id = header[starts[1]:starts[2]].replace("\0", "").strip()

    rows = []
    for line in lines[sep + 1:]:
        t = line.strip()
        if not t or set(t) == {"-"}:
            continue
        e = expand(line)
        cells = []
        for k, s in enumerate(starts):
            end = starts[k + 1] if k + 1 < len(starts) else len(e)
            cells.append(e[s:end].replace("\0", "").strip())
        pkg_id = cells[1]
        if not pkg_id or " " in pkg_id or pkg_id == header_id:
            continue
        rows.append(cells)
    return rows


def pick(cells, i):
    return cells[i] if len(cells) > i else ""


def capture(args):
    p = subprocess.run(
        ["winget"] + args,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
        creationflags=CREATE_NO_WINDOW,
    )
    return p.stdout


SIZE_RE = re.compile(r"([\d.,]+)\s*(KB|MB|GB)\s*/\s*([\d.,]+)\s*(KB|MB|GB)", re.I)
PCT_RE = re.compile(r"(\d{1,3})\s*%")
UNITS = {"kb": 1, "mb": 1024, "gb": 1024 * 1024}


def parse_progress(s):
    """Extrai a fração (0..1) de linhas de progresso do winget."""
    m = SIZE_RE.search(s)
    if m:
        try:
            done = float(m.group(1).replace(",", ".")) * UNITS[m.group(2).lower()]
            total = float(m.group(3).replace(",", ".")) * UNITS[m.group(4).lower()]
            if total > 0:
                return min(done / total, 1.0)
        except ValueError:
            pass
    m = PCT_RE.search(s)
    if m:
        return min(int(m.group(1)), 100) / 100
    return None


# ------------------------------------------------------- tabela com check ---
class CheckTree(ctk.CTkFrame):
    OFF, ON = "☐", "☑"

    def __init__(self, master, columns, on_double=None):
        super().__init__(master, fg_color=FIELD, border_color=BORDER,
                         border_width=1, corner_radius=10)
        sc = self.winfo_fpixels("1i") / 96
        self.rows = []
        self.checked = set()
        self.on_double = on_double

        names = ["_c"] + [c for c, _ in columns]
        self.tree = ttk.Treeview(self, columns=names, show="headings",
                                 selectmode="extended", style="Dark.Treeview")
        self.tree.heading("_c", text=self.OFF)
        self.tree.column("_c", width=int(52 * sc), minwidth=int(52 * sc),
                         stretch=False, anchor="center")
        for name, width in columns:
            self.tree.heading(name, text=name, anchor="center")
            self.tree.column(name, width=int(width * sc), minwidth=int(60 * sc), anchor="w")

        sb = ctk.CTkScrollbar(self, command=self.tree.yview, fg_color=FIELD,
                              button_color="#4a4a47", button_hover_color="#5e5d59")
        self.tree.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y", padx=(0, 4), pady=8)
        self.tree.pack(side="left", fill="both", expand=True, padx=(8, 0), pady=8)
        self.tree.bind("<Button-1>", self.on_click)
        self.tree.bind("<Double-1>", self.on_dbl)

    def on_click(self, e):
        region = self.tree.identify_region(e.x, e.y)
        col = self.tree.identify_column(e.x)
        if region == "heading" and col == "#1":
            self.toggle_all()
            return "break"
        if region == "cell" and col == "#1":
            iid = self.tree.identify_row(e.y)
            if iid:
                self.toggle(iid)
            return "break"
        return None

    def on_dbl(self, e):
        if (self.on_double and self.tree.identify_region(e.x, e.y) == "cell"
                and self.tree.identify_column(e.x) != "#1"):
            self.on_double()

    def refresh_header(self):
        all_on = bool(self.rows) and len(self.checked) == len(self.rows)
        self.tree.heading("_c", text=self.ON if all_on else self.OFF)

    def toggle(self, iid):
        if iid in self.checked:
            self.checked.discard(iid)
        else:
            self.checked.add(iid)
        self.tree.set(iid, "_c", self.ON if iid in self.checked else self.OFF)
        self.refresh_header()

    def toggle_all(self):
        turn_on = len(self.checked) != len(self.rows)
        self.checked = {str(i) for i in range(len(self.rows))} if turn_on else set()
        for i in range(len(self.rows)):
            self.tree.set(str(i), "_c", self.ON if turn_on else self.OFF)
        self.refresh_header()

    def fill(self, rows):
        self.tree.delete(*self.tree.get_children())
        self.rows = rows
        self.checked = set()
        for i, r in enumerate(rows):
            self.tree.insert("", "end", iid=str(i), values=(self.OFF, *r))
        self.refresh_header()

    def selected(self):
        """Linhas marcadas; se nenhuma estiver marcada, as linhas destacadas."""
        if self.checked:
            return [self.rows[int(i)] for i in sorted(self.checked, key=int)]
        return [self.rows[int(i)] for i in self.tree.selection()]


# -------------------------------------------------------------------- app ---
TABS = (("install", "Instalar", "\ue896"),
        ("uninstall", "Desinstalar", "\ue74d"),
        ("update", "Update", "\ue895"))

COLS = [("Nome", 320), ("ID", 320), ("Versão", 110), ("Origem", 100)]
COLS_UPDATE = [("Nome", 320), ("ID", 320), ("Atual", 110), ("Disponível", 110)]


class App(ctk.CTk):
    def __init__(self):
        ctk.set_appearance_mode("dark")
        try:  # faz o Windows tratar como app próprio (ícone certo na barra de tarefas)
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "ChoCkyTV.WingetManager")
        except Exception:  # noqa: BLE001
            pass
        super().__init__(fg_color=BG)
        self.title("Winget Manager")
        self.geometry("980x880")
        self.minsize(860, 720)

        self.ui_q = queue.Queue()
        self.busy = False
        self.force_admin = False
        self.buttons = []
        self.installed_all = []
        self.installed_dirty = True
        self.updates_dirty = True
        self.indet = False
        self.prog_range = (0.0, 1.0)
        self.spin_i = 0
        self.current_tab = None

        self.admin_var = tk.BooleanVar(value=False)
        self.admin_var.trace_add(
            "write", lambda *a: setattr(self, "force_admin", self.admin_var.get()))
        self.status = tk.StringVar(value="Pronto")
        self.search_count = tk.StringVar()
        self.installed_count = tk.StringVar()
        self.update_count = tk.StringVar()

        self.setup_style()
        self.build()
        self.after(50, self.poll)
        self.after(45, self.animate)
        self.after(150, self.style_titlebar)
        self.after(250, self.set_icon)  # o customtkinter troca o ícone no início
        self.after(300, self.check_winget)

    def set_icon(self):
        try:
            self.iconbitmap(resource_path("icon.ico"))
        except Exception:  # noqa: BLE001
            pass

    # ---------- barra de título escura (Windows 10/11) ----------
    def style_titlebar(self):
        try:
            import ctypes
            self.update_idletasks()
            hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
            dwm = ctypes.windll.dwmapi

            def setattr_(attr, value):
                v = ctypes.c_int(value)
                return dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(v), 4)

            if setattr_(20, 1) != 0:
                setattr_(19, 1)
            setattr_(35, 0x00242626)  # cor da barra = BG (COLORREF 0x00BBGGRR)
            setattr_(36, 0x00E1E6E8)  # cor do texto = FG
        except Exception:  # noqa: BLE001
            pass

    # ---------- infraestrutura ----------
    def poll(self):
        try:
            while True:
                self.ui_q.get_nowait()()
        except queue.Empty:
            pass
        self.after(50, self.poll)

    def ui(self, fn, *args):
        self.ui_q.put(lambda: fn(*args))

    def log(self, text):
        self.ui(self._log, text)

    def _log(self, text):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", text + "\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def set_text(self, text):
        self.status.set(text if len(text) <= 46 else text[:45] + "…")

    def indeterminate(self):
        if self.indet:
            return
        self.indet = True
        self.pbar.configure(mode="indeterminate")
        self.pbar.start()
        self.pct.configure(text="")

    def set_progress(self, frac):
        base, span = self.prog_range
        v = max(0.0, min(1.0, base + frac * span))
        if self.indet:
            self.pbar.stop()
            self.pbar.configure(mode="determinate")
            self.indet = False
        self.pbar.set(v)
        self.pct.configure(text=f"{int(v * 100)}%")

    def begin_item(self, i, n, text):
        self.prog_range = (i / n, 1 / n)
        self.set_text(text)

    def animate(self):
        if self.busy:
            self.spin_i = (self.spin_i + 1) % len(self.spin_frames)
            self.spinner.configure(image=self.spin_frames[self.spin_i])
        self.after(45, self.animate)

    def set_busy(self, busy, status=""):
        self.busy = busy
        for b in self.buttons:
            b.configure(state="disabled" if busy else "normal")
        if busy:
            self.prog_range = (0.0, 1.0)
            self.set_text(status)
            self.indeterminate()
        else:
            self.set_text("Pronto")
            self.pbar.stop()
            self.pbar.configure(mode="determinate")
            self.indet = False
            self.pbar.set(0)
            self.pct.configure(text="")
            self.spinner.configure(image=self.idle_img)

    def run_task(self, status, job, after=None):
        if self.busy:
            return
        self.set_busy(True, status)

        def worker():
            try:
                job()
            except FileNotFoundError:
                self.log("✖ winget não encontrado. Instale o 'App Installer' pela Microsoft Store.")
            except Exception as e:  # noqa: BLE001
                self.log(f"✖ Erro: {e}")
            finally:
                self.ui(self.set_busy, False, "")
                if after:
                    self.ui(after)

        threading.Thread(target=worker, daemon=True).start()

    def stream(self, args):
        p = subprocess.Popen(
            ["winget"] + args,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=CREATE_NO_WINDOW,
        )
        for line in p.stdout:
            s = line.strip()
            if not s or s in "-\\|/":
                continue
            frac = parse_progress(s)
            if frac is not None:
                self.ui(self.set_progress, frac)
            if "█" in s or "▒" in s or SIZE_RE.search(s) or re.fullmatch(r"\d+\s*%", s):
                continue
            self.log(s)
        return p.wait()

    def show_output(self, text):
        for line in text.splitlines():
            s = line.strip()
            if not s or s in "-\\|/" or "█" in s or "▒" in s or SIZE_RE.search(s):
                continue
            self.log(s)

    def ask(self, title, msg):
        """Pergunta ao usuário a partir da thread de trabalho."""
        result = {}
        ev = threading.Event()

        def f():
            result["v"] = messagebox.askyesno(title, msg)
            ev.set()

        self.ui(f)
        ev.wait()
        return result["v"]

    def stream_admin(self, args):
        """Roda o winget como administrador (o Windows pede permissão)."""
        self.ui(self.indeterminate)
        out_file = os.path.join(tempfile.gettempdir(), "winget_manager_out.txt")
        try:
            os.remove(out_file)
        except OSError:
            pass
        cmdline = subprocess.list2cmdline(["winget"] + args) + f' > "{out_file}" 2>&1'
        ps = (
            "$ErrorActionPreference='Stop'; "
            "try { $p = Start-Process cmd.exe -ArgumentList '/c','"
            + cmdline.replace("'", "''")
            + "' -Verb RunAs -Wait -PassThru -WindowStyle Hidden; exit $p.ExitCode } "
            "catch { exit 1223 }"
        )
        enc = base64.b64encode(ps.encode("utf-16-le")).decode()
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=CREATE_NO_WINDOW,
        )
        rc = p.returncode & 0xFFFFFFFF
        if os.path.exists(out_file):
            with open(out_file, encoding="utf-8", errors="replace") as f:
                self.show_output(f.read())
        elif rc == 1223:
            self.log("✖ Permissão de administrador não concedida.")
        return rc

    def run_action(self, args):
        """Normal primeiro; se falhar, oferece tentar como administrador."""
        if self.force_admin:
            self.log("🛡 Executando como administrador...")
            return self.stream_admin(args)
        rc = self.stream(args)
        if rc != 0 and self.ask(
            "Falhou",
            "A ação falhou.\n\nTentar novamente como administrador?\n"
            "O Windows vai pedir sua permissão.",
        ):
            self.log("🛡 Tentando como administrador...")
            rc = self.stream_admin(args)
        return rc

    def check_winget(self):
        def job():
            out = capture(["--version"]).strip()
            self.log(f"winget {out}")

        self.run_task("Verificando winget...", job)

    # ---------- estilo da tabela ----------
    def setup_style(self):
        sc = self.winfo_fpixels("1i") / 96
        s = ttk.Style(self)
        s.theme_use("clam")
        s.layout("Dark.Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        s.configure("Dark.Treeview", background=FIELD, fieldbackground=FIELD,
                    foreground=FG, rowheight=int(32 * sc), borderwidth=0,
                    font=("Segoe UI", 10))
        s.map("Dark.Treeview",
              background=[("selected", SEL)],
              foreground=[("selected", "#ffffff")])
        s.configure("Dark.Treeview.Heading", background=CARD, foreground=FG,
                    relief="flat", borderwidth=0, padding=(6, 9),
                    font=("Segoe UI", 10, "bold"))
        s.map("Dark.Treeview.Heading", background=[("active", BTN_HOVER)])

    # ---------- construção da interface ----------
    def make_button(self, parent, text, glyph, cmd, width=0):
        b = ctk.CTkButton(parent, text=text, image=icon(glyph, 18), compound="left",
                          command=cmd, height=40, corner_radius=8, border_width=1,
                          border_color=BORDER, fg_color=BTN, hover_color=BTN_HOVER,
                          text_color=FG, text_color_disabled="#6a6a66",
                          font=("Segoe UI", 13), **({"width": width} if width else {}))
        self.buttons.append(b)
        return b

    def make_entry(self, parent, placeholder):
        return ctk.CTkEntry(parent, placeholder_text=placeholder, height=40,
                            corner_radius=8, border_width=1, border_color=BORDER,
                            fg_color=FIELD, text_color=FG,
                            placeholder_text_color=MUTED, font=("Segoe UI", 13))

    def make_panel(self, parent):
        p = ctk.CTkFrame(parent, fg_color=CARD, border_color=BORDER,
                         border_width=1, corner_radius=10)
        p.pack(fill="x")
        return p

    def make_admin_check(self, parent):
        return ctk.CTkCheckBox(parent, text="Sempre executar como administrador",
                               variable=self.admin_var, checkbox_width=22,
                               checkbox_height=22, corner_radius=5, border_width=2,
                               border_color="#8a8984", fg_color="#6b6a65",
                               hover_color="#55544f", checkmark_color="#ffffff",
                               text_color=FG, font=("Segoe UI", 12))

    def build(self):
        ctk.CTkLabel(self, text="Winget Manager", font=("Segoe UI", 24, "bold"),
                     text_color=FG).pack(anchor="w", padx=28, pady=(18, 10))

        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=24)
        self.tab_btns = {}
        for key, label, glyph in TABS:
            b = ctk.CTkButton(bar, text=label, image=icon(glyph, 20), compound="left",
                              width=170, height=44, corner_radius=8, border_width=1,
                              font=("Segoe UI", 14),
                              command=lambda k=key: self.show_tab(k))
            b.pack(side="left", padx=(0, 6))
            self.tab_btns[key] = b

        pages = ctk.CTkFrame(self, fg_color="transparent")
        pages.pack(fill="both", expand=True, padx=24, pady=(10, 0))
        self.frames = {k: ctk.CTkFrame(pages, fg_color="transparent") for k, _, _ in TABS}
        self.build_install(self.frames["install"])
        self.build_uninstall(self.frames["uninstall"])
        self.build_update(self.frames["update"])

        # cartão de progresso
        self.spin_frames = spinner_frames()
        self.idle_img = idle_ring()
        card = ctk.CTkFrame(self, fg_color=CARD, border_color=BORDER,
                            border_width=1, corner_radius=10)
        card.pack(fill="x", padx=24, pady=(12, 0))
        self.spinner = ctk.CTkLabel(card, text="", image=self.idle_img, width=30)
        self.spinner.pack(side="left", padx=(14, 6), pady=12)
        ctk.CTkLabel(card, textvariable=self.status, width=330, anchor="w",
                     text_color=FG, font=("Segoe UI", 13)).pack(side="left")
        self.pct = ctk.CTkLabel(card, text="", width=60, anchor="e",
                                text_color=FG, font=("Segoe UI", 16, "bold"))
        self.pct.pack(side="right", padx=(8, 16))
        self.pbar = ctk.CTkProgressBar(card, height=10, corner_radius=5,
                                       fg_color=TROUGH, progress_color=BAR)
        self.pbar.set(0)
        self.pbar.pack(side="left", fill="x", expand=True, padx=(8, 0))

        self.logbox = ctk.CTkTextbox(self, height=130, fg_color=FIELD, border_color=BORDER,
                                     border_width=1, corner_radius=10, text_color=MUTED,
                                     font=("Consolas", 12), state="disabled")
        self.logbox.pack(fill="x", padx=24, pady=(12, 20))

        self.show_tab("install")

    def build_install(self, parent):
        top = self.make_panel(parent)
        self.search_entry = self.make_entry(top, "Pesquisar pacotes...")
        self.search_entry.pack(side="left", fill="x", expand=True, padx=(10, 8), pady=10)
        self.search_entry.bind("<Return>", lambda e: self.search())
        self.make_button(top, "Pesquisar", "\ue721", self.search).pack(
            side="right", padx=(0, 10), pady=10)

        self.search_tree = CheckTree(parent, COLS, on_double=self.install_selected)
        self.search_tree.pack(fill="both", expand=True, pady=(10, 0))

        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", pady=(10, 0))
        ctk.CTkLabel(bar, textvariable=self.search_count, text_color=MUTED).pack(side="left")
        self.make_button(bar, "Instalar selecionado", "\ue768", self.install_selected).pack(side="right")
        self.make_admin_check(bar).pack(side="right", padx=(0, 16))

    def build_uninstall(self, parent):
        top = self.make_panel(parent)
        self.filter_entry = self.make_entry(top, "Filtrar aplicativos instalados...")
        self.filter_entry.pack(side="left", fill="x", expand=True, padx=(10, 8), pady=10)
        self.filter_entry.bind("<KeyRelease>", lambda e: self.apply_filter())
        self.make_button(top, "Atualizar lista", "\ue895", self.load_installed).pack(
            side="right", padx=(0, 10), pady=10)

        self.installed_tree = CheckTree(parent, COLS)
        self.installed_tree.pack(fill="both", expand=True, pady=(10, 0))

        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", pady=(10, 0))
        ctk.CTkLabel(bar, textvariable=self.installed_count, text_color=MUTED).pack(side="left")
        self.make_button(bar, "Desinstalar selecionado", "\ue74d", self.uninstall_selected).pack(side="right")
        self.make_admin_check(bar).pack(side="right", padx=(0, 16))

    def build_update(self, parent):
        top = self.make_panel(parent)
        self.make_button(top, "Verificar atualizações", "\ue895", self.load_updates).pack(
            side="left", padx=10, pady=10)

        self.update_tree = CheckTree(parent, COLS_UPDATE)
        self.update_tree.pack(fill="both", expand=True, pady=(10, 0))

        bar = ctk.CTkFrame(parent, fg_color="transparent")
        bar.pack(fill="x", pady=(10, 0))
        ctk.CTkLabel(bar, textvariable=self.update_count, text_color=MUTED).pack(side="left")
        self.make_button(bar, "Atualizar todos", "\ue896", self.update_all).pack(side="right")
        self.make_button(bar, "Atualizar selecionado", "\ue895", self.update_selected).pack(
            side="right", padx=(0, 8))
        self.make_admin_check(bar).pack(side="right", padx=(0, 16))

    # ---------- abas ----------
    def show_tab(self, key):
        for k, f in self.frames.items():
            f.pack_forget()
            on = k == key
            self.tab_btns[k].configure(
                fg_color=BTN if on else CARD,
                border_color=GLOW if on else BORDER,
                text_color="#ffffff" if on else MUTED,
                hover_color=BTN_HOVER)
        self.frames[key].pack(fill="both", expand=True)
        self.current_tab = key
        if self.busy:
            return
        if key == "uninstall" and self.installed_dirty:
            self.load_installed()
        elif key == "update" and self.updates_dirty:
            self.load_updates()

    # ---------- instalar ----------
    def search(self):
        q = self.search_entry.get().strip()
        if not q:
            return

        def job():
            out = capture(["search", q, "--accept-source-agreements"])
            rows = [(c[0], c[1], pick(c, 2), c[-1] if len(c) > 3 else "")
                    for c in parse_table(out)]
            self.ui(self.search_tree.fill, rows)
            self.ui(self.search_count.set, f"{len(rows)} resultado(s)")
            if not rows:
                self.log(f"Nenhum resultado para '{q}'.")

        self.run_task(f"Pesquisando '{q}'...", job)

    def install_selected(self):
        items = self.search_tree.selected()
        if not items:
            messagebox.showinfo("Instalar", "Marque ou selecione um aplicativo na lista.")
            return

        def job():
            n = len(items)
            for i, (name, pkg_id, *_) in enumerate(items):
                self.ui(self.begin_item, i, n, f"Instalando: {pkg_id}")
                self.log(f"▶ Instalando {name} ({pkg_id})...")
                rc = self.run_action(["install", "--id", pkg_id, "--exact", "--silent",
                                      "--accept-package-agreements",
                                      "--accept-source-agreements"])
                self.log("✔ Concluído" if rc == 0 else f"✖ Falhou (código {rc})")
                self.ui(self.set_progress, 1.0)

        def after():
            self.installed_dirty = True
            self.updates_dirty = True

        self.run_task("Instalando...", job, after)

    # ---------- desinstalar ----------
    def load_installed(self):
        def job():
            out = capture(["list", "--accept-source-agreements"])
            rows = [(c[0], c[1], pick(c, 2), c[-1] if len(c) > 3 else "")
                    for c in parse_table(out)]
            self.ui(self.set_installed, rows)

        self.run_task("Carregando aplicativos instalados...", job)

    def set_installed(self, rows):
        self.installed_all = rows
        self.installed_dirty = False
        self.apply_filter()

    def apply_filter(self):
        q = self.filter_entry.get().strip().lower()
        rows = [r for r in self.installed_all if q in r[0].lower() or q in r[1].lower()]
        self.installed_tree.fill(rows)
        self.installed_count.set(f"{len(rows)} aplicativo(s)")

    def uninstall_selected(self):
        items = self.installed_tree.selected()
        if not items:
            messagebox.showinfo("Desinstalar", "Marque ou selecione um aplicativo na lista.")
            return
        names = "\n".join(f"• {i[0]}" for i in items[:10])
        if not messagebox.askyesno("Desinstalar", f"Desinstalar o(s) aplicativo(s)?\n\n{names}"):
            return

        def job():
            n = len(items)
            for i, (name, pkg_id, *_) in enumerate(items):
                self.ui(self.begin_item, i, n, f"Desinstalando: {pkg_id}")
                self.log(f"▶ Desinstalando {name} ({pkg_id})...")
                rc = self.run_action(["uninstall", "--id", pkg_id, "--exact", "--silent",
                                      "--accept-source-agreements"])
                self.log("✔ Concluído" if rc == 0 else f"✖ Falhou (código {rc})")
                self.ui(self.set_progress, 1.0)

        def after():
            self.updates_dirty = True
            self.load_installed()

        self.run_task("Desinstalando...", job, after)

    # ---------- update ----------
    def load_updates(self):
        def job():
            out = capture(["upgrade", "--accept-source-agreements"])
            rows = [(c[0], c[1], pick(c, 2), pick(c, 3)) for c in parse_table(out)]
            self.ui(self.set_updates, rows)

        self.run_task("Procurando atualizações...", job)

    def set_updates(self, rows):
        self.updates_dirty = False
        self.update_tree.fill(rows)
        self.update_count.set(f"{len(rows)} atualização(ões) disponível(is)")

    def update_selected(self):
        items = self.update_tree.selected()
        if not items:
            messagebox.showinfo("Update", "Marque ou selecione um aplicativo na lista.")
            return

        def job():
            n = len(items)
            for i, (name, pkg_id, *_) in enumerate(items):
                self.ui(self.begin_item, i, n, f"Atualizando: {pkg_id}")
                self.log(f"▶ Atualizando {name} ({pkg_id})...")
                rc = self.run_action(["upgrade", "--id", pkg_id, "--exact", "--silent",
                                      "--accept-package-agreements",
                                      "--accept-source-agreements"])
                self.log("✔ Concluído" if rc == 0 else f"✖ Falhou (código {rc})")
                self.ui(self.set_progress, 1.0)

        def after():
            self.installed_dirty = True
            self.load_updates()

        self.run_task("Atualizando...", job, after)

    def update_all(self):
        if not self.update_tree.rows:
            messagebox.showinfo("Update", "Não há atualizações na lista.")
            return
        if not messagebox.askyesno("Update", "Atualizar todos os aplicativos da lista?"):
            return

        def job():
            self.ui(self.set_text, "Atualizando todos os aplicativos...")
            self.log("▶ Atualizando todos os aplicativos...")
            rc = self.run_action(["upgrade", "--all", "--silent",
                                  "--accept-package-agreements",
                                  "--accept-source-agreements"])
            self.log("✔ Concluído" if rc == 0 else f"✖ Terminou com código {rc}")

        def after():
            self.installed_dirty = True
            self.load_updates()

        self.run_task("Atualizando todos...", job, after)


if __name__ == "__main__":
    App().mainloop()
