"""Return sample PR files for the desktop communication check."""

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
