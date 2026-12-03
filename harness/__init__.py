"""智能体运行壳包：隔离运行、红线断言、历史回放，全部只用 Python 标准库。"""  # 模块说明：harness 不替代 FastAPI，也不绕过业务门禁
from harness.cases import BUILTIN_CASES  # 内置回归用例集
from harness.core import AgentHarness, run_action  # 运行壳与动作白名单执行器
from harness.gates import evaluate  # 确定性红线断言
from harness.replay import replay, write_report  # 回放与报告落盘

__all__ = ["AgentHarness", "BUILTIN_CASES", "evaluate", "replay", "run_action", "write_report"]  # 对外暴露的最小接口
