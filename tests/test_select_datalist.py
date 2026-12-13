"""Select / DataList 适配器回归测试（公共层 bricks-qt）。

背景：outside 的 `ui/settings.ui`/`ui/server_edit.ui` 有 5 个 Select、`ui/main.ui` 有 1 个
DataList，P0 渲染器没适配 ⇒ 一并渲染成 QLabel「⟨Select⟩ 不可用（缺 适配 后端）」、
日志抽屉（DataList）整块不渲染（缺陷 BUG-001/BUG-002）。本用例锁四件事：

  1. 注册表有 Select/DataList，且 `build` 出来的是真控件，不是占位 QLabel；
  2. Select：items/value 初值、交互派发 change（payload 是**值**）、`text()/setText()` 按值回读回写；
  3. DataList：行数上限 500（超出丢最旧行）、空态「暂无日志」、`setText()/text()` 整段替换；
  4. `check` 类入口（`bricks_qt.app.inspect`）对这 6 个控件不再报「未渲染的 widget」，
     同时保留反例（未适配类型仍要告警）——否则「零告警」可能只是检查没看。

用法：python tests/test_select_datalist.py
"""

from __future__ import annotations

import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QLabel, QPlainTextEdit  # noqa: E402

from bricks_qt import app as A  # noqa: E402
from bricks_qt.widgets import (  # noqa: E402
    REGISTRY, BricksDataList, BricksSelect, Ctx, build,
)

A._app()          # 一个 QApplication，后面所有构建共用
FAIL = []


def check(cond, msg: str) -> None:
    print("  ok   %s" % msg if cond else "  FAIL %s" % msg)
    if not cond:
        FAIL.append(msg)


def _ctx():
    return Ctx(base_dir=os.getcwd())


def _node(widgettype, wid, **options):
    from bricks_qt.model import parse_node
    return parse_node({"widgettype": widgettype, "id": wid, "options": options})


MODE_ITEMS = [{"value": "global", "label": "全局接管"},
              {"value": "auto", "label": "自动"},
              {"value": "rules", "label": "规则"}]


# ── 1. 注册表 ─────────────────────────────────────────────────────────
def test_registry():
    print("[1] 注册表")
    check("Select" in REGISTRY, "REGISTRY 含 Select")
    check("DataList" in REGISTRY, "REGISTRY 含 DataList")
    ctx = _ctx()
    sel = build(_node("Select", "s_mode", value="auto", items=MODE_ITEMS), ctx)
    lst = build(_node("DataList", "logs", max_lines=500), ctx)
    check(isinstance(sel, BricksSelect), "Select 构建出 BricksSelect（不是占位 QLabel）")
    check(isinstance(lst, BricksDataList), "DataList 构建出 BricksDataList")
    check(not isinstance(sel, QLabel) and not isinstance(lst, QLabel), "两者都不是 QLabel 占位框")
    check(ctx.warnings == [], "构建期无告警（实际 %r）" % (ctx.warnings,))
    check(ctx.refs.get("s_mode") is sel and ctx.refs.get("logs") is lst, "ctx.refs 按 id 登记成功")


# ── 2. Select ────────────────────────────────────────────────────────
def test_select_init():
    print("[2] Select 初值/选项")
    ctx = _ctx()
    w = build(_node("Select", "s_mode", value="auto", items=MODE_ITEMS), ctx)
    check(w.count() == 3, "items 3 项（实际 %d）" % w.count())
    check(w.value() == "auto", "初值 value='auto'（实际 %r）" % w.value())
    check(w.currentText() == "自动", "显示标签取 label（实际 %r）" % w.currentText())
    check(w.text() == "auto", "text() 按值返回 'auto'（实际 %r）" % w.text())
    check(w.items()[2] == {"value": "rules", "label": "规则"}, "items() 回读结构化选项")
    # 纯字符串 items 也认（.ui 里两种写法都出现过）
    w2 = build(_node("Select", "s_p", value="b", items=["a", "b"]), _ctx())
    check(w2.count() == 2 and w2.value() == "b", "字符串 items + 值初值可用")


def test_select_interaction():
    print("[3] Select 交互与回读")
    ctx = _ctx()
    got = []
    ctx.on("settings_save", lambda node, event, payload: got.append(payload))
    node = _node("Select", "s_mode", value="auto", items=MODE_ITEMS)
    node.binds = [{"event": "change", "actiontype": "script", "script": "settings_save"}]
    w = build(node, ctx)
    # 真交互路径：改 currentIndex（= 用户在下拉里选一项）
    w.setCurrentIndex(0)
    evs = [e for e in ctx.events if e.get("event") == "change"]
    check(len(evs) == 1, "选一项派发 1 次 change（实际 %d 次）" % len(evs))
    check(got == ["global"], "change 交到宿主动作的值是 'global'（实际 %r）" % (got,))
    check(w.text() == "global", "回读值与选择一致（'global'）")
    # 写回口子（宿主 _set 走 setText）
    check(w.setText("rules") is None and w.value() == "rules", "setText('rules') 写回生效")
    check(w.currentText() == "规则", "写回后标签同步")
    # 边界：值不存在 / 标签当值 / None
    check(w.set_value("不存在") is False, "未知值返回 False 且不改动")
    check(w.value() == "rules", "未知值后当前值不变")
    check(w.set_value("全局接管") is True and w.value() == "global", "标签也能当值选中（兜底）")
    check(w.set_value(None) is False, "None 返回 False（不抛异常）")
    # 构建期不该提前派发 change（addItem 会发信号）
    ctx2 = _ctx()
    build(_node("Select", "s_x", value="rules", items=MODE_ITEMS), ctx2)
    check(ctx2.events == [], "仅构建不派发 change（实际 %r）" % (ctx2.events,))


def test_select_boundary():
    print("[4] Select 边界")
    ctx = _ctx()
    w = build(_node("Select", "s_gw_iface", value="", items=[]), ctx)
    check(w.count() == 0 and w.value() == "" and w.text() == "", "空 items 不崩，值为空串")
    ctx2 = _ctx()
    w2 = build(_node("Select", "s_bad", value="zzz", items=MODE_ITEMS), ctx2)
    check(len(ctx2.warnings) == 1 and "初值不在 items 里" in ctx2.warnings[0],
          "初值不在 items 里给告警（实际 %r）" % (ctx2.warnings,))
    check(w2.value() == "global", "告警后落到首项，不留空悬值")


# ── 5. DataList ──────────────────────────────────────────────────────
def test_datalist_basic():
    print("[5] DataList 渲染/整段写入")
    ctx = _ctx()
    w = build(_node("DataList", "logs", height="100%", max_lines=500, monospace=True), ctx)
    check(isinstance(w, QPlainTextEdit), "DataList 是 QPlainTextEdit 派生（有原生滚动条）")
    check(w.isReadOnly() is True, "只读（日志展示不让人改）")
    check(w.placeholderText() == "暂无日志", "空态提示「暂无日志」（实际 %r）" % w.placeholderText())
    check(w.lines() == [] and w.text() == "", "空表 lines()/text() 为空")
    w.setText("l1\nl2\nl3")
    check(w.lines() == ["l1", "l2", "l3"], "setText 整段替换（宿主 _set 口径）")
    check(w.text() == "l1\nl2\nl3", "text() 回读整段")
    w.set_lines(["a", "b"])
    check(w.lines() == ["a", "b"], "set_lines 覆盖写")
    check(w.max_lines == 500, "默认上限 500")


def test_datalist_cap():
    print("[6] DataList 500 行上限（超出丢最旧）")
    ctx = _ctx()
    w = build(_node("DataList", "logs", max_lines=500), ctx)
    for i in range(1, 601):
        w.append_line("line %d" % i)
    lines = w.lines()
    check(len(lines) == 500, "追加 600 行后仍是 500 行（实际 %d）" % len(lines))
    check(lines[-1] == "line 600", "末行是最新（%r）" % lines[-1])
    check(lines[0] == "line 101", "首行是最旧保留下来的 line 101（实际 %r）" % lines[0])
    check("line 1" not in lines, "最旧的 line 1..100 已丢弃")
    # 上限可配（.ui 里 max_lines 就是上限来源）
    w2 = build(_node("DataList", "logs2", max_lines=3), _ctx())
    for i in range(5):
        w2.append_line(str(i))
    check(w2.lines() == ["2", "3", "4"], "max_lines=3 生效（实际 %r）" % (w2.lines(),))
    # 初始 data 就超限（.ui 直接塞 600 行）
    w3 = build(_node("DataList", "logs3", max_lines=500,
                     data=["r%d" % i for i in range(600)]), _ctx())
    check(len(w3.lines()) == 500 and w3.lines()[-1] == "r599", "初始 data 超限也裁到 500")


# ── 7. check 入口 ────────────────────────────────────────────────────
def test_check_entry():
    print("[7] check 入口（inspect）无「未渲染的 widget」")
    ui = {
        "widgettype": "VBox", "id": "root", "options": {"height": "100%"},
        "subwidgets": [
            {"widgettype": "Select", "id": "s_mode", "options": {"value": "auto", "items": MODE_ITEMS}},
            {"widgettype": "Select", "id": "s_dns_mode",
             "options": {"value": "proxy", "items": [{"value": "proxy", "label": "经出口解析"},
                                                     {"value": "system", "label": "系统上游"}]}},
            {"widgettype": "Select", "id": "s_loglevel",
             "options": {"value": "info", "items": [{"value": "debug", "label": "debug"},
                                                    {"value": "info", "label": "info"}]}},
            {"widgettype": "Select", "id": "s_gw_iface", "options": {"value": "", "items": []}},
            {"widgettype": "Select", "id": "f_auth_type",
             "options": {"value": "password", "items": [{"value": "password", "label": "密码"}]}},
            {"widgettype": "DataList", "id": "logs",
             "options": {"height": "100%", "max_lines": 500, "monospace": True}},
        ],
    }
    fd, path = tempfile.mkstemp(suffix=".ui")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(ui, fh, ensure_ascii=False)
        r = A.inspect(path, [os.path.dirname(path)])
        hits = [w for w in r["warnings"] if "未渲染的 widget" in w]
        check(r["built"] is True, "inspect 构建成功")
        check(hits == [], "6 个控件零「未渲染」告警（实际 %r）" % (hits,))
        check(sorted(set(r["widgets"])) == ["DataList", "Select", "VBox"],
              "类型清单=%r" % (sorted(set(r["widgets"])),))
        # 反例：未适配类型仍必须告警，否则「零告警」只是检查没看
        ui2 = {"widgettype": "VBox", "id": "root", "subwidgets": [
            {"widgettype": "ChartBar", "id": "c1", "options": {}}]}
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(ui2, fh, ensure_ascii=False)
        r2 = A.inspect(path, [os.path.dirname(path)])
        check(any("未渲染的 widget：ChartBar" in w for w in r2["warnings"]),
              "反例：ChartBar 仍报未渲染（实际 %r）" % (r2["warnings"],))
    finally:
        os.unlink(path)


def main() -> int:
    for fn in (test_registry, test_select_init, test_select_interaction, test_select_boundary,
               test_datalist_basic, test_datalist_cap, test_check_entry):
        fn()
    print("")
    if FAIL:
        print("FAILED %d 项：" % len(FAIL))
        for f in FAIL:
            print("  -", f)
        print("SELECT_DATALIST_TEST_RC=1")
        return 1
    print("全部通过。SELECT_DATALIST_TEST_RC=0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
