import ctypes
import imaplib
import os
import re
import ssl
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from html.parser import HTMLParser

try:
    from PIL import Image, ImageDraw, ImageTk
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

from firstmail_otp import (
    IMAP_HOST,
    IMAP_PORT,
    connect_imap_session,
    fetch_latest_with_uid_from_client,
    make_ssl_context,
    parse_credentials,
)

APP_TITLE = "Mail OTP Reader"
POLL_INTERVAL_SEC = 5


def resource_path(rel_path):
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel_path)


def _hex_rgba(hex_color, alpha=255):
    h = hex_color.lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), alpha)


def rrect(c, x1, y1, x2, y2, r, **kw):
    pts = [
        x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
        x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
        x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
    ]
    return c.create_polygon(pts, smooth=True, **kw)


def make_aa_rrect_image(w, h, r, fill_hex, outline_hex, bg_hex, width=1.4):
    """Создаёт 4x-сглаженную картинку скруглённого прямоугольника через Pillow."""
    s = 4
    img = Image.new("RGBA", (w * s, h * s), _hex_rgba(bg_hex, 255))
    draw = ImageDraw.Draw(img)
    pad = s
    draw.rounded_rectangle(
        (pad, pad, w * s - pad, h * s - pad),
        radius=r * s,
        fill=_hex_rgba(fill_hex, 255),
        outline=_hex_rgba(outline_hex, 255),
        width=max(1, int(round(width * s))),
    )
    img = img.resize((w, h), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(img)


def make_aa_button_image(w, h, fill_hex, outline_hex, fg_hex, bg_hex, circle=False, icon=None):
    """Создаёт 4x-сглаженную кнопку (круг или pill) с векторной иконкой без пикселизации."""
    s = 4
    img = Image.new("RGBA", (w * s, h * s), _hex_rgba(bg_hex, 255))
    draw = ImageDraw.Draw(img)
    pad = s

    if circle:
        d = min(w, h) * s - 2 * pad
        x0 = (w * s - d) // 2
        y0 = (h * s - d) // 2
        draw.ellipse(
            (x0, y0, x0 + d, y0 + d),
            fill=_hex_rgba(fill_hex, 255),
            outline=_hex_rgba(outline_hex, 255),
            width=max(1, int(round(1.3 * s))),
        )
    else:
        draw.rounded_rectangle(
            (pad, pad, w * s - pad, h * s - pad),
            radius=(h * s) // 2,
            fill=_hex_rgba(fill_hex, 255),
            outline=_hex_rgba(outline_hex, 255),
            width=max(1, int(round(1.3 * s))),
        )

    fg = _hex_rgba(fg_hex, 255)
    cx, cy = (w * s) // 2, (h * s) // 2

    if icon == "open_mail":
        # Сглаженная дуга + стрелка вверх-вправо
        r = 8 * s
        draw.arc((cx - r, cy - r, cx + r, cy + r), start=25, end=275, fill=fg, width=int(1.8 * s))
        draw.line([(cx - 1 * s, cy + 1 * s), (cx + 7 * s, cy - 7 * s)], fill=fg, width=int(1.8 * s))
        draw.line(
            [(cx + 2 * s, cy - 7 * s), (cx + 7 * s, cy - 7 * s), (cx + 7 * s, cy - 2 * s)],
            fill=fg,
            width=int(1.8 * s),
            joint="curve",
        )
    elif icon == "play":
        tx = cx - 28 * s
        r = 9 * s
        draw.ellipse((tx - r, cy - r, tx + r, cy + r), outline=fg, width=int(1.5 * s))
        draw.polygon(
            [(tx - 2 * s, cy - 4 * s), (tx - 2 * s, cy + 4 * s), (tx + 5 * s, cy)],
            fill=fg,
        )
    elif icon == "stop":
        tx = cx - 28 * s
        r = 9 * s
        draw.ellipse((tx - r, cy - r, tx + r, cy + r), outline=fg, width=int(1.5 * s))
        draw.rounded_rectangle(
            (tx - 3 * s, cy - 3 * s, tx + 3 * s, cy + 3 * s),
            radius=1 * s,
            fill=fg,
        )

    img = img.resize((w, h), Image.Resampling.LANCZOS)
    return ImageTk.PhotoImage(img)


def apply_rounded_window(win, w, h, radius=24):
    if os.name != "nt":
        return
    try:
        hwnd = ctypes.windll.user32.GetParent(win.winfo_id()) or win.winfo_id()
        diam = radius * 2
        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, diam, diam)
        ctypes.windll.user32.SetWindowRgn(hwnd, rgn, True)
    except Exception:
        pass


class PillBtn(tk.Canvas):
    """Сглаженная pill-кнопка или круглая кнопка-иконка (4x SSAA при наличии Pillow)."""

    def __init__(
        self,
        p,
        text,
        cmd,
        w=150,
        h=42,
        bg="#1e3a5f",
        hv="#284d7d",
        fg="#e0f2fe",
        bd="#2e5282",
        circle=False,
        icon=None,
    ):
        super().__init__(p, width=w, height=h, bg=p["bg"], highlightthickness=0, cursor="hand2")
        self.parent_bg = p["bg"]
        self.text = text
        self.cmd = cmd
        self.w = w
        self.h = h
        self.bg = bg
        self.hv = hv
        self.fg = fg
        self.bd = bd
        self.circle = circle
        self.icon = icon
        self.on = False
        self.enabled = True
        self._img_ref = None
        self.draw()
        self.bind("<Enter>", lambda e: self.set_h(True))
        self.bind("<Leave>", lambda e: self.set_h(False))
        self.bind("<ButtonRelease-1>", lambda e: self.cmd() if (self.cmd and self.enabled) else None)

    def set_h(self, v):
        self.on = v
        self.draw()

    def set_enabled(self, v):
        self.enabled = v
        self.config(cursor="hand2" if v else "arrow")
        self.draw()

    def draw(self):
        self.delete("all")
        f = self.hv if (self.on and self.enabled) else self.bg
        fg = self.fg if self.enabled else "#475569"
        bd = self.bd if self.enabled else "#182235"
        cx, cy = self.w // 2, self.h // 2

        if HAS_PIL:
            self._img_ref = make_aa_button_image(
                self.w, self.h, f, bd, fg, self.parent_bg, circle=self.circle, icon=self.icon
            )
            self.create_image(0, 0, anchor="nw", image=self._img_ref)
            if self.text:
                tx = cx + 10 if self.icon in ("play", "stop") else cx
                self.create_text(tx, cy, text=self.text, fill=fg, font=("Segoe UI", 10, "bold"))
            return

        if self.circle:
            d = min(self.w, self.h) - 2
            x0, y0 = (self.w - d) // 2, (self.h - d) // 2
            self.create_oval(x0, y0, x0 + d, y0 + d, fill=f, outline=bd, width=1.2)
        else:
            rrect(self, 1, 1, self.w - 1, self.h - 1, self.h // 2, fill=f, outline=bd, width=1.2)

        if self.icon == "open_mail":
            self.create_arc(cx - 8, cy - 8, cx + 8, cy + 8, start=105, extent=250, style="arc", outline=fg, width=1.8)
            self.create_line(cx - 1, cy + 1, cx + 7, cy - 7, fill=fg, width=1.8, capstyle="round")
            self.create_line(cx + 2, cy - 7, cx + 7, cy - 7, cx + 7, cy - 2, fill=fg, width=1.8, capstyle="round")
        elif self.icon == "play":
            tx = cx - 28
            self.create_oval(tx - 9, cy - 9, tx + 9, cy + 9, outline=fg, width=1.4)
            self.create_polygon(tx - 2, cy - 4, tx - 2, cy + 4, tx + 5, cy, fill=fg, outline=fg)
            self.create_text(cx + 10, cy, text=self.text, fill=fg, font=("Segoe UI", 10, "bold"))
        elif self.icon == "stop":
            tx = cx - 28
            self.create_oval(tx - 9, cy - 9, tx + 9, cy + 9, outline=fg, width=1.4)
            self.create_rectangle(tx - 3, cy - 3, tx + 3, cy + 3, fill=fg, outline=fg)
            self.create_text(cx + 10, cy, text=self.text, fill=fg, font=("Segoe UI", 10, "bold"))
        else:
            self.create_text(cx, cy, text=self.text, fill=fg, font=("Segoe UI", 10, "bold"))


class CircleWinBtn(tk.Canvas):
    """Сглаженная круглая кнопка управления окном (свернуть / закрыть)."""

    def __init__(self, p, kind, cmd, bg="#0b1220", hv="#1e293b", fg="#94a3b8", hv_fg="#ffffff"):
        super().__init__(p, width=28, height=28, bg=bg, highlightthickness=0, cursor="hand2")
        self.kind = kind
        self.cmd = cmd
        self.bg = bg
        self.hv = hv
        self.fg = fg
        self.hv_fg = hv_fg
        self.on = False
        self._img_ref = None
        self.draw()
        self.bind("<Enter>", lambda e: self.set_h(True))
        self.bind("<Leave>", lambda e: self.set_h(False))
        self.bind("<ButtonRelease-1>", lambda e: self.cmd())

    def set_h(self, v):
        self.on = v
        self.draw()

    def draw(self):
        self.delete("all")
        fill = self.hv if self.on else self.bg
        fg = self.hv_fg if self.on else self.fg

        if HAS_PIL:
            s = 4
            w = h = 28
            img = Image.new("RGBA", (w * s, h * s), _hex_rgba(self.bg, 255))
            draw = ImageDraw.Draw(img)
            draw.ellipse((2 * s, 2 * s, 26 * s, 26 * s), fill=_hex_rgba(fill, 255))
            fg_c = _hex_rgba(fg, 255)
            if self.kind == "min":
                draw.line([(9 * s, 14 * s), (19 * s, 14 * s)], fill=fg_c, width=int(1.7 * s))
            elif self.kind == "close":
                draw.line([(10 * s, 10 * s), (18 * s, 18 * s)], fill=fg_c, width=int(1.7 * s))
                draw.line([(18 * s, 10 * s), (10 * s, 18 * s)], fill=fg_c, width=int(1.7 * s))
            img = img.resize((w, h), Image.Resampling.LANCZOS)
            self._img_ref = ImageTk.PhotoImage(img)
            self.create_image(0, 0, anchor="nw", image=self._img_ref)
            return

        self.create_oval(2, 2, 26, 26, fill=fill, outline="")
        if self.kind == "min":
            self.create_line(9, 14, 19, 14, fill=fg, width=1.7, capstyle="round")
        elif self.kind == "close":
            self.create_line(10, 10, 18, 18, fill=fg, width=1.7, capstyle="round")
            self.create_line(18, 10, 10, 18, fill=fg, width=1.7, capstyle="round")


def _parse_css_color(val):
    if not val:
        return None
    val = val.strip().lower()
    if re.fullmatch(r"#[0-9a-f]{3}|#[0-9a-f]{6}", val):
        return val
    m = re.match(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", val)
    if m:
        r, g, b = (max(0, min(255, int(x))) for x in m.groups())
        return f"#{r:02x}{g:02x}{b:02x}"
    named = {
        "black": "#000000", "white": "#ffffff", "red": "#dc2626", "blue": "#2563eb",
        "green": "#16a34a", "gray": "#6b7280", "grey": "#6b7280",
    }
    return named.get(val)


def _parse_inline_style(style_str):
    res = {}
    if not style_str:
        return res
    for decl in style_str.split(";"):
        if ":" not in decl:
            continue
        k, v = decl.split(":", 1)
        k = k.strip().lower()
        v = v.strip()
        if k == "color":
            c = _parse_css_color(v)
            if c:
                res["color"] = c
        elif k == "font-weight" and ("bold" in v.lower() or v in ("600", "700", "800")):
            res["bold"] = True
        elif k == "font-size":
            m = re.match(r"(\d+(?:\.\d+)?)\s*(px|pt)", v.lower())
            if m:
                num = float(m.group(1))
                pt = int(round(num * 0.75)) if m.group(2) == "px" else int(round(num))
                res["size"] = max(9, min(28, pt))
    return res


class TkinterHTMLRenderer(HTMLParser):
    """Рендерит HTML-письмо прямо в tk.Text с сохранением заголовков, цветов и ссылок."""

    BLOCK_TAGS = {"p", "div", "h1", "h2", "h3", "h4", "li", "tr", "section", "article", "header", "footer"}
    IGNORE_TAGS = {"script", "style", "head", "title", "meta", "link"}

    def __init__(self, text_widget):
        super().__init__(convert_charrefs=True)
        self.tw = text_widget
        self.ignore_depth = 0
        self.style_stack = []
        self.tag_counter = 0

    def _current_style(self):
        merged = {"bold": False, "italic": False, "underline": False, "color": "#111827", "size": 11, "href": None}
        for s in self.style_stack:
            merged.update({k: v for k, v in s.items() if v is not None})
        return merged

    def _ensure_newline(self, count=1):
        content = self.tw.get("1.0", "end-1c")
        if not content:
            return
        trailing = len(content) - len(content.rstrip("\n"))
        if trailing < count:
            self.tw.insert("end", "\n" * (count - trailing))

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in self.IGNORE_TAGS:
            self.ignore_depth += 1
            return
        if self.ignore_depth:
            return

        attr_map = dict(attrs)
        style = _parse_inline_style(attr_map.get("style", ""))

        if tag in ("b", "strong"):
            style["bold"] = True
        elif tag in ("i", "em"):
            style["italic"] = True
        elif tag == "u":
            style["underline"] = True
        elif tag == "h1":
            self._ensure_newline(2)
            style.setdefault("size", 22)
        elif tag == "h2":
            self._ensure_newline(2)
            style.setdefault("size", 17)
        elif tag in ("h3", "h4"):
            self._ensure_newline(2)
            style.setdefault("size", 13)
            style.setdefault("bold", True)
        elif tag == "a":
            style.setdefault("color", "#2563eb")
            style["underline"] = True
            style["href"] = attr_map.get("href")
        elif tag == "br":
            self.tw.insert("end", "\n")
        elif tag in self.BLOCK_TAGS:
            self._ensure_newline(2 if tag in ("p", "tr") else 1)

        if tag == "li":
            self.tw.insert("end", "• ")

        self.style_stack.append(style)

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in self.IGNORE_TAGS:
            if self.ignore_depth > 0:
                self.ignore_depth -= 1
            return
        if self.ignore_depth:
            return
        if self.style_stack:
            self.style_stack.pop()
        if tag in self.BLOCK_TAGS:
            self._ensure_newline(2 if tag in ("p", "h1", "h2", "h3", "h4") else 1)

    def handle_data(self, data):
        if self.ignore_depth or not data:
            return
        text = re.sub(r"[ \t\r\n]+", " ", data)
        if not text.strip():
            return
        cur = self._current_style()
        self.tag_counter += 1
        tname = f"html_{self.tag_counter}"
        styles = []
        if cur["bold"]:
            styles.append("bold")
        if cur["italic"]:
            styles.append("italic")
        font_tuple = ("Segoe UI", cur["size"], " ".join(styles)) if styles else ("Segoe UI", cur["size"])

        self.tw.tag_configure(
            tname,
            foreground=cur["color"],
            font=font_tuple,
            underline=cur["underline"],
        )
        if cur["href"]:
            href = cur["href"]
            self.tw.tag_bind(tname, "<Enter>", lambda e: self.tw.config(cursor="hand2"))
            self.tw.tag_bind(tname, "<Leave>", lambda e: self.tw.config(cursor="xterm"))
            self.tw.tag_bind(
                tname,
                "<Button-1>",
                lambda e, u=href: (self.tw.clipboard_clear(), self.tw.clipboard_append(u)),
            )
        self.tw.insert("end", text, tname)


class EmailViewer(tk.Toplevel):
    """Закруглённое встроенное окно просмотра последнего письма."""

    def __init__(self, parent, subject, sender, date_text, code, body_text, html_text):
        super().__init__(parent)
        self.configure(bg="#0b1220")
        self.overrideredirect(True)
        self.dx = 0
        self.dy = 0

        w, h = 760, 500
        px = parent.winfo_x() + (parent.winfo_width() - w) // 2
        py = parent.winfo_y() + (parent.winfo_height() - h) // 2
        self.geometry(f"{w}x{h}+{max(0, px)}+{max(0, py)}")

        outer = tk.Canvas(self, bg="#0b1220", highlightthickness=0)
        outer.pack(fill="both", expand=True)
        if HAS_PIL:
            self._bg_img = make_aa_rrect_image(w, h, 24, "#0b1220", "#2563eb", "#0b1220", width=1.4)
            outer.create_image(0, 0, anchor="nw", image=self._bg_img)
        else:
            rrect(outer, 1, 1, w - 1, h - 1, 24, fill="#0b1220", outline="#2563eb", width=1.4)

        root = tk.Frame(outer, bg="#0b1220")
        outer.create_window(10, 10, anchor="nw", width=w - 20, height=h - 20, window=root)

        hdr = tk.Frame(root, bg="#0b1220", height=40)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        hdr.bind("<ButtonPress-1>", lambda e: setattr(self, "dx", e.x) or setattr(self, "dy", e.y))
        hdr.bind("<B1-Motion>", lambda e: self.geometry(f"+{self.winfo_x() + e.x - self.dx}+{self.winfo_y() + e.y - self.dy}"))

        tk.Label(
            hdr,
            text=subject or "Последнее письмо (INBOX)",
            bg="#0b1220",
            fg="#f1f5f9",
            font=("Segoe UI", 10, "bold"),
        ).pack(side="left", padx=10)

        CircleWinBtn(hdr, "close", self.destroy, bg="#0b1220", hv="#7f1d1d", fg="#94a3b8", hv_fg="#ffffff").pack(
            side="right", padx=6, pady=6
        )

        meta = tk.Frame(root, bg="#0b1220")
        meta.pack(fill="x", padx=12, pady=(4, 8))
        info_line = f"От: {sender or '(неизвестно)'}   |   Дата: {date_text or '(неизвестна)'}"
        tk.Label(meta, text=info_line, bg="#0b1220", fg="#94a3b8", font=("Segoe UI", 9), anchor="w").pack(side="left")
        if code:
            tk.Label(meta, text=f"Код: {code}", bg="#0b1220", fg="#22c55e", font=("Consolas", 10, "bold")).pack(side="right")

        body_wrap = tk.Frame(root, bg="#ffffff", highlightbackground="#1e2d45", highlightthickness=1)
        body_wrap.pack(fill="both", expand=True, padx=12, pady=(0, 12))

        scroll = tk.Scrollbar(body_wrap)
        scroll.pack(side="right", fill="y")

        txt = tk.Text(
            body_wrap,
            bg="#ffffff",
            fg="#111827",
            relief="flat",
            bd=0,
            font=("Segoe UI", 11),
            wrap="word",
            padx=18,
            pady=14,
            yscrollcommand=scroll.set,
        )
        txt.pack(side="left", fill="both", expand=True)
        scroll.config(command=txt.yview)

        if html_text:
            renderer = TkinterHTMLRenderer(txt)
            try:
                renderer.feed(html_text)
                renderer.close()
            except Exception:
                txt.delete("1.0", "end")
                txt.insert("1.0", body_text or "")
        else:
            txt.insert("1.0", body_text or "(Письмо не содержит содержимого)")

        txt.config(state="disabled")

        ftr = tk.Frame(root, bg="#0b1220", height=42)
        ftr.pack(fill="x", padx=12, pady=(0, 4))
        ftr.pack_propagate(False)
        PillBtn(
            ftr, "Закрыть", self.destroy, w=120, h=36,
            bg="#152238", hv="#1f3252", fg="#e2e8f0", bd="#263b5e"
        ).pack(side="right")

        self.after(10, lambda: apply_rounded_window(self, w, h, 24))
        self.deiconify()
        self.lift()
        self.attributes("-topmost", True)
        self.after(60, lambda: self.attributes("-topmost", False))
        self.focus_force()


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.win_w, self.win_h = 820, 500
        self.configure(bg="#0b1220")
        self.overrideredirect(True)
        self.running = False
        self.busy = False
        self.active_creds = None
        self.imap_client = None
        self.imap_lock = threading.Lock()
        self.last_seen_uid = None
        self.viewer = None
        self._outer_img = None
        self._hdr_icon_img = None
        self._entry_img = None
        self._log_img = None
        self.dx = 0
        self.dy = 0

        ico = resource_path("app.ico")
        if os.path.exists(ico):
            try:
                self.iconbitmap(ico)
            except Exception:
                pass

        self.geometry(
            f"{self.win_w}x{self.win_h}+"
            f"{(self.winfo_screenwidth() - self.win_w) // 2}+"
            f"{(self.winfo_screenheight() - self.win_h) // 2}"
        )
        self.ui()
        self.after(10, self.setup_window)
        self.log(f"{APP_TITLE} запущен (IMAP: {IMAP_HOST}:{IMAP_PORT}, STARTTLS + SHA-256 pin)")

    def setup_window(self):
        if os.name == "nt":
            try:
                hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
                st = (ctypes.windll.user32.GetWindowLongW(hwnd, -20) & ~0x80) | 0x40000
                ctypes.windll.user32.SetWindowLongW(hwnd, -20, st)
                self.withdraw()
                self.after(10, lambda: (self.deiconify(), apply_rounded_window(self, self.win_w, self.win_h, 24)))
                return
            except Exception:
                pass
        apply_rounded_window(self, self.win_w, self.win_h, 24)

    def ui(self):
        outer = tk.Canvas(self, bg="#0b1220", highlightthickness=0)
        outer.pack(fill="both", expand=True)
        if HAS_PIL:
            self._outer_img = make_aa_rrect_image(
                self.win_w, self.win_h, 24, "#0b1220", "#1e3050", "#0b1220", width=1.4
            )
            outer.create_image(0, 0, anchor="nw", image=self._outer_img)
        else:
            rrect(outer, 1, 1, self.win_w - 1, self.win_h - 1, 24, fill="#0b1220", outline="#1e3050", width=1.4)

        root = tk.Frame(outer, bg="#0b1220")
        outer.create_window(12, 10, anchor="nw", width=self.win_w - 24, height=self.win_h - 20, window=root)

        # Заголовок
        hdr = tk.Frame(root, bg="#0b1220", height=44)
        hdr.pack(fill="x")
        hdr.pack_propagate(False)
        hdr.bind("<ButtonPress-1>", lambda e: setattr(self, "dx", e.x) or setattr(self, "dy", e.y))
        hdr.bind("<B1-Motion>", lambda e: self.geometry(f"+{self.winfo_x() + e.x - self.dx}+{self.winfo_y() + e.y - self.dy}"))

        ic = tk.Canvas(hdr, width=28, height=28, bg="#0b1220", highlightthickness=0)
        ic.pack(side="left", padx=(6, 10), pady=8)
        if HAS_PIL:
            s = 4
            img = Image.new("RGBA", (28 * s, 28 * s), _hex_rgba("#0b1220", 255))
            d = ImageDraw.Draw(img)
            d.ellipse((2 * s, 2 * s, 26 * s, 26 * s), fill=_hex_rgba("#2563eb", 255), outline=_hex_rgba("#60a5fa", 255), width=s)
            d.rounded_rectangle((7 * s, 10 * s, 21 * s, 19 * s), radius=2 * s, outline=(255, 255, 255, 245), width=int(1.4 * s))
            d.line([(8 * s, 11 * s), (14 * s, 15.5 * s), (20 * s, 11 * s)], fill=(255, 255, 255, 245), width=int(1.4 * s), joint="curve")
            d.ellipse((19 * s, 3 * s, 26 * s, 10 * s), fill=_hex_rgba("#22c55e", 255), outline=_hex_rgba("#0b1220", 255), width=s)
            self._hdr_icon_img = ImageTk.PhotoImage(img.resize((28, 28), Image.Resampling.LANCZOS))
            ic.create_image(0, 0, anchor="nw", image=self._hdr_icon_img)
        else:
            ic.create_oval(2, 2, 26, 26, fill="#2563eb", outline="#60a5fa", width=1.2)
            ic.create_line(8, 11, 8, 18, 20, 18, 20, 11, 8, 11, fill="#ffffff", width=1.4, joinstyle="round")
            ic.create_line(8, 11, 14, 15, 20, 11, fill="#ffffff", width=1.4, joinstyle="round")
            ic.create_oval(19, 3, 26, 10, fill="#22c55e", outline="#0b1220", width=1.2)

        tk.Label(hdr, text=APP_TITLE, bg="#0b1220", fg="#f8fafc", font=("Segoe UI", 11, "bold")).pack(side="left")

        CircleWinBtn(hdr, "close", self.close_app, bg="#0b1220", hv="#7f1d1d", fg="#94a3b8", hv_fg="#ffffff").pack(
            side="right", padx=(4, 4), pady=8
        )
        CircleWinBtn(hdr, "min", self.minimize_app, bg="#0b1220", hv="#1e293b", fg="#94a3b8", hv_fg="#ffffff").pack(
            side="right", padx=2, pady=8
        )

        # Панель ввода
        cred_row = tk.Frame(root, bg="#0b1220", height=48)
        cred_row.pack(fill="x", padx=8, pady=(8, 12))
        cred_row.pack_propagate(False)

        tk.Label(
            cred_row,
            text="Данные:",
            bg="#0b1220",
            fg="#94a3b8",
            font=("Segoe UI", 10, "bold"),
        ).pack(side="left", padx=(4, 10))

        self.entry_canvas = tk.Canvas(cred_row, bg="#0b1220", height=42, highlightthickness=0)
        self.entry_canvas.pack(side="left", fill="x", expand=True, padx=(0, 10))

        self.cred_var = tk.StringVar()
        self.cred_entry = tk.Entry(
            self.entry_canvas,
            textvariable=self.cred_var,
            bg="#080e1a",
            fg="#f1f5f9",
            disabledbackground="#080e1a",
            disabledforeground="#94a3b8",
            insertbackground="#60a5fa",
            relief="flat",
            bd=0,
            font=("Consolas", 10),
        )
        self.entry_win = self.entry_canvas.create_window(16, 21, anchor="w", window=self.cred_entry)
        self.entry_canvas.bind("<Configure>", self._rsz_entry)
        self.cred_entry.bind("<Return>", lambda e: self.start_once())
        self.cred_entry.bind("<<Paste>>", self._on_paste)
        self.cred_entry.bind("<Control-KeyPress>", self._on_ctrl_key)
        self.cred_entry.bind("<Shift-Insert>", self._on_paste)
        self.cred_entry.bind("<Button-3>", self._on_paste)

        self.sbtn = PillBtn(
            cred_row, "Start", self.toggle, w=136, h=42,
            bg="#1d4ed8", hv="#2563eb", fg="#eff6ff", bd="#3b82f6", icon="play"
        )
        self.sbtn.pack(side="right")

        self.mbtn = PillBtn(
            cred_row, "", self.open_last_email, w=42, h=42,
            bg="#132038", hv="#1d3154", fg="#e2e8f0", bd="#263c63",
            circle=True, icon="open_mail"
        )
        self.mbtn.set_enabled(False)
        self.mbtn.pack(side="right", padx=(0, 8))

        # Лог-консоль
        wrap = tk.Frame(root, bg="#0b1220")
        wrap.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.lc = tk.Canvas(wrap, bg="#0b1220", highlightthickness=0)
        self.lc.pack(fill="both", expand=True)
        self.lt = tk.Text(
            self.lc,
            bg="#080e1a",
            fg="#94a3b8",
            relief="flat",
            bd=0,
            font=("Consolas", 10),
            wrap="word",
            state="disabled",
            padx=12,
            pady=10,
        )
        self.lw = self.lc.create_window(10, 10, anchor="nw", window=self.lt)
        self.lc.bind("<Configure>", self.rsz)

    def _rsz_entry(self, e):
        self.entry_canvas.delete("eb")
        if e.width > 20 and e.height > 4:
            r = (e.height - 2) // 2
            if HAS_PIL:
                self._entry_img = make_aa_rrect_image(
                    e.width, e.height, r, "#080e1a", "#1e3050", "#0b1220", width=1.2
                )
                self.entry_canvas.create_image(0, 0, anchor="nw", image=self._entry_img, tags="eb")
            else:
                rrect(self.entry_canvas, 1, 1, e.width - 1, e.height - 1, r,
                      fill="#080e1a", outline="#1e3050", width=1.2, tags="eb")
            self.entry_canvas.tag_lower("eb")
            self.entry_canvas.itemconfigure(self.entry_win, width=max(40, e.width - 32))

    def rsz(self, e):
        self.lc.delete("b")
        if e.width > 10 and e.height > 10:
            if HAS_PIL:
                self._log_img = make_aa_rrect_image(
                    e.width, e.height, 18, "#080e1a", "#1e3050", "#0b1220", width=1.2
                )
                self.lc.create_image(0, 0, anchor="nw", image=self._log_img, tags="b")
            else:
                rrect(self.lc, 1, 1, e.width - 1, e.height - 1, 18,
                      fill="#080e1a", outline="#1e3050", width=1.2, tags="b")
            self.lc.tag_lower("b")
            self.lc.itemconfigure(self.lw, width=e.width - 20, height=e.height - 20)

    def minimize_app(self):
        if os.name == "nt":
            try:
                hwnd = ctypes.windll.user32.GetParent(self.winfo_id())
                ctypes.windll.user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
                return
            except Exception:
                pass
        self.iconify()

    def close_app(self):
        self.running = False
        self._close_imap_async()
        self.destroy()

    def log(self, msg):
        line = f"[{datetime.now().strftime('%H:%M:%S')}] > {msg}\n"
        self.after(
            0,
            lambda: (
                self.lt.config(state="normal"),
                self.lt.insert("end", line),
                self.lt.see("end"),
                self.lt.config(state="disabled"),
            ),
        )

    def set_session_ui(self, active):
        def _upd():
            self.running = active
            if active:
                self.sbtn.text = "Stop"
                self.sbtn.icon = "stop"
                self.sbtn.bg, self.sbtn.hv, self.sbtn.fg, self.sbtn.bd = (
                    "#7f1d1d", "#991b1b", "#fee2e2", "#ef4444"
                )
                self.cred_entry.config(state="disabled")
                self.mbtn.set_enabled(True)
            else:
                self.sbtn.text = "Start"
                self.sbtn.icon = "play"
                self.sbtn.bg, self.sbtn.hv, self.sbtn.fg, self.sbtn.bd = (
                    "#1d4ed8", "#2563eb", "#eff6ff", "#3b82f6"
                )
                self.cred_entry.config(state="normal")
                self.mbtn.set_enabled(False)
            self.sbtn.draw()

        self.after(0, _upd)

    def _close_imap_async(self):
        client = self.imap_client
        self.imap_client = None
        if client is not None:
            def _bye():
                try:
                    if getattr(client, "sock", None):
                        client.sock.settimeout(2)
                    client.logout()
                except Exception:
                    pass
            threading.Thread(target=_bye, daemon=True).start()

    def _on_ctrl_key(self, event):
        if event.keycode == 86:
            return self._on_paste(event)
        return None

    def _on_paste(self, event=None):
        if self.running:
            return "break"
        try:
            clip = self.clipboard_get()
        except tk.TclError:
            self.log("Ошибка вставки: буфер обмена пуст или недоступен.")
            return "break"

        cleaned = clip.strip()
        try:
            address, password = parse_credentials(cleaned)
        except ValueError as exc:
            self.log(f"Ошибка вставки: {exc}")
            return "break"

        self.cred_var.set(f"{address}:{password}")
        self.cred_entry.icursor("end")
        return "break"

    def _show_viewer(self, email_data):
        try:
            if self.viewer is not None and self.viewer.winfo_exists():
                self.viewer.destroy()
            self.viewer = EmailViewer(self, *email_data)
        except Exception as exc:
            self.log(f"Ошибка открытия окна письма: {exc}")

    def _fetch_once_locked(self, address, password):
        context = make_ssl_context()
        if self.imap_client is None:
            self.imap_client = connect_imap_session(
                address, password, context, log_fn=self.log
            )
            if not self.running:
                return None
            self.log("STARTTLS установлен; чтение последнего письма из INBOX...")

        try:
            return fetch_latest_with_uid_from_client(self.imap_client)
        except (imaplib.IMAP4.abort, OSError, ssl.SSLError):
            try:
                self.imap_client.logout()
            except Exception:
                pass
            self.imap_client = connect_imap_session(
                address, password, context, log_fn=self.log
            )
            if not self.running:
                return None
            return fetch_latest_with_uid_from_client(self.imap_client)

    def open_last_email(self):
        if not self.running or not self.active_creds:
            self.log("Сначала нажмите Start для привязки к почте.")
            return
        if self.busy:
            self.log("Дождитесь завершения текущей проверки...")
            return

        address, password = self.active_creds
        self.busy = True
        self.log(f"Открытие последнего письма для {address}...")

        def _open():
            try:
                with self.imap_lock:
                    res = self._fetch_once_locked(address, password)
                if not self.running:
                    return
                if res is None:
                    self.log("Почта пуста (писем нет).")
                    return
                uid_str, subject, sender, date_text, code, body_text, html_text = res
                self.last_seen_uid = uid_str
                email_data = (subject, sender, date_text, code, body_text, html_text)
                self.after(0, lambda data=email_data: self._show_viewer(data))
            except Exception as exc:
                self.log(f"Ошибка: {exc}")
            finally:
                self.busy = False

        threading.Thread(target=_open, daemon=True).start()

    def start_once(self):
        if not self.running:
            self.toggle()

    def toggle(self):
        if not self.running:
            raw = self.cred_var.get()
            try:
                address, password = parse_credentials(raw)
            except ValueError as exc:
                self.log(f"Ошибка ввода: {exc}")
                return

            self.running = True
            self.active_creds = (address, password)
            self.last_seen_uid = None
            self.set_session_ui(True)
            self.log(f"Подключение к {IMAP_HOST}:{IMAP_PORT} для {address} (автопроверка каждые {POLL_INTERVAL_SEC}с)...")
            threading.Thread(target=self.poll_loop, args=(address, password), daemon=True).start()
        else:
            self.running = False
            self.active_creds = None
            self.last_seen_uid = None
            self.set_session_ui(False)
            self._close_imap_async()
            self.log("Остановлено. TLS Соединение отключено.")

    def poll_loop(self, address, password):
        first_check = True
        while self.running:
            self.busy = True
            try:
                with self.imap_lock:
                    if not self.running:
                        break
                    res = self._fetch_once_locked(address, password)
                if not self.running:
                    break

                if res is None:
                    self.log("Почта пуста (писем нет).")
                else:
                    uid_str, subject, sender, date_text, code, _, _ = res
                    if first_check or uid_str != self.last_seen_uid:
                        self.last_seen_uid = uid_str
                        self.log(f"Тема: {subject or '(без темы)'}")
                        self.log(f"От: {sender or '(неизвестный отправитель)'}")
                        self.log(f"Дата: {date_text or '(неизвестна)'}")
                        if code:
                            self.log(f"ШЕСТИЗНАЧНЫЙ КОД: {code}")
                        else:
                            self.log("В последнем письме из INBOX не найден шестизначный код.")
                    else:
                        self.log("Код старый (новых писем нет).")
                first_check = False
            except ssl.SSLCertVerificationError as exc:
                self.log(f"Ошибка TLS при подключении к IMAP: {exc}")
                break
            except imaplib.IMAP4.error as exc:
                self.log(f"Ошибка входа/чтения IMAP: {exc}")
            except (OSError, ssl.SSLError, TimeoutError) as exc:
                self.log(f"Ошибка соединения: {exc}")
            except Exception as exc:
                self.log(f"Ошибка: {exc}")
            finally:
                self.busy = False

            for _ in range(POLL_INTERVAL_SEC * 2):
                if not self.running:
                    return
                time.sleep(0.5)


if __name__ == "__main__":
    App().mainloop()
