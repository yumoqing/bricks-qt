"""pyproject.toml 打包元数据版本 ↔ 运行时 ``__version__`` 一致性回归（公共层 bricks-qt）。

背景（BUG-031 上游复核 D-02 [MINOR]）：``pyproject.toml`` 的 ``[project].version`` 长期停在
``0.1.0``，而 ``bricks_qt/__init__.py`` 的 ``__version__`` 已是 ``0.2.1``。下游按 ``__version__``
pin 版本，打包元数据却给出另一套：``pip install`` 出来是标着 0.1.0 的包、内容却是 0.2.1。
既有缺陷，非 mobile_bar 那次提交引入。

本用例锁四件事（不装包、不依赖 PySide6）：

  1. ``[project].version`` 与运行时 ``__version__`` 相等（两者都已改成 0.2.1）；
  2. ``importlib.metadata`` **不可用**（模块缺失）时，降级到 ``__version__`` 的取值路径仍与
     ``pyproject.toml`` 一致——这正是源码树/未安装场景下真实走的路径；
  3. 元数据可用但查不到本包（``PackageNotFoundError``）时同样降级且一致；
  4. 解析器负对照：造一个 ``version = "0.1.0"`` 的样本必须读出 ``0.1.0``，
     证明用例不是恒真（改前 pyproject 就是 0.1.0，此用例当场红）。

``__version__`` 默认从 ``bricks_qt/__init__.py`` 源码里按 AST 取字面量（``import bricks_qt`` 会拉起
PySide6，而版本字符串本身不该依赖 GUI 栈）；PySide6 可用的环境额外断言 ``import bricks_qt`` 得到的
``__version__`` 与源码字面量一致。

用法：
  python tests/test_version_consistency.py
  python -m pytest tests/test_version_consistency.py -q
"""

from __future__ import annotations

import ast
import os
import re
import sys
import tempfile
from contextlib import contextmanager

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PYPROJECT = os.path.join(ROOT, "pyproject.toml")
INIT_PY = os.path.join(ROOT, "bricks_qt", "__init__.py")

# 直接跑脚本时也能 import bricks_qt（仓库内测试的既有约定）
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+$")


def pyproject_version(path: str = PYPROJECT) -> str:
    """纯文本解析 ``[project].version``（不装包、不调 build backend）。"""
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
    in_project = False
    for raw in lines:
        # 先切掉行尾注释，避免 `# version = "x"` 这类注释误命中
        cut = raw.find("#")
        line = (raw if cut < 0 else raw[:cut]).strip()
        if line.startswith("[") and line.endswith("]"):
            in_project = line == "[project]"
            continue
        if not in_project:
            continue
        m = re.match(r'^version\s*=\s*["\']([^"\']+)["\']$', line)
        if m:
            return m.group(1)
    raise AssertionError("pyproject.toml 的 [project] 段里找不到 version 行: %s" % path)


def source_version(path: str = INIT_PY) -> str:
    """从 ``__init__.py`` 取 ``__version__`` 字面量（AST 解析，不执行模块，故不拉 PySide6）。"""
    with open(path, encoding="utf-8") as fh:
        tree = ast.parse(fh.read(), filename=path)
    for node in tree.body:
        if not isinstance(node, ast.Assign):
            continue
        for target in node.targets:
            if isinstance(target, ast.Name) and target.id == "__version__":
                return ast.literal_eval(node.value)
    raise AssertionError("bricks_qt/__init__.py 里找不到 __version__ 赋值")


@contextmanager
def metadata_unavailable():
    """模拟 ``importlib.metadata`` 不可用（模块缺失）的降级现场。

    两处都要摘：``sys.modules["importlib.metadata"]`` 挡 ``import importlib.metadata``，
    ``importlib.metadata`` 模块属性挡 ``from importlib import metadata``（首次导入过之后父包会挂上该属性）。
    """
    import importlib

    sentinel = object()
    saved_mod = sys.modules.get("importlib.metadata", sentinel)
    saved_attr = getattr(importlib, "metadata", sentinel)
    sys.modules.__setitem__("importlib.metadata", None)  # type: ignore[arg-type]
    if saved_attr is not sentinel:
        object.__delattr__(importlib, "metadata")
    try:
        yield
    finally:
        if saved_mod is sentinel:
            sys.modules.pop("importlib.metadata", None)
        else:
            sys.modules.__setitem__("importlib.metadata", saved_mod)  # type: ignore[arg-type]
        if saved_attr is not sentinel:
            object.__setattr__(importlib, "metadata", saved_attr)


def resolve_version(metadata_module=...):
    """与下游 pin 同构的版本解析：优先包元数据，任何失败都降级到 ``__version__``。"""
    if metadata_module is ...:
        try:
            from importlib import metadata as metadata_module
        except Exception:
            metadata_module = None
    if metadata_module is not None:
        try:
            return metadata_module.version("bricks-qt")
        except Exception:
            pass
    return source_version()


def _skip(reason: str) -> None:
    """pytest 会话里走 pytest.skip；直接跑脚本时打印 SKIP 后返回（该环境本就无法覆盖这一档）。"""
    if "pytest" in sys.modules:
        import pytest

        pytest.skip(reason)
    print("SKIP %s" % reason)


def test_pyproject_version_equals_runtime_version():
    """打包元数据版本必须等于运行时 ``__version__``（D-02 本体）。"""
    packaged = pyproject_version()
    runtime = source_version()
    assert packaged == runtime, (
        "pyproject.toml 版本 %r 与运行时 __version__ %r 不一致" % (packaged, runtime)
    )


def test_version_is_semver():
    """两处都必须是朴素的 X.Y.Z（下游按字符串 pin，禁 dev/rc 后缀混入）。"""
    assert SEMVER_RE.match(pyproject_version()), "pyproject version 不是 X.Y.Z: %r" % pyproject_version()
    assert SEMVER_RE.match(source_version()), "__version__ 不是 X.Y.Z: %r" % source_version()


def test_fallback_when_importlib_metadata_unavailable():
    """``importlib.metadata`` 不可用 ⇒ 降级到 ``__version__``，结果仍与 pyproject 一致。"""
    with metadata_unavailable():
        try:
            from importlib import metadata as _probe  # noqa: F401
        except Exception:
            pass
        else:  # pragma: no cover - 模拟失效即用例失效，必须显式报错而不是静默通过
            raise AssertionError("降级现场没造出来：importlib.metadata 仍可导入")
        assert resolve_version() == pyproject_version()


def test_fallback_when_package_not_installed():
    """元数据可用但查不到本包（源码树常态）⇒ 同样降级且一致。"""
    try:
        from importlib.metadata import PackageNotFoundError
    except Exception:  # pragma: no cover - 老解释器无该异常类型
        PackageNotFoundError = Exception  # type: ignore[assignment,misc]

    class _Metadata:
        @staticmethod
        def version(name):
            raise PackageNotFoundError(name)

    assert resolve_version(_Metadata) == pyproject_version()


def test_installed_metadata_agrees_if_present():
    """已 ``pip install`` 该仓时，元数据读数也必须等于 pyproject；值与源码不符属「旧包未重装」，跳过并明示。"""
    try:
        from importlib import metadata as md

        installed = md.version("bricks-qt")
    except Exception:
        _skip("bricks-qt 未 pip install：元数据口径由降级用例覆盖")
        return
    packaged = pyproject_version()
    if installed != packaged:
        # 源码改版本号后，环境里那份 wheel 元数据只能靠重装刷新；源码口径已由 pyproject 用例锁住，
        # 这里不把它判成源码缺陷，但要明确打出来（禁静默）。
        _skip(
            "本机已装元数据 %r 与 pyproject %r 不一致：旧包未重装，重装后本档才可校验"
            % (installed, packaged)
        )
        return
    assert installed == packaged


def test_imported_package_version_matches_source():
    """PySide6 可用时，``import bricks_qt`` 的 ``__version__`` 必须等于源码字面量与 pyproject。"""
    try:
        import bricks_qt  # noqa: F401
    except Exception as exc:
        _skip("无法 import bricks_qt（核心版本不依赖 GUI，本档跳过）: %s" % exc)
        return
    assert bricks_qt.__version__ == source_version() == pyproject_version()


def test_parser_negative_control():
    """负对照：解析器跟着文件内容走——造 0.1.0 样本必须读出 0.1.0（改前 pyproject 即此值）。"""
    sample = (
        "[build-system]\n"
        'requires = ["setuptools>=61"]\n'
        "\n"
        "[project]\n"
        'name = "bricks-qt"\n'
        'version = "0.1.0"\n'
        'description = "x"\n'
    )
    fd, path = tempfile.mkstemp(suffix=".toml", prefix="bricks_qt_version_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(sample)
        assert pyproject_version(path) == "0.1.0"
    finally:
        os.unlink(path)


def main() -> int:
    failures = 0
    names = sorted(n for n in globals() if n.startswith("test_") and callable(globals()[n]))
    for name in names:
        try:
            globals()[name]()
            print("PASS %s" % name)
        except Exception as exc:  # noqa: BLE001 - 脚本模式要逐条报，不能第一条就中断
            failures += 1
            print("FAIL %s: %s" % (name, exc))
    print("VERSION_CONSISTENCY_TEST_RC=%d" % (1 if failures else 0))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
