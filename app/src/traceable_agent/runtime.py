"""安装版路径由桌面壳传入，开发版从源文件定位仓库。"""

import os
import sys
from pathlib import Path


def runtime_path(variable: str, development: str) -> Path:
    if variable in os.environ:
        path = Path(os.environ[variable])
        if not path.is_absolute():
            raise ValueError(f"{variable} 必须是绝对路径。")
        return path
    # 冻结程序的 __file__ 在安装目录内，不能从这里推算数据或开发工具路径。
    if getattr(sys, "frozen", False):
        raise RuntimeError(f"缺少 {variable}，请从桌面应用启动。")
    return Path(__file__).resolve().parents[3] / development
