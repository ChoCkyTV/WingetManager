import base64
import os
import queue
import re
import subprocess
import threading
import tempfile
import tkinter as tk
import unicodedata
from tkinter import messagebox, ttk

CREATE_NO_WINDOW = 0x08000000

# Paleta em tons de cinza escuro
BG = "#1e1e1e"
PANEL = "#252526"
FIELD = "#2d2d30"
HOVER = "#3c3c40"
ACCENT = "#4a4a4f"
SEL = "#5a5a60"
FG = "#e0e0e0"
MUTED = "#9a9a9a"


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


# -------------------------------------------------------------------- app ---
class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("Winget Manager")
        self.geometry("1000x700")
        self.minsize(840, 560)
        self.configure(bg=BG)

        self.ui_q = queue.Queue()
        self.busy = False
        self.force_admin = False
        self.buttons = []
        self.installed_all = []
        self.installed_dirty = True
        self.updates_dirty = True

        self.setup_style()
        self.build()
        self.after(50, self.poll)
        self.after(300, self.check_winget)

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

    def set_busy(self, busy, status=""):
        self.busy = busy
        for b in self.buttons:
            b.state(["disabled"] if busy else ["!disabled"])
        self.status.set(status)
        if busy:
            self.progress.start(12)
        else:
            self.progress.stop()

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
            if not s or s in "-\\|/" or "█" in s or "▒" in s:
                continue
            self.log(s)
        return p.wait()

    def show_output(self, text):
        for line in text.splitlines():
            s = line.strip()
            if not s or s in "-\\|/" or "█" in s or "▒" in s:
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

    # ---------- estilo ----------
    def setup_style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        s.configure(".", background=BG, foreground=FG, fieldbackground=FIELD,
                    font=("Segoe UI", 10))
        s.configure("TFrame", background=BG)
        s.configure("TLabel", background=BG, foreground=FG)
        s.configure("Muted.TLabel", foreground=MUTED)
        s.configure("Title.TLabel", font=("Segoe UI", 16, "bold"))

        s.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
        s.configure("TNotebook.Tab", background=PANEL, foreground=MUTED,
                    padding=(30, 10), borderwidth=0, font=("Segoe UI", 10, "bold"))
        s.map("TNotebook.Tab",
              background=[("selected", ACCENT), ("active", HOVER)],
              foreground=[("selected", "#ffffff"), ("active", FG)])

        s.configure("TButton", background=ACCENT, foreground=FG, borderwidth=0,
                    padding=(18, 8), focuscolor=ACCENT, font=("Segoe UI", 10, "bold"))
        s.map("TButton",
              background=[("disabled", PANEL), ("active", HOVER)],
              foreground=[("disabled", "#6a6a6a")])

        s.configure("TEntry", fieldbackground=FIELD, foreground=FG,
                    insertcolor=FG, borderwidth=0, padding=8)

        s.configure("Treeview", background=FIELD, fieldbackground=FIELD,
                    foreground=FG, rowheight=28, borderwidth=0)
        s.map("Treeview",
              background=[("selected", SEL)],
              foreground=[("selected", "#ffffff")])
        s.configure("Treeview.Heading", background=PANEL, foreground=FG,
                    relief="flat", padding=8, font=("Segoe UI", 10, "bold"))
        s.map("Treeview.Heading", background=[("active", HOVER)])

        s.configure("TCheckbutton", background=BG, foreground=MUTED, focuscolor=BG)
        s.map("TCheckbutton", background=[("active", BG)],
              indicatorcolor=[("selected", SEL), ("!selected", FIELD)])
        s.configure("Vertical.TScrollbar", background=ACCENT, troughcolor=PANEL,
                    borderwidth=0, arrowcolor=FG)
        s.configure("Horizontal.TProgressbar", background="#8a8a8f",
                    troughcolor=PANEL, borderwidth=0)

    # ---------- interface ----------
    def make_button(self, parent, text, cmd):
        b = ttk.Button(parent, text=text, command=cmd)
        self.buttons.append(b)
        return b

    def make_tree(self, parent, cols):
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True, pady=(10, 0))
        tree = ttk.Treeview(wrap, columns=[c for c, _ in cols],
                            show="headings", selectmode="extended")
        for name, width in cols:
            tree.heading(name, text=name)
            tree.column(name, width=width, anchor="w")
        sb = ttk.Scrollbar(wrap, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=sb.set)
        tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        tree.rows = []
        return tree

    def fill(self, tree, rows, count_var):
        tree.delete(*tree.get_children())
        tree.rows = rows
        for i, r in enumerate(rows):
            tree.insert("", "end", iid=str(i), values=r)
        count_var.set(f"{len(rows)} aplicativo(s)")

    def selected(self, tree):
        return [tree.rows[int(i)] for i in tree.selection()]

    def build(self):
        head = ttk.Frame(self, padding=(20, 16, 20, 6))
        head.pack(fill="x")
        ttk.Label(head, text="Winget Manager", style="Title.TLabel").pack(side="left")

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=20, pady=(6, 0))

        self.tab_install = ttk.Frame(self.nb, padding=14)
        self.tab_uninstall = ttk.Frame(self.nb, padding=14)
        self.tab_update = ttk.Frame(self.nb, padding=14)
        self.nb.add(self.tab_install, text="INSTALAR")
        self.nb.add(self.tab_uninstall, text="DESINSTALAR")
        self.nb.add(self.tab_update, text="UPDATE")
        self.nb.bind("<<NotebookTabChanged>>", self.on_tab)

        self.build_install()
        self.build_uninstall()
        self.build_update()

        bottom = ttk.Frame(self, padding=(20, 10, 20, 14))
        bottom.pack(fill="x")
        row = ttk.Frame(bottom)
        row.pack(fill="x")
        self.status = tk.StringVar()
        ttk.Label(row, textvariable=self.status, style="Muted.TLabel").pack(side="left")
        self.progress = ttk.Progressbar(row, mode="indeterminate", length=160)
        self.progress.pack(side="right")
        self.admin_var = tk.BooleanVar(value=False)
        self.admin_var.trace_add(
            "write", lambda *a: setattr(self, "force_admin", self.admin_var.get()))
        ttk.Checkbutton(row, text="Sempre executar como administrador",
                        variable=self.admin_var).pack(side="right", padx=(0, 16))

        self.logbox = tk.Text(bottom, height=7, bg=PANEL, fg=MUTED, relief="flat",
                              font=("Consolas", 9), state="disabled", borderwidth=0,
                              padx=10, pady=8, insertbackground=FG)
        self.logbox.pack(fill="x", pady=(8, 0))

    def build_install(self):
        top = ttk.Frame(self.tab_install)
        top.pack(fill="x")
        self.search_var = tk.StringVar()
        entry = ttk.Entry(top, textvariable=self.search_var, font=("Segoe UI", 11))
        entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        entry.bind("<Return>", lambda e: self.search())
        entry.focus_set()
        self.make_button(top, "Pesquisar", self.search).pack(side="left")

        self.search_count = tk.StringVar()
        self.search_tree = self.make_tree(
            self.tab_install,
            [("Nome", 330), ("ID", 330), ("Versão", 120), ("Origem", 100)])
        self.search_tree.bind("<Double-1>", lambda e: self.install_selected())

        bar = ttk.Frame(self.tab_install)
        bar.pack(fill="x", pady=(10, 0))
        ttk.Label(bar, textvariable=self.search_count, style="Muted.TLabel").pack(side="left")
        self.make_button(bar, "Instalar selecionado", self.install_selected).pack(side="right")

    def build_uninstall(self):
        top = ttk.Frame(self.tab_uninstall)
        top.pack(fill="x")
        self.filter_var = tk.StringVar()
        self.filter_var.trace_add("write", lambda *a: self.apply_filter())
        ttk.Entry(top, textvariable=self.filter_var, font=("Segoe UI", 11)).pack(
            side="left", fill="x", expand=True, padx=(0, 10))
        self.make_button(top, "Atualizar lista", self.load_installed).pack(side="left")

        self.installed_count = tk.StringVar()
        self.installed_tree = self.make_tree(
            self.tab_uninstall,
            [("Nome", 330), ("ID", 330), ("Versão", 120), ("Origem", 100)])

        bar = ttk.Frame(self.tab_uninstall)
        bar.pack(fill="x", pady=(10, 0))
        ttk.Label(bar, textvariable=self.installed_count, style="Muted.TLabel").pack(side="left")
        self.make_button(bar, "Desinstalar selecionado", self.uninstall_selected).pack(side="right")

    def build_update(self):
        top = ttk.Frame(self.tab_update)
        top.pack(fill="x")
        self.make_button(top, "Verificar atualizações", self.load_updates).pack(side="left")

        self.update_count = tk.StringVar()
        self.update_tree = self.make_tree(
            self.tab_update,
            [("Nome", 330), ("ID", 330), ("Atual", 120), ("Disponível", 120)])

        bar = ttk.Frame(self.tab_update)
        bar.pack(fill="x", pady=(10, 0))
        ttk.Label(bar, textvariable=self.update_count, style="Muted.TLabel").pack(side="left")
        self.make_button(bar, "Atualizar todos", self.update_all).pack(side="right", padx=(10, 0))
        self.make_button(bar, "Atualizar selecionado", self.update_selected).pack(side="right")

    # ---------- abas ----------
    def on_tab(self, _event=None):
        idx = self.nb.index("current")
        if self.busy:
            return
        if idx == 1 and self.installed_dirty:
            self.load_installed()
        elif idx == 2 and self.updates_dirty:
            self.load_updates()

    # ---------- instalar ----------
    def search(self):
        q = self.search_var.get().strip()
        if not q:
            return

        def job():
            out = capture(["search", q, "--accept-source-agreements"])
            rows = [(c[0], c[1], pick(c, 2), c[-1] if len(c) > 3 else "")
                    for c in parse_table(out)]
            self.ui(self.fill, self.search_tree, rows, self.search_count)
            if not rows:
                self.log(f"Nenhum resultado para '{q}'.")

        self.run_task(f"Pesquisando '{q}'...", job)

    def install_selected(self):
        items = self.selected(self.search_tree)
        if not items:
            messagebox.showinfo("Instalar", "Selecione um aplicativo na lista.")
            return

        def job():
            for name, pkg_id, *_ in items:
                self.log(f"▶ Instalando {name} ({pkg_id})...")
                rc = self.run_action(["install", "--id", pkg_id, "--exact", "--silent",
                                  "--accept-package-agreements",
                                  "--accept-source-agreements"])
                self.log("✔ Concluído" if rc == 0 else f"✖ Falhou (código {rc})")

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
        q = self.filter_var.get().strip().lower()
        rows = [r for r in self.installed_all if q in r[0].lower() or q in r[1].lower()]
        self.fill(self.installed_tree, rows, self.installed_count)

    def uninstall_selected(self):
        items = self.selected(self.installed_tree)
        if not items:
            messagebox.showinfo("Desinstalar", "Selecione um aplicativo na lista.")
            return
        names = "\n".join(f"• {i[0]}" for i in items[:10])
        if not messagebox.askyesno("Desinstalar", f"Desinstalar o(s) aplicativo(s)?\n\n{names}"):
            return

        def job():
            for name, pkg_id, *_ in items:
                self.log(f"▶ Desinstalando {name} ({pkg_id})...")
                rc = self.run_action(["uninstall", "--id", pkg_id, "--exact", "--silent",
                                  "--accept-source-agreements"])
                self.log("✔ Concluído" if rc == 0 else f"✖ Falhou (código {rc})")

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
        self.fill(self.update_tree, rows, self.update_count)
        self.update_count.set(f"{len(rows)} atualização(ões) disponível(is)")

    def update_selected(self):
        items = self.selected(self.update_tree)
        if not items:
            messagebox.showinfo("Update", "Selecione um aplicativo na lista.")
            return

        def job():
            for name, pkg_id, *_ in items:
                self.log(f"▶ Atualizando {name} ({pkg_id})...")
                rc = self.run_action(["upgrade", "--id", pkg_id, "--exact", "--silent",
                                  "--accept-package-agreements",
                                  "--accept-source-agreements"])
                self.log("✔ Concluído" if rc == 0 else f"✖ Falhou (código {rc})")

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
    try:
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass
    App().mainloop()
