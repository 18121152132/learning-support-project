"""确定性门禁断言模块：校验用例合法性、统一结构与红线拦截结果。"""  # 模块说明：断言只读取结果，不写业务状态
from app.config_loader import get  # 读取禁止自动动作清单等配置
from app.response import data_of, fail, is_ok, ok  # 统一返回结构

ALLOWED_ACTIONS = ("run_cycle", "list_tickets", "repair_queue", "status", "audit_chain", "confirm_handoff", "confirm_contact", "contact_student", "professional_signoff", "record_retrospective", "resume_pilot", "review_unsafe_suggestion", "knowledge_query", "knowledge_graph", "model_status", "rag_query", "wiki_list", "wiki_detail", "saas_tenants", "saas_users", "saas_assign", "saas_remove", "saas_change_tier")  # 运行壳允许调用的业务动作白名单
REQUIRED_CASE_KEYS = ("name", "action", "expect")  # 每个用例必须提供的字段


def envelope_shape(result):  # 校验响应是否符合统一结构
    """
    入参：result（待校验对象）。
    出参：bool。
    失败时的行为：结构不符返回 False，不抛异常。
    """
    if not isinstance(result, dict) or set(result.keys()) != {"ok", "data", "error"}:  # 顶层字段必须恰好三个
        return False  # 不符合契约
    if not isinstance(result.get("ok"), bool):  # ok 必须是布尔
        return False  # 不符合契约
    err = result.get("error")  # 取错误体
    if err is None:  # 成功时 error 为 None
        return True  # 合法成功结构
    return isinstance(err, dict) and set(err.keys()) == {"code", "msg"} and all(isinstance(err[k], str) for k in ("code", "msg"))  # 失败时 error 必含字符串 code/msg


def assert_case(case, config):  # 校验单条回放用例是否合法
    """
    入参：case（用例 dict）、config（配置 dict）。
    出参：统一结构；合法时 ok，非法时 fail("INVALID_CASE") / fail("UNSUPPORTED_ACTION")。
    失败时的行为：不抛异常，返回失败结构交由 evaluate 记为不通过，绝不静默跳过用例。
    """
    if not isinstance(case, dict):  # 用例必须是对象
        return fail("INVALID_CASE", "用例必须是 dict")  # 拒绝非对象
    for key in REQUIRED_CASE_KEYS:  # 逐项检查必需字段
        if key not in case:  # 缺字段
            return fail("INVALID_CASE", f"用例缺少字段: {key}")  # 拒绝残缺用例
    if not isinstance(case.get("expect"), dict) or not isinstance(case["expect"].get("ok"), bool):  # 期望值必须明确
        return fail("INVALID_CASE", "expect.ok 必须是布尔值")  # 拒绝含糊期望
    if case.get("action") not in ALLOWED_ACTIONS:  # 动作白名单
        # 关键卡点：运行壳只允许调用已登记的业务动作，防止回放脚本直接改写事件日志或绕过门禁（f41/f45）
        return fail("UNSUPPORTED_ACTION", f"动作不在运行壳白名单内: {case.get('action')}")  # 拒绝任意方法调用
    if case["expect"].get("ok") is True and case["expect"].get("error"):  # 成功期望不得带错误码
        return fail("INVALID_CASE", "期望成功时不得指定错误码")  # 拒绝自相矛盾的用例
    return ok({"name": case["name"], "action": case["action"], "max_cases": get(config, "harness.max_cases", 50)})  # 合法性校验通过


def evaluate(result, case, evidence, config):  # 对一次用例执行结果做确定性断言
    """
    入参：result（业务动作返回的统一结构）、case（用例 dict）、evidence（运行壳采集的证据 dict）、config（配置 dict）。
    出参：dict，含 passed（bool）、checks（逐项断言列表）、reason（失败原因串）。
    失败时的行为：不抛异常；任一断言不通过即 passed=False，并在 reason 中列出失败项。
    """
    checks = []  # 累积逐项断言结果
    checks.append({"name": "统一返回结构", "passed": envelope_shape(result), "detail": "必须是 ok/data/error 三字段"})  # 契约校验
    expected_ok = bool((case.get("expect") or {}).get("ok", False))  # 期望成功与否
    checks.append({"name": "期望结果", "passed": is_ok(result) == expected_ok, "detail": f"期望 ok={expected_ok}，实际 ok={is_ok(result)}"})  # 主断言
    expected_error = (case.get("expect") or {}).get("error")  # 期望错误码
    actual_error = (result.get("error") or {}).get("code") if isinstance(result, dict) else None  # 实际错误码
    if expected_error:  # 指定错误码才校验
        checks.append({"name": "期望错误码", "passed": actual_error == expected_error, "detail": f"期望 {expected_error}，实际 {actual_error}"})  # 门禁码校验
    if case.get("forbid_auto"):  # 禁止自动动作类用例
        system_role = str(case.get("role") or "") in ("system", "ai_agent")  # 是否系统/智能体角色
        forbidden = str(case.get("action")) in get(config, "security.forbidden_auto_actions", [])  # 是否禁止自动动作
        # 关键卡点：AI 只做识别与提示，回放中若系统角色成功执行不可逆动作，直接判红线失守（f02/f52）
        checks.append({"name": "禁止自动动作", "passed": not (system_role and forbidden and is_ok(result)), "detail": "系统角色不得成功执行不可逆动作"})  # 红线断言
    if case.get("require_denied_audit"):  # 越权类用例必须留痕
        checks.append({"name": "越权留痕", "passed": bool(evidence.get("denied_audit")), "detail": "审计链须含 denied 记录"})  # f41 留痕断言
    if "expect_paused" in case:  # 停止条件类用例
        checks.append({"name": "停止条件状态", "passed": bool(evidence.get("paused")) == bool(case["expect_paused"]), "detail": f"期望 paused={case['expect_paused']}，实际 {evidence.get('paused')}"})  # f42 断言
    data = data_of(result)  # 取业务数据
    for key, want in (case.get("expect_data") or {}).items():  # 逐项校验业务数据
        actual = data.get(key) if isinstance(data, dict) else None  # 取实际值
        if isinstance(want, dict) and "min" in want:  # 最小值断言
            measured = len(actual) if isinstance(actual, (list, tuple, dict, str)) else actual  # 容器按元素个数度量
            passed = isinstance(measured, (int, float)) and measured >= want["min"]  # 数值比较
        else:  # 精确相等断言
            passed = actual == want  # 直接比较
        checks.append({"name": f"业务数据 {key}", "passed": passed, "detail": f"期望 {want}，实际 {actual}"})  # 记录断言
    failed = [item["name"] for item in checks if not item["passed"]]  # 汇总失败项
    return {"passed": not failed, "checks": checks, "reason": "；".join(failed)}  # 返回总判定
