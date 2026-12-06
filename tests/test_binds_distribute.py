""".ui 顶层 binds 下发回归测试。

为什么要有：0.2.0 里所有按钮点了没反应，就是这块缺失——`.ui` 把 28 条 binds 写在
根节点、用 wid 指向控件，而 dispatch() 只读 node.binds。没测试就会再犯，且症状是
"界面正常、点了没反应、日志只有（无 binds）"，很难从用户报告反推。

    python tests/test_binds_distribute.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from bricks_qt.model import distribute_binds, parse_node  # noqa: E402


def test_toplevel_binds_reach_children():
    root = parse_node({
        "id": "root", "widgettype": "Widget",
        "subwidgets": [
            {"id": "b1", "widgettype": "Button", "options": {"label": "打开"}},
            {"id": "box", "widgettype": "Widget", "subwidgets": [
                {"id": "b2", "widgettype": "Button", "options": {"label": "深层"}},
            ]},
        ],
        "binds": [
            {"wid": "b1", "event": "click", "actiontype": "script", "script": "f()"},
            {"wid": "b2", "event": "click", "actiontype": "script", "script": "g()"},
        ],
    })
    assert distribute_binds(root) == []
    b1, box = root.subwidgets[0], root.subwidgets[1]
    b2 = box.subwidgets[0]
    assert [b.get("wid") for b in b1.binds] == ["b1"]
    assert [b.get("wid") for b in b2.binds] == ["b2"]
    assert root.binds == [], "下发完根节点不该留着副本，否则一次点击触发两遍"


def test_scoped_to_own_subtree():
    """容器上的 binds 只在自身子树里找 wid；找不到必须报出来（不许静默）。"""
    root = parse_node({
        "id": "root", "widgettype": "Widget",
        "subwidgets": [
            {"id": "a", "widgettype": "Button"},
            {"id": "box", "widgettype": "Widget",
             "subwidgets": [{"id": "b", "widgettype": "Button"}],
             "binds": [
                 {"wid": "a", "event": "click", "actiontype": "script", "script": "x()"},
                 {"wid": "b", "event": "click", "actiontype": "script", "script": "y()"},
             ]},
        ],
    })
    assert distribute_binds(root) == ["a"]
    box = root.subwidgets[1]
    assert [x.get("wid") for x in box.subwidgets[0].binds] == ["b"]
    assert box.binds == []


def test_bind_on_container_itself_stays():
    root = parse_node({"id": "c", "widgettype": "Widget",
                       "binds": [{"wid": "c", "event": "click",
                                  "actiontype": "script", "script": "z()"}]})
    assert distribute_binds(root) == []
    assert len(root.binds) == 1, "指向容器自身的绑定要留着给容器自己 dispatch"


if __name__ == "__main__":
    for name in sorted(k for k in list(globals()) if k.startswith("test_")):
        globals()[name]()
        print("PASS", name)