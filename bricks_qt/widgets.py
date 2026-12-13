"""widget 注册表与 Qt 构建器（P0：覆盖 bricks 高频控件，其余给占位并记录缺口）。"""

from __future__ import annotations

import os
import re
from typing import Any, Callable, Dict, List, Optional

from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QPixmap, QFont, QGuiApplication
from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QLabel, QPushButton, QLineEdit,
    QScrollArea, QSplitter, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem,
    QTabWidget, QFormLayout, QComboBox, QSpinBox, QCheckBox, QTextEdit, QPlainTextEdit,
    QDialog,
    QToolButton, QFrame, QSizePolicy, QMenuBar, QMenu, QGroupBox, QToolBox, QDateEdit,
    QMessageBox, QProgressBar,
)

from .model import Node, to_px, is_expand, load_file, parse_node

REGISTRY: Dict[str, Callable[[Node, "Ctx"], QWidget]] = {}


def _say(msg: str) -> None:
    """派发层日志：windowed 冻结包里 sys.stdout 是 None，裸 print 会抛 AttributeError。

    轮到这个 print 抛异常时，动作函数已经跑完 —— 但它会把异常抛回 Qt 事件处理，
    真正在动作里出错的那条 traceback 反而没人看见。写法改 _say，宁可丢日志也不抛。
    """
    try:
        print(msg)
    except Exception:  # noqa: BLE001
        pass


def make_copyable(lab: QLabel) -> QLabel:
    """正文/体检输出默认是 QLabel → 选不中、Ctrl+C 无效、没有右键菜单。

    必须在**构建时**就设：`.ui` 里动态生成的 Text（体检报告、对话气泡）在窗口建好之后才存在，
    宿主启动时对 findChildren(QLabel) 兜一遍漏掉它们，用户就报"结果复制不了"。
    flag 用位或，别跟整值比（控件可能已带 LinksAccessibleByMouse=0x4）。
    """
    lab.setTextInteractionFlags(lab.textInteractionFlags()
                                | Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard)
    lab.setCursor(Qt.IBeamCursor)
    lab.setContextMenuPolicy(Qt.CustomContextMenu)

    def _menu(pos, _w=lab):
        m = QMenu(_w)
        sel = _w.selectedText()
        a_sel = m.addAction("复制选中")
        a_sel.setEnabled(bool(sel))
        a_sel.triggered.connect(lambda: QGuiApplication.clipboard().setText(sel))
        m.addAction("复制全部").triggered.connect(
            lambda: QGuiApplication.clipboard().setText(_w.text()))
        m.exec(_w.mapToGlobal(pos))

    lab.customContextMenuRequested.connect(_menu)
    return lab

PRIMARY_BUTTON_QSS = (
    "QPushButton{background:#1677ff;color:#fff;border:0;border-radius:4px;"
    "padding:6px 18px;font-weight:600} QPushButton:hover{background:#4096ff}"
    " QPushButton:pressed{background:#0958d9}"
)

# 依赖 JS 生态、P0 只给占位（后续接 QWebEngineView）
WEB_TYPES = {
    "ChartBar", "ChartLine", "ChartPie", "ChartRadar", "ChartScatter", "ChartKLine",
    "ChartHeatmap", "ChartMap", "MarkdownViewer", "MdWidget", "CodeEditor", "Scene3D",
    "GlbViewer", "DOCXviewer", "PDFviewer", "EXCELviewer", "Html", "Iframe", "Wterm",
    "WebSocket", "Camera", "ASRClient", "AudioRecorder", "VideoPlayer", "Video",
    "WebASR", "WebTTS", "IconbarPage", "QAFrame", "ResourceBrowser", "ApiDoc",
}


def register(*names: str):
    def deco(fn):
        for n in names:
            REGISTRY[n] = fn
        return fn
    return deco


class Ctx:
    """渲染上下文：日志、资源解析、事件分发、窗口引用。"""

    def __init__(self, base_dir: str = "", asset_roots: Optional[List[str]] = None,
                 navigator: Optional[Callable[[str], None]] = None):
        self.base_dir = base_dir or os.getcwd()
        self.asset_roots = list(asset_roots or [])
        self.navigator = navigator
        # options.mobile_bar 的点击接管（宿柱可覆盖：本仓只渲染，页面切换归宿主）
        self.mobile_bar: Optional[Callable[[str, "Node"], Any]] = None
        self.warnings: List[str] = []
        self.events: List[dict] = []
        self.window = None
        self.deferred: List[Callable[[], None]] = []
        self.depth = 0            # urlwidget 嵌套深度（防环）
        # 宿主动作表：.ui 里 binds.actiontype=script 且 script 命中这里 → 调 Python 函数。
        # 这样同一份 .ui 在 web 侧跑 JS 函数、在桌面侧跑注册的 Python 函数，JSON 不用改。
        self.handlers: Dict[str, Callable] = {}
        self.refs: Dict[str, QWidget] = {}    # 建立时按 widget id 登记，宿主用 ctx.get("id") 取

    def fork(self, base_dir: str) -> "Ctx":
        """换一个基准目录建子上下文，告警/事件/窗口共享。"""
        c = Ctx(base_dir=base_dir, asset_roots=self.asset_roots, navigator=self.navigator)
        c.mobile_bar = self.mobile_bar
        c.warnings = self.warnings
        c.events = self.events
        c.deferred = self.deferred
        c.window = self.window
        c.depth = self.depth + 1
        c.handlers = self.handlers
        c.refs = self.refs
        return c

    # ---- 宿主动作 ----
    def on(self, name: str, fn: Callable) -> Callable:
        """注册一个动作：.ui 里 script=<name> 的事件会调到它。"""
        self.handlers[name] = fn
        return fn

    def on_mobile_bar(self, fn: Callable[[str, "Node"], Any]) -> Callable:
        """接管 `options.mobile_bar` 底栏的点击：fn(target, tab_node)。

        bricks-qt 只负责把底栏画出来；页面怎么切（换页/弹窗/路由）是宿主的事。
        宿主不接管时才退回构造 Ctx 时传的 navigator(target)。
        """
        self.mobile_bar = fn
        return fn

    def get(self, wid: str):
        return self.refs.get(wid)

    # ---- 日志 / 告警 ----
    def warn(self, msg: str):
        self.warnings.append(msg)

    # ---- 资源 ----
    def asset(self, path: str) -> str:
        p = str(path or "").strip()
        if not p:
            return ""
        if os.path.isabs(p) and os.path.isfile(p):
            return p
        cands = [os.path.join(self.base_dir, p.lstrip("/\\"))]
        for r in self.asset_roots:
            cands.append(os.path.join(r, p.lstrip("/\\")))
        for c in cands:
            if os.path.isfile(c):
                return c
        return ""

    # ---- 事件 ----
    def dispatch(self, node: Node, event: str, payload: Any = None):
        hit = False
        for b in node.binds or []:
            if (b.get("event") or "") != event:
                continue
            hit = True
            kind = (b.get("actiontype") or "script").lower()
            rec = {"widget": node.widgettype, "event": event, "actiontype": kind,
                   "wid": b.get("wid"), "target": b.get("target")}
            if kind == "script":
                name = b.get("script") or ""
                rec["script"] = name
                fn = self.handlers.get(name)
                if fn is not None:
                    try:
                        rec["result"] = fn(node, event, payload)
                    except Exception as e:        # noqa: BLE001
                        rec["error"] = str(e)[:200]
                        # 动作里的异常必须留两条路：宿主日志（Ctx.log 若提供）+ 屏幕可见
                        say = getattr(self, "log", None)
                        if callable(say):
                            try:
                                say("动作 %s 失败：%r" % (name, e))
                            except Exception:     # noqa: BLE001
                                pass
                        _say("[bricks-qt] 动作 %s 失败：%r" % (name, e))
            elif kind in ("urlwidget", "newwindow", "link", "popupwindow"):
                rec["url"] = b.get("url")
                if kind == "urlwidget" and self.navigator and b.get("url"):
                    self.navigator(b["url"])
            elif kind == "submit":
                rec["url"] = b.get("url")
            elif kind in ("navigate", "mobilebar"):
                # options.mobile_bar 的 tab：target 是页面名（不是 url），先问宿主接管
                tgt = b.get("target")
                rec["target"] = tgt
                if self.mobile_bar is not None:
                    rec["handler"] = "mobile_bar"
                    try:
                        rec["result"] = self.mobile_bar(str(tgt or ""), node)
                    except Exception as e:        # noqa: BLE001
                        rec["error"] = str(e)[:200]
                        _say("[bricks-qt] 底栏动作失败 target=%r：%r" % (tgt, e))
                elif self.navigator and tgt:
                    self.navigator(tgt)
            self.events.append(rec)
            _say("[bricks-qt] 事件 %s.%s -> %s %s" % (node.widgettype, event, kind,
                                                      (rec.get("script") or rec.get("url")
                                                       or str(rec.get("target") or ""))[:80]))
        if not hit:
            _say("[bricks-qt] 事件 %s.%s（无 binds）" % (node.widgettype, event))
        return hit


def _apply_size(w: QWidget, node: Node):
    """bricks 的 width/height：px 固定、100%/百分号扩展、auto 交给 sizeHint。"""
    width, height = node.opt("width"), node.opt("height")
    if is_expand(width):
        w.setSizePolicy(QSizePolicy.Expanding, w.sizePolicy().verticalPolicy())
    else:
        px = to_px(width)
        if px:
            w.setMinimumWidth(px)
            w.setMaximumWidth(px)
    if is_expand(height):
        w.setSizePolicy(w.sizePolicy().horizontalPolicy(), QSizePolicy.Expanding)
    else:
        px = to_px(height)
        if px:
            w.setMinimumHeight(px)
            w.setMaximumHeight(px)


def _label_text(node: Node) -> str:
    return str(node.opt("text", "otext", "label", "title", "value", default=""))


def _box(node: Node, ctx: Ctx, horizontal: bool) -> QWidget:
    w = QWidget()
    lay = QHBoxLayout(w) if horizontal else QVBoxLayout(w)
    # 外边距：options.margin / padding（"8" / "8px" / "8,12"），默认 0 保持旧行为
    margin = node.opt("margin", "padding", default=None)
    if margin is not None:
        parts = [p for p in str(margin).replace("px", "").split(",") if p.strip()]
        try:
            vals = [int(float(p)) for p in parts]
        except ValueError:
            vals = []
        if len(vals) == 1:
            lay.setContentsMargins(vals[0], vals[0], vals[0], vals[0])
        elif len(vals) == 2:
            lay.setContentsMargins(vals[1], vals[0], vals[1], vals[0])
        elif len(vals) == 4:
            lay.setContentsMargins(vals[3], vals[0], vals[1], vals[2])
        else:
            lay.setContentsMargins(0, 0, 0, 0)
    else:
        lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(4)
    for child in node.subwidgets:
        cw = build(child, ctx)
        if cw is not None:
            stretch = 1 if (is_expand(child.opt("height")) if not horizontal
                            else is_expand(child.opt("width"))) else 0
            lay.addWidget(cw, stretch)
    _apply_size(w, node)
    return w


@register("VBox")
def b_vbox(node, ctx):
    return _box(node, ctx, horizontal=False)


@register("HBox", "Toolbar")
def b_hbox(node, ctx):
    if node.widgettype == "Toolbar":
        return _toolbar(node, ctx)
    return _box(node, ctx, horizontal=True)


@register("FVBox", "FVbox")
def b_fvbox(node, ctx):
    return _box(node, ctx, horizontal=False)


@register("FHBox", "FHbox")
def b_fhbox(node, ctx):
    return _box(node, ctx, horizontal=True)


@register("Cols")
def b_cols(node, ctx):
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    for child in node.subwidgets:
        lay.addWidget(build(child, ctx), 1)
    _apply_size(w, node)
    return w


@register("Filler", "VScrollPanel", "ScrollPanel")
def b_filler(node, ctx):
    inner = QWidget()
    lay = QVBoxLayout(inner)
    lay.setContentsMargins(0, 0, 0, 0)
    for child in node.subwidgets:
        lay.addWidget(build(child, ctx))
    lay.addStretch(1)
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setWidget(inner)
    sa.setFrameShape(QFrame.NoFrame)
    _apply_size(sa, node)
    return sa


@register("HFiller", "HScrollPanel")
def b_hfiller(node, ctx):
    inner = QWidget()
    lay = QHBoxLayout(inner)
    lay.setContentsMargins(0, 0, 0, 0)
    for child in node.subwidgets:
        lay.addWidget(build(child, ctx))
    lay.addStretch(1)
    sa = QScrollArea()
    sa.setWidgetResizable(True)
    sa.setWidget(inner)
    sa.setFrameShape(QFrame.NoFrame)
    _apply_size(sa, node)
    return sa


@register("Splitter")
def b_splitter(node, ctx):
    horizontal = bool(node.opt("horizontal", "orient", default=True))
    sp = QSplitter(Qt.Horizontal if horizontal else Qt.Vertical)
    for child in node.subwidgets:
        sp.addWidget(build(child, ctx))
    _apply_size(sp, node)
    return sp


@register("Text")
def b_text(node, ctx):
    lab = make_copyable(QLabel(_label_text(node)))
    lab.setWordWrap(bool(node.opt("wordwrap", "wrap", default=False)))
    color = node.opt("color", "font_color")
    if color:
        lab.setStyleSheet("color:%s" % color)
    _apply_size(lab, node)
    return lab


def _title(size: int, bold=True):
    def builder(node, ctx):
        lab = make_copyable(QLabel(_label_text(node)))
        f = QFont()
        f.setPointSize(size)
        f.setBold(bold)
        lab.setFont(f)
        lab.setWordWrap(True)
        _apply_size(lab, node)
        return lab
    return builder


for _i, _size in enumerate((22, 19, 17, 15, 14, 13), start=1):
    REGISTRY["Title%d" % _i] = _title(_size)


@register("Button")
def b_button(node, ctx):
    btn = QPushButton(str(node.opt("label", "text", "title", default="按钮")))
    if node.opt("icon"):
        p = ctx.asset(node.opt("icon"))
        if p:
            btn.setIcon(QPixmap(p))
    if node.opt("enabled") is False:
        btn.setEnabled(False)
    btn.clicked.connect(lambda: ctx.dispatch(node, "click"))
    _apply_size(btn, node)
    return btn


@register("Icon", "BlankIcon", "MultipleStateIcon", "StatedIcon")
def b_icon(node, ctx):
    path = ctx.asset(node.opt("icon", "url", "src", "image", default=""))
    lab = QLabel()
    if path:
        pix = QPixmap(path)
        size = to_px(node.opt("width", "icon_size"), 0) or 0
        if size:
            pix = pix.scaled(QSize(size, size), Qt.KeepAspectRatio, Qt.SmoothTransformation)
        lab.setPixmap(pix)
    else:
        lab.setText(str(node.opt("label", default="⟨icon⟩")))
        lab.setStyleSheet("color:#999")
    _apply_size(lab, node)
    return lab


@register("Image", "Svg", "MultipleStateImage")
def b_image(node, ctx):
    path = ctx.asset(node.opt("url", "src", "image", "path", default=""))
    lab = QLabel()
    lab.setAlignment(Qt.AlignCenter)
    if path:
        pix = QPixmap(path)
        w = to_px(node.opt("width"), 0) or pix.width()
        if w and pix.width() > w:
            pix = pix.scaledToWidth(w, Qt.SmoothTransformation)
        lab.setPixmap(pix)
    else:
        lab.setText("[image] %s" % node.opt("url", "src", "image", "path", default=""))
        lab.setStyleSheet("color:#999;border:1px dashed #ccc;padding:8px")
    _apply_size(lab, node)
    return lab


@register("Input", "KeyinText", "UiStr")   # web 的 UiStr ≡ 桌面 QLineEdit
def b_input(node, ctx):
    led = QLineEdit(str(node.opt("value", "text", default="")))
    led.setPlaceholderText(str(node.opt("placeholder", "label", "title", default="")))
    if str(node.opt("type", "uitype", default="")).lower() == "password":
        led.setEchoMode(QLineEdit.Password)
    led.textChanged.connect(lambda t: ctx.dispatch(node, "change", t))
    _apply_size(led, node)
    return led


@register("SearchBar")
def b_searchbar(node, ctx):
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    led = QLineEdit()
    led.setPlaceholderText(str(node.opt("placeholder", "label", default="搜索")))
    btn = QPushButton(str(node.opt("button_text", default="搜索")))
    btn.clicked.connect(lambda: ctx.dispatch(node, "search", led.text()))
    lay.addWidget(led, 1)
    lay.addWidget(btn)
    _apply_size(w, node)
    return w


def _password_line(f):
    e = QLineEdit()
    e.setEchoMode(QLineEdit.Password)
    return e


def _spin(f):
    sb = QSpinBox()
    sb.setRange(int(f.get("min", 0)), int(f.get("max", 100)))
    sb.setSingleStep(int(f.get("step", 1)))
    if f.get("value") not in (None, ""):
        try:
            sb.setValue(int(float(f["value"])))
        except (TypeError, ValueError):
            pass
    return sb


def _date_edit(f):
    from PySide6.QtCore import QDate
    de = QDateEdit()
    de.setCalendarPopup(True)                 # 带日历弹窗
    de.setDisplayFormat(str(f.get("format", "yyyy-MM-dd")))
    d = QDate.fromString(str(f.get("value", "")), "yyyy-MM-dd")
    de.setDate(d if d.isValid() else QDate.currentDate())
    return de


_FIELD_WIDGETS = {
    "str": lambda f: QLineEdit(str(f.get("value", ""))),
    "text": lambda f: QLineEdit(str(f.get("value", ""))),
    "email": lambda f: QLineEdit(str(f.get("value", ""))),
    "tel": lambda f: QLineEdit(str(f.get("value", ""))),
    "url": lambda f: QLineEdit(str(f.get("value", ""))),
    "password": _password_line,
    "number": _spin,
    "int": _spin,
    "float": _spin,
    "date": _date_edit,
    "textarea": lambda f: QTextEdit(str(f.get("value", ""))),
    "checkbox": lambda f: QCheckBox(""),      # 标签已在左侧行标题，别重复
    "bool": lambda f: QCheckBox(""),
    "file": lambda f: QLineEdit(str(f.get("value", ""))),
}


@register("Form")
def b_form(node, ctx):
    box = QGroupBox(str(node.opt("title", default="")) or "")
    outer = QVBoxLayout(box)
    if node.opt("description"):
        desc = QLabel(str(node.opt("description")))
        desc.setStyleSheet("color:#666")
        desc.setWordWrap(True)
        outer.addWidget(desc)
    form = QFormLayout()
    fields = node.opt("fields", "items", default=[]) or []
    for f in fields:
        if not isinstance(f, dict):
            continue
        uitype = str(f.get("uitype", f.get("type", "str"))).lower()
        label = str(f.get("label", f.get("name", "")))
        if uitype in ("select", "choice", "combo", "dropdown"):
            cb = QComboBox()
            for opt in (f.get("options") or f.get("values") or []):
                cb.addItem(str(opt.get("label", opt)) if isinstance(opt, dict) else str(opt))
            widget = cb
        else:
            widget = _FIELD_WIDGETS.get(uitype, _FIELD_WIDGETS["str"])(f)
        if f.get("required") and isinstance(widget, QLineEdit):
            widget.setPlaceholderText("* 必填")
        form.addRow(label + (" *" if f.get("required") else ""), widget)
    outer.addLayout(form)
    btn = QPushButton(str(node.opt("submit_text", default="提交")))
    btn.setStyleSheet(PRIMARY_BUTTON_QSS)
    btn.clicked.connect(lambda: ctx.dispatch(node, "submit"))
    outer.addWidget(btn, 0, Qt.AlignRight)
    _apply_size(box, node)
    return box


@register("DataGrid", "DataViewer", "DataRow", "Tabular")
def b_datagrid(node, ctx):
    cols: List[str] = []
    for f in (node.opt("fields", "columns", default=[]) or []):
        if isinstance(f, dict):
            cols.append(str(f.get("label", f.get("name", ""))))
        else:
            cols.append(str(f))
    rows = node.opt("data", "rows", "values", default=[]) or []
    tbl = QTableWidget(len(rows), max(len(cols), 1))
    tbl.setHorizontalHeaderLabels(cols or ["（无列定义）"])
    for r, row in enumerate(rows):
        vals = row if isinstance(row, (list, tuple)) else [row]
        for c, v in enumerate(vals[:tbl.columnCount()]):
            tbl.setItem(r, c, QTableWidgetItem(str(v)))
    tbl.verticalHeader().setVisible(False)
    tbl.setAlternatingRowColors(True)
    from PySide6.QtWidgets import QHeaderView
    tbl.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    tbl.horizontalHeader().setStretchLastSection(True)
    tbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
    tbl.setTextElideMode(Qt.ElideRight)
    tbl.itemSelectionChanged.connect(lambda: ctx.dispatch(node, "select"))
    _apply_size(tbl, node)
    return tbl


@register("Tree", "EditableTree")
def b_tree(node, ctx):
    tree = QTreeWidget()
    heads = node.opt("columns", "fields", default=[]) or []
    if heads:
        tree.setHeaderLabels([str(h.get("label", h.get("name", ""))) if isinstance(h, dict) else str(h)
                              for h in heads])
    else:
        tree.setHeaderLabels([str(node.opt("label", "title", default="名称"))])

    text_key = str(node.opt("textField", "labelField", default="text"))
    child_key = str(node.opt("childrenField", default="children"))

    def add(parent, items):
        for it in items or []:
            if isinstance(it, dict):
                label = (it.get(text_key) or it.get("label") or it.get("text")
                         or it.get("name") or "")
                nodeitem = QTreeWidgetItem([str(label)])
                (parent.addChild(nodeitem) if parent else tree.addTopLevelItem(nodeitem))
                add(nodeitem, it.get(child_key) or it.get("nodes") or it.get("children")
                    or it.get("subwidgets"))
            else:
                (parent.addChild(QTreeWidgetItem([str(it)])) if parent
                 else tree.addTopLevelItem(QTreeWidgetItem([str(it)])))

    data = node.opt("data", "nodes", "items", "tree", default=[]) or []
    add(None, data)
    tree.expandAll()
    tree.itemClicked.connect(lambda i, c: ctx.dispatch(node, "node_selected", i.text(0)))
    _apply_size(tree, node)
    return tree


@register("TabPanel", "TabBar")
def b_tab(node, ctx):
    tabs = QTabWidget()
    items = node.opt("items", "tabs", default=[]) or []
    # 内容型控件（VBox/urlwidget 指到的整页）要吃掉整页高度；否则
    # 页内历史/列表会被压成 sizeHint 高，下面输入框只露半行。
    EXPAND = {"VBox", "HBox", "FVBox", "FVbox", "FHBox", "FHbox", "Splitter", "TabPanel",
              "Terminal", "RemoteFiles", "ResourceBrowser", "DataGrid", "DataViewer",
              "Tabular", "Tree", "EditableTree", "ScrollPanel", "VScrollPanel", "Cols",
              "urlwidget", "UrlWidget", "URLWidget"}
    if items:
        for i, it in enumerate(items):
            if not isinstance(it, dict):
                continue
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(6, 6, 6, 6)
            content = it.get("content") or it.get("subwidget")
            # 用 parse_node 预建好的页节点（node.items），别在这里重 parse：
            # 重 parse 会得到另一份 Node，binds 下发到的那份和实际渲染的不是同一个对象。
            cnode = node.items[i] if i < len(node.items) else None
            if cnode is None and isinstance(content, dict):
                from .model import parse_node
                cnode = parse_node(content, node.source)
            w = None
            if cnode is not None:
                w = build(cnode, ctx)
                if w is not None:
                    expand = (cnode.widgettype in EXPAND
                              or w.sizePolicy().verticalPolicy() in
                              (QSizePolicy.Expanding, QSizePolicy.MinimumExpanding))
                    lay.addWidget(w, 1 if expand else 0)
                    if not expand:
                        lay.addStretch(1)
            for sub in it.get("subwidgets") or []:
                lay.addWidget(build(sub, ctx) if isinstance(sub, Node) else build(parse_node(sub, node.source), ctx))
            if w is None:
                lay.addStretch(1)
            tabs.addTab(page, str(it.get("label", it.get("title", "页"))))
    else:
        # 内容型控件（终端/文件/表格/子面板）要吃掉整页高度；纯按钮才留 stretch。
        # 早期一律 addStretch(1)，Terminal 没有 sizeHint 就被压成 0 高 → 页签里一片空白。
        EXPAND = {"VBox", "HBox", "FVBox", "FVbox", "FHBox", "FHbox", "Splitter", "TabPanel",
                  "Terminal", "RemoteFiles", "ResourceBrowser", "DataGrid", "DataViewer",
                  "Tabular", "Tree", "EditableTree", "ScrollPanel", "VScrollPanel", "Cols"}
        for i, sub in enumerate(node.subwidgets):
            page = QWidget()
            lay = QVBoxLayout(page)
            lay.setContentsMargins(6, 6, 6, 6)
            w = build(sub, ctx)
            if w is None:
                continue
            expand = sub.widgettype in EXPAND
            lay.addWidget(w, 1 if expand else 0)
            if not expand:
                lay.addStretch(1)
            title = str(sub.opt("label", "title", default="") or ("页 %d" % (i + 1)))
            tabs.addTab(page, title)
    if node.opt("closable"):
        tabs.setTabsClosable(True)
        tabs.setMovable(True)
        tabs.tabCloseRequested.connect(lambda i: ctx.dispatch(node, "close", i))
    tabs.currentChanged.connect(lambda i: ctx.dispatch(node, "change", i))
    _apply_size(tabs, node)
    return tabs


def _toolbar(node, ctx):
    bar = QWidget()
    lay = QHBoxLayout(bar)
    lay.setContentsMargins(4, 2, 4, 2)
    lay.setSpacing(4)
    items = node.opt("items", "buttons", default=[]) or []
    if items:
        for it in items:
            if not isinstance(it, dict):
                continue
            b = QToolButton()
            b.setText(str(it.get("label", it.get("text", ""))))
            p = ctx.asset(it.get("icon", ""))
            if p:
                b.setIcon(QPixmap(p))
            b.clicked.connect(lambda _=False, item=it: ctx.events.append(
                {"widget": "Toolbar", "event": "click", "actiontype": "item", "label": item.get("label")}))
            lay.addWidget(b)
    for sub in node.subwidgets:
        lay.addWidget(build(sub, ctx))
    lay.addStretch(1)
    par = QFrame()
    par.setLayout(lay)
    par.setFrameShape(QFrame.StyledPanel)
    _apply_size(par, node)
    return par


@register("Accordion", "DynamicAccordion")
def b_accordion(node, ctx):
    from .model import parse_node
    box = QToolBox()
    for i, it in enumerate(node.opt("items", default=[]) or []):
        if not isinstance(it, dict):
            continue
        page = QWidget()
        lay = QVBoxLayout(page)
        content = it.get("content")
        cnode = node.items[i] if i < len(node.items) else None
        if cnode is None and isinstance(content, dict):
            cnode = parse_node(content, node.source)
        if cnode is not None:
            lay.addWidget(build(cnode, ctx))
        lay.addStretch(1)
        box.addItem(page, str(it.get("label", it.get("name", "项"))))
    _apply_size(box, node)
    return box


@register("Paging")
def b_paging(node, ctx):
    total = int(node.opt("total", "count", default=0) or 0)
    size = int(node.opt("page_size", default=20) or 20)
    pages = max(1, (total + size - 1) // size)
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    prev = QPushButton("上一页")
    nxt = QPushButton("下一页")
    lab = QLabel("第 1 / %d 页（共 %d 条）" % (pages, total))
    prev.setEnabled(pages > 1)
    nxt.setEnabled(pages > 1)
    prev.clicked.connect(lambda: ctx.dispatch(node, "prev"))
    nxt.clicked.connect(lambda: ctx.dispatch(node, "next"))
    lay.addWidget(prev); lay.addWidget(lab); lay.addWidget(nxt); lay.addStretch(1)
    _apply_size(w, node)
    return w


@register("Message", "Tooltip")
def b_message(node, ctx):
    lab = QLabel(_label_text(node))
    kind = str(node.opt("type", "kind", default="info")).lower()
    color = {"info": "#e8f2ff", "warning": "#fff7e6", "error": "#ffecec", "success": "#eafbea"}.get(kind, "#f5f5f5")
    border = {"info": "#b6d4fe", "warning": "#ffd591", "error": "#ffa39e", "success": "#b7eb8f"}.get(kind, "#ddd")
    lab.setStyleSheet("background:%s;border:1px solid %s;padding:8px;border-radius:4px" % (color, border))
    lab.setWordWrap(True)
    _apply_size(lab, node)
    return lab


@register("Modal", "Popup", "PopupWindow", "NewWindow")
def b_modal(node, ctx):
    title = str(node.opt("title", "label", default=node.widgettype))
    # button=<文字>：按钮就长这样（不再拼「打开 xx」）；不给则沿用老文案。
    btn = QPushButton(str(node.opt("button", "button_label", default="") or ("打开 %s" % title)))
    dlg = QDialog(ctx.window)
    dlg.setWindowTitle(title)
    lay = QVBoxLayout(dlg)
    for sub in node.subwidgets:
        lay.addWidget(build(sub, ctx))
    close = QPushButton("关闭")
    close.clicked.connect(dlg.accept)
    lay.addWidget(close, 0, Qt.AlignRight)
    w = to_px(node.opt("width")); h = to_px(node.opt("height"))
    if w and h:
        dlg.resize(w, h)
    btn.clicked.connect(dlg.exec)
    # 宿主可按 <id>_dialog 取到弹窗本身（保存成功后自动关窗这类动作要用）
    if getattr(node, "id", ""):
        ctx.refs[str(node.id) + "_dialog"] = dlg
    if node.opt("auto_open"):
        ctx.deferred.append(dlg.open)
    return btn


@register("Menu")
def b_menu(node, ctx):
    """有 QMainWindow 就进菜单栏，否则退化成一行按钮。"""
    items = node.opt("items", default=[]) or []

    def fill(menu, entries):
        for it in entries or []:
            if not isinstance(it, dict):
                menu.addAction(str(it))
                continue
            sub = it.get("items") or it.get("submenu")
            if sub:
                fill(menu.addMenu(str(it.get("label", it.get("text", "")))), sub)
            else:
                act = menu.addAction(str(it.get("label", it.get("text", ""))))
                act.triggered.connect(lambda _=False, x=it: ctx.events.append(
                    {"widget": "Menu", "event": "click", "actiontype": "item", "label": x.get("label")}))

    mb = ctx.window.menuBar() if (ctx.window is not None and hasattr(ctx.window, "menuBar")) else None
    if mb is not None:
        for it in items:
            if isinstance(it, dict):
                fill(mb.addMenu(str(it.get("label", it.get("text", "")))), it.get("items") or it.get("submenu"))
        spacer = QWidget()
        spacer.setFixedHeight(0)
        return spacer
    w = QWidget()
    lay = QHBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    for it in items:
        b = QPushButton(str(it.get("label", it.get("text", ""))) if isinstance(it, dict) else str(it))
        lay.addWidget(b)
    lay.addStretch(1)
    _apply_size(w, node)
    return w


# ── urlwidget：把一个 .ui/.json 当子控件嵌进来（bricks 里最常用的组装方式）──
_URL_EXPR = re.compile(r"entire_url\(\s*['\"]([^'\"]+)['\"]")


@register("urlwidget", "UrlWidget", "URLWidget")
def b_urlwidget(node, ctx):
    raw = str(node.opt("url", "src", default="")).strip()
    m = _URL_EXPR.search(raw)
    path = (m.group(1) if m else raw).strip()
    low = path.lower()

    def placeholder(msg):
        w = QLabel("<%s>（P0 未接入，P2 用 WebEngine 承载）" % msg)
        w.setAlignment(Qt.AlignCenter)
        w.setWordWrap(True)
        w.setStyleSheet("color:#888;border:1px dashed #bbb;background:#fafafa;padding:10px")
        _apply_size(w, node)
        return w

    if ctx.depth >= 6:
        return placeholder("urlwidget 嵌套过深：%s" % path)
    if low.endswith((".tmpl", ".html")):
        ctx.warn("urlwidget 指向 HTML 模板（需 WebEngine）：%s" % path)
        return placeholder("HTML 模板 %s" % path)
    if low.endswith(".bcrud"):
        ctx.warn("urlwidget 指向 CRUD 端点（需后端+WebEngine）：%s" % path)
        return placeholder("CRUD %s" % path)

    rel = path.lstrip("/")
    for pre in ("bricks/", "wwwroot/"):
        if rel.startswith(pre):
            rel = rel[len(pre):]
    full = ctx.asset(rel)
    if not full:
        ctx.warn("urlwidget 找不到文件：%s" % path)
        return placeholder("找不到 %s" % path)
    try:
        sub = load_file(full)
    except Exception as e:                     # noqa: BLE001
        ctx.warn("urlwidget 解析失败 %s：%s" % (path, str(e)[:60]))
        return placeholder("解析失败 %s" % path)
    if not sub.widgettype or sub.widgettype in ("Widget", "None"):
        ctx.warn("urlwidget 目标不是 widget：%s" % path)
        return placeholder("%s（非 widget 数据）" % path)
    return build(sub, ctx.fork(os.path.dirname(full)))


@register("UiCheckBox", "CheckBox", "Switch", "Toggle")
def b_checkbox(node, ctx):
    cb = QCheckBox(str(node.opt("label", "text", "title", default="")))
    val = node.opt("value", "checked", "selected", default=False)
    cb.setChecked(bool(val) if not isinstance(val, str) else val.lower() in ("1", "true", "yes", "on"))
    cb.toggled.connect(lambda v: ctx.dispatch(node, "change", v))
    _apply_size(cb, node)
    return cb


@register("Conform", "Confirm", "MiniForm")
def b_conform(node, ctx):
    box = QGroupBox(str(node.opt("title", "label", default="")) or "")
    lay = QVBoxLayout(box)
    for sub in node.subwidgets:
        lay.addWidget(build(sub, ctx))
    fields = node.opt("fields", default=[]) or []
    if fields:
        form = QFormLayout()
        for f in fields:
            if not isinstance(f, dict):
                continue
            uitype = str(f.get("uitype", f.get("type", "str"))).lower()
            widget = _FIELD_WIDGETS.get(uitype, _FIELD_WIDGETS["str"])(f)
            form.addRow(str(f.get("label", f.get("name", ""))), widget)
        lay.addLayout(form)
    btn = QPushButton(str(node.opt("submit_text", default="确定")))
    btn.clicked.connect(lambda: ctx.dispatch(node, "submit"))
    lay.addWidget(btn, 0, Qt.AlignRight)
    _apply_size(box, node)
    return box


@register("IconBar", "IconTextBar", "Floaticonbar", "Floaticontextbar", "IconBarText")
def b_iconbar(node, ctx):
    bar = QWidget()
    lay = QHBoxLayout(bar)
    lay.setContentsMargins(2, 2, 2, 2)
    lay.setSpacing(2)
    show_text = "text" in node.widgettype.lower() or node.opt("show_text")
    for it in (node.opt("items", "buttons", default=[]) or []):
        if not isinstance(it, dict):
            continue
        b = QToolButton()
        b.setToolButtonStyle(Qt.ToolButtonTextUnderIcon if show_text else Qt.ToolButtonIconOnly)
        if show_text:
            b.setText(str(it.get("label", it.get("text", ""))))
        b.setToolTip(str(it.get("tooltip", it.get("label", ""))))
        p = ctx.asset(it.get("icon", ""))
        if p:
            b.setIcon(QPixmap(p))
        b.clicked.connect(lambda _=False, item=it: ctx.events.append(
            {"widget": node.widgettype, "event": "click", "actiontype": "item",
             "label": item.get("label")}))
        lay.addWidget(b)
    for sub in node.subwidgets:
        lay.addWidget(build(sub, ctx))
    lay.addStretch(1)
    _apply_size(bar, node)
    return bar


@register("Running", "Progress", "Loading")
def b_running(node, ctx):
    pb = QProgressBar()
    pb.setRange(0, 0) if not node.opt("value") else pb.setValue(int(node.opt("value")))
    pb.setTextVisible(bool(node.opt("show_text", default=True)))
    if node.opt("label", "text"):
        pb.setFormat(str(node.opt("label", "text")))
    _apply_size(pb, node)
    return pb


# ── Select / DataList：bricks 的「选择项」与「日志类只读列表」 ─────────────
class BricksSelect(QComboBox):
    """bricks 的 Select：``options.items`` 为 ``[{value,label}]``（也吃 ``[v1,v2]``
    与 ``[[value,label],...]``），``options.value`` 是初值。

    ``text()`` / ``setText()`` 故意按 **值** 读写、不按显示标签：
    bricks 里 ``options.value`` 本来就是机器值（``auto``/``proxy``/``info``），
    宿主侧通用帮手（取 ``w.text()``、写 ``w.setText()``）不必为 Select 特判。
    """

    def items(self):
        return [{"value": self.itemData(i), "label": self.itemText(i)} for i in range(self.count())]

    def set_items(self, items=None) -> "BricksSelect":
        self.clear()
        for it in items or []:
            if isinstance(it, dict):
                val = it.get("value", it.get("label", it.get("text", "")))
                label = it.get("label", it.get("text", val))
                self.addItem(str(label), val)
            elif isinstance(it, (list, tuple)) and len(it) >= 2:
                self.addItem(str(it[1]), it[0])
            else:
                self.addItem(str(it), it)
        return self

    def value(self) -> str:
        data = self.itemData(self.currentIndex())
        return "" if data is None else str(data)

    # ---- 宿主通用帮手走的两个口子 ----
    def text(self) -> str:                       # noqa: D401 —— 有意覆盖语义
        return self.value()

    def setText(self, v) -> None:                # noqa: N802 —— Qt 风格命名
        self.set_value(v)

    def set_value(self, v) -> bool:
        """按值选中；值匹配不上再按标签匹配（.ui 里常把标签直接当值写）。"""
        if v is None:
            return False
        want = str(v)
        for i in range(self.count()):
            if str(self.itemData(i)) == want:
                self.setCurrentIndex(i)
                return True
        for i in range(self.count()):
            if self.itemText(i) == want:
                self.setCurrentIndex(i)
                return True
        return False


@register("Select")
def b_select(node, ctx):
    w = BricksSelect()
    items = node.opt("items", "values", default=[]) or []
    if isinstance(items, str):                    # "a,b,c" 也认
        items = [s.strip() for s in items.split(",") if s.strip()]
    w.set_items(items)
    val = node.opt("value", "selected", "default", default=None)
    if val is not None and not w.set_value(val):
        ctx.warn("Select 初值不在 items 里：%s=%r（items=%d 项）"
                 % (node.id or node.widgettype, val, len(items)))
    # 先填完 items/初值再接信号：addItem 本身会发 currentIndexChanged，
    # 早接会在构建期就派发一次 change（宿主收到还没初始化的值）。
    w.currentIndexChanged.connect(lambda _i: ctx.dispatch(node, "change", w.value()))
    _apply_size(w, node)
    return w


class BricksDataList(QPlainTextEdit):
    """bricks 的 DataList：日志类只读列表，行数上限默认 500（超出丢最旧行）。

    上限用 Qt 原生 ``setMaximumBlockCount`` 实现（文档层直接丢老块，不靠 Python 切片），
    空表显示 ``empty_text``（默认「暂无日志」）。``setText``/``text()`` 供宿主通用帮手。
    """

    def __init__(self, max_lines: int = 500, monospace: bool = False,
                 empty_text: str = "暂无日志"):
        super().__init__()
        self.max_lines = int(max_lines or 500)
        self.setReadOnly(True)
        self.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.setMaximumBlockCount(self.max_lines)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setPlaceholderText(str(empty_text or "暂无日志"))
        if monospace:
            self.set_monospace(True)

    def set_monospace(self, on: bool = True) -> None:
        f = QFont("Consolas")
        f.setStyleHint(QFont.Monospace)
        if on:
            f.setFamilies(["Consolas", "Menlo", "DejaVu Sans Mono", "monospace"])
        self.setFont(f)

    def lines(self):
        body = self.toPlainText()
        return body.split("\n") if body else []

    def set_lines(self, rows=None) -> None:
        rows = rows or []
        if isinstance(rows, str):
            rows = rows.split("\n")
        self.setPlainText("\n".join(str(r) for r in rows))

    def append_line(self, line) -> None:
        """追加一行；用户没上滑看历史时自动跟到底（上滑查看历史时不抢滚动位）。"""
        bar = self.verticalScrollBar()
        at_bottom = bar.value() >= bar.maximum() - 1
        text = str(line)
        if self.toPlainText() == "":
            self.setPlainText(text)
        else:
            self.appendPlainText(text)
        if at_bottom:
            bar.setValue(bar.maximum())

    # ---- 宿主通用帮手 ----
    def text(self) -> str:
        return self.toPlainText()

    def setText(self, t) -> None:                # noqa: N802
        self.setPlainText(str(t))


@register("DataList")
def b_datalist(node, ctx):
    try:
        max_lines = int(node.opt("max_lines", "maxlines", default=500) or 500)
    except (TypeError, ValueError):
        max_lines = 500
    w = BricksDataList(max_lines=max_lines,
                       monospace=bool(node.opt("monospace", default=False)),
                       empty_text=str(node.opt("empty_text", default="暂无日志")))
    data = node.opt("data", "lines", "values", default=[]) or []
    if isinstance(data, str):
        data = data.split("\n")
    w.set_lines(data)
    _apply_size(w, node)
    return w


def _placeholder(node: Node, ctx: Ctx) -> QWidget:
    from .providers import CAPABILITY_OF, install_hint
    label = node.widgettype
    cap = CAPABILITY_OF.get(label)
    hint = install_hint(cap) if cap else ""
    if cap:
        msg = "⟨%s⟩\n需要安装 %s 能力后端：%s" % (label, cap, hint or "见 bricks-qt caps")
    else:
        msg = "⟨%s⟩ 尚未适配" % label
    # 占位提示必须撑得住一行：wordWrap + 固定矮高 会把两行文字裁成半行（"内容看不到"）。
    # 一行短文案 + tooltip 放完整原因，既不占高度也不误导。
    short = "⟨%s⟩ 不可用（缺 %s 后端）" % (label, cap or "适配")
    if hint:
        short += " · 装 %s" % hint
    w = QLabel(short)
    w.setAlignment(Qt.AlignCenter)
    w.setWordWrap(False)
    w.setToolTip(msg)
    w.setTextInteractionFlags(Qt.TextSelectableByMouse)
    w.setStyleSheet("color:#888;border:1px dashed #bbb;background:#fafafa;padding:2px")
    _apply_size(w, node)
    if w.minimumHeight() <= 0 and w.maximumHeight() >= 26:
        w.setMinimumHeight(22)          # 没有显式高度时至少一行可读
    ctx.warn("未渲染的 widget：%s（能力=%s，可装 %s）" % (label, cap or "-", hint or "-"))
    return w


# ── options.mobile_bar：底栏（.ui 在根/容器上声明 mobile_bar.tabs）──────────────
MOBILE_BAR_QSS = (
    "QFrame#mobile_bar{background:#f5f5f5;border-top:1px solid #e0e0e0}"
    " QFrame#mobile_bar QPushButton{background:transparent;border:0;color:#595959;"
    "padding:5px 0;font-size:13px}"
    " QFrame#mobile_bar QPushButton:hover{color:#1677ff}"
)


def mobile_bar_tabs(node: Node) -> List[Dict[str, Any]]:
    """读 options.mobile_bar 的 tab 清单；形态容错：dict.tabs / dict.items / 直接数组。"""
    spec = node.opt("mobile_bar")
    if isinstance(spec, dict):
        tabs = spec.get("tabs") or spec.get("items") or []
    elif isinstance(spec, list):
        tabs = spec
    else:
        tabs = []
    return [t for t in tabs if isinstance(t, dict)]


def build_mobile_bar(node: Node, ctx: Ctx) -> Optional[QWidget]:
    """把 mobile_bar.tabs 渲染成底栏：每 tab 一个可点控件（label 文字，target 跳转目标）。

    只给**声明了** mobile_bar 的节点加这一条，所以没声明的 .ui 版式与之前逐像素一致。
    点击派发 actiontype=navigate 的 click 事件（rec["target"]=target）：
    `ctx.on_mobile_bar(fn)` 可接管；未接管则退回构造 Ctx 时传的 navigator(target)；
    两者都没有就只把事件记进 ctx.events（页面切换是宿主的职责，本仓不猜）。
    """
    tabs = mobile_bar_tabs(node)
    if not tabs:
        return None
    bar = QFrame()
    bar.setObjectName("mobile_bar")
    bar.setFrameShape(QFrame.NoFrame)
    lay = QHBoxLayout(bar)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    for i, tab in enumerate(tabs):
        tid = str(tab.get("id") or tab.get("name") or ("tab%d" % (i + 1)))
        label = str(tab.get("label") or tab.get("text") or tab.get("title") or tid)
        target = str(tab.get("target") or tab.get("url") or "")
        tab_node = Node(widgettype="MobileBarTab", options=dict(tab), id=tid,
                        source=node.source,
                        binds=[{"event": "click", "actiontype": "navigate",
                                "target": target, "wid": tid}])
        btn = QPushButton(label)
        btn.setObjectName("mobile_bar_tab_%s" % tid)
        btn.setProperty("target", target)
        btn.setToolTip(target or label)
        btn.setMinimumHeight(36)
        # 绑定里带上 tab 节点：dispatch 读 binds 的 target，宿主也能拿到整个 tab 定义
        btn.clicked.connect(
            lambda _checked=False, n=tab_node: ctx.dispatch(n, "click", dict(n.options)))
        lay.addWidget(btn, 1)
    bar.setStyleSheet(MOBILE_BAR_QSS)
    return bar


def _wrap_mobile_bar(w: QWidget, node: Node, ctx: Ctx) -> QWidget:
    """内容在上、底栏在下；只沿 node 的 100%/% 传播扩展性，不复制固定宽高（否则会把底栏裁掉）。"""
    box = QWidget()
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.setSpacing(0)
    lay.addWidget(w, 1)
    lm = build_mobile_bar(node, ctx)
    if lm is not None:
        lay.addWidget(lm, 0)
    hp, vp = w.sizePolicy().horizontalPolicy(), w.sizePolicy().verticalPolicy()
    if is_expand(node.opt("width")):
        hp = QSizePolicy.Expanding
    if is_expand(node.opt("height")):
        vp = QSizePolicy.Expanding
    box.setSizePolicy(hp, vp)
    return box


def build(node: Node, ctx: Ctx) -> Optional[QWidget]:
    fn = REGISTRY.get(node.widgettype)
    if fn is not None:
        w = fn(node, ctx)
        if w is not None and mobile_bar_tabs(node):
            w = _wrap_mobile_bar(w, node, ctx)
        if w is not None and getattr(node, "id", ""):
            ctx.refs[node.id] = w
        return w
    # 未直接用 Qt 映射的类型，交给可插拔 provider（图表/3D/文档/代码/媒体…）
    from .providers import build_capability
    w = build_capability(node, ctx)
    if w is not None:
        _apply_size(w, node)
        if getattr(node, "id", ""):
            ctx.refs[node.id] = w        # 宿主要按 id 取到媒体/图表等 provider 控件
        return w
    w = _placeholder(node, ctx)
    if getattr(node, "id", ""):
        ctx.refs[node.id] = w
    return w


# ── 原生扩展控件（桌面专属能力，web 侧对应 Wterm / ResourceBrowser）──
@register("Terminal")
def b_terminal(node, ctx):
    from .terminal import Terminal
    size = to_px(node.opt("font_size", "fontsize"), 0) or 12
    t = Terminal(font_family=str(node.opt("font_family", default="Consolas")),
                 font_size=int(size))
    t.set_property = lambda k, v: None          # 占位：bricks 的属性 setter 后面再补
    if node.opt("prompt"):
        t.feed(str(node.opt("prompt")).encode("utf-8"))
    t.clicked_handler = None
    _apply_size(t, node)
    return t


@register("RemoteFiles", "ResourceBrowser")
def b_remotefiles(node, ctx):
    from .remotefiles import RemoteFiles
    w = RemoteFiles()
    _apply_size(w, node)
    return w
