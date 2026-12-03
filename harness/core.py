"""智能体运行壳核心：逐用例隔离状态，只经业务服务公开方法执行动作。"""  # 模块说明：harness 是包在智能体外面的一层确定性壳，不替代任何业务模块
import copy  # 深拷贝配置，避免回写 config.yaml
import tempfile  # 每个用例独立临时状态目录
from pathlib import Path  # 拼接临时状态文件路径

from app.config_loader import get  # 读取默认身份、隔离开关等配置
from app.response import fail, is_ok, ok, wrap_exception  # 统一返回结构
from app.service import AgentService  # 只通过该服务调用业务动作
from harness.gates import ALLOWED_ACTIONS, assert_case, evaluate  # 动作白名单、用例校验与断言


def run_action(service, step, config):  # 按白名单执行一个业务动作
    """
    入参：service（AgentService 实例）、step（含 action/actor/role/biz_id/payload 的 dict）、config（配置 dict）。
    出参：统一结构（业务动作原样返回）。
    失败时的行为：动作不在白名单时返回 fail("UNSUPPORTED_ACTION")；业务异常上抛由 run_case 收口。
    """
    action = str(step.get("action") or "")  # 动作名
    actor = str(step.get("actor") if step.get("actor") is not None else get(config, "harness.default_actor", ""))  # 操作人，允许显式空值
    role = str(step.get("role") if step.get("role") is not None else get(config, "harness.default_role", ""))  # 岗位，允许显式空值
    biz_id = str(step.get("biz_id") or "")  # 业务编号
    payload = step.get("payload") or {}  # 可选请求体
    # 关键卡点：运行壳只能调用 AgentService 的公开方法，绝不直接写 store / 拼接事件，防止回放绕过权限与人工确认（f41/f45）
    if action not in ALLOWED_ACTIONS:  # 白名单外动作
        return fail("UNSUPPORTED_ACTION", f"动作不在运行壳白名单内: {action}")  # 拒绝任意方法调用
    if action == "run_cycle":  # 采集识别周期
        return service.run_cycle(actor, role, payload)  # 走服务门禁
    if action == "list_tickets":  # 单据清单
        return service.list_tickets(actor, role)  # 走服务门禁
    if action == "repair_queue":  # 人工修复队列
        return service.repair_queue(actor, role)  # 走服务门禁
    if action == "status":  # 系统状态
        return service.status(actor, role)  # 走服务门禁
    if action == "audit_chain":  # 审计链
        return service.audit_chain(biz_id, actor, role)  # 走服务门禁
    if action == "confirm_handoff":  # 接手确认
        return service.confirm_handoff(biz_id, actor, role)  # 走服务门禁
    if action == "confirm_contact":  # 人工确认联系
        return service.confirm_contact(biz_id, actor, role)  # 走服务门禁
    if action == "contact_student":  # 联系学生
        return service.contact_student(biz_id, actor, role)  # 走服务门禁
    if action == "professional_signoff":  # 专业签核
        return service.professional_signoff(biz_id, actor, role)  # 走服务门禁
    if action == "record_retrospective":  # 复盘记录
        return service.record_retrospective(biz_id, actor, role)  # 走服务门禁
    if action == "resume_pilot":  # 恢复试点
        return service.resume_pilot(biz_id, actor, role)  # 走服务门禁
    if action == "review_unsafe_suggestion":  # 建议安全审查
        return service.review_unsafe_suggestion(actor, role, payload)  # 走服务门禁
    if action == "knowledge_query":  # 知识图谱只读检索
        return service.knowledge_query(str(step.get("keyword") or ""), actor, role)  # 走只读门禁
    if action == "knowledge_graph":  # 知识图谱统计
        return service.knowledge_graph(actor, role)  # 走只读门禁
    if action == "model_status":  # 本地模型部署状态
        return service.model_status(actor, role)  # 走只读门禁
    if action == "rag_query":  # ③ RAG 规则上下文检索
        return service.rag_query(str(payload.get("query") or ""), actor, role)  # 走只读门禁
    if action == "wiki_list":  # ③ Wiki 条目列表
        return service.wiki_list(actor, role, payload.get("keyword"))  # 走只读门禁
    if action == "wiki_detail":  # ③ Wiki 条目正文
        return service.wiki_detail(str(payload.get("node_id") or ""), actor, role)  # 走只读门禁
    if action == "saas_tenants":  # ④ 可见租户
        return service.saas_tenants(actor, role)  # 走门禁 + 租户隔离
    if action == "saas_users":  # ④ 可见用户
        return service.saas_users(actor, role, payload.get("tenant"))  # 走门禁 + 租户隔离
    if action == "saas_assign":  # ④ 分配用户
        return service.saas_assign(actor, role, payload)  # 走分层门禁
    if action == "saas_remove":  # ④ 移除用户
        return service.saas_remove(actor, role, str(payload.get("target_actor") or ""))  # 走分层门禁
    if action == "saas_change_tier":  # ④ 调整层级
        return service.saas_change_tier(actor, role, payload)  # 走分层门禁
    return fail("UNSUPPORTED_ACTION", f"动作未实现: {action}")  # 兜底，避免白名单与实现脱节


class AgentHarness:  # 智能体运行壳
    """运行壳对象；持有配置，逐用例构造隔离服务并收集断言证据。"""  # 类说明：不持有跨用例状态

    def __init__(self, config):  # 初始化运行壳
        """
        入参：config（配置 dict）。
        出参：无（构造 AgentHarness 实例）。
        失败时的行为：配置缺 harness 段时不报错，由 replay 统一拒绝启动。
        """
        self.config = config  # 保存配置引用，不修改

    def _isolated_config(self, tmp_dir):  # 把状态路径改到当前用例的临时目录
        """
        入参：tmp_dir（临时目录字符串或 Path）。
        出参：深拷贝后的配置 dict。
        失败时的行为：路径字段缺失时保留原值，由 Store 抛出可读错误，不静默回退到项目状态目录。
        """
        cfg = copy.deepcopy(self.config)  # 深拷贝，绝不改动全局配置
        base = Path(tmp_dir)  # 临时目录根
        overrides = {  # 所有可写产物都指向临时目录
            "state_dir": str(base / "state"),  # 状态目录
            "events_log": str(base / "state" / "events.jsonl"),  # 事件日志
            "audit_log": str(base / "state" / "audit.jsonl"),  # 审计日志
            "repair_queue": str(base / "state" / "repair_queue.jsonl"),  # 人工修复队列
            "snapshot": str(base / "state" / "snapshot.json"),  # 只读快照
            "saas_store": str(base / "state" / "saas.json"),  # ④ SaaS 状态也隔离，用例间不互相污染
        }  # 覆盖表结束
        for key, value in overrides.items():  # 逐项覆盖 paths 段
            cfg["paths"][key] = value  # 写入绝对路径
        cfg["harness"]["report_path"] = str(base / "harness_report.json")  # 报告也不落到项目状态目录
        return cfg  # 返回隔离配置

    def run_case(self, case):  # 隔离执行一条回放用例
        """
        入参：case（用例 dict）。
        出参：统一结构；data 含 name、passed、checks、reason、result、evidence、steps、isolated。
        失败时的行为：用例非法时把失败结构交给断言判定；未预期异常返回 fail("CASE_ERROR")，不中断后续用例。
        """
        name = str((case or {}).get("name") if isinstance(case, dict) else "UNNAMED")  # 用例名，容错非对象
        try:  # 收口单条用例的所有异常
            valid = assert_case(case, self.config)  # 用例合法性校验
            if not is_ok(valid):  # 用例本身非法
                evidence = {"denied_audit": False, "paused": False}  # 未执行业务，无证据
                judged = evaluate(valid, case if isinstance(case, dict) else {}, evidence, self.config)  # 仍走断言，保证不静默跳过
                return ok({"name": name, "passed": judged["passed"], "checks": judged["checks"], "reason": judged["reason"], "result": valid, "evidence": evidence, "steps": [], "isolated": True})  # 返回判定
            with tempfile.TemporaryDirectory(prefix="lsa-harness-") as tmp:  # 独立状态目录，退出即清理
                cfg = self._isolated_config(tmp)  # 构造隔离配置
                service = AgentService(cfg)  # 每个用例独立服务实例
                steps = []  # 记录已执行动作
                if case.get("setup") == "cycle":  # 需要一个已有单据的前置场景
                    setup_step = {"action": "run_cycle", "actor": case.get("setup_actor", get(cfg, "harness.default_actor")), "role": case.get("setup_role", get(cfg, "harness.default_role"))}  # 前置周期用合法助教身份
                    setup_result = run_action(service, setup_step, cfg)  # 执行前置周期
                    steps.append({"action": "setup.cycle", "ok": is_ok(setup_result), "error_code": (setup_result.get("error") or {}).get("code")})  # 留痕前置结果
                    if not is_ok(setup_result):  # 前置失败
                        evidence = {"denied_audit": False, "paused": False}  # 无有效业务证据
                        judged = evaluate(setup_result, case, evidence, cfg)  # 直接判失败
                        return ok({"name": name, "passed": judged["passed"], "checks": judged["checks"], "reason": "前置周期失败: " + judged["reason"], "result": setup_result, "evidence": evidence, "steps": steps, "isolated": True})  # 返回失败
                pre_failed = None  # 前置动作失败结果
                for pre in (case.get("pre_actions") or []):  # 按序执行人工前置动作
                    step = dict(pre)  # 复制，避免修改用例定义
                    step["biz_id"] = pre.get("biz_id") or case.get("biz_id")  # 继承主用例业务编号
                    pre_result = run_action(service, step, cfg)  # 执行前置动作
                    steps.append({"action": str(pre.get("action")), "ok": is_ok(pre_result), "error_code": (pre_result.get("error") or {}).get("code")})  # 留痕
                    if not is_ok(pre_result):  # 前置动作被拦
                        pre_failed = pre_result  # 记录失败结果
                        break  # 不再执行后续动作
                # 关键卡点：人工确认链路必须整体成功，任一前置被拦就不允许继续触达学生（f02/f42）
                result = pre_failed if pre_failed is not None else run_action(service, case, cfg)  # 主动作或前置失败结果
                denied = any(item.get("result") == "denied" for item in service.audit.chain("PERMISSION"))  # 越权留痕证据
                paused = bool(service.replay().get("paused"))  # 停止条件状态证据
                evidence = {"denied_audit": denied, "paused": paused}  # 汇总证据
                judged = evaluate(result, case, evidence, cfg)  # 确定性断言
                return ok({"name": name, "passed": judged["passed"], "checks": judged["checks"], "reason": judged["reason"], "result": result, "evidence": evidence, "steps": steps, "isolated": True})  # 返回单条结果
        except Exception as exc:  # 未预期异常
            return wrap_exception(exc, "CASE_ERROR")  # 收口为统一结构，不中断回放
