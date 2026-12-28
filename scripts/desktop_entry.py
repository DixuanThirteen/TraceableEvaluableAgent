"""安装版的两个标准输入输出协议，共用一个 Python 运行环境。"""

import sys
from multiprocessing import freeze_support


def main():
    freeze_support()
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    if len(sys.argv) == 1:
        from traceable_agent.desktop import main as run
    elif sys.argv[1] == "notify":
        from traceable_agent.notify_server import main as run
    elif sys.argv[1] == "reminders":
        from traceable_agent.notifications import worker as run
    elif sys.argv[1:] == ["chat"]:
        from traceable_agent.llm_chat import main as run
    else:
        raise SystemExit(2)
    run()


if __name__ == "__main__":
    main()
