"""人工确认模块：建议先挂起，人工确认后才允许联系学生，确认必须本人且不可代签。"""  # 模块说明：f02/f41/f44 的落地
# 联系学生是不可逆对外动作，因此把确认做成独立的 append-only 事件
from app.config_loader import get  # 配置读取：试点状态与签核人
from app.response import fail, ok  # 统一返回结构
from app.store import now_iso  # 确认时间戳


def request_confirmation(biz_id, suggestion, store, audit, config):  # 建议挂起等待人工确认
    """
    入参：biz_id、suggestion（已过安全审查的建议 dict）、store、audit、config。
    出参：统一结构；data 含 biz_id 与 status。
    失败时的行为：suggestion 缺事实引用返回 fail("NO_EVIDENCE")；写事件失败由 StoreError 上抛。
    """
    refs = suggestion.get("fact_refs") if isinstance(suggestion, dict) else None  # 取行为证据
    if not refs:  # 无证据建议不能进入确认队列
        return fail("NO_EVIDENCE", "建议无行为证据，禁止进入人工确认队列")  # 二次卡点，防止绕过审查
    store.append_event({"type": "SUGGESTION_PENDING", "biz_id": str(biz_id), "suggestion": suggestion, "status": "waiting_human_confirmation"})  # 只追加待确认事件
    audit.record(biz_id=str(biz_id), actor="system", role="system", action="suggestion_pending", result="waiting_human_confirmation", fact_refs=refs, suggestion=suggestion, reason="AI 只做识别与提示，须人工确认后再联系学生（f02）")  # 留痕建议全文与事实引用
    return ok({"biz_id": str(biz_id), "status": "waiting_human_confirmation"})  # 返回挂起状态


def confirm_contact(biz_id, actor, role, store, audit, config):  # 人工确认「可以联系学生」
    """
    入参：biz_id、actor、role、store、audit、config。
    出参：统一结构；data 含 confirmed_at 与 signer。
    失败时的行为：无挂起建议返回 fail("SUGGESTION_NOT_PENDING")；试点已暂停由上层拦截；已确认时幂等返回。
    """
    events = store.read_events()  # 重放事件
    pending = [item for item in events if item.get("type") == "SUGGESTION_PENDING" and str(item.get("biz_id")) == str(biz_id)]  # 找挂起建议
    confirmed = [item for item in events if item.get("type") == "CONTACT_CONFIRMED" and str(item.get("biz_id")) == str(biz_id)]  # 找已有确认
    if confirmed:  # 已确认
        return ok({"biz_id": str(biz_id), "already_confirmed": True, "signer": confirmed[-1].get("signer")})  # 幂等，避免重复待办
    if not pending:  # 没有待确认建议
        return fail("SUGGESTION_NOT_PENDING", f"业务编号 {biz_id} 无待人工确认的建议")  # 拦截凭空确认
    suggestion = pending[-1].get("suggestion", {})  # 取最新建议
    event = store.append_event({"type": "CONTACT_CONFIRMED", "biz_id": str(biz_id), "signer": str(actor), "role": str(role), "confirmed_at": now_iso(), "config_version": get(config, "service.config_version")})  # 确认事件含本人签核
    audit.record(biz_id=str(biz_id), actor=actor, role=role, action="confirm_contact", result="contact_confirmed", fact_refs=suggestion.get("fact_refs"), suggestion=suggestion, human_changes={"decision": "同意联系"}, signer=actor, reason="人工确认后再联系学生（f02），标注触发原因、接手人、确认时间（f44）")  # 审计含人工改动与签核人
    return ok({"biz_id": str(biz_id), "confirmed_at": event["confirmed_at"], "signer": str(actor)})  # 返回确认结果


def contact_student(biz_id, actor, role, store, audit, config, paused=False):  # 执行联系学生（不可逆对外动作）
    """
    入参：biz_id、actor、role、store、audit、config、paused（试点是否已暂停）。
    出参：统一结构；成功时 data 含 contacted_at。
    失败时的行为：未人工确认、确认人非本人、试点暂停时均返回对应 fail 结构，不产生任何对外动作。
    """
    # 关键卡点：人工确认后再联系学生是合规红线（f02/f42）；确认人必须本人，不得借用账号或代签（f41）
    if paused:  # 试点已暂停
        return fail("PILOT_PAUSED", "试点已暂停，禁止联系学生")  # 停止条件优先级最高
    events = store.read_events()  # 重放事件
    contacted = [item for item in events if item.get("type") == "STUDENT_CONTACTED" and str(item.get("biz_id")) == str(biz_id)]  # 找已联系记录
    if contacted:  # 已联系过
        # 关键卡点：按业务编号去重，不重复触发同一待办、不重复对外触达（f35）
        return ok({"biz_id": str(biz_id), "already_contacted": True})  # 幂等返回，不产生第二次对外动作
    confirmed = [item for item in events if item.get("type") == "CONTACT_CONFIRMED" and str(item.get("biz_id")) == str(biz_id)]  # 找确认记录
    if not confirmed:  # 没有人工确认
        return fail("NOT_CONFIRMED", "未人工确认，禁止 AI 直接触达学生")  # 拦截自动触达
    signer = str(confirmed[-1].get("signer"))  # 取确认人
    if signer != str(actor):  # 操作人不是确认人
        return fail("PERMISSION_DENIED", f"须由确认人 {signer} 本人联系，不得代操作或借用账号")  # 卡住代操作
    pending = [item for item in events if item.get("type") == "SUGGESTION_PENDING" and str(item.get("biz_id")) == str(biz_id)]  # 取挂起建议，用于对外动作的事实引用
    fact_refs = (pending[-1].get("suggestion", {}) or {}).get("fact_refs") if pending else []  # 从原始建议取行为证据，不从确认事件里猜
    event = store.append_event({"type": "STUDENT_CONTACTED", "biz_id": str(biz_id), "actor": str(actor), "role": str(role), "contacted_at": now_iso()})  # 记录实际联系
    audit.record(biz_id=str(biz_id), actor=actor, role=role, action="contact_student", result="student_contacted", fact_refs=fact_refs, signer=signer, reason="已取得本人人工确认")  # 留痕对外动作
    return ok({"biz_id": str(biz_id), "contacted_at": event["contacted_at"], "actor": str(actor)})  # 返回执行结果
