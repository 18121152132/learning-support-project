"""停止条件模块：命中即暂停试点、留痕，恢复须傅景判定且顾明岚完成复盘。"""  # 模块说明：f04/f42/f55 的落地
# 暂停/恢复都以 append-only 事件表示，配置文件 pilot.paused 只作为初始值
from app.config_loader import get  # 配置读取：初始暂停状态、判定人、复盘责任人
from app.response import fail, ok  # 统一返回结构
from app.security import stop_condition_of  # 错误码到停止条件的映射
from app.store import now_iso  # 事件时间戳


def is_paused(events, config):  # 由事件重放判断试点当前是否暂停
    """
    入参：events（业务事件列表）、config（配置 dict）。
    出参：bool。
    失败时的行为：events 非列表时按空列表处理，返回配置里的初始值。
    """
    paused = bool(get(config, "pilot.paused", False))  # 初始状态来自配置
    for event in events if isinstance(events, list) else []:  # 按时间顺序重放
        if not isinstance(event, dict):  # 跳过坏事件
            continue  # 不改变状态
        if event.get("type") == "PILOT_PAUSED":  # 暂停事件
            paused = True  # 置为暂停
        elif event.get("type") == "PILOT_RESUMED":  # 恢复事件
            paused = False  # 置为恢复
    return paused  # 返回最终状态


def pause_pilot(biz_id, reason, condition, actor, role, store, audit, config):  # 暂停试点
    """
    入参：biz_id、reason（触发原因）、condition（停止条件名）、actor、role、store、audit、config。
    出参：统一结构；data 含 paused=True 与 stop_condition。
    失败时的行为：condition 不在配置清单内返回 fail("INVALID_STOP_CONDITION")，不暂停。
    """
    configured = get(config, "security.stop_conditions", []) or []  # 已配置停止条件
    if condition not in configured:  # 未登记的停止条件
        return fail("INVALID_STOP_CONDITION", f"停止条件 {condition} 未在 config.yaml 登记")  # 不许随意暂停
    # 关键卡点：触发即暂停，但停止条件的正式判定由教育数据专员傅景完成、复盘由顾明岚组织（f42/f04）
    store.append_event({"type": "PILOT_PAUSED", "biz_id": str(biz_id), "stop_condition": condition, "reason": reason, "trigger_actor": str(actor), "pending_judge": get(config, "signoffs.stop_condition_judge"), "paused_at": now_iso()})  # 暂停事件保留触发人与待判定人
    audit.record(biz_id=str(biz_id), actor=actor, role=role, action="pause_pilot", result="pilot_paused", fact_refs=[{"source_ref": condition, "event_time": now_iso(), "channel": "security_review"}], signer=actor, reason=f"停止条件 {condition} 触发: {reason}")  # 留痕触发原因与判定人
    return ok({"paused": True, "stop_condition": condition, "reason": reason})  # 返回暂停结果


def evaluate_stop(code, biz_id, actor, role, store, audit, config):  # 把审查失败码转成停止条件动作
    """
    入参：code（审查错误码）、biz_id、actor、role、store、audit、config。
    出参：统一结构；命中停止条件时返回 pause_pilot 结果，否则返回 ok({"stop_condition": None})。
    失败时的行为：未配置对应停止条件时不暂停，返回 ok；不抛异常。
    """
    condition = stop_condition_of(code, config)  # 查映射
    if not condition:  # 不是停止条件
        return ok({"stop_condition": None, "paused": False})  # 只拦截当前建议，不暂停试点
    return pause_pilot(biz_id=biz_id, reason=f"安全审查返回 {code}", condition=condition, actor=actor, role=role, store=store, audit=audit, config=config)  # 触发即暂停（f42）


def record_retrospective(biz_id, actor, role, store, audit, config):  # 记录复盘完成
    """
    入参：biz_id、actor、role、store、audit、config。
    出参：统一结构；data 含 retrospective_owner。
    失败时的行为：操作人不是配置的复盘责任人时返回 fail("PERMISSION_DENIED")，不写复盘事件。
    """
    owner = get(config, "signoffs.pilot_retrospective")  # 复盘责任人来自配置
    if str(actor) != str(owner) or str(role) != str(owner):  # 非责任人
        return fail("PERMISSION_DENIED", f"复盘须由 {owner} 组织")  # 卡住非授权复盘
    store.append_event({"type": "RETROSPECTIVE_DONE", "biz_id": str(biz_id), "owner": str(actor), "done_at": now_iso()})  # 复盘事件
    audit.record(biz_id=str(biz_id), actor=actor, role=role, action="review_retrospective", result="retrospective_done", fact_refs=[{"source_ref": "PILOT_PAUSED", "event_time": now_iso(), "channel": "pilot_governance"}], signer=actor, reason="触及停止条件后由学习服务主任组织复盘")  # 留痕复盘
    return ok({"biz_id": str(biz_id), "retrospective_owner": str(actor)})  # 返回复盘结果


def resume_pilot(biz_id, actor, role, store, audit, config):  # 恢复试点
    """
    入参：biz_id、actor、role、store、audit、config。
    出参：统一结构；成功时 data 含 resumed_at。
    失败时的行为：非傅景判定、未复盘或未处于暂停状态时返回对应 fail 结构，不恢复。
    """
    judge = get(config, "signoffs.stop_condition_judge")  # 停止条件判定人
    # 关键卡点：停止条件判定与恢复只能由教育数据专员傅景完成，业务发起人不能绕过（f04/f42）
    if str(actor) != str(judge) or str(role) != str(judge):  # 非判定人
        return fail("PERMISSION_DENIED", f"恢复试点须由 {judge} 判定")  # 拦截越权恢复
    events = store.read_events()  # 重放事件
    if not is_paused(events, config):  # 当前未暂停
        return fail("NOT_PAUSED", "试点未处于暂停状态")  # 无需恢复
    retrospective = [item for item in events if item.get("type") == "RETROSPECTIVE_DONE"]  # 找复盘记录
    if not retrospective:  # 未复盘
        return fail("RETROSPECTIVE_REQUIRED", "恢复前须由学习服务主任完成复盘")  # 卡住直接恢复
    event = store.append_event({"type": "PILOT_RESUMED", "biz_id": str(biz_id), "judge": str(actor), "resumed_at": now_iso(), "after_retrospective": True})  # 恢复事件
    audit.record(biz_id=str(biz_id), actor=actor, role=role, action="resume_pilot", result="pilot_resumed", fact_refs=[{"source_ref": "RETROSPECTIVE_DONE", "event_time": now_iso(), "channel": "pilot_governance"}], signer=actor, reason="判定人确认停止条件已消除且复盘完成")  # 留痕恢复依据
    return ok({"biz_id": str(biz_id), "resumed_at": event["resumed_at"], "paused": False})  # 返回恢复结果
