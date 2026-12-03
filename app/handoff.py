"""交接模块：生成五要素交接单、接手方确认才算完成、超时升级到学习服务主任。"""  # 模块说明：f23/f25 的落地
# 仅发消息或只写「已转交」不产生确认事件，因此不算完成
from datetime import datetime, timedelta, timezone  # 超时计算：统一按 UTC 比较
from app.config_loader import get  # 配置读取：五要素、超时阈值、升级对象
from app.response import fail, ok  # 统一返回结构
from app.store import now_iso  # 事件时间戳


def build_handoff(ticket, config):  # 生成五要素交接单
    """
    入参：ticket（候选单 dict）、config（配置 dict）。
    出参：交接单 dict，含配置中列明的五要素。
    失败时的行为：ticket 缺 biz_id 或五要素配置缺失时返回 fail("INVALID_HANDOFF")，不生成半成品单据。
    """
    if not isinstance(ticket, dict) or not ticket.get("biz_id"):  # 业务编号是交接主键
        return fail("INVALID_HANDOFF", "候选单缺业务编号，无法生成交接单")  # 拦截无主键单据
    five = get(config, "handoff.five_fields", []) or []  # 五要素清单来自配置
    if not five:  # 配置缺失
        return fail("INVALID_HANDOFF", "配置缺少 handoff.five_fields")  # 不猜测字段
    unresolved = list(ticket.get("signal_flags") or [])  # 未解决事项来自识别信号
    if ticket.get("repeated"):  # 连续求助必须显式列出
        unresolved.append("连续求助需人工核对是否漏接")  # 写成可核对的未解决事项
    draft = {"biz_id": str(ticket.get("biz_id")), "current_version": ticket.get("current_version") or get(config, "service.config_version"), "status": "waiting_handoff_confirmation", "unresolved": unresolved, "assignee": get(config, "signoffs.handoff_receiver"), "fact_refs": ticket.get("fact_refs") or []}  # 一次构造五要素与事实引用
    missing = [field for field in five if field not in draft or draft.get(field) is None]  # 五要素必须存在且非 None；未解决事项允许空列表，表示已核对无遗留
    if missing:  # 有空字段
        return fail("INVALID_HANDOFF", f"交接单五要素缺失: {missing}")  # 卡住不完整交接（f23）
    return ok({"handoff": draft})  # 返回完整交接单


def confirm_handoff(biz_id, actor, role, store, audit, config):  # 接手方确认接手
    """
    入参：biz_id、actor（确认人）、role、store、audit、config。
    出参：统一结构；成功时 data 含 biz_id 与 confirmed_at。
    失败时的行为：无待确认交接单返回 fail("HANDOFF_NOT_FOUND")；已确认时幂等返回 ok，不重复触发待办。
    """
    events = store.read_events()  # 重放全部业务事件
    created = [item for item in events if item.get("type") == "HANDOFF_CREATED" and str(item.get("biz_id")) == str(biz_id)]  # 找该单的交接单
    confirmed = [item for item in events if item.get("type") == "HANDOFF_CONFIRMED" and str(item.get("biz_id")) == str(biz_id)]  # 找已确认记录
    if confirmed:  # 已确认过
        return ok({"biz_id": str(biz_id), "already_confirmed": True})  # 幂等处理，避免重复待办（f35）
    if not created:  # 没有待确认的交接单
        return fail("HANDOFF_NOT_FOUND", f"业务编号 {biz_id} 无待确认交接单")  # 拦截凭空确认
    handoff = created[-1].get("handoff", {})  # 取最新一份交接单
    event = store.append_event({"type": "HANDOFF_CONFIRMED", "biz_id": str(biz_id), "receiver": str(actor), "role": str(role), "confirmed_at": now_iso(), "handoff": handoff})  # 只有本事件才代表交接完成
    audit.record(biz_id=str(biz_id), actor=actor, role=role, action="confirm_handoff", result="handoff_confirmed", fact_refs=handoff.get("fact_refs"), signer=actor, reason="接手方确认接手，仅发消息不算完成（f23）")  # 留痕含接手人与确认时间
    return ok({"biz_id": str(biz_id), "confirmed_at": event["confirmed_at"], "assignee": handoff.get("assignee")})  # 返回确认结果


def check_timeout(store, audit, config):  # 超时未确认的交接单升级
    """
    入参：store、audit、config。
    出参：统一结构；data 含 escalated 列表。
    失败时的行为：事件时间戳不可解析时跳过该单并计入 skipped，不误升级。
    """
    hours = float(get(config, "handoff.timeout_hours", 8))  # 约定时限来自配置（具体值业务待核实）
    limit = timedelta(hours=hours)  # 转成时间差
    events = store.read_events()  # 重放事件
    confirmed_ids = {str(item.get("biz_id")) for item in events if item.get("type") == "HANDOFF_CONFIRMED"}  # 已确认单据
    escalated_ids = {str(item.get("biz_id")) for item in events if item.get("type") == "ESCALATED"}  # 已升级单据
    escalated = []  # 本次升级结果
    skipped = []  # 时间不可解析的单据
    for item in events:  # 逐条检查交接单创建事件
        if item.get("type") != "HANDOFF_CREATED":  # 只关心创建事件
            continue  # 跳过其他事件
        biz_id = str(item.get("biz_id"))  # 取业务编号
        if biz_id in confirmed_ids or biz_id in escalated_ids:  # 已闭环或已升级
            continue  # 不重复升级
        try:  # 解析事件时间
            created_at = datetime.fromisoformat(str(item.get("ts")))  # ISO-8601 带时区
        except (ValueError, TypeError):  # 时间格式异常
            skipped.append(biz_id)  # 记录但不升级
            continue  # 保守跳过
        if datetime.now(timezone.utc) - created_at <= limit:  # 未超时
            continue  # 保持待确认
        store.append_event({"type": "ESCALATED", "biz_id": biz_id, "to": get(config, "handoff.escalate_to"), "reason": "交接单超时未确认"})  # 升级事件（f25）
        audit.record(biz_id=biz_id, actor="system", role="system", action="escalate_timeout", result="escalated", fact_refs=item.get("handoff", {}).get("fact_refs"), reason="超过约定时限未确认接手")  # 内部自动升级留痕，不产生对外动作
        escalated.append(biz_id)  # 累积结果
    return ok({"escalated": escalated, "skipped": skipped})  # 返回升级清单
