"""建议模块：生成附实际行为证据的支持建议；模型地址、模型名与提示词只从 config.yaml / 外置模板读取。"""  # 模块说明：f40/f05 与 ⑤ 本地部署的落地
# 模型关闭时用本地规则建议；任何输出（含本地模型输出）都必须过安全审查与人工确认
import json  # 构造模型请求体与解析响应
import os  # 从环境变量读取密钥，不在代码或配置里保存密钥明文
import urllib.request  # 调用本地/外部模型（仅配置启用时）
from app.config_loader import abs_path, get  # 配置读取与提示词模板路径解析
from app.knowledge import rule_refs  # 知识库规则引用（明确不充当行为证据）
from app.rag import retrieve as rag_retrieve  # ③ RAG 检索：规则上下文，绝不充当行为证据
from app.response import fail, is_ok, ok  # 统一返回结构
from app.security import review_suggestion  # 建议安全审查


def _rule_text(ticket):  # 离线规则生成建议文本
    """
    入参：ticket（候选单 dict）。
    出参：中文提示文本字符串。
    失败时的行为：ticket 非字典时返回最小化提示，不抛异常。
    """
    if not isinstance(ticket, dict):  # 输入异常
        return "发现求助记录，请人工核对后决定是否联系学生。"  # 保守提示
    parts = ["归集到求助记录，建议人工核对原始记录与待确认字段。"]  # 固定开场：只提示不结论
    if ticket.get("repeated"):  # 连续求助
        parts.append(f"同一学生在窗口内出现 {ticket.get('request_count')} 次求助，请核对是否漏接。")  # 只陈述事实频次
    if "playback_high_needs_human_check" in (ticket.get("signal_flags") or []):  # 高播放时长
        parts.append("存在高播放时长记录，不能认定已理解，须暂停理解判定并转课程运营员核对。")  # 明确转人工（f11/f15）
    parts.append("本建议仅供参考，不构成学生能力判断，人工确认后才可联系学生。")  # 合规声明
    return "".join(parts)  # 返回拼接文本


def _load_prompt_template(config):  # 读取外置提示词模板
    """
    入参：config（配置 dict）。
    出参：模板字符串；模板不存在或不可读时返回空字符串。
    失败时的行为：不抛异常；空模板时由 _build_prompt 退化为规则文本，不静默伪造提示词。
    """
    try:  # 捕获路径与 IO 异常
        path = abs_path(config, "paths.prompt_template")  # 模板路径只来自配置
        if not path.exists():  # 模板缺失
            return ""  # 交给上层退化处理
        return path.read_text(encoding="utf-8")  # 读取模板全文
    except Exception:  # 路径非法或编码异常
        return ""  # 不阻断业务，改用规则文本


def _build_prompt(rule_text, config, rag_context=""):  # 用模板组装模型提示词
    """
    入参：rule_text（已核实的规则化事实文本）、config（配置 dict）、rag_context（可选，RAG 检索的规则上下文文本）。
    出参：提示词字符串。
    失败时的行为：模板缺失或不含占位符时，按「模板 + 事实文本 + 规则上下文」拼接；仍不可用则原样返回规则文本。
    """
    template = _load_prompt_template(config)  # 读取模板
    if not template:  # 无模板
        return str(rule_text)  # 直接用规则文本，不拼入未标注来源的上下文
    prompt = template.replace("{rule_text}", str(rule_text))  # 注入已核实事实
    prompt = prompt.replace("{rag_context}", str(rag_context or "（本次无知识库规则上下文）"))  # 注入标注过的规则上下文
    return prompt  # 返回完整提示词


def _rag_context(ticket, config):  # 为建议检索规则上下文（严守证据红线）
    """
    入参：ticket（候选单 dict）、config（配置 dict）。
    出参：统一结构；data 含 text（用于提示词的上下文摘要）、refs（检索来源列表）。
    失败时的行为：RAG 关闭或检索失败时返回 ok 且 text 为空，绝不阻断建议主链路；任何结果都不写入 fact_refs。
    """
    # 关键卡点：RAG 检索的是规则/资料解释，不是该学生的行为证据；混入 fact_refs 即违反 f40 红线
    if not bool(get(config, "knowledge.rag.enabled", False)):  # RAG 未启用
        return ok({"text": "", "refs": []})  # 返回空上下文
    flags = list((ticket or {}).get("signal_flags") or [])  # 信号标签
    query = " ".join(flags + ["人工确认", "行为证据"])  # 查询词来自信号与固定安全词
    found = rag_retrieve(config, query)  # 本地检索
    if not found["ok"]:  # 检索失败
        return ok({"text": "", "refs": []})  # 降级为空上下文，不影响主链路
    chunks = found["data"]["chunks"]  # 命中块
    text = "；".join(str(c["text"])[:80] for c in chunks)  # 截断拼接成上下文摘要
    refs = [{"chunk_id": c["chunk_id"], "source_ref": c["source_ref"], "relevance": c["score"], "kind": "rag_rule_context", "usage": "规则解释上下文，非学生行为证据"} for c in chunks]  # 显式标注用途，键名避开禁止字段 score
    return ok({"text": text, "refs": refs})  # 返回上下文与来源


def _check_model_text(text, config):  # 对模型输出做文本级禁止判断词扫描
    """
    入参：text（模型返回文本）、config（配置 dict）。
    出参：统一结构；通过时 ok，命中禁止词时 fail("SENSITIVE_ATTRIBUTE")。
    失败时的行为：配置缺清单时直接放行；空文本返回 fail("MODEL_ERROR")，不把空文本冒充建议。
    """
    if not isinstance(text, str) or not text.strip():  # 空输出
        return fail("MODEL_ERROR", "本地模型返回空文本")  # 不静默降级
    terms = get(config, "security.banned_text_terms", []) or []  # 禁止判断词来自配置
    hits = [str(term) for term in terms if str(term) in text]  # 命中词列表
    # 关键卡点：模型可能绕过结构化字段审查，须在文本层再卡一次敏感属性与能力定性（f40/f52）
    if hits:  # 出现禁止判断词
        return fail("SENSITIVE_ATTRIBUTE", f"模型输出含禁止判断词 {hits}，属停止条件")  # 拦截并触发停止条件
    return ok({"text": text.strip()})  # 返回审定文本


def _call_ollama(prompt, config):  # 调用本地 Ollama 生成接口
    """
    入参：prompt（提示词字符串）、config（配置 dict）。
    出参：统一结构；成功时 data 为模型返回文本。
    失败时的行为：地址/模型名未配置、密钥缺失、超时、空输出或 HTTP 异常时返回 fail("MODEL_ERROR")，不伪造模型输出。
    """
    base_url = str(get(config, "model.base_url", "") or "")  # 生成地址只来自配置
    if not base_url:  # 未配置地址
        return fail("MODEL_ERROR", "model.provider=ollama 但 model.base_url 为空")  # 卡住误配置
    model_name = str(get(config, "model.model_name", "") or "")  # 模型名只来自配置
    if not model_name:  # 未配置模型名
        return fail("MODEL_ERROR", "model.provider=ollama 但 model.model_name 为空")  # 卡住误配置
    headers = {"Content-Type": "application/json"}  # 本地部署默认无需密钥
    if bool(get(config, "model.api_key_required", False)):  # 部署方显式要求密钥
        key_env = str(get(config, "model.api_key_env", "") or "")  # 环境变量名来自配置
        api_key = os.environ.get(key_env, "") if key_env else ""  # 密钥只从环境读取
        if not api_key:  # 未注入密钥
            return fail("MODEL_ERROR", f"环境变量 {key_env} 未提供密钥")  # 不降级
        headers["Authorization"] = f"Bearer {api_key}"  # 密钥仅在请求头
    body = json.dumps({"model": model_name, "prompt": str(prompt), "stream": False, "think": bool(get(config, "model.think", False)), "options": {"temperature": get(config, "model.temperature", 0), "num_predict": int(get(config, "model.max_tokens", 128))}}, ensure_ascii=False).encode("utf-8")  # Ollama 原生请求体，think 开关来自配置
    request = urllib.request.Request(base_url, data=body, headers=headers, method="POST")  # 构造请求
    try:  # 捕获网络异常
        with urllib.request.urlopen(request, timeout=float(get(config, "model.timeout_seconds", 60))) as response:  # 按配置超时
            payload = json.loads(response.read().decode("utf-8"))  # 解析响应 JSON
        text = payload.get("response") or payload.get("text") or ""  # Ollama 返回字段
        if not text and payload.get("thinking"):  # 思考型模型把 token 用尽
            return fail("MODEL_ERROR", "本地模型仅返回思考过程，无正文；请设置 model.think=false 或增大 model.max_tokens")  # 明确排障指引
        return _check_model_text(text, config)  # 文本级审查后返回
    except Exception as exc:  # 网络、超时或解析失败
        return fail("MODEL_ERROR", f"本地模型调用失败: {type(exc).__name__}: {exc}")  # 向上暴露


def _call_compatible(prompt, config):  # 调用通用 HTTP 模型接口（保留原能力，非本地部署）
    """
    入参：prompt（提示词字符串）、config（配置 dict）。
    出参：统一结构；成功时 data 为模型返回文本。
    失败时的行为：地址为空、密钥环境变量未设置、超时或 HTTP 异常时返回 fail("MODEL_ERROR")，不静默伪造模型输出。
    """
    base_url = str(get(config, "model.base_url", "") or "")  # 模型地址只来自配置
    if not base_url:  # 未配置地址
        return fail("MODEL_ERROR", "model.base_url 为空")  # 卡住误配置
    key_env = str(get(config, "model.api_key_env", "") or "")  # 密钥环境变量名来自配置
    api_key = os.environ.get(key_env, "") if key_env else ""  # 密钥只从环境读取
    if not api_key:  # 未注入密钥
        return fail("MODEL_ERROR", f"环境变量 {key_env} 未提供密钥")  # 不降级
    body = json.dumps({"prompt": str(prompt), "temperature": get(config, "model.temperature", 0)}, ensure_ascii=False).encode("utf-8")  # 构造请求体
    request = urllib.request.Request(base_url, data=body, headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"}, method="POST")  # 密钥只在请求头
    try:  # 捕获网络异常
        with urllib.request.urlopen(request, timeout=float(get(config, "model.timeout_seconds", 60))) as response:  # 按配置超时
            payload = json.loads(response.read().decode("utf-8"))  # 解析响应 JSON
        return _check_model_text(str(payload.get("text") or payload.get("output") or ""), config)  # 文本级审查后返回
    except Exception as exc:  # 网络、超时或解析失败
        return fail("MODEL_ERROR", f"模型调用失败: {type(exc).__name__}: {exc}")  # 向上暴露


def _call_model(prompt, config):  # 按 provider 分发模型调用
    """
    入参：prompt（提示词字符串）、config（配置 dict）。
    出参：统一结构；成功时 data 为模型返回文本。
    失败时的行为：未配置或不支持的 provider 返回 fail("MODEL_ERROR")，不默认选任一厂商。
    """
    provider = str(get(config, "model.provider", "") or "")  # provider 来自配置
    if provider == "ollama":  # 本地部署
        return _call_ollama(prompt, config)  # 走 Ollama 原生接口
    if provider == "openai_compatible":  # 通用 HTTP 接口
        return _call_compatible(prompt, config)  # 走兼容接口
    return fail("MODEL_ERROR", f"未支持的 model.provider: {provider}")  # 不猜测厂商


def build_suggestion(ticket, config):  # 构造并审查支持建议
    """
    入参：ticket（候选单 dict）、config（配置 dict）。
    出参：统一结构；成功时 data 含 suggestion（含 fact_refs、knowledge_refs、model_provider）。
    失败时的行为：模型调用失败（且未开启显式降级）或安全审查未通过时返回对应 fail 结构，不生成任何可对外触达的内容。
    """
    if not isinstance(ticket, dict) or not ticket.get("biz_id"):  # 候选单必须有业务编号
        return fail("INVALID_REQUEST", "候选单缺业务编号，无法生成建议")  # 拦截无主键建议
    refs = ticket.get("fact_refs") or []  # 行为证据引用来自识别结果，绝不由模型或知识库生成
    rag = _rag_context(ticket, config)  # 检索规则上下文（与行为证据分离）
    suggestion = {"biz_id": str(ticket.get("biz_id")), "mode": "suggestion_only", "text": "", "fact_refs": refs, "rag_refs": rag["data"]["refs"], "signal_flags": ticket.get("signal_flags") or [], "knowledge_refs": rule_refs(config, ticket), "model_provider": "offline_rule"}  # 建议只追加，不覆盖原记录（f15）
    rule = _rule_text(ticket)  # 规则文本同时作为离线建议与事实输入
    if get(config, "model.enabled", False):  # 是否启用模型（本地 Ollama 部署时置 true）
        model_result = _call_model(_build_prompt(rule, config, rag["data"]["text"]), config)  # 调模型，注入 RAG 规则上下文
        if not is_ok(model_result):  # 模型不可用
            # 关键卡点：默认绝不静默把规则输出冒充模型输出；只有配置显式允许降级才追加标注
            if not bool(get(config, "model.offline_fallback", False)):  # 未允许降级
                return model_result  # 直接返回错误
            suggestion["text"] = rule + "【模型不可用，本条为离线规则提示，不是模型输出】"  # 显式标注降级
            suggestion["model_provider"] = "explicit_rule_fallback"  # 标明来源
        else:  # 模型成功
            suggestion["text"] = model_result["data"]["text"]  # 使用已审定的模型文本
            suggestion["model_provider"] = "ollama:" + str(get(config, "model.model_name", ""))  # 标明本地模型
    else:  # 离线规则模式
        suggestion["text"] = rule  # 使用本地规则文本
    verdict = review_suggestion(suggestion, config)  # 模型输出与规则输出一律过安全审查
    if not is_ok(verdict):  # 命中红线
        return verdict  # 返回拦截结果，由上层映射停止条件（f40/f42）
    return ok({"suggestion": suggestion})  # 返回可进入人工确认的建议
