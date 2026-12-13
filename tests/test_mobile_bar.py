"""options.mobile_bar 底栏渲染回归测试（公共层 bricks-qt）。

背景：outside `ui/main.ui:5-10` 声明 `options.mobile_bar.tabs`（4 个 tab：状态/出口/日志/设置），
bricks-qt 从未实现该容器选项（aee93d5 grep 命中 0）⇒ 底栏完全不渲染、设置页不可达（BUG-031）。
本用例锁四件事：

  1. 声明 mobile_bar 的 .ui 会多出一条底栏（QFrame#mobile_bar），tab 数与 .ui 一致，
     控件 id = `mobile_bar_tab_<tab.id>`、文字 = label、target 挂在控件属性上；
  2. 点击每个 tab 派发 actiontype=navigate 的 click 事件，事件里 target 正确；
     `ctx.on_mobile_bar(fn)` 能接管，未接管时退回 navigator(target)；
  3. 未声明 mobile_bar 的既有 `examples/demo_app.ui` **不出现底栏**（桌面版式零变化，
     负向对照的机器判据见 tests/tree_dump.py）；
  4. 边界：tabs 为空 / mobile_bar 是数组形态 / tab 缺 target —— 不崩、不静默吞。

用法：python tests/test_mobile_bar.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QFrame, QPushButton, QVBoxLayout  # noqa: E402

from bricks_qt import app as A  # noqa: E402
from bricks_qt.model import Node, parse_node  # noqa: E402
from bricks_qt.widgets import Ctx, build, build_mobile_bar, mobile_bar_tabs  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EX_MOBILE = os.path.join(ROOT, "examples", "mobile_bar.ui")
EX_DEMO = os.path.join(ROOT, "examples", "demo_app.ui")

A._app()          # 一个 QApplication，后面所有构建共用
FAIL = []


def check(cond, msg: str) -> None:
    print("  ok   %s" % msg if cond else "  FAIL %s" % msg)
    if not cond:
        FAIL.append(msg)


def _bar(widget):
    return widget.findChild(QFrame, "mobile_bar")


def _tabs_of(root: Node):
    return mobile_bar_tabs(root)


def test_render_tabs() -> None:
    """声明的 4 个 tab 真的渲染成 4 个可点控件，文字/属性与 .ui 一致。"""
    node, ctx = A.load(EX_MOBILE)
    w = build(node, ctx)
    bar = _bar(w)
    check(bar is not None, "examples/mobile_bar.ui 渲染出底栏 QFrame#mobile_bar")
    if bar is None:
        return
    btns = bar.findChildren(QPushButton)
    check(len(btns) == 4, "底栏 tab 数 = 4（实际 %d）" % len(btns))
    labels = [b.text() for b in btns]
    check(labels == ["状态", "出口", "日志", "设置"], "tab 文字取自 label：%s" % labels)
    names = [b.objectName() for b in btns]
    check(names == ["mobile_bar_tab_tab_status", "mobile_bar_tab_tab_exits",
                    "mobile_bar_tab_tab_logs", "mobile_bar_tab_tab_settings"],
          "tab 控件 id = mobile_bar_tab_<id>：%s" % names)
    targets = [b.property("target") for b in btns]
    check(targets == ["main", "server_edit", "logs", "settings"],
          "tab target 挂在控件上：%s" % targets)
    # 底栏在内容下方：包装器第 2 个布局项就是底栏（不是把内容挤掉）
    lay = w.layout()
    check(lay is not None and lay.count() == 2 and lay.itemAt(1).widget() is bar,
          "底栏挂在内容之后的布局项（内容仍占第 1 项）")
    check(len(node.subwidgets) == 4 and ctx.get("btn_demo") is not None,
          "原有子控件照旧构建（btn_demo 可取到）")


def test_click_dispatch() -> None:
    """点击每个 tab：派发 navigate 事件，target 正确；宿主接管优先，其次 navigator。"""
    node, ctx = A.load(EX_MOBILE)
    seen = []
    ctx.on_mobile_bar(lambda target, n: seen.append((target, n.id)))
    w = build(node, ctx)
    bar = _bar(w)
    btns = bar.findChildren(QPushButton)
    for b in btns:
        QTest.mouseClick(b, Qt.LeftButton)
    got = [(e.get("actiontype"), e.get("target")) for e in ctx.events]
    want = [("navigate", "main"), ("navigate", "server_edit"),
            ("navigate", "logs"), ("navigate", "settings")]
    check(got == want, "4 次点击各派发一条 navigate 事件：%s" % got)
    check(seen == [("main", "tab_status"), ("server_edit", "tab_exits"),
                   ("logs", "tab_logs"), ("settings", "tab_settings")],
          "on_mobile_bar 收到 (target, tab_id)：%s" % seen)
    check(all(e.get("handler") == "mobile_bar" for e in ctx.events),
          "事件记录标明由 mobile_bar 接管")


def test_click_navigator_fallback() -> None:
    """宿主没接管时退回 navigator(target)：load() 传的 navigator 能收到页面名。"""
    visited = []
    node, ctx = A.load(EX_MOBILE, navigator=visited.append)
    w = build(node, ctx)
    QTest.mouseClick(_bar(w).findChildren(QPushButton)[3], Qt.LeftButton)
    check(visited == ["settings"], "navigator 收到 target=settings（实际 %s）" % visited)


def test_no_mobile_bar_unchanged() -> None:
    """负向对照：未声明 mobile_bar 的既有 demo_app.ui 不出现底栏，也没有包装器。"""
    node, ctx = A.load(EX_DEMO)
    check(mobile_bar_tabs(node) == [], "demo_app.ui 无 mobile_bar 声明")
    w = build(node, ctx)
    check(_bar(w) is None, "demo_app.ui 渲染结果里没有 QFrame#mobile_bar")
    lay = w.layout()
    check(lay is not None and lay.count() == len(node.subwidgets),
          "根控件仍是原容器（子项数 %d，未被包装器加一层）" % len(node.subwidgets))
    check(not any(e.get("actiontype") == "navigate" for e in ctx.events),
          "demo_app.ui 未产生 navigate 事件")


def test_boundaries() -> None:
    """边界：data 形态容错与空清单。"""
    empty = parse_node({"widgettype": "VBox", "options": {"mobile_bar": {"tabs": []}},
                        "subwidgets": []})
    ctx = Ctx(base_dir=ROOT)
    check(build(empty, ctx) is not None, "tabs 为空时不崩、照常构建内容")
    arr = parse_node({"widgettype": "VBox", "options": {"mobile_bar": [
        {"label": "A", "target": "a"}, {"label": "B"}]}, "subwidgets": []})
    check(len(mobile_bar_tabs(arr)) == 2, "mobile_bar 直接给数组也识别（2 个 tab）")
    bar = build_mobile_bar(arr, ctx)
    btns = bar.findChildren(QPushButton)
    check([b.text() for b in btns] == ["A", "B"], "缺 id 用序号兜底、缺 target 不崩：%s"
          % [b.text() for b in btns])
    check(btns[1].property("target") == "", "缺 target 时属性为空串（不写占位假数据）")


def main() -> int:
    for fn in (test_render_tabs, test_click_dispatch, test_click_navigator_fallback,
               test_no_mobile_bar_unchanged, test_boundaries):
        print("[%s]" % fn.__name__)
        fn()
    print("")
    if FAIL:
        print("FAILED %d 项：" % len(FAIL))
        for f in FAIL:
            print("  -", f)
        print("MOBILE_BAR_TEST_RC=1")
        return 1
    print("全部通过。MOBILE_BAR_TEST_RC=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
