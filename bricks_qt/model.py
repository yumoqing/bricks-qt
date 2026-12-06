"""bricks .ui 模型层：容错解析（bricks 的 .ui 不是严格 JSON）+ 尺寸换算。"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List

try:
    import json5
except ImportError:  # 兜底：没有 json5 时用正则清洗，能覆盖 90% 的 .ui
    json5 = None


@dataclass
class Node:
    widgettype: str
    options: Dict[str, Any] = field(default_factory=dict)
    subwidgets: List["Node"] = field(default_factory=list)
    binds: List[Dict[str, Any]] = field(default_factory=list)
    id: str = ""
    source: str = ""          # 来自哪个 .ui 文件（urlwidget 嵌套时用）
    # options.items[*].content 对应的节点，与 options["items"] 下标对齐（缺省 None）。
    # TabPanel / Accordion 把页内容藏在这里，它同样是这棵树的一部分。
    items: List[Any] = field(default_factory=list)

    def opt(self, *names, default=None):
        for n in names:
            if n in self.options and self.options[n] not in (None, ""):
                return self.options[n]
        return default


def _cleanup(text: str) -> str:
    """把 JS 风格的 .ui 文本洗成严格 JSON：单引号、注释、尾逗号。"""
    t = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    t = re.sub(r"(?m)//.*$", "", t)
    # 单引号字符串 -> 双引号（只处理成对的，内容里的双引号转义）
    def _sq(m):
        inner = m.group(1).replace('\\"', '"').replace('"', '\\"')
        return '"%s"' % inner
    t = re.sub(r"'([^'\\]*(?:\\.[^'\\]*)*)'", _sq, t)
    t = re.sub(r",(\s*[}\]])", r"\1", t)      # 尾逗号
    return t


def loads(text: str) -> Any:
    text = text.lstrip("\ufeff \t\r\n")
    if json5 is not None:
        try:
            return json5.loads(text)
        except Exception:
            pass
    try:
        return json.loads(text)
    except Exception:
        return json.loads(_cleanup(text))


def parse_node(d: Any, source: str = "") -> Node:
    if not isinstance(d, dict):
        raise ValueError("widget 节点必须是对象，得到 %r" % type(d).__name__)
    children = d.get("subwidgets") or d.get("widgets") or d.get("children") or []
    node = Node(
        widgettype=str(d.get("widgettype") or d.get("uitype") or "Widget"),
        options=d.get("options") or {},
        subwidgets=[parse_node(c, source) for c in children if isinstance(c, dict)],
        binds=d.get("binds") or [],
        id=str(d.get("id") or ""),
        source=source,
    )
    node.items = [
        parse_node(c, source) if isinstance(c, dict) else None
        for c in ((it.get("content") or it.get("subwidget")) if isinstance(it, dict) else None
                  for it in (node.options.get("items") or []))
    ]
    return node


def distribute_binds(root: "Node") -> List[str]:
    """把容器上的 binds 下发到它子树里的目标控件。

    bricks 的 .ui 惯例是「binds 数组写在根/某个容器节点上，每条用 wid 指向控件」，
    而 Ctx.dispatch() 只读 node.binds。不先下发，所有按钮点击都会打印
    "（无 binds）」——界面正常显示、点了完全没反应，也没有任何报错。

    语义与 web 端一致：一条 bind 只在**它所在节点的子树**里找 wid；
    找不到就丢弃并把 wid 返回给调用方告警，别让「点了没反应」再次变成静默失败。
    """
    missing: List[str] = []

    def kids(n: Node):
        yield from n.subwidgets
        yield from (c for c in n.items if c is not None)

    def index(n: Node, acc: Dict[str, Node]) -> Dict[str, Node]:
        if n.id:
            acc.setdefault(n.id, n)
        for c in kids(n):
            index(c, acc)
        return acc

    def walk(n: Node) -> None:
        if n.binds:
            idx = index(n, {})
            keep: List[Dict[str, Any]] = []
            for b in n.binds:
                if not isinstance(b, dict):
                    continue
                wid = str(b.get("wid") or "")
                if not wid:                      # 无 wid：当成作用于容器自身
                    keep.append(b)
                    continue
                tgt = idx.get(wid)
                if tgt is None:
                    missing.append(wid)
                elif tgt is n:
                    keep.append(b)
                else:
                    tgt.binds.append(b)
            n.binds = keep
        for c in kids(n):
            walk(c)

    walk(root)
    return missing


def load_file(path: str) -> Node:
    with open(path, encoding="utf-8", errors="replace") as fh:
        return parse_node(loads(fh.read()), source=os.path.abspath(path))


# ── 尺寸换算（bricks 里是 "700px" / "auto" / "100%" / 28）──
def to_px(value, base: int = 0):
    """返回像素整数；auto/百分比/空 -> None（交给布局自适应）。"""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return int(value)
    s = str(value).strip().lower()
    if s in ("auto", "none"):
        return None
    m = re.match(r"^(-?\d+(?:\.\d+)?)\s*px$", s)
    if m:
        return int(float(m.group(1)))
    if s.endswith("%"):
        try:
            pct = float(s[:-1])
        except ValueError:
            return None
        return int(base * pct / 100.0) if base else None
    try:
        return int(float(s))
    except ValueError:
        return None


def is_expand(value) -> bool:
    s = str(value or "").strip()
    return s.endswith("%") or s == "100%"