"""历史回放模块：按固定顺序跑用例集、汇总红线路况并把报告落盘。"""  # 模块说明：回放只读样本源，不改动项目状态业务记录
import json  # 报告序列化
import sys  # 记录解释器版本
from datetime import datetime, timezone  # 生成带时区的报告时间

from app.config_loader import abs_path, get  # 报告路径与配置读取
from app.response import data_of, fail, is_ok, ok, wrap_exception  # 统一返回结构
from harness.cases import BUILTIN_CASES  # 内置回归用例集
from harness.core import AgentHarness  # 隔离运行壳


def write_report(config, report):  # 把回放报告写入配置指定路径
    """
    入参：config（配置 dict）、report（报告 dict）。
    出参：统一结构；data 含 path。
    失败时的行为：路径缺失或写入失败时返回 fail("REPORT_WRITE_FAILED")，不静默丢弃回放结果。
    """
    try:  # 捕获路径与 IO 异常
        path = abs_path(config, "harness.report_path")  # 报告路径只来自配置
        path.parent.mkdir(parents=True, exist_ok=True)  # 确保父目录存在
        report["report_path"] = str(path)  # 报告自述位置，便于事后核对
        path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")  # 覆盖写的是运行报告，不是业务记录
        return ok({"path": str(path)})  # 返回落盘位置
    except Exception as exc:  # 路径非法、权限不足等
        return wrap_exception(exc, "REPORT_WRITE_FAILED")  # 收口为统一结构


def replay(config, cases=None):  # 执行一轮历史回放
    """
    入参：config（配置 dict）、cases（可选用例列表，缺省使用内置用例集）。
    出参：统一结构；data 含 total、passed、failed、cases、generated_at、framework、python、config_version、report_path。
    失败时的行为：harness 未启用、用例超限或报告写失败时返回对应 fail 结构；单条用例异常记为失败但不中断整轮。
    """
    try:  # 收口整轮回放异常
        if not bool(get(config, "harness.enabled", False)):  # 配置关闭运行壳
            return fail("HARNESS_DISABLED", "config.yaml 中 harness.enabled 为 false")  # 拒跑
        selected = list(BUILTIN_CASES if cases is None else cases)  # 选定用例集
        limit = int(get(config, "harness.max_cases", 50))  # 用例上限来自配置
        if len(selected) > limit:  # 超限
            return fail("TOO_MANY_CASES", f"用例数 {len(selected)} 超过配置上限 {limit}")  # 拒绝无限回放
        harness = AgentHarness(config)  # 建立运行壳
        results = []  # 汇总逐条结果
        for case in selected:  # 顺序执行
            single = harness.run_case(case)  # 隔离执行一条
            if is_ok(single):  # 正常返回判定
                results.append(data_of(single))  # 收集完整判定
            else:  # 运行壳异常
                results.append({"name": str((case or {}).get("name") if isinstance(case, dict) else "UNNAMED"), "passed": False, "checks": [], "reason": (single.get("error") or {}).get("msg"), "result": single, "evidence": {}, "steps": [], "isolated": True})  # 记为失败
            if bool(get(config, "harness.fail_fast", False)) and not results[-1]["passed"]:  # 快速失败开关
                break  # 按配置提前结束
        passed_count = sum(1 for item in results if item["passed"])  # 通过数
        report = {  # 回放报告
            "total": len(results),  # 执行总数
            "passed": passed_count,  # 通过数
            "failed": len(results) - passed_count,  # 失败数
            "cases": results,  # 逐条明细
            "generated_at": datetime.now(timezone.utc).isoformat(),  # 带时区时间戳
            "framework": "fastapi",  # 用户指定技术栈
            "python": sys.version.split()[0],  # 实际解释器版本
            "config_version": get(config, "service.config_version"),  # 配置版本
            "isolated": bool(get(config, "harness.isolate_cases", True)),  # 是否逐用例隔离
        }  # 报告结束
        written = write_report(config, report)  # 落盘
        if not is_ok(written):  # 报告写失败
            return written  # 不静默丢弃结果
        report["report_path"] = data_of(written)["path"]  # 回填报告位置
        return ok(report)  # 返回完整报告
    except Exception as exc:  # 未预期异常
        return wrap_exception(exc, "REPLAY_ERROR")  # 收口为统一结构
