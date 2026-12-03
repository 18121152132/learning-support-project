"""采集模块：只读归集群聊/作业评论/学习事件，脏数据入人工修复队列，接口中断用带时间戳只读快照。"""  # 模块说明：f30/f31/f33/f34/f35 的落地
# 只读源系统，绝不回写；所有写入只落在本地状态目录
from app.config_loader import get  # 配置读取：样本源文件名与规则版本
from app.response import fail, is_ok, ok, data_of  # 统一返回结构与结果判断
from app.security import detect_version_conflict, validate_quality  # 质量校验与版本冲突检测
from app.store import now_iso  # 快照时间戳

def collect(store, config, simulate_outage=False):  # 只读采集，必要时降级为快照
    """
    入参：store（Store 实例）、config（配置 dict）、simulate_outage（是否模拟接口中断）。
    出参：统一结构；成功时 data 含 records、stale、snapshot_ts、outage。
    失败时的行为：源不可用且无快照时返回 fail("SOURCE_UNAVAILABLE")；快照损坏由 StoreError 上抛。
    """
    if simulate_outage:  # 模拟 LMS/直播/工单接口中断
        snapshot = store.read_snapshot()  # 读取上一份带时间戳的只读快照
        if not snapshot:  # 从未成功采集过，没有可降级的数据
            return fail("SOURCE_UNAVAILABLE", "接口中断且无只读快照，现有人工流程继续运行")  # 触发停止条件判定
        # 关键卡点：故障期只能展示带时间戳的旧状态并标「暂未更新」，不能把旧状态当实时承诺（f35）
        return ok({"records": snapshot.get("records", []), "stale": True, "snapshot_ts": snapshot.get("ts"), "note": "暂未更新", "outage": True})  # 返回快照数据
    records = []  # 累积本次采集到的原始记录
    for row in store.read_csv("group_chat.csv"):  # 群聊求助
        item = dict(row)  # 复制行，避免污染只读源
        item.setdefault("channel", "group_chat")  # 补齐渠道字段，供行为证据引用
        records.append(item)  # 加入原始记录集
    for row in store.read_csv("assignment_comments.csv"):  # 作业评论求助
        item = dict(row)  # 复制行
        item.setdefault("channel", "assignment_comment")  # 补齐渠道字段
        records.append(item)  # 加入原始记录集
    for row in store.read_json("lms_events.json", default=[]) or []:  # 平台学习事件
        item = dict(row)  # 复制行
        item.setdefault("channel", "lms")  # 补齐渠道字段
        records.append(item)  # 加入原始记录集
    if not records:  # 三处源全不可用，等价于接口中断
        snapshot = store.read_snapshot()  # 尝试读取上一份快照
        if not snapshot:  # 无快照可降级
            return fail("SOURCE_UNAVAILABLE", "三类源均不可用且无只读快照")  # 触发停止条件判定
        return ok({"records": snapshot.get("records", []), "stale": True, "snapshot_ts": snapshot.get("ts"), "note": "暂未更新", "outage": True})  # 降级返回
    snapshot = {"ts": now_iso(), "records": records}  # 快照是派生数据，可覆盖，不覆盖原始源
    store.write_snapshot(snapshot)  # 原子写快照，供下次接口中断时降级
    return ok({"records": records, "stale": False, "snapshot_ts": snapshot["ts"], "note": "", "outage": False})  # 正常返回


def screen(records, store, config):  # 质量筛查：脏数据进人工修复队列，冲突只上报不合并
    """
    入参：records（原始记录列表）、store（Store 实例）、config（配置 dict）。
    出参：统一结构；data 含 clean、repaired、version_conflict。
    失败时的行为：单条记录校验失败不中止整批，只把该条写入修复队列；写队列失败由 StoreError 上抛。
    """
    clean = []  # 通过校验、可进入识别环节的记录
    repaired = []  # 被拦下的脏数据
    for record in records:  # 逐条校验
        verdict = validate_quality(record, config)  # 质量校验
        if is_ok(verdict):  # 通过
            clean.append(record)  # 进入干净样本集
        else:  # 不通过
            # 关键卡点：缺主编号/时间/版本或补交撤回记录不进自动推荐样本，必须人工确认后才回流（f31/f33）
            queued = store.append_repair({"record": record, "reason": verdict["error"]["msg"], "owner": get(config, "escalation.data_repair_owner")})  # 入人工修复队列
            repaired.append({"biz_id": record.get("biz_id"), "reason": verdict["error"]["msg"], "queue_status": queued.get("queue_status")})  # 记录拦下原因
    conflict = data_of(detect_version_conflict(clean, config))  # 检测业务规则版本冲突
    # 关键卡点：规则冲突时附两版交教育数据专员裁决，系统不自行合并、不选宽松条款（f24）
    return ok({"clean": clean, "repaired": repaired, "version_conflict": conflict})  # 返回筛查结果
