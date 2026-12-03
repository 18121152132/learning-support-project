"""端到端验证脚本：python scripts/verify.py，覆盖配置、门禁、全链路、停止条件、harness 与 FastAPI 接口。"""  # 模块说明：直接跑通即代表本阶段可用
# 验证过程使用临时状态目录，绝不改动 data/sources 下的只读样本源
import copy  # 深拷贝配置：测试只覆盖状态路径，不改动 config.yaml 内容
import json  # HTTP 请求体与响应解析
import shutil  # 清理临时状态目录
import socket  # 申请空闲端口给 uvicorn，避免端口冲突
import subprocess  # 必要时自动构建知识图谱
import sys  # 设置导入路径与退出码
import tempfile  # 创建独立临时状态目录，保证脚本可重复运行
import threading  # 后台线程跑 ASGI 服务
import time  # 等待 uvicorn 完成启动
import urllib.error  # 捕获 HTTP 错误响应
import urllib.request  # 发起 HTTP 冒烟请求
from pathlib import Path  # 路径处理
from urllib.parse import quote  # 中文身份按 URL 编码放进 HTTP 头（头字段只允许 latin-1）

import uvicorn  # 用户指定技术栈的 ASGI 服务器

ROOT = Path(__file__).resolve().parent.parent  # 项目根目录
sys.path.insert(0, str(ROOT))  # 保证从任意目录运行都能导入 app 包
from app.api import create_app  # FastAPI 应用工厂
from app.config_loader import get, load_config  # 配置加载
from app.ingest import collect  # 只读快照验证
from app.rbac import check_permission  # 权限矩阵验证
from app.response import data_of, fail, is_ok, ok  # 统一返回结构
from app.security import detect_version_conflict, mask_sensitive, review_suggestion  # 安全审查验证
from app.service import AgentService  # 业务编排服务
from harness.cases import BUILTIN_CASES  # 内置回放用例集
from harness.replay import replay  # 智能体运行壳回放

PASSED = []  # 累计通过的检查项名称

GOOD_REF = {"source_ref": "GC-001", "event_time": "2026-10-28T09:10:00", "channel": "group_chat"}  # 合法行为证据样本


def check(name, condition, detail=""):  # 断言并打印一项检查结果
    """
    入参：name（检查项名称）、condition（布尔结果）、detail（失败时补充说明）。
    出参：无。
    失败时的行为：任一检查不通过即抛 AssertionError，脚本以非零码退出，不静默跳过。
    """
    if not condition:  # 结果不为真
        raise AssertionError(f"{name} 未通过: {detail}")  # 立即失败，保留失败项名称
    PASSED.append(name)  # 记录通过项
    print(f"[PASS] {name}")  # 输出通过项，便于人工核对


def error_code(result):  # 从统一结构中取错误码
    """
    入参：result（统一结构 dict）。
    出参：错误码字符串或 None。
    失败时的行为：结构非法返回 None，不抛异常。
    """
    return (result.get("error") or {}).get("code") if isinstance(result, dict) else None  # 安全降级取值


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


def make_config():  # 构造指向临时状态目录的配置副本
    """
    入参：无。
    出参：(config, tmp_dir) 二元组。
    失败时的行为：config.yaml 不可读时由 load_config 抛 ConfigError，脚本直接失败。
    """
    config = copy.deepcopy(load_config(str(ROOT / "config.yaml")))  # 读取唯一配置文件并深拷贝
    tmp = Path(tempfile.mkdtemp(prefix="lsa-verify-"))  # 创建临时状态目录，避免污染项目状态
    config["paths"]["state_dir"] = str(tmp / "state")  # 状态目录改到临时位置
    config["paths"]["events_log"] = str(tmp / "state" / "events.jsonl")  # 事件日志改到临时位置
    config["paths"]["audit_log"] = str(tmp / "state" / "audit.jsonl")  # 审计日志改到临时位置
    config["paths"]["repair_queue"] = str(tmp / "state" / "repair_queue.jsonl")  # 修复队列改到临时位置
    config["paths"]["snapshot"] = str(tmp / "state" / "snapshot.json")  # 只读快照改到临时位置
    config["paths"]["saas_store"] = str(tmp / "state" / "saas.json")  # ④ SaaS 状态改到临时位置，避免写脏真实 state
    graph_path = ROOT / "data" / "knowledge" / "graph.json"  # 知识图谱属于只读交付数据
    if not graph_path.exists():  # 尚未构建
        subprocess.run([sys.executable, str(ROOT / "scripts" / "build_knowledge.py")], cwd=str(ROOT), check=True, capture_output=True, text=True)  # 自动构建，不静默跳过
    wiki_path = ROOT / "data" / "knowledge" / "wiki.json"  # ③ LLM Wiki 属于只读交付数据
    if not wiki_path.exists():  # 尚未构建
        subprocess.run([sys.executable, str(ROOT / "scripts" / "build_wiki.py")], cwd=str(ROOT), check=True, capture_output=True, text=True)  # 自动构建，不静默跳过
    return config, tmp  # 返回配置副本与临时目录


def http_call(port, method, path, body=None, actor="", role=""):  # 发起一次 HTTP 冒烟请求
    """
    入参：port（端口）、method（GET/POST）、path（路由）、body（请求体 dict 或原始字符串）、actor、role。
    出参：解析后的统一结构 dict。
    失败时的行为：HTTP 4xx/5xx 时读取其 body 返回（仍为统一结构）；网络异常向上抛出。
    """
    url = f"http://127.0.0.1:{port}{path}"  # 拼接本地地址
    if method == "POST":  # 只有 POST 带请求体
        data = body.encode("utf-8") if isinstance(body, str) else json.dumps(body or {}, ensure_ascii=False).encode("utf-8")  # 字符串按原始字节发送，便于测非法 JSON
    else:  # GET 无请求体
        data = None  # 不带 body
    request = urllib.request.Request(url, data=data, method=method, headers={"Content-Type": "application/json", "X-Actor": quote(actor), "X-Role": quote(role)})  # 演示级身份放请求头，中文先 URL 编码
    try:  # 正常响应
        with urllib.request.urlopen(request, timeout=5) as response:  # 发起请求
            return json.loads(response.read().decode("utf-8"))  # 解析响应体
    except urllib.error.HTTPError as exc:  # 4xx/5xx 响应体仍是统一结构
        return json.loads(exc.read().decode("utf-8"))  # 返回错误结构供断言


def main():  # 执行全部验证项
    """
    入参：无。
    出参：int 退出码（全部通过为 0）。
    失败时的行为：任一检查失败抛 AssertionError，打印失败项并以非零码退出；finally 中关闭服务并清理临时目录。
    """
    config, tmp = make_config()  # 构造独立状态目录的配置副本
    service = AgentService(config)  # 建立服务
    server = None  # 预置 HTTP 服务引用，便于 finally 清理
    thread = None  # 预置后台线程引用
    try:  # 保证异常时也能清理资源
        check("配置来自 config.yaml 且含六角色", isinstance(get(config, "service.port"), int) and len(get(config, "roles", {})) == 6)  # 配置解析正确
        code_text = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "app").glob("*.py"))  # 扫描业务代码全文
        check("模型地址与模型名只存 config.yaml", "11434" not in code_text and "qwen3.5" not in code_text and get(config, "model.provider") == "ollama" and bool(get(config, "model.base_url")))  # 地址不写死
        check("默认离线且本地部署无需密钥", get(config, "model.enabled") is False and get(config, "model.api_key_required") is False)  # 本地鉴权边界
        check("知识库与提示词路径来自配置", bool(get(config, "paths.knowledge_graph")) and bool(get(config, "paths.prompt_template")) and get(config, "knowledge.forbid_as_behavior_evidence") is True)  # ④ 红线配置
        check("统一返回结构合法", envelope_shape(ok({"a": 1})) and envelope_shape(fail("X", "y")))  # 成功与失败结构都合规
        check("脱敏删除敏感属性", mask_sensitive({"gender": "x", "password": "p", "keep": 1}, config) == {"keep": 1})  # f45 不记录敏感信息
        check("唐映秋不能代傅景签核", not is_ok(check_permission(config, "唐映秋", "唐映秋", "professional_signoff")))  # f22 权限边界
        check("系统角色不得自动联系学生", not is_ok(check_permission(config, "ai", "ai_agent", "contact_student")))  # f02 自动动作禁令
        check("秦芮不得自动给成绩", not is_ok(check_permission(config, "秦芮", "秦芮", "auto_grade")))  # f32 接口边界
        check("无行为证据建议被拦", error_code(review_suggestion({"biz_id": "BAD-1", "mode": "suggestion_only", "text": "无证据"}, config)) == "NO_EVIDENCE")  # f40 证据约束
        check("敏感属性建议被拦", error_code(review_suggestion({"biz_id": "BAD-2", "gender": "x", "fact_refs": [GOOD_REF]}, config)) == "SENSITIVE_ATTRIBUTE")  # f40 停止条件
        check("自动评分建议被拦", error_code(review_suggestion({"biz_id": "BAD-3", "score": 90, "fact_refs": [GOOD_REF]}, config)) == "AUTO_SCORING_ATTEMPT")  # f52 禁止定性评分
        check("合规建议通过审查", is_ok(review_suggestion({"biz_id": "GOOD-1", "mode": "suggestion_only", "text": "提示", "fact_refs": [GOOD_REF]}, config)))  # 正常建议可进入人工确认
        check("规则版本冲突只上报不合并", data_of(detect_version_conflict([{"current_version": "pilot-v1"}, {"current_version": "pilot-v2"}], config))["conflict"] is True)  # f24 附两版交裁决
        cycle = service.run_cycle("林亦舟", "林亦舟")  # 执行一个完整周期
        check("周期执行成功", is_ok(cycle), str(cycle.get("error")))  # 主链路可用
        summary = data_of(cycle)  # 取周期结果
        check("采集 9 条 / 脏数据 3 条", summary["collected"] == 9 and summary["repaired"] == 3)  # 质量筛查生效
        check("生成 4 张候选单", len(summary["tickets"]) == 4)  # 归集与识别生效
        check("连续求助合并成一张单", any(item["biz_id"] == "HELP-241028-072" and item["repeated"] for item in summary["tickets"]))  # f10 连续求助识别
        check("高播放时长只标记不判定已理解", any("playback_high_needs_human_check" in item["signal_flags"] for item in summary["tickets"]))  # f11/f31 不作掌握结论
        tickets = data_of(service.list_tickets("顾明岚", "顾明岚"))["tickets"]  # 重放单据状态
        five = get(config, "handoff.five_fields", [])  # 五要素清单
        check("交接单五要素齐全", all(all(field in item["handoff"] for field in five) for item in tickets.values()))  # f23 交接单
        check("初始状态为待人工确认", all(item["status"] == "waiting_human_confirmation" for item in tickets.values()))  # AI 只提示
        repairs = data_of(service.repair_queue("秦芮", "秦芮"))["items"]  # 读取修复队列
        check("脏数据未进入自动推荐样本", len(repairs) == 3 and all(item["queue_status"] == "waiting_human" for item in repairs))  # f31/f33 人工修复队列
        second = service.run_cycle("林亦舟", "林亦舟")  # 再跑一个周期
        check("按业务编号去重不重复触发待办", is_ok(second) and len(data_of(second)["skipped"]) == 4 and data_of(second)["tickets"] == [])  # f35 去重
        snapshot = collect(service.store, config, simulate_outage=True)  # 模拟接口中断
        check("接口中断用只读快照并标暂未更新", is_ok(snapshot) and data_of(snapshot)["stale"] is True and data_of(snapshot)["note"] == "暂未更新" and bool(data_of(snapshot)["snapshot_ts"]))  # f35 故障降级
        biz = "HELP-241028-072"  # 选一张连续求助单做门禁验证
        check("未人工确认禁止联系学生", error_code(service.contact_student(biz, "林亦舟", "林亦舟")) == "NOT_CONFIRMED")  # f02 合规红线
        proxy = service.professional_signoff(biz, "唐映秋", "唐映秋")  # 尝试代签
        check("代签被拦截并留痕", error_code(proxy) == "PERMISSION_DENIED" and any(item.get("result") == "denied" for item in service.audit.chain("PERMISSION")))  # f41 越权拦截留痕
        check("无待确认交接单不得确认", error_code(service.confirm_handoff("NO-SUCH", "唐映秋", "唐映秋")) == "HANDOFF_NOT_FOUND")  # 凭空确认被拒
        check("接手确认成功", is_ok(service.confirm_handoff(biz, "唐映秋", "唐映秋")))  # f23 接手确认
        check("人工确认成功", is_ok(service.confirm_contact(biz, "林亦舟", "林亦舟")))  # f02 人工确认
        check("他人不得代确认人联系", error_code(service.contact_student(biz, "唐映秋", "唐映秋")) == "PERMISSION_DENIED")  # f41 不得借用账号
        check("本人确认后允许联系", is_ok(service.contact_student(biz, "林亦舟", "林亦舟")))  # 合规对外动作
        check("重复联系幂等不重复触达", data_of(service.contact_student(biz, "林亦舟", "林亦舟")).get("already_contacted") is True)  # f35 幂等
        chain = service.audit_chain(biz, "傅景", "傅景")  # 重建审计链
        check("审计链可重建", is_ok(chain) and data_of(chain)["count"] >= 3)  # f45 审计留痕
        results = [entry["result"] for entry in data_of(chain)["entries"]]  # 取链路结果序列
        check("审计含建议/确认/联系留痕", "suggestion_pending" in results and "contact_confirmed" in results and "student_contacted" in results)  # 全链路可追溯
        unsafe = {"biz_id": "STOP-1", "mode": "suggestion_only", "gender": "x", "text": "依据敏感属性判断", "fact_refs": [GOOD_REF]}  # 触发停止条件的建议
        blocked = service.review_unsafe_suggestion("林亦舟", "林亦舟", {"suggestion": unsafe})  # 提交安全审查
        check("敏感属性建议触发停止条件并暂停试点", not is_ok(blocked) and error_code(blocked) == "SENSITIVE_ATTRIBUTE" and "试点暂停" in blocked["error"]["msg"])  # f40/f42
        check("暂停后周期被拦", error_code(service.run_cycle("林亦舟", "林亦舟")) == "PILOT_PAUSED")  # 停止条件生效
        check("暂停后联系被拦", error_code(service.contact_student("HELP-241028-080", "林亦舟", "林亦舟")) == "PILOT_PAUSED")  # 停止条件生效
        check("未复盘不得恢复", error_code(service.resume_pilot("STOP-1", "傅景", "傅景")) == "RETROSPECTIVE_REQUIRED")  # f42 复盘前置
        check("顾明岚组织复盘", is_ok(service.record_retrospective("STOP-1", "顾明岚", "顾明岚")))  # 复盘责任人
        check("非判定人不得恢复", error_code(service.resume_pilot("STOP-1", "顾明岚", "顾明岚")) == "PERMISSION_DENIED")  # f04 否决/判定权
        check("傅景判定恢复试点", is_ok(service.resume_pilot("STOP-1", "傅景", "傅景")))  # 恢复链路
        check("恢复后状态正常", data_of(service.status("顾明岚", "顾明岚"))["paused"] is False)  # 状态重放正确
        harness_config = copy.deepcopy(config)  # 回放用独立配置副本
        harness_config["harness"]["report_path"] = str(tmp / "harness_report.json")  # 报告写到临时目录，不污染项目状态
        harness_report = replay(harness_config)  # 执行 12 条隔离回归用例
        expected_cases = len(BUILTIN_CASES)  # 用例总数由用例集决定，新增用例不必改脚本
        check(f"harness 回放 {expected_cases}/{expected_cases} 全过", is_ok(harness_report) and data_of(harness_report)["failed"] == 0 and data_of(harness_report)["total"] == expected_cases, str(harness_report.get("error")))  # 运行壳门禁全过
        check("harness 报告落盘且逐例隔离", Path(data_of(harness_report)["report_path"]).exists() and all(item["isolated"] for item in data_of(harness_report)["cases"]))  # 报告与隔离证据
        app = create_app(service, config)  # 建立 FastAPI 应用
        probe = socket.socket()  # 只用于申请空闲端口
        probe.bind(("127.0.0.1", 0))  # 由系统分配端口，避免冲突
        port = probe.getsockname()[1]  # 取实际端口
        probe.close()  # 立即释放给 uvicorn
        asgi = uvicorn.Config(app, host="127.0.0.1", port=port, log_level=str(get(config, "asgi.log_level", "warning")), access_log=bool(get(config, "asgi.access_log", False)), lifespan=str(get(config, "asgi.lifespan", "off")))  # ASGI 参数全部来自配置
        server = uvicorn.Server(asgi)  # 建立 ASGI 服务器实例
        server.install_signal_handlers = lambda: None  # 后台线程内不注册信号处理器
        thread = threading.Thread(target=server.run, daemon=True)  # 后台线程跑 uvicorn
        thread.start()  # 启动服务
        for _ in range(50):  # 最多等待 5 秒
            if server.started:  # 已开始接受请求
                break  # 结束等待
            time.sleep(0.1)  # 短暂让出 CPU
        check("FastAPI/uvicorn 服务启动", server.started)  # 框架与服务器就绪
        health = http_call(port, "GET", "/health")  # 健康检查
        check("HTTP 健康检查统一结构", envelope_shape(health) and health["ok"] is True and data_of(health)["framework"] == "fastapi")  # /health 且确认为 FastAPI
        status = http_call(port, "GET", "/api/v1/status", actor="顾明岚", role="顾明岚")  # 带身份的状态接口
        check("HTTP 状态接口", envelope_shape(status) and is_ok(status))  # 统一结构与权限
        repairs_http = http_call(port, "GET", "/api/v1/repairs", actor="秦芮", role="秦芮")  # 人工修复队列接口
        check("HTTP 人工修复队列接口", envelope_shape(repairs_http) and is_ok(repairs_http))  # 队列只读
        kg_query = http_call(port, "GET", "/api/v1/knowledge/query?keyword=" + quote("漏单"), actor="傅景", role="傅景")  # 知识图谱只读检索
        check("HTTP 知识图谱检索命中", envelope_shape(kg_query) and is_ok(kg_query) and data_of(kg_query)["count"] >= 1)  # ④ 知识库
        kg_stats = http_call(port, "GET", "/api/v1/knowledge/graph", actor="秦芮", role="秦芮")  # 图谱统计
        check("HTTP 知识图谱规模可核对", envelope_shape(kg_stats) and is_ok(kg_stats) and data_of(kg_stats)["node_count"] >= 20)  # ④ 图谱
        rag = http_call(port, "GET", "/api/v1/rag/query?query=" + quote("人工确认 行为证据"), actor="傅景", role="傅景")  # ③ RAG 检索
        check("HTTP RAG 规则上下文检索", envelope_shape(rag) and is_ok(rag) and data_of(rag)["count"] >= 1)  # ③ 新增
        wiki = http_call(port, "GET", "/api/v1/wiki/list", actor="顾明岚", role="顾明岚")  # ③ Wiki 列表
        check("HTTP LLM Wiki 条目只读", envelope_shape(wiki) and is_ok(wiki) and data_of(wiki)["count"] >= 20)  # ③ 新增
        wiki_detail = http_call(port, "GET", "/api/v1/wiki/detail?node_id=" + quote("POLICY:合规约束"), actor="顾明岚", role="顾明岚")  # ③ Wiki 正文
        check("HTTP Wiki 条目正文可查", envelope_shape(wiki_detail) and is_ok(wiki_detail) and "sections" in data_of(wiki_detail)["entry"])  # ③ 新增
        saas_tenants = http_call(port, "GET", "/api/v1/saas/tenants", actor="顾明岚", role="顾明岚")  # ④ 管理员看全部租户
        check("HTTP SaaS 管理员可见全部租户", envelope_shape(saas_tenants) and is_ok(saas_tenants) and len(data_of(saas_tenants)["tenants"]) >= 2)  # ④ 新增
        saas_cross = http_call(port, "GET", "/api/v1/saas/users?tenant=T-DEMO", actor="林亦舟", role="林亦舟")  # ④ 跨租户被拒
        check("HTTP SaaS 跨租户访问被拦", envelope_shape(saas_cross) and error_code(saas_cross) == "SAAS_TENANT_DENIED")  # ④ 新增
        model_state = http_call(port, "GET", "/api/v1/model/status", actor="顾明岚", role="顾明岚")  # 本地模型状态
        check("HTTP 本地模型状态只读", envelope_shape(model_state) and is_ok(model_state) and data_of(model_state)["provider"] == "ollama")  # ⑤ 部署
        prompt_doc = (ROOT / "docs" / "提示词.md").read_text(encoding="utf-8")  # 提示词文档
        template = (ROOT / "data" / "prompts" / "suggestion.txt").read_text(encoding="utf-8")  # 运行时模板
        check("提示词文档与运行时模板一致", "{rule_text}" in template and template.strip() in prompt_doc)  # docs 与代码一致
        cycle_http = http_call(port, "POST", "/api/v1/cycle", {}, "林亦舟", "林亦舟")  # 触发周期
        check("HTTP 周期接口", envelope_shape(cycle_http) and is_ok(cycle_http))  # 接口可用
        no_confirm = http_call(port, "POST", "/api/v1/contact", {"biz_id": "HELP-241028-080"}, "林亦舟", "林亦舟")  # 未确认联系
        check("HTTP 未确认联系被拦", envelope_shape(no_confirm) and error_code(no_confirm) == "NOT_CONFIRMED")  # 门禁在接口层生效
        proxy_http = http_call(port, "POST", "/api/v1/signoff", {"biz_id": "STOP-1"}, "唐映秋", "唐映秋")  # 代签请求
        check("HTTP 代签被拦", envelope_shape(proxy_http) and error_code(proxy_http) == "PERMISSION_DENIED")  # 权限在接口层生效
        bad_json = http_call(port, "POST", "/api/v1/contact", "这不是JSON", "林亦舟", "林亦舟")  # 非法请求体
        check("HTTP 非法请求体转统一结构", envelope_shape(bad_json) and error_code(bad_json) == "INVALID_REQUEST")  # 框架异常不破契约
        method_not_allowed = http_call(port, "GET", "/api/v1/cycle", actor="林亦舟", role="林亦舟")  # 方法不允许
        check("HTTP 405 仍返回统一结构", envelope_shape(method_not_allowed) and error_code(method_not_allowed) == "HTTP_ERROR")  # 框架异常不破契约
        not_found = http_call(port, "GET", "/api/v1/nope", actor="顾明岚", role="顾明岚")  # 未知路由
        check("HTTP 未知路由仍返回统一结构", envelope_shape(not_found) and error_code(not_found) == "NOT_FOUND")  # 契约不破
        print(f"ALL CHECKS PASSED: {len(PASSED)}")  # 输出总计
        return 0  # 全部通过
    except AssertionError as exc:  # 任一检查失败
        print(f"VERIFY FAILED: {exc}")  # 输出失败项
        return 1  # 非零退出码
    finally:  # 无论成败都释放资源
        if server is not None:  # 已启动 ASGI 服务
            server.should_exit = True  # 通知 uvicorn 优雅退出
        if thread is not None:  # 已启动后台线程
            thread.join(timeout=5)  # 等待线程退出
        shutil.rmtree(str(tmp), ignore_errors=True)  # 只清理本次验证创建的临时状态目录


if __name__ == "__main__":  # 作为脚本运行时执行
    sys.exit(main())  # 以 main 返回值作为进程退出码
