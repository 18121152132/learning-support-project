"""harness 命令行入口：python -m harness 回放内置回归用例并输出统一结构摘要。"""  # 模块说明：CLI 只做展示，业务判定全在 harness/gates.py
import argparse  # 命令行参数解析
import json  # JSON 格式输出
import sys  # 导入路径与退出码
from pathlib import Path  # 定位项目根与默认配置文件

ROOT = Path(__file__).resolve().parent.parent  # 项目根目录
sys.path.insert(0, str(ROOT))  # 保证从任意目录运行都能导入 app 与 harness 包
from app.config_loader import get, load_config  # 配置加载
from app.response import data_of, is_ok  # 统一返回结构
from harness.cases import BUILTIN_CASES  # 内置用例集
from harness.replay import replay  # 回放执行器

DEFAULT_CONFIG = str(ROOT / "config.yaml")  # 默认配置文件路径


def build_parser():  # 构造命令行参数解析器
    """
    入参：无。
    出参：argparse.ArgumentParser 对象。
    失败时的行为：不抛异常；参数非法由 argparse 自行以退出码 2 结束。
    """
    parser = argparse.ArgumentParser(prog="harness", description="学习支持与辅导协作智能体运行壳回放")  # 解析器
    parser.add_argument("--config", default=DEFAULT_CONFIG, help="配置文件路径，缺省为项目根 config.yaml")  # 配置路径
    parser.add_argument("--case", action="append", default=[], help="只跑名称包含该文本的用例，可重复指定")  # 用例筛选
    parser.add_argument("--list", action="store_true", help="只列出用例名称，不执行回放")  # 列表模式
    parser.add_argument("--json", action="store_true", help="以 JSON 输出完整回放报告")  # JSON 模式
    return parser  # 返回解析器


def select_cases(names):  # 按名称子串筛选用例
    """
    入参：names（名称子串列表）。
    出参：用例 dict 列表。
    失败时的行为：无筛选条件时返回内置全集；筛选不到任何用例时返回空列表，由回放报告如实呈现。
    """
    if not names:  # 未指定筛选
        return list(BUILTIN_CASES)  # 返回全集
    return [case for case in BUILTIN_CASES if any(str(word) in str(case.get("name", "")) for word in names)]  # 子串匹配


def main(argv=None):  # 命令行主函数
    """
    入参：argv（可选参数列表，缺省读取 sys.argv）。
    出参：int 退出码（全部通过为 0，失败或无用例为 1）。
    失败时的行为：配置不可读、回放失败或存在失败用例时打印原因并返回 1，不抛异常到控制台。
    """
    args = build_parser().parse_args(argv)  # 解析参数
    cases = select_cases(args.case)  # 筛选用例
    if args.list:  # 只列名称
        for case in cases:  # 逐条打印
            print(str(case.get("name")))  # 输出用例名
        return 0  # 列表模式不写报告
    if not cases:  # 未匹配到用例
        print("没有匹配的回放用例")  # 明确提示
        return 1  # 非零退出
    try:  # 捕获配置与回放异常
        config = load_config(args.config)  # 读取唯一配置
        result = replay(config, cases)  # 执行回放
    except Exception as exc:  # 配置错误等
        print(f"回放启动失败: {type(exc).__name__}: {exc}")  # 不泄漏堆栈
        return 1  # 非零退出
    if not is_ok(result):  # 回放本身失败
        print(f"回放失败: {(result.get('error') or {}).get('code')}: {(result.get('error') or {}).get('msg')}")  # 输出错误码
        return 1  # 非零退出
    report = data_of(result)  # 取报告
    if args.json:  # JSON 模式
        print(json.dumps(report, ensure_ascii=False))  # 输出完整报告
    else:  # 人类可读摘要
        for item in report["cases"]:  # 逐条打印
            print(f"[{'PASS' if item['passed'] else 'FAIL'}] {item['name']}" + (f"  {item['reason']}" if item["reason"] else ""))  # 通过/失败与原因
        print(f"HARNESS REPLAY: {report['passed']}/{report['total']}  框架: {report['framework']}  Python: {report['python']}  报告: {get(config, 'harness.report_path')}")  # 汇总
    return 0 if report["failed"] == 0 else 1  # 有失败即非零退出
