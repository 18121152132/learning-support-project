"""服务编排模块：把采集、识别、交接、建议、安全审查、人工确认、停止条件串成一条可审计链路。"""  # 模块说明：智能体/工具边界的执行层
# 所有对外方法返回统一结构，失败时业务状态保持不变（append-only）
from app import advisor, confirmation, handoff, ingest, identify, knowledge, qa, rag, saas, stop, wiki  # 引入各业务环节模块与本地知识库/RAG/Wiki/SaaS/智能问答
from app.audit import AuditTrail  # 审计留痕
import os  # 只检查密钥环境变量是否存在，不读取也不回传其值
import urllib.request  # 探测配置提供的本地模型健康地址
from app.config_loader import get  # 配置读取
from app.rbac import check_permission, check_signature  # 权限与签核校验
from app.response import data_of, fail, is_ok, ok  # 统一返回结构
from app.security import assert_not_automatic, review_suggestion  # 自动动作拦截与建议审查
from app.store import Store, now_iso  # 本地 append-only 存储与时间戳

STATUS_RANK = {"new": 0, "waiting_handoff_confirmation": 1, "waiting_human_confirmation": 2, "rule_conflict_reported": 2, "handoff_confirmed": 3, "escalated": 3, "contact_confirmed": 4, "signed_off": 4, "student_contacted": 5}  # 状态优先级，防止乱序事件把状态回退


class AgentService:  # 业务编排服务
    """服务对象；构造时按 config.yaml 建立存储与审计，所有公开方法返回统一结构。"""  # 类说明：无外部连接

    def __init__(self, config):  # 初始化依赖
        """
        入参：config（配置 dict）。
        出参：无（构造 AgentService 实例）。
        失败时的行为：配置路径非法或状态目录不可用时由底层抛异常，不降级为内存态。
        """
        self.config = config  # 保存配置
        self.store = Store(config)  # 建立本地存储
        self.audit = AuditTrail(config, self.store)  # 建立审计留痕

    def _guard(self, actor, role, action):  # 统一的权限/自动动作/签核门禁
        """
        入参：actor（操作人）、role（岗位）、action（动作名）。
        出参：统一结构；成功时 data 含 actor/role/action/signer。
        失败时的行为：任一校验失败即写审计「denied」并返回该失败结构，绝不继续执行后续业务。
        """
        perm = check_permission(self.config, actor, role, action)  # 岗位权限校验
        if not is_ok(perm):  # 未通过
            self.audit.record(biz_id="PERMISSION", actor=actor or "anonymous", role=role or "unknown", action=action, result="denied", reason=perm["error"]["msg"])  # 越权请求必须拦截并留痕（f41）
            return perm  # 返回权限失败结构
        auto = assert_not_automatic(action, role, self.config)  # 禁止系统自动执行不可逆动作
        if not is_ok(auto):  # 命中禁止自动动作
            self.audit.record(biz_id="PERMISSION", actor=actor, role=role, action=action, result="denied", reason=auto["error"]["msg"])  # 留痕
            return auto  # 返回自动动作失败结构
        sig = check_signature(self.config, actor, role, action)  # 签核人校验
        if not is_ok(sig):  # 代签或借用账号
            self.audit.record(biz_id="PERMISSION", actor=actor, role=role, action=action, result="denied", reason=sig["error"]["msg"])  # 留痕
            return sig  # 返回签核失败结构
        return ok({"actor": actor, "role": role, "action": action, "signer": data_of(sig).get("signer")})  # 三层全过才放行

    def replay(self):  # 由 append-only 事件重放当前业务状态
        """
        入参：无。
        出参：dict，含 events、tickets（按业务编号）、paused。
        失败时的行为：事件日志坏行由 StoreError 上抛；单个坏事件跳过，不影响其他单据。
        """
        events = self.store.read_events()  # 读取全部事件
        tickets = {}  # 按业务编号聚合状态
        for event in events:  # 顺序重放
            if not isinstance(event, dict):  # 跳过非对象事件
                continue  # 保持其他单据可用
            biz_id = str(event.get("biz_id") or "")  # 取业务编号
            if not biz_id or biz_id in ("PERMISSION", "RULE", "SYSTEM", "SECURITY"):  # 全局事件不进单据表
                continue  # 单独由 is_paused 等处理
            state = tickets.setdefault(biz_id, {"biz_id": biz_id, "status": "new", "ticket": None, "handoff": None, "suggestion": None, "signer": None, "fact_refs": []})  # 初始化单据状态
            kind = event.get("type")  # 事件类型
            if kind == "HANDOFF_CREATED":  # 生成交接单
                state["ticket"] = event.get("ticket")  # 保存候选单
                state["handoff"] = event.get("handoff")  # 保存五要素交接单
                state["fact_refs"] = (event.get("ticket") or {}).get("fact_refs") or []  # 保存行为证据
                self._set_status(state, "waiting_handoff_confirmation")  # 进入待接手确认
            elif kind == "SUGGESTION_PENDING":  # 建议挂起
                state["suggestion"] = event.get("suggestion")  # 保存建议全文
                self._set_status(state, "waiting_human_confirmation")  # 进入待人工确认
            elif kind == "HANDOFF_CONFIRMED":  # 接手确认
                self._set_status(state, "handoff_confirmed")  # 交接闭环完成
            elif kind == "CONTACT_CONFIRMED":  # 联系确认
                state["signer"] = event.get("signer")  # 保存确认人
                self._set_status(state, "contact_confirmed")  # 进入已确认
            elif kind == "STUDENT_CONTACTED":  # 实际联系
                self._set_status(state, "student_contacted")  # 最终状态
            elif kind == "ESCALATED":  # 超时升级
                self._set_status(state, "escalated")  # 升级状态
            elif kind == "PROFESSIONAL_SIGNOFF":  # 专业签核
                self._set_status(state, "signed_off")  # 签核状态
            elif kind == "RULE_CONFLICT_REPORTED":  # 规则冲突上报
                self._set_status(state, "rule_conflict_reported")  # 待裁决状态
        return {"events": events, "tickets": tickets, "paused": stop.is_paused(events, self.config)}  # 返回重放结果

    def _set_status(self, state, status):  # 按优先级更新单据状态，避免乱序事件回退
        """
        入参：state（单据状态 dict）、status（新状态字符串）。
        出参：无（原地更新 state）。
        失败时的行为：未知状态按 new 处理，不抛异常。
        """
        new_rank = STATUS_RANK.get(status, 0)  # 新状态优先级
        old_rank = STATUS_RANK.get(state.get("status"), 0)  # 当前状态优先级
        if new_rank >= old_rank:  # 只允许同级或更高优先级覆盖
            state["status"] = status  # 更新状态

    def run_cycle(self, actor, role, payload=None):  # 一个完整的只读归集 → 识别 → 建议 → 待确认周期
        """
        入参：actor、role、payload（可选，支持 simulate_outage 模拟接口中断）。
        出参：统一结构；data 含 collected/repaired/tickets/skipped/stale/version_conflict/escalated。
        失败时的行为：未授权、试点暂停、源不可用或建议触发红线时返回对应 fail 结构；
                      已生成的事件不回滚（append-only），错误建议不写入、不覆盖原记录。
        """
        gate = self._guard(actor, role, "run_cycle")  # 门禁
        if not is_ok(gate):  # 未通过
            return gate  # 直接返回
        if stop.is_paused(self.store.read_events(), self.config):  # 试点暂停
            return fail("PILOT_PAUSED", "试点已暂停，须判定与复盘后恢复")  # 停止条件优先
        payload = payload or {}  # 空 payload 视为普通周期
        collected = ingest.collect(self.store, self.config, simulate_outage=bool(payload.get("simulate_outage", False)))  # 只读采集
        if not is_ok(collected):  # 源不可用且无快照
            stop.evaluate_stop("SOURCE_UNAVAILABLE", "SYSTEM", actor, role, self.store, self.audit, self.config)  # 判定停止条件
            return collected  # 返回原始失败
        source = data_of(collected)  # 采集结果
        screened = ingest.screen(source["records"], self.store, self.config)  # 质量筛查
        conflict = data_of(screened).get("version_conflict", {})  # 版本冲突信息
        if conflict.get("conflict"):  # 出现两版规则
            # 关键卡点：规则冲突附两版交教育数据专员裁决，系统不自行合并、不选宽松条款（f24）
            self.store.append_event({"type": "RULE_CONFLICT_REPORTED", "biz_id": "RULE", "versions": conflict.get("versions"), "judge": get(self.config, "signoffs.rule_conflict_judge")})  # 上报事件
            self.audit.record(biz_id="RULE", actor=actor, role=role, action="report_version_conflict", result="waiting_judge", fact_refs=[{"source_ref": str(conflict.get("versions")), "event_time": source["snapshot_ts"], "channel": "rule_registry"}], reason="业务规则版本冲突，附两版交裁决")  # 留痕
        identified = identify.identify_repeated_help(data_of(screened)["clean"], self.config)  # 连续求助识别
        existing = set(self.replay()["tickets"].keys())  # 已有单据业务编号
        created = []  # 本周期新建单据
        skipped = []  # 因去重跳过的单据
        prepared = []  # 预检通过、等待统一写入的候选单
        for ticket in data_of(identified)["tickets"]:  # 逐张候选单做确定性预检
            biz_ids = set(ticket.get("related_biz_ids") or []) | {ticket.get("biz_id")}  # 主编号与关联编号
            if biz_ids & existing:  # 已存在同编号单据
                # 关键卡点：接口重连后按业务编号去重补齐，不重复触发同一待办（f35）
                skipped.append(ticket.get("biz_id"))  # 记录跳过原因
                continue  # 不生成重复待办
            handoff_result = handoff.build_handoff(ticket, self.config)  # 生成五要素交接单
            if not is_ok(handoff_result):  # 五要素不全
                self.audit.record(biz_id=ticket.get("biz_id"), actor=actor, role=role, action="build_handoff", result="blocked", fact_refs=ticket.get("fact_refs"), reason=handoff_result["error"]["msg"])  # 只留痕，不写业务单据
                return handoff_result  # 返回失败，不生成半成品单据
            suggestion_result = advisor.build_suggestion(ticket, self.config)  # 生成并审查建议
            if not is_ok(suggestion_result):  # 建议被安全审查拦截
                self.audit.record(biz_id=ticket.get("biz_id"), actor=actor, role=role, action="build_suggestion", result="blocked", fact_refs=ticket.get("fact_refs"), reason=suggestion_result["error"]["msg"])  # 留痕但不写建议
                stop.evaluate_stop(suggestion_result["error"]["code"], ticket.get("biz_id"), actor, role, self.store, self.audit, self.config)  # 命中停止条件即暂停
                return suggestion_result  # 返回拦截结果，不覆盖原记录
            prepared.append((ticket, biz_ids, data_of(handoff_result)["handoff"], data_of(suggestion_result)["suggestion"]))  # 暂存预检结果
        # 关键卡点：不可逆动作前先跑完全部确定性校验，避免前几单已落库、后几单失败造成部分成功（f15）
        for ticket, biz_ids, handoff_doc, suggestion in prepared:  # 全部通过后才统一写事件
            self.store.append_event({"type": "HANDOFF_CREATED", "biz_id": ticket.get("biz_id"), "ticket": ticket, "handoff": handoff_doc})  # 交接单待确认事件
            confirmation.request_confirmation(ticket.get("biz_id"), suggestion, self.store, self.audit, self.config)  # 建议挂起等待人工确认
            self.audit.record(biz_id=ticket.get("biz_id"), actor=actor, role=role, action="run_cycle", result="suggestion_pending", fact_refs=ticket.get("fact_refs"), suggestion=suggestion, reason="AI 只做识别与提示，等待人工确认")  # 全链路留痕
            created.append({"biz_id": ticket.get("biz_id"), "repeated": ticket.get("repeated"), "signal_flags": ticket.get("signal_flags")})  # 汇总本单
            existing |= biz_ids  # 更新去重集合
        escalated = data_of(handoff.check_timeout(self.store, self.audit, self.config))  # 超时升级检查
        return ok({"collected": len(source["records"]), "repaired": len(data_of(screened)["repaired"]), "tickets": created, "skipped": skipped, "stale": source["stale"], "snapshot_ts": source["snapshot_ts"], "version_conflict": conflict, "escalated": escalated["escalated"]})  # 返回周期结果

    def review_unsafe_suggestion(self, actor, role, payload):  # 外部建议安全审查入口（用于验证停止条件）
        """
        入参：actor、role、payload（须含 suggestion 对象）。
        出参：统一结构；通过时 ok，命中红线时 fail 并在 msg 中说明是否暂停试点。
        失败时的行为：缺 suggestion 返回 fail("INVALID_REQUEST")；审查失败时写审计并按配置暂停试点。
        """
        gate = self._guard(actor, role, "run_cycle")  # 门禁：只有授权岗位能提交建议
        if not is_ok(gate):  # 未通过
            return gate  # 返回权限失败
        suggestion = (payload or {}).get("suggestion")  # 取待审建议
        if not isinstance(suggestion, dict):  # 缺对象
            return fail("INVALID_REQUEST", "payload 缺少 suggestion 对象")  # 拦截空请求
        verdict = review_suggestion(suggestion, self.config)  # 安全审查
        if is_ok(verdict):  # 通过
            return ok({"allowed": True, "biz_id": suggestion.get("biz_id")})  # 返回通过结果
        biz_id = str(suggestion.get("biz_id") or "SECURITY")  # 取业务编号
        self.audit.record(biz_id=biz_id, actor=actor, role=role, action="review_suggestion", result="blocked", fact_refs=suggestion.get("fact_refs"), suggestion=suggestion, reason=verdict["error"]["msg"])  # 留痕拦截
        stop_result = stop.evaluate_stop(verdict["error"]["code"], biz_id, actor, role, self.store, self.audit, self.config)  # 判定停止条件
        condition = data_of(stop_result).get("stop_condition") if is_ok(stop_result) else None  # 取停止条件名
        suffix = f"；停止条件 {condition} 已触发，试点暂停" if condition else ""  # 组装提示
        return fail(verdict["error"]["code"], verdict["error"]["msg"] + suffix)  # 返回拦截结果（含暂停信息）

    def list_tickets(self, actor, role):  # 查看当前全部单据状态
        """
        入参：actor、role。
        出参：统一结构；data 含 tickets 字典、count、paused。
        失败时的行为：未授权返回权限失败结构；事件坏行由 StoreError 上抛。
        """
        gate = self._guard(actor, role, "view_tickets")  # 门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        state = self.replay()  # 重放状态
        return ok({"tickets": state["tickets"], "count": len(state["tickets"]), "paused": state["paused"]})  # 返回单据清单

    def confirm_handoff(self, biz_id, actor, role):  # 接手确认
        """
        入参：biz_id、actor、role。
        出参：统一结构。
        失败时的行为：未授权或无待确认交接单时返回失败结构，不写确认事件。
        """
        gate = self._guard(actor, role, "confirm_handoff")  # 门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return handoff.confirm_handoff(biz_id, actor, role, self.store, self.audit, self.config)  # 执行确认

    def confirm_contact(self, biz_id, actor, role):  # 人工确认可以联系学生
        """
        入参：biz_id、actor、role。
        出参：统一结构。
        失败时的行为：未授权、试点暂停或无挂起建议时返回失败结构。
        """
        gate = self._guard(actor, role, "confirm_contact")  # 门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        if stop.is_paused(self.store.read_events(), self.config):  # 试点暂停
            return fail("PILOT_PAUSED", "试点已暂停，禁止确认联系学生")  # 停止条件优先
        return confirmation.confirm_contact(biz_id, actor, role, self.store, self.audit, self.config)  # 执行确认

    def contact_student(self, biz_id, actor, role):  # 联系学生（不可逆对外动作）
        """
        入参：biz_id、actor、role。
        出参：统一结构。
        失败时的行为：未授权、未人工确认、非确认人本人或试点暂停时返回失败结构，不产生对外动作。
        """
        gate = self._guard(actor, role, "contact_student")  # 门禁（含签核人名单校验）
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        paused = stop.is_paused(self.store.read_events(), self.config)  # 读取暂停状态
        return confirmation.contact_student(biz_id, actor, role, self.store, self.audit, self.config, paused=paused)  # 执行联系

    def professional_signoff(self, biz_id, actor, role):  # 专业签核（验证代签拦截）
        """
        入参：biz_id、actor、role。
        出参：统一结构。
        失败时的行为：非傅景本人一律返回权限失败并留痕，不写签核事件。
        """
        gate = self._guard(actor, role, "professional_signoff")  # 门禁（含本人签核校验）
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        self.store.append_event({"type": "PROFESSIONAL_SIGNOFF", "biz_id": str(biz_id), "signer": str(actor), "role": str(role)})  # 签核事件
        self.audit.record(biz_id=str(biz_id), actor=actor, role=role, action="professional_signoff", result="signed_off", fact_refs=[{"source_ref": "PROFESSIONAL_SIGNOFF", "event_time": now_iso(), "channel": "signoff"}], signer=actor, reason="专业签核由本人完成")  # 留痕
        return ok({"biz_id": str(biz_id), "signer": str(actor)})  # 返回签核结果

    def record_retrospective(self, biz_id, actor, role):  # 复盘记录
        """
        入参：biz_id、actor、role。
        出参：统一结构。
        失败时的行为：非复盘责任人返回权限失败结构。
        """
        gate = self._guard(actor, role, "review_retrospective")  # 门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return stop.record_retrospective(biz_id, actor, role, self.store, self.audit, self.config)  # 写复盘

    def resume_pilot(self, biz_id, actor, role):  # 恢复试点
        """
        入参：biz_id、actor、role。
        出参：统一结构。
        失败时的行为：非傅景、未复盘或未暂停时返回失败结构，不写恢复事件。
        """
        gate = self._guard(actor, role, "resume_pilot")  # 门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return stop.resume_pilot(biz_id, actor, role, self.store, self.audit, self.config)  # 执行恢复

    def audit_chain(self, biz_id, actor, role):  # 查看某业务编号的完整审计链
        """
        入参：biz_id、actor、role。
        出参：统一结构；成功时 data 含链路条目。
        失败时的行为：未授权或链路不存在/不完整时返回失败结构。
        """
        gate = self._guard(actor, role, "view_audit")  # 门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return self.audit.verify_chain(biz_id)  # 返回链路校验结果

    def repair_queue(self, actor, role):  # 查看人工修复队列
        """
        入参：actor、role。
        出参：统一结构；data 含队列条目与数量。
        失败时的行为：未授权或队列坏行时返回失败结构或由 StoreError 上抛。
        """
        gate = self._guard(actor, role, "view_repair_queue")  # 门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        items = self.store.read_repairs()  # 读取队列
        return ok({"items": items, "count": len(items)})  # 返回队列

    def status(self, actor, role):  # 查看系统状态（含试点范围与暂停状态）
        """
        入参：actor、role。
        出参：统一结构；data 含 paused、ticket_count、repair_count、config_version、pilot。
        失败时的行为：未授权返回权限失败结构。
        """
        gate = self._guard(actor, role, "view_status")  # 门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        state = self.replay()  # 重放状态
        return ok({"paused": state["paused"], "ticket_count": len(state["tickets"]), "repair_count": len(self.store.read_repairs()), "config_version": get(self.config, "service.config_version"), "pilot": {"classes": get(self.config, "pilot.classes", []), "team": get(self.config, "pilot.team"), "miss_rate_target": get(self.config, "pilot.miss_rate_target")}})  # 返回状态

    def knowledge_query(self, keyword, actor, role):  # 只读检索本地知识图谱
        """
        入参：keyword（查询关键字）、actor、role。
        出参：统一结构；data 含 matched/neighbors/edges/count。
        失败时的行为：未授权返回权限失败结构；关键字为空或图谱未构建时返回对应失败结构，不返回全图。
        """
        gate = self._guard(actor, role, "view_status")  # 只读动作，复用公共只读权限
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        # 关键卡点：知识库只读核对，接口不提供任何回写图谱的能力（f30/f45）
        return knowledge.query_graph(self.config, keyword)  # 返回检索结果

    def knowledge_graph(self, actor, role):  # 查看知识图谱规模与来源
        """
        入参：actor、role。
        出参：统一结构；data 含 node_count/edge_count/types/version/source_documents。
        失败时的行为：未授权或图谱不可用时返回失败结构，不编造统计数字。
        """
        gate = self._guard(actor, role, "view_status")  # 只读动作
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return knowledge.graph_stats(self.config)  # 返回统计

    def model_status(self, actor, role):  # 查看本地模型部署状态
        """
        入参：actor、role。
        出参：统一结构；data 含 enabled/provider/model_name/reachable/api_key_present 等状态位。
        失败时的行为：未授权返回权限失败结构；健康探测异常时 reachable=False，不抛异常、不回传密钥或完整地址。
        """
        gate = self._guard(actor, role, "view_status")  # 只读动作
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        health_url = str(get(self.config, "model.health_url", "") or "")  # 健康地址来自配置
        reachable = False  # 默认不可达
        if health_url:  # 配置了探测地址
            try:  # 捕获探测异常
                with urllib.request.urlopen(health_url, timeout=2) as response:  # 短超时探测
                    reachable = response.status == 200  # 以 200 判定可达
            except Exception:  # 超时或连接失败
                reachable = False  # 明确标记不可达
        key_env = str(get(self.config, "model.api_key_env", "") or "")  # 密钥变量名来自配置
        api_key_present = bool(os.environ.get(key_env, "")) if key_env else False  # 只判存在，不取值
        return ok({"enabled": bool(get(self.config, "model.enabled", False)), "provider": get(self.config, "model.provider", ""), "model_name": get(self.config, "model.model_name", ""), "base_url_configured": bool(get(self.config, "model.base_url", "")), "health_url_configured": bool(health_url), "reachable": reachable, "api_key_present": api_key_present, "offline_fallback": bool(get(self.config, "model.offline_fallback", False)), "prompt_template_configured": bool(get(self.config, "paths.prompt_template", ""))})  # 返回状态位，不泄漏密钥

    def ask(self, question, actor, role):  # 智能问答：面向学习者的知识问答，只读门禁，绝不涉及学生行为数据
        """
        入参：question（学习者提问）、actor、role。
        出参：统一结构；data 含 answer/sources/faq。
        失败时的行为：未授权或空问题返回失败结构；只答通用知识，不对任何学习者定性、不充当行为证据。
        """
        gate = self._guard(actor, role, "view_status")  # 复用只读门禁，所有登录角色可问
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return qa.answer(question, self.config)  # 交给问答模块，绝不带入业务状态或学生数据

    def rag_query(self, query, actor, role):  # ③ RAG 规则上下文检索
        """
        入参：query（查询字符串）、actor、role。
        出参：统一结构；data 含 query/chunks/count/graph_version。
        失败时的行为：未授权、空查询或语料不可用时返回失败结构；检索结果只作规则解释，不写行为证据。
        """
        gate = self._guard(actor, role, "view_status")  # 只读门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return rag.retrieve(self.config, query)  # 返回本地检索结果

    def wiki_list(self, actor, role, keyword=None):  # ③ LLM Wiki 条目列表
        """
        入参：actor、role、keyword（可选过滤）。
        出参：统一结构；data 含 entries/count/version。
        失败时的行为：未授权或 Wiki 未构建时返回失败结构，不自动构建。
        """
        gate = self._guard(actor, role, "view_status")  # 只读门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return wiki.wiki_list(self.config, keyword)  # 返回条目摘要

    def wiki_detail(self, node_id, actor, role):  # ③ LLM Wiki 条目正文
        """
        入参：node_id（节点编号）、actor、role。
        出参：统一结构；data 含 entry。
        失败时的行为：未授权、空编号或条目不存在时返回失败结构。
        """
        gate = self._guard(actor, role, "view_status")  # 只读门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return wiki.wiki_detail(self.config, node_id)  # 返回条目正文

    def saas_tenants(self, actor, role):  # ④ 列出可见租户
        """
        入参：actor、role。
        出参：统一结构；data 含 tenants/cross_tenant。
        失败时的行为：身份未授权时返回失败结构；非跨租户用户只见本租户。
        """
        gate = self._guard(actor, role, "view_status")  # 先过只读门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return saas.list_tenants(self.config, actor)  # 返回可见租户

    def saas_users(self, actor, role, tenant=None):  # ④ 列出可见用户
        """
        入参：actor、role、tenant（可选租户过滤）。
        出参：统一结构；data 含 users/count。
        失败时的行为：未授权、跨租户或状态异常时返回失败结构；列表脱敏不含凭据。
        """
        gate = self._guard(actor, role, "view_status")  # 先过只读门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        return saas.list_users(self.config, actor, tenant)  # 返回脱敏用户

    def saas_assign(self, actor, role, payload):  # ④ 分配/调整用户
        """
        入参：actor、role、payload（含 target_actor/tenant/tier）。
        出参：统一结构；data 含 user。
        失败时的行为：缺参、门禁未过、分层不足或写入失败时返回失败结构；每步留痕。
        """
        gate = self._guard(actor, role, "view_status")  # 先过只读门禁（管理动作由 saas 层再校验）
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        target = str((payload or {}).get("target_actor") or "")  # 目标用户
        tenant = str((payload or {}).get("tenant") or "")  # 目标租户
        tier = str((payload or {}).get("tier") or "")  # 目标层级
        if not target or not tenant or not tier:  # 缺参
            return fail("INVALID_REQUEST", "saas_assign 需要 target_actor/tenant/tier")  # 卡住不完整请求
        result = saas.assign_user(self.config, actor, target, tenant, tier)  # 执行分配
        if is_ok(result):  # 成功
            self.audit.record(biz_id="SAAS", actor=actor, role=role, action="saas_assign", result="ok", reason=f"{target}->{tenant}/{tier}")  # 审计留痕
        return result  # 返回结果

    def saas_remove(self, actor, role, target_actor):  # ④ 移除用户
        """
        入参：actor、role、target_actor（目标用户）。
        出参：统一结构；data 含 removed。
        失败时的行为：缺参、门禁未过或目标受保护时返回失败结构；每步留痕。
        """
        gate = self._guard(actor, role, "view_status")  # 先过只读门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        target = str(target_actor or "")  # 目标用户
        if not target:  # 缺参
            return fail("INVALID_REQUEST", "saas_remove 需要 target_actor")  # 卡住
        result = saas.remove_user(self.config, actor, target)  # 执行移除
        if is_ok(result):  # 成功
            self.audit.record(biz_id="SAAS", actor=actor, role=role, action="saas_remove", result="ok", reason=target)  # 审计留痕
        return result  # 返回结果

    def saas_change_tier(self, actor, role, payload):  # ④ 调整用户层级
        """
        入参：actor、role、payload（含 target_actor/tier）。
        出参：统一结构；data 含 user。
        失败时的行为：缺参、门禁未过或分层不足时返回失败结构；每步留痕。
        """
        gate = self._guard(actor, role, "view_status")  # 先过只读门禁
        if not is_ok(gate):  # 未通过
            return gate  # 返回失败
        target = str((payload or {}).get("target_actor") or "")  # 目标用户
        tier = str((payload or {}).get("tier") or "")  # 新层级
        if not target or not tier:  # 缺参
            return fail("INVALID_REQUEST", "saas_change_tier 需要 target_actor/tier")  # 卡住
        result = saas.change_tier(self.config, actor, target, tier)  # 执行调整
        if is_ok(result):  # 成功
            self.audit.record(biz_id="SAAS", actor=actor, role=role, action="saas_change_tier", result="ok", reason=f"{target}->{tier}")  # 审计留痕
        return result  # 返回结果
