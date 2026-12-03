"""阶段2验证脚本：python scripts/verify_stage2.py，验证采集、识别、去重、人工确认与审计链。"""  # 模块说明：使用临时状态目录，不改样本源
# 只依赖标准库与 app 业务模块
import copy  # 深拷贝配置，仅覆盖状态路径
import shutil  # 清理临时状态目录
import sys  # 设置导入路径与退出码
import tempfile  # 创建独立临时状态目录
from pathlib import Path  # 路径处理

ROOT = Path(__file__).resolve().parent.parent  # 项目根目录
sys.path.insert(0, str(ROOT))  # 保证从任意目录运行都能导入 app 包
from app.config_loader import get, load_config  # 配置加载
from app.response import data_of, error_of, is_ok  # 统一返回结构
from app.service import AgentService  # 业务编排服务


def make_config():  # 构造指向临时状态目录的配置副本
    """
    入参：无。
    出参：(config, tmp_dir) 二元组。
    失败时的行为：config.yaml 不可读时由 load_config 抛 ConfigError，脚本直接失败。
    """
    config = copy.deepcopy(load_config(str(ROOT / "config.yaml")))  # 读取并深拷贝配置
    tmp = Path(tempfile.mkdtemp(prefix="lsa-stage2-"))  # 创建临时状态目录
    config["paths"]["state_dir"] = str(tmp / "state")  # 状态目录改到临时位置
    config["paths"]["events_log"] = str(tmp / "state" / "events.jsonl")  # 事件日志改到临时位置
    config["paths"]["audit_log"] = str(tmp / "state" / "audit.jsonl")  # 审计日志改到临时位置
    config["paths"]["repair_queue"] = str(tmp / "state" / "repair_queue.jsonl")  # 修复队列改到临时位置
    config["paths"]["snapshot"] = str(tmp / "state" / "snapshot.json")  # 只读快照改到临时位置
    return config, tmp  # 返回配置副本与临时目录


def main():  # 执行阶段2全部断言
    """
    入参：无。
    出参：int 退出码（全部通过为 0）。
    失败时的行为：任一断言失败抛 AssertionError；finally 中清理临时状态目录，不留运行产物。
    """
    config, tmp = make_config()  # 构造独立状态目录
    try:  # 保证异常时也清理临时目录
        service = AgentService(config)  # 建立服务
        cycle = service.run_cycle("林亦舟", "林亦舟")  # 跑一个完整周期
        assert is_ok(cycle), str(error_of(cycle))  # 周期必须成功
        summary = data_of(cycle)  # 取周期结果
        assert summary["collected"] == 9 and summary["repaired"] == 3  # 9 条采集、3 条脏数据入修复队列
        assert len(summary["tickets"]) == 4  # 生成 4 张候选单
        assert any(item["biz_id"] == "HELP-241028-072" and item["repeated"] for item in summary["tickets"])  # 连续求助合并
        assert any("playback_high_needs_human_check" in item["signal_flags"] for item in summary["tickets"])  # 高播放时长只标记不判定
        tickets = data_of(service.list_tickets("顾明岚", "顾明岚"))["tickets"]  # 重放单据
        assert all(all(field in item["handoff"] for field in get(config, "handoff.five_fields", [])) for item in tickets.values())  # 交接单五要素齐全
        second = service.run_cycle("林亦舟", "林亦舟")  # 再跑一次周期
        assert is_ok(second) and len(data_of(second)["skipped"]) == 4  # 按业务编号去重，不重复触发待办
        biz = "HELP-241028-072"  # 选一张单验证门禁
        assert error_of(service.contact_student(biz, "林亦舟", "林亦舟"))["code"] == "NOT_CONFIRMED"  # 未人工确认禁止联系
        assert is_ok(service.confirm_handoff(biz, "唐映秋", "唐映秋"))  # 接手确认
        assert is_ok(service.confirm_contact(biz, "林亦舟", "林亦舟"))  # 人工确认
        assert is_ok(service.contact_student(biz, "林亦舟", "林亦舟"))  # 本人确认后允许联系
        chain = service.audit_chain(biz, "傅景", "傅景")  # 重建审计链
        assert is_ok(chain) and data_of(chain)["count"] >= 3  # 审计链完整
        print("STAGE2 OK: 采集/识别/交接/人工确认/审计链 全部通过")  # 输出结果
        return 0  # 返回成功退出码
    finally:  # 无论成败都清理临时状态
        shutil.rmtree(str(tmp), ignore_errors=True)  # 只删除本脚本创建的临时目录


if __name__ == "__main__":  # 作为脚本运行时执行
    sys.exit(main())  # 以 main 返回值作为退出码
