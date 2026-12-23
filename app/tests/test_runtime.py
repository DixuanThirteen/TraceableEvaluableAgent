"""验证桌面安装路径与开发环境隔离，工具发现无需连接外部服务。"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from traceable_agent import services
from traceable_agent.runtime import runtime_path


def test_development_fallback_only_in_source_tree(monkeypatch):
    monkeypatch.delenv("TRACEABLE_AGENT_DATA_DIR", raising=False)
    expected = Path(__file__).resolve().parents[2] / "data/local"
    assert runtime_path("TRACEABLE_AGENT_DATA_DIR", "data/local") == expected
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    with pytest.raises(RuntimeError, match="TRACEABLE_AGENT_DATA_DIR"):
        runtime_path("TRACEABLE_AGENT_DATA_DIR", "data/local")


@pytest.mark.parametrize("value", ["", "relative/agent.exe"])
def test_never_locate_tools_by_working_directory(monkeypatch, value):
    monkeypatch.setenv("TRACEABLE_MCP_SERVER", value)
    with pytest.raises(ValueError, match="绝对路径"):
        runtime_path("TRACEABLE_MCP_SERVER", "target/debug/traceable-mcp-server")


def test_installed_paths_with_unicode_and_spaces(tmp_path):
    data = tmp_path / "用户 数据"
    server = tmp_path / ("已安装 MCP" + services.SERVER.suffix)
    shutil.copy2(services.SERVER, server)
    env = {
        **os.environ,
        "TRACEABLE_AGENT_DATA_DIR": str(data),
        "TRACEABLE_MCP_SERVER": str(server),
    }
    # 模拟壳从任意工作目录启动，先核对路径，再执行真实 MCP 发现并写入临时库。
    script = """
import os
from pathlib import Path
from traceable_agent import desktop, services
assert services.SERVER == Path(os.environ["TRACEABLE_MCP_SERVER"])
assert desktop.DEFAULT_DATABASE == Path(os.environ["TRACEABLE_AGENT_DATA_DIR"]) / "history.sqlite3"
desktop.main()
"""
    reply = subprocess.run(
        [sys.executable, "-I", "-X", "utf8", "-c", script],
        cwd=tmp_path,
        env=env,
        input='{"action":"pr_tools"}\n',
        capture_output=True,
        encoding="utf-8",
        timeout=20,
        check=True,
    )
    catalog = json.loads(reply.stdout)
    assert catalog["type"] == "result", catalog
    assert len(catalog["data"]) == 3
    assert (data / "history.sqlite3").is_file()
