"""模块入口：允许用 python -m harness 直接执行回放。"""  # 模块说明：不写业务逻辑，只转发给 harness/cli.py
import sys  # 进程退出码

from harness.cli import main  # 命令行主函数

if __name__ == "__main__":  # 仅作为模块入口运行时执行
    sys.exit(main())  # 以回放结果作为进程退出码
