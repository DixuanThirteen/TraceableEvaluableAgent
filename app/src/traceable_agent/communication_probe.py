"""用固定的中英文路径检查桌面子进程的启动和字符编码，无需访问 GitHub。"""

import json
import platform


def main() -> None:
    result = {
        "python_version": platform.python_version(),
        "files": ["README.md", "docs/使用说明.md"],
    }
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
