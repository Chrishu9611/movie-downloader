import tkinter as tk
from tkinter import ttk, messagebox
import webbrowser
import os
import threading
import time
import sys
import io
from urllib.parse import urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from src.cnmkv import CNmkvCrawler
from src.hdzu import HdzuCrawler
from src.deduplicator import Deduplicator
from src.excel_exporter import export_to_excel
from src.crawler import BaseCrawler
import config

# Lazy import Pillow
try:
    from PIL import Image, ImageDraw, ImageTk
    HAS_PIL = True
except Exception:
    HAS_PIL = False

# Apple-style color palette
BG_COLOR = "#F5F5F7"
CARD_BG = "#FFFFFF"
PRIMARY = "#007AFF"
TEXT = "#1D1D1F"
TEXT_SECONDARY = "#86868B"
BORDER = "#D2D2D7"
HOVER_BG = "#E8E8ED"
SELECTED_BG = "#007AFF"
SELECTED_TEXT = "#FFFFFF"
DANGER = "#FF3B30"


class CheckboxIcons:
    def __init__(self, master):
        self.master = master
        self._unchecked = None
        self._checked = None
        self._build()

    def _build(self):
        if not HAS_PIL:
            return
        size = 18
        # Unchecked: rounded gray border
        img_u = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw_u = ImageDraw.Draw(img_u)
        if hasattr(draw_u, "rounded_rectangle"):
            draw_u.rounded_rectangle([1, 1, size - 1, size - 1], radius=4, outline="#C7C7CC", width=2)
        else:
            draw_u.rectangle([1, 1, size - 1, size - 1], outline="#C7C7CC", width=2)
        self._unchecked = ImageTk.PhotoImage(img_u, master=self.master)

        # Checked: blue fill with white checkmark
        img_c = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw_c = ImageDraw.Draw(img_c)
        if hasattr(draw_c, "rounded_rectangle"):
            draw_c.rounded_rectangle([0, 0, size - 1, size - 1], radius=4, fill=PRIMARY)
        else:
            draw_c.rectangle([0, 0, size - 1, size - 1], fill=PRIMARY)
        # Checkmark
        draw_c.line([(4, size // 2 + 1), (8, size - 4), (size - 4, 4)], fill="white", width=2)
        self._checked = ImageTk.PhotoImage(img_c, master=self.master)

    @property
    def unchecked(self):
        return self._unchecked

    @property
    def checked(self):
        return self._checked


class MovieTooltip:
    def __init__(self, master):
        self.master = master
        self.tip = None
        self.label_img = None
        self.label_text = None
        self._pending = None
        self._photo = None

    def show(self, movie, x, y):
        self.hide()
        self.tip = tk.Toplevel(self.master)
        self.tip.overrideredirect(True)
        self.tip.configure(
            bg=CARD_BG,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        self.tip.attributes("-topmost", True)

        # Image placeholder
        self.label_img = tk.Label(self.tip, bg=CARD_BG, text="加载中...", fg=TEXT_SECONDARY)
        self.label_img.pack(padx=12, pady=(12, 6))

        # Text
        desc = movie.get("description", "暂无简介")
        self.label_text = tk.Label(
            self.tip, bg=CARD_BG, fg=TEXT, font=("Microsoft YaHei", 10),
            text=desc, wraplength=280, justify="left", anchor="nw"
        )
        self.label_text.pack(padx=12, pady=(0, 12))

        # Position
        self._position(x, y)

        # Async load cover (prefer local path)
        cover_path = movie.get("cover_path", "")
        cover_url = movie.get("cover_url", "")
        target = cover_path if cover_path else cover_url
        if target and HAS_PIL:
            self._pending = target
            threading.Thread(target=self._load_image, args=(target,), daemon=True).start()

    def _load_image(self, url_or_path):
        try:
            if os.path.exists(url_or_path):
                img = Image.open(url_or_path)
            else:
                session = BaseCrawler("tmp", "").session
                resp = session.get(url_or_path, timeout=(5, 8))
                resp.raise_for_status()
                img = Image.open(io.BytesIO(resp.content))
            # Resize to max 200px width
            w, h = img.size
            if w > 200:
                ratio = 200 / w
                w, h = 200, int(h * ratio)
                img = img.resize((w, h), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img, master=self.master)
            self.master.after(0, lambda: self._set_image(photo, w, h))
        except Exception:
            self.master.after(0, lambda: self._set_image(None, 0, 0))

    def _set_image(self, photo, w, h):
        if self.tip is None or not self.tip.winfo_exists():
            return
        self._photo = photo
        if photo:
            self.label_img.config(image=photo, text="", width=w, height=h)
        else:
            self.label_img.config(text="无法加载封面", fg=TEXT_SECONDARY)

    def _position(self, x, y):
        if self.tip is None:
            return
        # Offset slightly right and down from cursor
        tip_x = x + 20
        tip_y = y + 20
        # Keep inside screen
        sw = self.master.winfo_screenwidth()
        sh = self.master.winfo_screenheight()
        self.tip.update_idletasks()
        tw = self.tip.winfo_width()
        th = self.tip.winfo_height()
        if tip_x + tw > sw:
            tip_x = x - tw - 10
        if tip_y + th > sh:
            tip_y = y - th - 10
        self.tip.geometry(f"+{tip_x}+{tip_y}")

    def hide(self):
        if self.tip and self.tip.winfo_exists():
            self.tip.destroy()
        self.tip = None
        self._photo = None
        self._pending = None


class MovieDownloaderApp:
    def __init__(self, root):
        self.root = root
        self.root.title("电影自动下载器")
        self.root.geometry("1400x800")
        self.root.minsize(1100, 600)
        self.root.configure(bg=BG_COLOR)

        self.dedup = Deduplicator()
        self.movies = []
        self.filtered_movies = []
        self.checked_ids = set()
        self.tooltip = MovieTooltip(self.root)
        self._hover_job = None
        self._last_hover_iid = None
        self._crawl_stop = False
        self.new_movie_keys = set()
        self._select_all_state = False
        self.active_filters = {}
        self._filter_popup = None

        self.icons = CheckboxIcons(self.root)
        self._create_ui()
        self.load_data()

    def _create_ui(self):
        # Configure ttk style for flat look
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("Treeview",
                        background=CARD_BG,
                        foreground=TEXT,
                        fieldbackground=CARD_BG,
                        rowheight=32,
                        borderwidth=0,
                        font=("Microsoft YaHei", 10))
        style.configure("Treeview.Heading",
                        background=CARD_BG,
                        foreground=TEXT_SECONDARY,
                        font=("Microsoft YaHei", 10, "bold"),
                        borderwidth=0,
                        relief="flat")
        style.map("Treeview",
                  background=[("selected", SELECTED_BG)],
                  foreground=[("selected", SELECTED_TEXT)])
        style.layout("Treeview.Heading", [
            ("Treeheading.cell", {"sticky": "nswe"}),
            ("Treeheading.border", {"sticky": "nswe", "children": [
                ("Treeheading.padding", {"sticky": "nswe", "children": [
                    ("Treeheading.image", {"sticky": ""}),
                    ("Treeheading.text", {"sticky": "we"})
                ]})
            ]})
        ])

        # Top toolbar card
        toolbar = tk.Frame(self.root, bg=CARD_BG, padx=16, pady=12)
        toolbar.pack(fill=tk.X, padx=16, pady=(16, 0))

        # Title
        tk.Label(toolbar, text="电影自动下载器", bg=CARD_BG, fg=TEXT,
                 font=("Microsoft YaHei", 16, "bold")).pack(side=tk.LEFT)

        # Buttons
        btn_pad = {"padx": 8, "pady": 6}
        tk.Button(toolbar, text="立即爬取", command=self.on_crawl,
                  bg=PRIMARY, fg="white", activebackground="#0056D3", activeforeground="white",
                  relief="flat", bd=0, highlightthickness=0, cursor="hand2",
                  font=("Microsoft YaHei", 10), **btn_pad).pack(side=tk.LEFT, padx=(24, 8))

        tk.Button(toolbar, text="批量下载", command=self.on_download,
                  bg=PRIMARY, fg="white", activebackground="#0056D3", activeforeground="white",
                  relief="flat", bd=0, highlightthickness=0, cursor="hand2",
                  font=("Microsoft YaHei", 10), **btn_pad).pack(side=tk.LEFT, padx=8)

        tk.Button(toolbar, text="删除选中", command=self.on_delete_selected,
                  bg=CARD_BG, fg=DANGER, activebackground=HOVER_BG, activeforeground=DANGER,
                  relief="flat", bd=1, highlightthickness=0, cursor="hand2",
                  font=("Microsoft YaHei", 10), highlightbackground=BORDER, **btn_pad).pack(side=tk.LEFT, padx=8)

        tk.Button(toolbar, text="导出Excel", command=self.on_export,
                  bg=CARD_BG, fg=PRIMARY, activebackground=HOVER_BG, activeforeground=PRIMARY,
                  relief="flat", bd=1, highlightthickness=0, cursor="hand2",
                  font=("Microsoft YaHei", 10), highlightbackground=BORDER, **btn_pad).pack(side=tk.LEFT, padx=8)

        tk.Button(toolbar, text="清空筛选", command=self.reset_filters,
                  bg=CARD_BG, fg=TEXT_SECONDARY, activebackground=HOVER_BG, activeforeground=TEXT,
                  relief="flat", bd=1, highlightthickness=0, cursor="hand2",
                  font=("Microsoft YaHei", 10), highlightbackground=BORDER, **btn_pad).pack(side=tk.LEFT, padx=8)

        tk.Button(toolbar, text="重置数据", command=self.on_reset,
                  bg=CARD_BG, fg=DANGER, activebackground=HOVER_BG, activeforeground=DANGER,
                  relief="flat", bd=1, highlightthickness=0, cursor="hand2",
                  font=("Microsoft YaHei", 10), highlightbackground=BORDER, **btn_pad).pack(side=tk.LEFT, padx=8)

        # Search
        search_frame = tk.Frame(toolbar, bg=BORDER, padx=1, pady=1)
        search_frame.pack(side=tk.RIGHT, padx=(16, 0))
        search_inner = tk.Frame(search_frame, bg=CARD_BG)
        search_inner.pack()
        tk.Label(search_inner, text="搜索", bg=CARD_BG, fg=TEXT_SECONDARY,
                 font=("Microsoft YaHei", 10)).pack(side=tk.LEFT, padx=(8, 4))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *args: self.on_search())
        search_entry = tk.Entry(search_inner, textvariable=self.search_var, width=24,
                                relief="flat", bd=0, highlightthickness=0, bg=CARD_BG, fg=TEXT,
                                font=("Microsoft YaHei", 10))
        search_entry.pack(side=tk.LEFT, padx=(0, 8), pady=6)

        # Status label in toolbar
        self.status_label = tk.Label(toolbar, text="就绪", bg=CARD_BG, fg=TEXT_SECONDARY,
                                     font=("Microsoft YaHei", 10))
        self.status_label.pack(side=tk.RIGHT, padx=16)

        # Main content area (left: table, right: detail panel)
        paned = tk.PanedWindow(self.root, orient=tk.HORIZONTAL, bg=BG_COLOR,
                               sashrelief="flat", sashwidth=4)
        paned.pack(fill=tk.BOTH, expand=True, padx=16, pady=16)

        # Left: Table card
        left_frame = tk.Frame(paned, bg=CARD_BG)
        paned.add(left_frame, minsize=600, stretch="always")

        columns = ("name", "year", "genre", "size", "source", "link_type", "is_downloaded", "is_edited")
        self.tree = ttk.Treeview(left_frame, columns=columns, show="tree headings",
                                 selectmode="browse")
        self.tree.heading("#0", text="", image=(self.icons.unchecked if self.icons.unchecked else ""),
                          command=self.on_select_all)
        self.tree.column("#0", width=48, anchor="center", minwidth=48, stretch=False)
        self.tree.tag_configure("new", foreground="#FF3B30")

        self._column_names = {
            "name": "电影名", "year": "年份", "genre": "分类",
            "size": "文件大小", "source": "来源", "link_type": "链接类型",
            "is_downloaded": "已下载", "is_edited": "已剪辑"
        }
        for col in columns:
            self.tree.heading(col, text=self._column_names[col],
                              command=lambda c=col: self._open_column_filter(c))

        self.tree.column("name", width=180, anchor="w", stretch=False)
        self.tree.column("year", width=50, anchor="center", stretch=False)
        self.tree.column("genre", width=60, anchor="center", stretch=False)
        self.tree.column("size", width=70, anchor="center", stretch=False)
        self.tree.column("source", width=60, anchor="center", stretch=False)
        self.tree.column("link_type", width=80, anchor="center", stretch=False)
        self.tree.column("is_downloaded", width=55, anchor="center", stretch=False)
        self.tree.column("is_edited", width=55, anchor="center", stretch=False)

        # Checked count label at bottom of left panel
        self.checked_label = tk.Label(left_frame, text="已勾选 0 部", bg=CARD_BG, fg=PRIMARY,
                                      font=("Microsoft YaHei", 10, "bold"),
                                      anchor=tk.W, padx=8)
        self.checked_label.pack(side=tk.BOTTOM, fill=tk.X, padx=8, pady=(0, 8))

        vsb = ttk.Scrollbar(left_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        # Bind events
        self.tree.bind("<ButtonRelease-1>", self.on_tree_click)
        self.tree.bind("<Motion>", self.on_tree_hover)
        self.tree.bind("<Leave>", self.on_tree_leave)
        self.tree.bind("<Double-1>", self.on_tree_double_click)
        self.tree.bind("<<TreeviewSelect>>", self.on_tree_select)

        # Right: Detail panel
        right_frame = tk.Frame(paned, bg=CARD_BG, width=360)
        paned.add(right_frame, minsize=300, stretch="never")

        self._build_detail_panel(right_frame)

        # Bottom status
        self.bottom_status = tk.Label(self.root, text="共 0 部电影 | 已勾选 0 部",
                                      bg=BG_COLOR, fg=TEXT_SECONDARY,
                                      font=("Microsoft YaHei", 10), anchor=tk.W, padx=16, pady=8)
        self.bottom_status.pack(side=tk.BOTTOM, fill=tk.X)

    def _build_detail_panel(self, parent):
        # Top half: cover (left) + meta info (right)
        top_frame = tk.Frame(parent, bg=CARD_BG)
        top_frame.pack(fill=tk.BOTH, expand=False, padx=8, pady=(16, 8))

        # Left: Cover image
        cover_frame = tk.Frame(top_frame, bg=CARD_BG)
        cover_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.detail_cover = tk.Label(cover_frame, bg=CARD_BG, text="请选择电影",
                                     fg=TEXT_SECONDARY, font=("Microsoft YaHei", 10))
        self.detail_cover.pack(expand=True)

        # Right: Meta info
        meta_frame = tk.Frame(top_frame, bg=CARD_BG)
        meta_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(16, 0))

        self.detail_title = tk.Label(meta_frame, bg=CARD_BG, fg=TEXT,
                                     font=("Microsoft YaHei", 13, "bold"),
                                     wraplength=160, justify="left", anchor="nw")
        self.detail_title.pack(fill=tk.X, pady=(0, 12))

        self.detail_year = tk.Label(meta_frame, bg=CARD_BG, fg=TEXT_SECONDARY,
                                    font=("Microsoft YaHei", 10), anchor="w")
        self.detail_year.pack(fill=tk.X, pady=(0, 4))

        self.detail_genre = tk.Label(meta_frame, bg=CARD_BG, fg=TEXT_SECONDARY,
                                     font=("Microsoft YaHei", 10), anchor="w")
        self.detail_genre.pack(fill=tk.X, pady=(0, 4))

        self.detail_source = tk.Label(meta_frame, bg=CARD_BG, fg=TEXT_SECONDARY,
                                      font=("Microsoft YaHei", 10), anchor="w")
        self.detail_source.pack(fill=tk.X, pady=(0, 4))

        self.detail_size = tk.Label(meta_frame, bg=CARD_BG, fg=TEXT_SECONDARY,
                                    font=("Microsoft YaHei", 10), anchor="w")
        self.detail_size.pack(fill=tk.X, pady=(0, 4))

        self.detail_link_type = tk.Label(meta_frame, bg=CARD_BG, fg=TEXT_SECONDARY,
                                         font=("Microsoft YaHei", 10), anchor="w")
        self.detail_link_type.pack(fill=tk.X, pady=(0, 8))

        self.detail_link = tk.Label(meta_frame, bg=CARD_BG, fg=PRIMARY,
                                    font=("Microsoft YaHei", 10, "underline"),
                                    cursor="hand2", wraplength=160, justify="left",
                                    anchor="w")
        self.detail_link.pack(fill=tk.X)
        self.detail_link.bind("<Button-1>", self._on_detail_link_click)

        # Bottom half: Description
        bottom_frame = tk.Frame(parent, bg=CARD_BG)
        bottom_frame.pack(fill=tk.BOTH, expand=True, padx=8, pady=(8, 16))

        tk.Label(bottom_frame, text="简介", bg=CARD_BG, fg=TEXT_SECONDARY,
                 font=("Microsoft YaHei", 10, "bold")).pack(anchor="w")

        desc_frame = tk.Frame(bottom_frame, bg=CARD_BG)
        desc_frame.pack(fill=tk.BOTH, expand=True, pady=(4, 0))

        self.detail_desc = tk.Text(desc_frame, bg=CARD_BG, fg=TEXT,
                                   font=("Microsoft YaHei", 10),
                                   wrap="word", relief="flat", highlightthickness=0,
                                   padx=8, pady=4)
        self.detail_desc.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self.detail_desc.config(state="disabled")

        desc_scroll = ttk.Scrollbar(desc_frame, orient="vertical", command=self.detail_desc.yview)
        desc_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.detail_desc.configure(yscrollcommand=desc_scroll.set)

        self._detail_photo = None
        self._detail_pending = None
        self._detail_link_url = ""

    def _show_detail(self, movie):
        self._detail_pending = None
        self.detail_title.config(text=movie.get("name", ""))
        self.detail_year.config(text=f"年份：{movie.get('year', '-')}")
        self.detail_genre.config(text=f"分类：{movie.get('genre', '-')}")
        self.detail_source.config(text=f"来源：{movie.get('source', '-')}")
        self.detail_size.config(text=f"大小：{movie.get('size', '-')}")
        self.detail_link_type.config(text=f"类型：{movie.get('link_type', '-')}")

        link = movie.get("link", "")
        self._detail_link_url = link
        self.detail_link.config(text=link if link else "无下载链接")

        desc = movie.get("description", "") or "暂无简介"
        self.detail_desc.config(state="normal")
        self.detail_desc.delete("1.0", tk.END)
        self.detail_desc.insert("1.0", desc)
        self.detail_desc.config(state="disabled")

        # Async load cover (prefer local path)
        cover_path = movie.get("cover_path", "")
        cover_url = movie.get("cover_url", "")
        target = cover_path if cover_path else cover_url
        if target and HAS_PIL:
            self.detail_cover.config(text="加载中...", image="")
            self._detail_pending = target
            name = movie.get("name", "")
            year = movie.get("year", "")
            threading.Thread(target=self._load_detail_image, args=(target, cover_url, name, year), daemon=True).start()
        else:
            self._detail_photo = None
            self.detail_cover.config(text="暂无封面", image="")

    def _load_detail_image(self, url_or_path, cover_url, name, year):
        try:
            if os.path.exists(url_or_path):
                img = Image.open(url_or_path)
            else:
                session = BaseCrawler("tmp", "").session
                resp = session.get(url_or_path, timeout=(5, 8))
                resp.raise_for_status()
                img = Image.open(io.BytesIO(resp.content))
                # Save to local cache if loaded from network and we have movie info
                if cover_url and name:
                    try:
                        import hashlib
                        ext = cover_url.split("?")[0].split(".")[-1]
                        if ext not in ("jpg", "jpeg", "png", "webp", "gif"):
                            ext = "jpg"
                        filename = hashlib.md5(cover_url.encode()).hexdigest() + "." + ext
                        filepath = os.path.join(config.COVERS_DIR, filename)
                        if not os.path.exists(filepath):
                            with open(filepath, "wb") as f:
                                f.write(resp.content)
                            # Update DB
                            self.dedup._update_cover_path(name, year, filepath)
                            # Update in-memory movie
                            for m in self.movies:
                                if m.get("name") == name and m.get("year", "") == year:
                                    m["cover_path"] = filepath
                                    break
                    except Exception:
                        pass
            w, h = img.size
            max_w = 300
            if w > max_w:
                ratio = max_w / w
                w, h = max_w, int(h * ratio)
                img = img.resize((w, h), Image.LANCZOS)
            photo = ImageTk.PhotoImage(img, master=self.root)
            self.root.after(0, lambda: self._set_detail_image(photo))
        except Exception:
            self.root.after(0, lambda: self._set_detail_image(None))

    def _set_detail_image(self, photo):
        if self._detail_pending is None:
            return
        self._detail_photo = photo
        if photo:
            self.detail_cover.config(image=photo, text="")
        else:
            self.detail_cover.config(text="无法加载封面", image="")

    def _on_detail_link_click(self, event):
        if self._detail_link_url:
            webbrowser.open(self._detail_link_url)

    def on_tree_select(self, event):
        iid = self.tree.focus()
        if not iid:
            return
        idx = int(iid)
        if 0 <= idx < len(self.filtered_movies):
            movie = self.filtered_movies[idx]
            self._show_detail(movie)

    def load_data(self):
        self.movies = self.dedup.get_all()
        self.apply_filters()

    def refresh_table(self, movies):
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.filtered_movies = movies
        self.checked_ids.clear()
        self._select_all_state = False
        self.tree.heading("#0", text="", image=(self.icons.unchecked if self.icons.unchecked else ""))

        img = self.icons.unchecked if self.icons.unchecked else ""
        for i, movie in enumerate(movies):
            iid = str(i)
            tags = ()
            if (movie.get("name"), movie.get("year", "")) in self.new_movie_keys:
                tags = ("new",)
            self.tree.insert("", tk.END, iid=iid, image=img, values=(
                movie.get("name", ""),
                movie.get("year", ""),
                movie.get("genre", ""),
                movie.get("size", ""),
                movie.get("source", ""),
                movie.get("link_type", ""),
                "☑" if movie.get("is_downloaded") else "☐",
                "☑" if movie.get("is_edited") else "☐",
            ), tags=tags)
        self.update_status()

    def on_select_all(self):
        all_iids = self.tree.get_children()
        if not all_iids:
            return
        if self._select_all_state:
            self.checked_ids.clear()
            img = self.icons.unchecked if self.icons.unchecked else ""
            for iid in all_iids:
                self.tree.item(iid, image=img)
            self.tree.heading("#0", text="", image=img)
            self._select_all_state = False
        else:
            self.checked_ids = set(all_iids)
            img = self.icons.checked if self.icons.checked else ""
            for iid in all_iids:
                self.tree.item(iid, image=img)
            self.tree.heading("#0", text="", image=img)
            self._select_all_state = True
        self.update_status()

    def _update_heading_text(self, column):
        base = self._column_names.get(column, column)
        if column in self.active_filters:
            if column == "year":
                yf, yt = self.active_filters[column]
                parts = []
                if yf is not None:
                    parts.append(f"≥{yf}")
                if yt is not None:
                    parts.append(f"≤{yt}")
                label = " ".join(parts) if parts else ""
                self.tree.heading(column, text=f"{base} ▼ {label}")
            else:
                self.tree.heading(column, text=f"{base} ▼")
        else:
            self.tree.heading(column, text=base)

    def _open_column_filter(self, column):
        if self._filter_popup and self._filter_popup.winfo_exists():
            self._filter_popup.destroy()

        if column == "year":
            self._open_year_filter()
            return

        field = column
        is_bool = field in ("is_downloaded", "is_edited")

        # Extract unique values from all movies
        values = []
        seen = set()
        for m in self.movies:
            raw = m.get(field, "")
            if is_bool:
                disp = "已下载" if raw else "未下载"
            else:
                disp = raw if raw else "（空白）"
            key = (raw, disp)
            if key not in seen:
                seen.add(key)
                values.append(key)
        values.sort(key=lambda x: x[1])

        if not values:
            return

        active_set = self.active_filters.get(column, set())
        if not active_set:
            active_set = {v[0] for v in values}

        popup = tk.Toplevel(self.root)
        popup.title(f"筛选 - {self._column_names.get(column, column)}")
        popup.geometry("260x480")
        popup.transient(self.root)
        popup.grab_set()
        popup.configure(bg=CARD_BG)
        popup.resizable(False, False)

        # Search
        tk.Label(popup, text="搜索", bg=CARD_BG, fg=TEXT_SECONDARY,
                 font=("Microsoft YaHei", 9)).pack(anchor="w", padx=12, pady=(12, 4))
        search_var = tk.StringVar()
        search_entry = tk.Entry(popup, textvariable=search_var, relief="flat", bd=1,
                                highlightthickness=1, highlightbackground=BORDER,
                                bg=CARD_BG, fg=TEXT, font=("Microsoft YaHei", 10))
        search_entry.pack(fill=tk.X, padx=12, pady=(0, 8))

        # Options frame with scrollbar
        outer = tk.Frame(popup, bg=CARD_BG)
        outer.pack(fill=tk.BOTH, expand=True, padx=12, pady=(0, 8))

        vsb = ttk.Scrollbar(outer, orient="vertical")
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        canvas = tk.Canvas(outer, bg=CARD_BG, highlightthickness=0,
                           yscrollcommand=vsb.set)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.config(command=canvas.yview)

        inner = tk.Frame(canvas, bg=CARD_BG, width=210)
        canvas.create_window((0, 0), window=inner, anchor="nw")

        def on_inner_configure(event=None):
            inner.update_idletasks()
            h = inner.winfo_height()
            canvas.config(scrollregion=(0, 0, 210, h))

        inner.bind("<Configure>", on_inner_configure)

        check_vars = {}
        cb_widgets = {}

        def rebuild_options(term=""):
            for w in inner.winfo_children():
                w.destroy()
            term = term.lower()
            for raw, disp in values:
                if term and term not in disp.lower():
                    continue
                var = check_vars.get(raw)
                if var is None:
                    var = tk.BooleanVar(value=raw in active_set)
                    check_vars[raw] = var
                cb = tk.Checkbutton(inner, text=disp, variable=var, bg=CARD_BG, fg=TEXT,
                                    font=("Microsoft YaHei", 10), anchor="w",
                                    selectcolor=CARD_BG)
                cb.pack(fill=tk.X, pady=1)
                cb_widgets[raw] = cb
            inner.after(10, on_inner_configure)
            canvas.yview_moveto(0)

        rebuild_options()

        def on_search(*args):
            rebuild_options(search_var.get())

        search_var.trace_add("write", on_search)

        # Buttons
        btn_frame = tk.Frame(popup, bg=CARD_BG)
        btn_frame.pack(fill=tk.X, padx=12, pady=(0, 12))

        def select_all():
            for var in check_vars.values():
                var.set(True)

        def clear_all():
            for var in check_vars.values():
                var.set(False)

        def confirm():
            selected = {raw for raw, var in check_vars.items() if var.get()}
            all_raws = {v[0] for v in values}
            if selected == all_raws or not selected:
                self.active_filters.pop(column, None)
            else:
                self.active_filters[column] = selected
            self._update_heading_text(column)
            self.apply_filters()
            popup.destroy()
            self._filter_popup = None

        def cancel():
            popup.destroy()
            self._filter_popup = None

        tk.Button(btn_frame, text="全选", command=select_all, bg=CARD_BG, fg=TEXT,
                  relief="flat", bd=1, highlightbackground=BORDER,
                  font=("Microsoft YaHei", 9), padx=6).pack(side=tk.LEFT, padx=(0, 4))
        tk.Button(btn_frame, text="清空", command=clear_all, bg=CARD_BG, fg=TEXT,
                  relief="flat", bd=1, highlightbackground=BORDER,
                  font=("Microsoft YaHei", 9), padx=6).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_frame, text="确定", command=confirm, bg=PRIMARY, fg="white",
                  relief="flat", bd=0, font=("Microsoft YaHei", 9), padx=10).pack(side=tk.LEFT, padx=4)
        tk.Button(btn_frame, text="取消", command=cancel, bg=CARD_BG, fg=TEXT,
                  relief="flat", bd=1, highlightbackground=BORDER,
                  font=("Microsoft YaHei", 9), padx=6).pack(side=tk.LEFT, padx=4)

        self._filter_popup = popup

    def _open_year_filter(self):
        popup = tk.Toplevel(self.root)
        popup.title("筛选 - 年份")
        popup.geometry("240x180")
        popup.transient(self.root)
        popup.grab_set()
        popup.configure(bg=CARD_BG)
        popup.resizable(False, False)

        tk.Label(popup, text="年份范围", bg=CARD_BG, fg=TEXT_SECONDARY,
                 font=("Microsoft YaHei", 10)).pack(anchor="w", padx=16, pady=(20, 12))

        frame = tk.Frame(popup, bg=CARD_BG)
        frame.pack(fill=tk.X, padx=16)

        tk.Label(frame, text="从", bg=CARD_BG, fg=TEXT,
                 font=("Microsoft YaHei", 10)).pack(side=tk.LEFT)
        from_var = tk.StringVar()
        tk.Entry(frame, textvariable=from_var, width=8, relief="flat", bd=1,
                 highlightthickness=1, highlightbackground=BORDER,
                 bg=CARD_BG, fg=TEXT, font=("Microsoft YaHei", 10)).pack(side=tk.LEFT, padx=4)

        tk.Label(frame, text="到", bg=CARD_BG, fg=TEXT,
                 font=("Microsoft YaHei", 10)).pack(side=tk.LEFT, padx=(12, 0))
        to_var = tk.StringVar()
        tk.Entry(frame, textvariable=to_var, width=8, relief="flat", bd=1,
                 highlightthickness=1, highlightbackground=BORDER,
                 bg=CARD_BG, fg=TEXT, font=("Microsoft YaHei", 10)).pack(side=tk.LEFT, padx=4)

        if "year" in self.active_filters:
            yf, yt = self.active_filters["year"]
            if yf is not None:
                from_var.set(str(yf))
            if yt is not None:
                to_var.set(str(yt))

        def confirm():
            yf = None
            yt = None
            try:
                if from_var.get().strip():
                    yf = int(from_var.get().strip())
            except ValueError:
                pass
            try:
                if to_var.get().strip():
                    yt = int(to_var.get().strip())
            except ValueError:
                pass

            if yf is None and yt is None:
                self.active_filters.pop("year", None)
            else:
                self.active_filters["year"] = (yf, yt)

            self._update_heading_text("year")
            self.apply_filters()
            popup.destroy()
            self._filter_popup = None

        def cancel():
            popup.destroy()
            self._filter_popup = None

        def clear():
            from_var.set("")
            to_var.set("")
            self.active_filters.pop("year", None)
            self._update_heading_text("year")
            self.apply_filters()
            popup.destroy()
            self._filter_popup = None

        btn_frame = tk.Frame(popup, bg=CARD_BG)
        btn_frame.pack(fill=tk.X, padx=16, pady=(20, 16))
        tk.Button(btn_frame, text="清空", command=clear, bg=CARD_BG, fg=TEXT,
                  relief="flat", bd=1, highlightbackground=BORDER,
                  font=("Microsoft YaHei", 10), padx=10).pack(side=tk.LEFT)
        tk.Button(btn_frame, text="确定", command=confirm, bg=PRIMARY, fg="white",
                  relief="flat", bd=0, font=("Microsoft YaHei", 10), padx=16).pack(side=tk.LEFT, padx=8)
        tk.Button(btn_frame, text="取消", command=cancel, bg=CARD_BG, fg=TEXT,
                  relief="flat", bd=1, highlightbackground=BORDER,
                  font=("Microsoft YaHei", 10), padx=10).pack(side=tk.LEFT, padx=8)

        self._filter_popup = popup

    def apply_filters(self):
        keyword = self.search_var.get().strip().lower()
        filtered = self.movies

        # Column filters
        for col, allowed in self.active_filters.items():
            if col == "year":
                yf, yt = allowed
                def year_match(m, f=yf, t=yt):
                    y = m.get("year", "")
                    if not y:
                        return False
                    try:
                        yi = int(y)
                        if f is not None and yi < f:
                            return False
                        if t is not None and yi > t:
                            return False
                        return True
                    except ValueError:
                        return False
                filtered = [m for m in filtered if year_match(m)]
            else:
                is_bool = col in ("is_downloaded", "is_edited")
                def make_match(m, f=col, a=allowed, b=is_bool):
                    raw = m.get(f, "")
                    if b:
                        disp = "已下载" if raw else "未下载"
                    else:
                        disp = raw if raw else "（空白）"
                    return disp in a
                filtered = [m for m in filtered if make_match(m)]

        if keyword:
            filtered = [m for m in filtered if keyword in m.get("name", "").lower()
                        or keyword in m.get("year", "").lower()
                        or keyword in m.get("genre", "").lower()]

        self.refresh_table(filtered)

    def reset_filters(self):
        self.search_var.set("")
        self.active_filters.clear()
        for col in self._column_names:
            self._update_heading_text(col)
        self.apply_filters()

    def on_search(self):
        self.apply_filters()

    def on_tree_click(self, event):
        region = self.tree.identify_region(event.x, event.y)
        iid = self.tree.identify_row(event.y)
        if not iid:
            return

        col = self.tree.identify_column(event.x)
        if region == "tree" or col == "#0":
            if iid in self.checked_ids:
                self.checked_ids.discard(iid)
                if self.icons.unchecked:
                    self.tree.item(iid, image=self.icons.unchecked)
                if self._select_all_state:
                    self._select_all_state = False
                    self.tree.heading("#0", text="", image=(self.icons.unchecked if self.icons.unchecked else ""))
            else:
                self.checked_ids.add(iid)
                if self.icons.checked:
                    self.tree.item(iid, image=self.icons.checked)
            self.update_status()
        elif col == "#7":  # is_downloaded
            self._toggle_status(iid, "is_downloaded")
        elif col == "#8":  # is_edited
            self._toggle_status(iid, "is_edited")
        else:
            idx = int(iid)
            if 0 <= idx < len(self.filtered_movies):
                self._show_detail(self.filtered_movies[idx])

    def _toggle_status(self, iid, field):
        idx = int(iid)
        if 0 <= idx < len(self.filtered_movies):
            movie = self.filtered_movies[idx]
            name = movie.get("name", "")
            year = movie.get("year", "")
            if field == "is_downloaded":
                new_val = self.dedup.toggle_downloaded(name, year)
            else:
                new_val = self.dedup.toggle_edited(name, year)

            movie[field] = new_val
            for m in self.movies:
                if m.get("name") == name and m.get("year") == year:
                    m[field] = new_val
                    break

            col_map = {"is_downloaded": 6, "is_edited": 7}
            values = list(self.tree.item(iid, "values"))
            values[col_map[field]] = "☑" if new_val else "☐"
            self.tree.item(iid, values=values)

    def on_tree_hover(self, event):
        iid = self.tree.identify_row(event.y)
        if iid == self._last_hover_iid:
            return
        self._last_hover_iid = iid

        if self._hover_job:
            self.root.after_cancel(self._hover_job)
            self._hover_job = None

        self.tooltip.hide()

        if not iid:
            return

        idx = int(iid)
        if 0 <= idx < len(self.filtered_movies):
            movie = self.filtered_movies[idx]
            self._hover_job = self.root.after(500, lambda: self.tooltip.show(movie, event.x_root, event.y_root))

    def on_tree_leave(self, event):
        if self._hover_job:
            self.root.after_cancel(self._hover_job)
            self._hover_job = None
        self.tooltip.hide()
        self._last_hover_iid = None

    def on_tree_double_click(self, event):
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        idx = int(iid)
        if 0 <= idx < len(self.filtered_movies):
            movie = self.filtered_movies[idx]
            self._open_link(movie)

    def on_crawl(self):
        self._crawl_stop = False
        self.new_movie_keys.clear()
        before_count = len(self.dedup.get_all())

        def on_page(source, category, page, page_movies):
            if not page_movies:
                return
            new_movies = self.dedup.deduplicate(page_movies)
            for m in new_movies:
                self.new_movie_keys.add((m.get("name"), m.get("year", "")))
            msg = f"[{source}] {category} 第{page}页 | 本页新增 {len(new_movies)} 部"
            self.root.after(0, lambda m=msg: self.set_status(m, PRIMARY))
            self.root.after(0, self.load_data)

        def crawl_task():
            self.root.after(0, lambda: self.set_status("正在初始化爬取...", PRIMARY))
            try:
                # Check cnmkv availability first
                cnmkv = CNmkvCrawler()
                self.root.after(0, lambda: self.set_status("检测 [cnmkv] 站点可用性...", PRIMARY))
                if not cnmkv.is_alive():
                    print("[crawl] cnmkv site unreachable, skipping")
                    self.root.after(0, lambda: self.set_status("[cnmkv] 站点无法访问，已跳过", DANGER))
                else:
                    for cat_key in config.SITES["cnmkv"]["categories"]:
                        if self._crawl_stop:
                            break
                        cat_name = config.SITES["cnmkv"]["categories"][cat_key]["name"]
                        self.root.after(0, lambda c=cat_name: self.set_status(f"正在爬取 [cnmkv] {c}...", PRIMARY))
                        cnmkv.crawl_category(
                            cat_key, limit=None, dedup=self.dedup,
                            on_page=lambda p, m, c=cat_name: on_page("cnmkv", c, p, m)
                        )
                        time.sleep(1)

                if not self._crawl_stop:
                    # Check hdzu availability
                    hdzu = HdzuCrawler()
                    self.root.after(0, lambda: self.set_status("检测 [hdzu] 站点可用性...", PRIMARY))
                    if not hdzu.is_alive():
                        print("[crawl] hdzu site unreachable, skipping")
                        self.root.after(0, lambda: self.set_status("[hdzu] 站点无法访问，已跳过", DANGER))
                    else:
                        self.root.after(0, lambda: self.set_status("正在爬取 [hdzu] 全部...", PRIMARY))
                        hdzu.crawl(
                            limit=None, dedup=self.dedup,
                            on_page=lambda p, m: on_page("hdzu", "全部", p, m)
                        )

                self.root.after(0, lambda bc=before_count: self._crawl_done(bc))
            except Exception as e:
                self.root.after(0, lambda: self._crawl_error(str(e)))

        threading.Thread(target=crawl_task, daemon=True).start()

    def _crawl_done(self, before_count):
        self.load_data()
        total = len(self.movies)
        new_count = total - before_count
        self.set_status(f"爬取完成，新增 {new_count} 部电影 | 共 {total} 部", "#34C759")
        messagebox.showinfo("完成", f"爬取完成！\n新增 {new_count} 部电影。\n数据库共 {total} 部。")

    def _crawl_error(self, msg):
        self.load_data()
        self.set_status(f"爬取出错: {msg}", DANGER)
        messagebox.showerror("错误", f"爬取过程中出现错误:\n{msg}")

    def on_download(self):
        if not self.checked_ids:
            messagebox.showwarning("提示", "请先勾选要下载的电影")
            return

        count = 0
        for iid in self.checked_ids:
            idx = int(iid)
            if 0 <= idx < len(self.filtered_movies):
                movie = self.filtered_movies[idx]
                self._open_link(movie)
                count += 1
                time.sleep(1.5)

        self.set_status(f"已打开 {count} 个下载链接", "#34C759")

    def _open_link(self, movie):
        link = movie.get("link", "")
        link_type = movie.get("link_type", "")
        if not link:
            return
        try:
            if link_type == "夸克网盘":
                webbrowser.open(link)
            elif link_type == "磁力链接":
                os.startfile(link)
            else:
                webbrowser.open(link)
        except Exception as e:
            print(f"[Download] Failed to open {link}: {e}")

    def on_delete_selected(self):
        if not self.checked_ids:
            messagebox.showwarning("提示", "请先勾选要删除的电影")
            return

        names = []
        for iid in self.checked_ids:
            idx = int(iid)
            if 0 <= idx < len(self.filtered_movies):
                names.append(self.filtered_movies[idx].get("name", ""))

        preview = "\n".join(names[:5])
        if len(names) > 5:
            preview += f"\n... 等共 {len(names)} 部"

        if not messagebox.askyesno("确认删除", f"确定要删除以下电影吗？\n\n{preview}\n\n此操作不可恢复。"):
            return

        deleted = 0
        failed = 0
        for iid in list(self.checked_ids):
            idx = int(iid)
            if 0 <= idx < len(self.filtered_movies):
                movie = self.filtered_movies[idx]
                name = movie.get("name", "")
                year = movie.get("year", "")
                if self.dedup.delete(name, year):
                    deleted += 1
                else:
                    failed += 1

        self.checked_ids.clear()
        self.load_data()
        self.set_status(f"已删除 {deleted} 部电影", DANGER)
        messagebox.showinfo("完成", f"删除完成！\n成功 {deleted} 部" + (f"，失败 {failed} 部" if failed else ""))

    def on_reset(self):
        if not messagebox.askyesno("确认", "确定要清空所有电影数据吗？\n这将删除数据库和已下载的封面缓存，不可恢复。"):
            return
        try:
            self.dedup.clear_all()
            self.new_movie_keys.clear()
            self.active_filters.clear()
            for col in self._column_names:
                self._update_heading_text(col)
            import shutil
            if os.path.exists(config.COVERS_DIR):
                shutil.rmtree(config.COVERS_DIR)
                os.makedirs(config.COVERS_DIR, exist_ok=True)
            self.load_data()
            self.set_status("数据已重置，请重新爬取", DANGER)
            messagebox.showinfo("完成", "数据库和封面缓存已清空，请点击【立即爬取】重新获取数据。")
        except Exception as e:
            messagebox.showerror("错误", f"重置失败: {e}")

    def on_export(self):
        try:
            export_to_excel(self.movies)
            self.set_status(f"Excel已导出至 {config.EXCEL_PATH}", "#34C759")
            messagebox.showinfo("完成", f"Excel 已导出至:\n{config.EXCEL_PATH}")
        except Exception as e:
            messagebox.showerror("错误", f"导出失败: {e}")

    def set_status(self, text, color=TEXT_SECONDARY):
        self.status_label.config(text=text, fg=color)
        self.bottom_status.config(text=text)

    def update_status(self):
        total = len(self.filtered_movies)
        checked = len(self.checked_ids)
        self.bottom_status.config(text=f"共 {total} 部电影 | 已勾选 {checked} 部")
        self.checked_label.config(text=f"已勾选 {checked} 部")


def main():
    root = tk.Tk()
    app = MovieDownloaderApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
