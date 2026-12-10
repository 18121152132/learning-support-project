"""智能问答模块：优先调用云端大模型自由问答；无密钥/失败时降级为已审定 FAQ + 知识库检索。"""  # 模块说明
# 关键红线：本模块只答通用知识与流程；不接触工单/学生记录，不充当行为证据，不对任何人定性
import json  # 解析 FAQ 与模型响应
import os  # 从环境变量读取密钥，绝不写进配置或代码
import urllib.request  # 调用 OpenAI 兼容 chat/completions（仅配置启用时）
from app.config_loader import abs_path, get  # 配置路径与参数只来自 config.yaml
from app.rag import retrieve as rag_retrieve  # 复用本地 RAG 检索（规则解释上下文）
from app.response import fail, is_ok, ok  # 统一返回结构

# 输入红线：这些问题即便接了大模型也必须先拦下，不交给模型自由发挥
_INPUT_DENY = [  # 命中任一短语即拒答（针对"评价/定性具体个人"的问法）
    "给这个学生打分", "给该生打分", "给某学生评分", "评价这个学生", "评价该生",  # 打分/评价
    "判断他是否在学习", "判断她是否在学习", "判断这个学生能力", "诊断这个学生",  # 定性/诊断
    "能力不足吗", "是不是智力低下", "给他下结论", "给她下结论",  # 能力定性
]  # 输入拒绝短语清单


def load_faq(config):  # 加载常见问题知识
    """
    入参：config（配置 dict）。
    出参：统一结构；data 含 items（问题条目列表）。
    失败时的行为：文件缺失、非法或空列表时返回空 items，不阻断问答（退化为仅知识库检索）。
    """
    path = abs_path(config, "paths.knowledge_faq")  # 路径只来自配置
    try:  # 捕获读取与解析异常
        if not path.exists():  # FAQ 文件不存在
            return ok({"items": []})  # 退化为空
        data = json.loads(path.read_text(encoding="utf-8"))  # 按 UTF-8 读取
        items = data.get("items") if isinstance(data, dict) else []  # 取条目
        return ok({"items": items if isinstance(items, list) else []})  # 保证列表
    except Exception:  # 读取或解析失败
        return ok({"items": []})  # 静默退化，不编造知识


def _score(item, question):  # 计算问题与条目的匹配分（关键词整词匹配，避免单字误命中）
    """
    入参：item（FAQ 条目 dict）、question（原始问题字符串）。
    出参：匹配分（整数，命中关键词个数）。
    失败时的行为：字段非字符串时按 0 计，不抛异常。
    """
    text = str(question).lower()  # 问题文本归一化
    score = 0  # 初始分
    for key in (item.get("keywords") or []):  # 逐关键词
        word = str(key).lower().strip()  # 关键词归一化
        if len(word) >= 2 and word in text:  # 仅整词（≥2字）作为子串命中才计分，避免"谁""吗"等单字误判
            score += len(word)  # 按词长加权：更具体的长关键词优先（如"连续求助"胜过"求助"）
    return score  # 返回分


def _denied(question):  # 输入红线判定：是否命中"评价具体个人"的禁用问法
    """
    入参：question（用户问题字符串）。
    出参：命中时返回命中的短语，否则返回空字符串。
    失败时的行为：问题非字符串时按空串处理，不抛异常。
    """
    text = str(question or "")  # 归一化
    for phrase in _INPUT_DENY:  # 逐条禁用短语
        if phrase in text:  # 命中
            return phrase  # 返回命中项
    return ""  # 未命中


def _load_system_prompt(config):  # 读取问答红线提示词模板
    """
    入参：config（配置 dict）。
    出参：提示词字符串；缺失或不可读时返回空串，由调用方跳过模型调用降级。
    失败时的行为：不抛异常；空模板意味着不调用模型，绝不用空 system 提示词放任模型自由发挥。
    """
    try:  # 捕获路径与 IO 异常
        path = abs_path(config, "paths.qa_system_prompt")  # 模板路径只来自配置
        if not path.is_file():  # 模板缺失
            return ""  # 交给上层降级
        return path.read_text(encoding="utf-8").strip()  # 读取并去首尾空白
    except Exception:  # 路径非法或编码异常
        return ""  # 不阻断，降级


def _rag_context(config, question):  # 检索知识库作为模型回答的参考资料（规则解释，非行为证据）
    """
    入参：config（配置 dict）、question（用户问题）。
    出参：上下文文本字符串（可能为空）。
    失败时的行为：RAG 关闭或检索失败时返回空串，不阻断问答；结果只作规则解释，绝不当行为证据。
    """
    if not bool(get(config, "knowledge.rag.enabled", False)):  # RAG 未启用
        return ""  # 空上下文
    found = rag_retrieve(config, str(question))  # 本地检索
    if not is_ok(found) or not found["data"].get("chunks"):  # 检索失败或无命中
        return ""  # 空上下文
    chunks = found["data"]["chunks"][:3]  # 取前三条，控制篇幅
    return "\n".join("- " + str(c["text"])[:120] for c in chunks)  # 拼接为行列表


def _guard_output(text, config):  # 对模型输出做文本级红线扫描
    """
    入参：text（模型返回文本）、config（配置 dict）。
    出参：统一结构；通过时 ok 且 data.text 为审定文本；命中禁止词时 fail("SENSITIVE_ATTRIBUTE")。
    失败时的行为：空文本返回 fail("MODEL_ERROR")，不把空文本冒充回答。
    """
    if not isinstance(text, str) or not text.strip():  # 空输出
        return fail("MODEL_ERROR", "模型返回空内容")  # 不静默降级
    terms = get(config, "security.banned_text_terms", []) or []  # 禁止判断词来自配置
    hits = [str(t) for t in terms if str(t) in text]  # 命中词列表
    if hits:  # 模型文本出现敏感定性词
        return fail("SENSITIVE_ATTRIBUTE", "回答触及禁止的判断表述，已拦截")  # 拦截，交由上层降级
    return ok({"text": text.strip()})  # 返回审定文本


def _call_llm(question, config, context):  # 调用 OpenAI 兼容 chat/completions
    """
    入参：question（用户问题）、config（配置 dict）、context（知识库参考资料文本）。
    出参：统一结构；成功时 data 含 answer / sources。
    失败时的行为：未启用、地址/模型名/密钥缺失、超时、HTTP 异常或输出触线时返回 fail，绝不伪造模型回答。
    """
    if not bool(get(config, "llm_qa.enabled", False)):  # 大模型问答未启用
        return fail("QA_LLM_DISABLED", "大模型问答未启用")  # 交给上层降级
    base_url = str(get(config, "llm_qa.base_url", "") or "").strip()  # 地址只来自配置
    model_name = str(get(config, "llm_qa.model_name", "") or "").strip()  # 模型名只来自配置
    if not base_url or not model_name:  # 缺地址或模型名
        return fail("QA_LLM_CONFIG", "问答模型地址或名称未配置")  # 卡住误配置
    key_env = str(get(config, "llm_qa.api_key_env", "") or "")  # 密钥环境变量名来自配置
    api_key = os.environ.get(key_env, "") if key_env else ""  # 密钥只从环境变量读取
    if not api_key:  # 未注入密钥
        return fail("QA_NO_KEY", "问答模型密钥未配置")  # 不降级为伪造回答
    system = _load_system_prompt(config)  # 读取红线提示词
    if not system:  # 提示词模板缺失
        return fail("QA_LLM_CONFIG", "问答红线提示词缺失")  # 绝不用空 system 放行
    ref = ("\n\n【参考资料（规则解释，非个人行为证据）】\n" + context) if context else ""  # 有上下文才拼入
    body = {  # OpenAI 兼容请求体
        "model": model_name,  # 模型名
        "messages": [  # 消息列表
            {"role": "system", "content": system},  # 第一条必须是 system，承载红线
            {"role": "user", "content": str(question) + ref},  # 用户问题 + 参考资料
        ],  # 消息数组
        "temperature": float(get(config, "llm_qa.temperature", 0.3)),  # 采样温度来自配置
        "max_tokens": int(get(config, "llm_qa.max_tokens", 512)),  # 输出上限来自配置
        "stream": False,  # 一次性返回，便于后端统一审查后再展示
    }  # 请求体构造完成
    request = urllib.request.Request(  # 构造请求
        base_url,  # 地址来自配置
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),  # UTF-8 编码
        headers={"Content-Type": "application/json", "Authorization": "Bearer " + api_key},  # 密钥只在请求头
        method="POST",  # 兼容接口标准方法
    )  # 请求对象就绪
    try:  # 捕获网络与解析异常
        with urllib.request.urlopen(request, timeout=float(get(config, "llm_qa.timeout_seconds", 30))) as resp:  # 按配置超时
            payload = json.loads(resp.read().decode("utf-8"))  # 解析响应
        text = ""  # 回答正文
        choices = payload.get("choices") or []  # 候选列表
        if choices:  # 有候选
            text = str((choices[0].get("message") or {}).get("content") or "")  # 取正文
        verdict = _guard_output(text, config)  # 输出红线审查
        if not is_ok(verdict):  # 触线
            return verdict  # 拦截
        return ok({"answer": verdict["data"]["text"], "sources": []})  # 返回审定回答
    except Exception as exc:  # 网络、超时、解析失败
        return fail("QA_LLM_ERROR", f"问答模型调用失败: {type(exc).__name__}")  # 向上暴露，由上层降级


def answer(question, config):  # 生成问题回答
    """
    入参：question（用户提问）、config（配置 dict）。
    出参：统一结构；data 含 answer（回答文本）、sources（来源列表）、faq（是否命中标准问答）、engine（回答引擎）。
    失败时的行为：空问题返回失败；命中输入红线直接拒答；大模型失败或无密钥自动降级到已审定 FAQ + 知识库，绝不编造。
    """
    q = str(question or "").strip()  # 去空白
    if not q:  # 空问题
        return fail("INVALID_REQUEST", "请输入你的问题")  # 卡住空检索
    hit = _denied(q)  # 输入红线判定：评价/定性具体个人
    if hit:  # 命中禁止问法
        return ok({"answer": "这类涉及具体个人的判断需要由老师或工作人员核实，建议联系助教确认。", "sources": [], "faq": False, "engine": "guard"})  # 统一拒答，不交给模型

    # ① 优先路径：大模型自由问答（有密钥且启用时）
    llm = _call_llm(q, config, _rag_context(config, q))  # 调用模型，内部已含红线 system 与输出审查
    if is_ok(llm):  # 模型回答通过审查
        answer_text = llm["data"]["answer"]  # 取模型回答
        return ok({"answer": answer_text, "sources": [], "faq": False, "engine": "llm"})  # 返回模型回答

    # ② 降级路径：已审定 FAQ + 知识库检索（无密钥/模型失败/触线时）
    faq = load_faq(config)  # 加载 FAQ
    best = None  # 最佳匹配
    best_score = 0  # 最佳分数
    for item in faq["data"]["items"]:  # 遍历条目
        score = _score(item, q)  # 计算匹配分（整词匹配）
        if score > best_score:  # 刷新最佳
            best, best_score = item, score  # 记录
    rag = rag_retrieve(config, q)  # 知识库检索（规则解释上下文）
    sources = []  # 来源列表
    answer_text = ""  # 回答正文
    if best is not None and best_score >= 2:  # 命中标准问答
        answer_text = str(best.get("answer") or "")  # 使用审定答案，绝不编造
        sources = [{"chunk_id": "FAQ", "title": str(best.get("question") or "常见问题")}]  # 来源标注
    elif is_ok(rag) and rag["data"].get("chunks"):  # 未命中 FAQ 但有知识库片段
        chunks = rag["data"]["chunks"][:3]  # 取前三条
        answer_text = "根据现有知识：\n" + "\n".join("- " + str(c["text"])[:120] for c in chunks)  # 摘录，不编造
        answer_text += "\n如需进一步帮助，请联系助教或工作人员确认。"  # 保守收尾
        sources = [{"chunk_id": c["chunk_id"], "title": str(c.get("text") or "")[:40]} for c in chunks]  # 来源标注
    else:  # 完全无命中
        answer_text = "目前知识库暂无这个问题的明确答复。为避免给你不准确的信息，建议直接联系助教或工作人员确认。"  # 兜底，不编造
    return ok({"answer": answer_text, "sources": sources, "faq": best is not None and best_score >= 2, "engine": "knowledge"})  # 返回回答与来源
