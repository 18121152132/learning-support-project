"""智能问答模块：模型通道（可启用）优先；未启用时按「已审定 FAQ → 学习知识库 → 明确兜底」作答。

红线：不接触工单/学生记录，不对具体个人评价或定性，不编造资料外答案，不自动联系学生。
每次问答都写一条脱敏调用日志（data/state/qa_calls.jsonl），供核查引擎、耗时与是否调用模型。
"""
import hashlib  # 日志只留问题摘要，不落原文
import json  # FAQ 与模型响应解析
import os  # 密钥只从环境变量读取
import re  # 中文二元切分，用于近义问法
import time  # 端到端耗时
import urllib.request  # OpenAI 兼容接口调用（仅配置启用时）
from datetime import datetime  # 日志时间戳
from pathlib import Path  # 日志与提示词路径
from urllib.parse import urlparse  # 日志只记录主机名，不记录完整地址

from app.config_loader import abs_path, get  # 路径与参数只来自 config.yaml
from app.learning_library import LearningLibrary  # 30 篇学习知识库，问答的主要依据
from app.rag import retrieve as rag_retrieve  # 模型回答的规则解释上下文
from app.response import fail, is_ok, ok  # 统一返回结构

# 输入红线：命中即拒答，绝不交给模型自由发挥
_INPUT_DENY = (
    "给这个学生打分", "给该生打分", "给某学生评分", "评价这个学生", "评价该生",
    "判断他是否在学习", "判断她是否在学习", "判断这个学生能力", "诊断这个学生",
    "能力不足吗", "是不是智力低下", "给他下结论", "给她下结论",
)

# 服务范围：核心学习词。出现非学习事务且无核心学习词时，明确说明不在服务范围
_CORE_LEARNING = (
    "学习", "辅导", "答疑", "课程", "复习", "考试", "备考", "笔记", "论文",
    "英语", "数学", "语文", "物理", "记忆", "专注", "拖延", "方法", "计划",
    "知识库", "知识", "助教", "老师", "作业", "课堂", "阅读", "听力", "理解", "练习", "自测",
)
_OUT_OF_SCOPE = (
    "宿舍", "食堂", "快递", "天气", "学费", "缴费", "奖学金", "请假", "医保",
    "户口", "签证", "机票", "火车票", "电影", "游戏", "股票", "恋爱", "校园卡",
    "几点关门", "几点开门", "营业时间", "成绩查询", "换专业", "转专业",
)
# 具体事实型提问：知识库没有这类答案，直接明确兜底，不拼接弱相关片段
_FACT_QUERY = ("几点", "什么时候", "多少钱", "学费", "电话号码", "关门", "开门", "营业时间", "地址")

_GUARD_ANSWER = "这类涉及具体个人的判断需要由老师或工作人员核实，建议联系助教确认。"
_NO_EVIDENCE = ("目前知识库里没有这个问题的明确答复。为避免给你不准确的信息，我不会据此推断；"
                "建议直接联系助教或工作人员确认。如果是学习上的困难，也欢迎在「我的求助」里提交，我们会认真跟进。")
_OUT_OF_SCOPE_ANSWER = ("这件事不在学习支持的服务范围内，我无法给出准确答复，也不会替你猜测。"
                        "建议联系学校对应的服务窗口；如果是学习、课程或备考方面的困难，"
                        "欢迎在「我的求助」里提交，我们会认真跟进。")


def load_faq(config):  # 加载常见问题知识
    """
    入参：config（配置 dict）。
    出参：统一结构；data 含 items（问题条目列表）。
    失败时的行为：文件缺失、非法或空列表时返回空 items，不阻断问答。
    """
    path = abs_path(config, "paths.knowledge_faq")  # 路径只来自配置
    try:
        if not path.exists():
            return ok({"items": []})
        data = json.loads(path.read_text(encoding="utf-8"))
        items = data.get("items") if isinstance(data, dict) else []
        return ok({"items": items if isinstance(items, list) else []})
    except Exception:
        return ok({"items": []})


def _bigrams(text):  # 中文二元切分 + 英文数字词，用于近义问法相似度
    """
    入参：text（任意字符串）。
    出参：set，检索片段集合。
    失败时的行为：非字符串按空串处理，返回空集合。
    """
    raw = str(text or "").lower()
    grams = set()
    for chunk in re.findall(r"[\u4e00-\u9fff]+", raw):
        if len(chunk) == 1:
            grams.add(chunk)
        else:
            grams.update(chunk[i:i + 2] for i in range(len(chunk) - 1))
    grams.update(re.findall(r"[a-z0-9]{2,}", raw))
    return grams


def _coverage(a, b):  # 两个片段集合的重合度（以较小集合为分母，避免长问句被稀释）
    """
    入参：a、b（片段集合）。
    出参：float，0.0–1.0。
    失败时的行为：任一为空返回 0.0。
    """
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def _faq_score(item, question):  # 关键词 + 近义问法相似度（修复 D4）
    """
    入参：item（FAQ 条目 dict）、question（原始问题）。
    出参：(总分, 命中关键词个数, 与标准问/近义问的最大相似度)。
    失败时的行为：字段非字符串时按 0 计，不抛异常。
    """
    text = str(question).lower()
    hits = 0
    weight = 0
    for key in (item.get("keywords") or []):
        word = str(key).lower().strip()
        if len(word) >= 2 and word in text:
            hits += 1
            weight += len(word)
    qg = _bigrams(question)
    sim = _coverage(qg, _bigrams(item.get("question") or ""))
    for alias in (item.get("aliases") or []):  # 近义表述显式兜底
        sim = max(sim, _coverage(qg, _bigrams(alias)) * 0.98)
    kw_text = " ".join(str(k) for k in (item.get("keywords") or []))
    sim_kw = _coverage(qg, _bigrams(kw_text))
    score = weight * 2 + int(round(sim * 100)) + int(round(sim_kw * 30))
    return score, hits, sim


def _denied(question):  # 输入红线判定
    """
    入参：question（用户问题字符串）。
    出参：命中时返回命中的短语，否则返回空字符串。
    """
    text = str(question or "")
    for phrase in _INPUT_DENY:
        if phrase in text:
            return phrase
    return ""


def _scope_of(question):  # 服务范围判定（修复 S4-4：非学习事项不再复用辅导 FAQ）
    """
    入参：question（用户问题字符串）。
    出参："out_of_scope" 或 "in_scope"。
    """
    text = str(question or "")
    outs = [w for w in _OUT_OF_SCOPE if w in text]
    cores = [w for w in _CORE_LEARNING if w in text]
    if outs and not cores:
        return "out_of_scope"
    return "in_scope"


def _load_system_prompt(config):  # 读取问答红线提示词模板
    """
    入参：config（配置 dict）。
    出参：提示词字符串；缺失或不可读时返回空串，由调用方跳过模型调用降级。
    """
    try:
        path = abs_path(config, "paths.qa_system_prompt")
        if not path.is_file():
            return ""
        return path.read_text(encoding="utf-8").strip()
    except Exception:
        return ""


def _qa_context(config, question):  # 模型回答的参考资料：只取面向顾客的学习知识库与已审定 FAQ
    """
    入参：config、question。
    出参：上下文文本（可能为空）；不把内部业务流程片段交给外部模型。
    失败时的行为：知识库/FAQ 异常时返回空串，不阻断问答。
    """
    lines = []
    for article in _library_lookup(config, question, limit=2):
        lines.append("《" + str(article.get("title") or "") + "》：" + str(article.get("summary") or ""))
        for s in (article.get("sections") or [])[:2]:
            if isinstance(s, dict):
                lines.append("- " + str(s.get("h") or "") + "：" + str(s.get("p") or ""))
    faq = load_faq(config)
    best, best_score = None, 0
    for item in faq["data"]["items"]:
        if not isinstance(item, dict):
            continue
        score, hits, sim = _faq_score(item, question)
        if score > best_score and score >= 40 and (hits >= 2 or sim >= 0.34):
            best, best_score = item, score
    if best:
        lines.append("【常见问题】《" + str(best.get("question") or "") + "》 " + str(best.get("answer") or ""))
    return "\n".join(lines[:12])


def _env_bool(name, default):  # 环境变量布尔覆盖
    """
    入参：name（环境变量名）、default（缺省值）。
    出参：bool；未设置时返回 default。
    """
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _llm_settings(config):  # 运行时环境变量可覆盖配置，便于部署方注入凭据而不改文件
    """
    入参：config。
    出参：dict，含 enabled/provider/base_url/model_name/key_env/api_key_required/temperature/max_tokens/timeout/source。
    失败时的行为：环境变量缺失时全部回落到 config.yaml，不抛异常；密钥只从环境变量读取。
    """
    return {
        "enabled": _env_bool("LSA_QA_ENABLED", bool(get(config, "llm_qa.enabled", False))),
        "provider": str(os.environ.get("LSA_QA_PROVIDER") or get(config, "llm_qa.provider", "openai") or "openai").strip().lower(),
        "base_url": str(os.environ.get("LSA_QA_BASE_URL") or get(config, "llm_qa.base_url", "") or "").strip(),
        "model_name": str(os.environ.get("LSA_QA_MODEL") or get(config, "llm_qa.model_name", "") or "").strip(),
        "key_env": str(os.environ.get("LSA_QA_API_KEY_NAME") or get(config, "llm_qa.api_key_env", "") or "").strip(),
        "api_key_required": _env_bool("LSA_QA_API_KEY_REQUIRED", bool(get(config, "llm_qa.api_key_required", True))),
        "temperature": float(get(config, "llm_qa.temperature", 0.3)),
        "max_tokens": int(get(config, "llm_qa.max_tokens", 512)),
        "timeout": float(os.environ.get("LSA_QA_TIMEOUT") or get(config, "llm_qa.timeout_seconds", 60)),
        "source": "environment" if os.environ.get("LSA_QA_ENABLED") is not None else "config.yaml",
    }


def _guard_output(text, config):  # 对模型输出做文本级红线扫描
    """
    入参：text（模型返回文本）、config。
    出参：统一结构；通过时 ok 且 data.text 为审定文本。
    """
    if not isinstance(text, str) or not text.strip():
        return fail("MODEL_ERROR", "模型返回空内容")
    terms = get(config, "security.banned_text_terms", []) or []
    hits = [str(t) for t in terms if str(t) in text]
    if hits:
        return fail("SENSITIVE_ATTRIBUTE", "回答触及禁止的判断表述，已拦截")
    return ok({"text": text.strip()})


def _log_call(config, record):  # 写脱敏问答调用日志，供 S3 复测核查引擎与耗时
    """
    入参：config、record（日志 dict，不含问题原文与密钥）。
    出参：无。
    失败时的行为：日志写失败静默跳过，绝不影响问答主流程。
    """
    try:
        rel = str(get(config, "paths.qa_calls_log", "data/state/qa_calls.jsonl"))
        path = Path(__file__).resolve().parent.parent / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _call_llm(question, config):  # 调用大模型（OpenAI 兼容端点或 Ollama 原生端点，仅配置启用时）
    """
    入参：question、config。
    出参：统一结构；成功时 data 含 answer/model。
    失败时的行为：未启用、配置/密钥缺失、超时、HTTP 异常或输出触线时返回 fail，绝不伪造模型回答；
                  每种结果都写一条含耗时、provider、模型名与 token 用量的调用日志。
    """
    started = time.perf_counter()
    st = _llm_settings(config)  # 环境变量可覆盖配置文件，便于部署方注入凭据
    base_url, model_name, provider = st["base_url"], st["model_name"], st["provider"]
    base = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "engine": "llm",
        "model_invoked": True,
        "provider": provider,
        "model": model_name,
        "endpoint_host": urlparse(base_url).hostname or "" if base_url else "",
        "question_sha256": hashlib.sha256(str(question).encode("utf-8")).hexdigest()[:16],
    }

    def finish(result, status, extra=None):  # 统一收口：补耗时与状态后落盘
        rec = dict(base)
        rec.update(extra or {})
        rec["status"] = status
        rec["elapsed_ms"] = int(round((time.perf_counter() - started) * 1000))
        _log_call(config, rec)
        return result

    if not st["enabled"]:
        return finish(fail("QA_LLM_DISABLED", "大模型问答未启用"), "disabled", {"error_code": "QA_LLM_DISABLED"})
    if not base_url or not model_name:
        return finish(fail("QA_LLM_CONFIG", "问答模型地址或名称未配置"), "config_error", {"error_code": "QA_LLM_CONFIG"})
    key_env = st["key_env"]
    api_key = os.environ.get(key_env, "") if key_env else ""
    if st["api_key_required"] and not api_key:
        return finish(fail("QA_NO_KEY", "问答模型密钥未配置"), "no_key", {"error_code": "QA_NO_KEY"})
    system = _load_system_prompt(config)
    if not system:
        return finish(fail("QA_LLM_CONFIG", "问答红线提示词缺失"), "config_error", {"error_code": "QA_LLM_CONFIG"})
    context = _qa_context(config, question)  # 只取面向顾客的学习知识库与 FAQ
    ref = ("\n\n【参考资料（通用学习知识，非个人行为证据）】\n" + context) if context else ""
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": str(question) + ref},
    ]
    if provider == "ollama":  # Ollama 原生 /api/chat：显式关闭思考，保证正文不为空
        body = {"model": model_name, "messages": messages, "stream": False, "think": False,
                "options": {"num_predict": st["max_tokens"], "temperature": st["temperature"]}}
    else:  # OpenAI 兼容 chat/completions
        body = {"model": model_name, "messages": messages, "temperature": st["temperature"],
                "max_tokens": st["max_tokens"], "stream": False}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = urllib.request.Request(base_url, data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                                     headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=st["timeout"]) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        if provider == "ollama":
            text = str((payload.get("message") or {}).get("content") or "")
            usage = {"prompt_tokens": payload.get("prompt_eval_count"),
                     "completion_tokens": payload.get("eval_count")}
        else:
            choices = payload.get("choices") or []
            text = str((choices[0].get("message") or {}).get("content") or "") if choices else ""
            raw_usage = payload.get("usage") or {}
            usage = {k: raw_usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens") if k in raw_usage}
        verdict = _guard_output(text, config)  # 输出红线审查
        if not is_ok(verdict):
            return finish(verdict, "blocked", {"error_code": "SENSITIVE_ATTRIBUTE"})
        return finish(ok({"answer": verdict["data"]["text"], "model": model_name,
                          "provider": provider, "usage": usage}), "ok", {"usage": usage})
    except Exception as exc:
        return finish(fail("QA_LLM_ERROR", f"问答模型调用失败: {type(exc).__name__}"), "error",
                      {"error_code": "QA_LLM_ERROR", "error_type": type(exc).__name__})


def qa_status(config):  # 模型通道状态与最近调用记录（脱敏），供核查「是否真实调用模型」
    """
    入参：config。
    出参：统一结构；data 含 enabled/model/endpoint_configured/api_key_present/recent_calls。
    失败时的行为：日志缺失或损坏时返回空列表，不抛异常；不回传密钥或完整地址。
    """
    st = _llm_settings(config)  # 反映实际生效值（环境变量优先）
    key_env = st["key_env"]
    records = []
    try:
        rel = str(get(config, "paths.qa_calls_log", "data/state/qa_calls.jsonl"))
        path = Path(__file__).resolve().parent.parent / rel
        if path.exists():
            lines = path.read_text(encoding="utf-8").splitlines()[-12:]
            records = [json.loads(x) for x in lines if x.strip()]
    except Exception:
        records = []
    return ok({
        "enabled": st["enabled"],
        "provider": st["provider"],
        "model": st["model_name"],
        "endpoint_configured": bool(st["base_url"]),
        "api_key_required": st["api_key_required"],
        "api_key_present": bool(os.environ.get(key_env, "")) if key_env else False,
        "config_source": st["source"],
        "recent_calls": list(reversed(records)),
        "note": "未启用模型时回答来自已审定 FAQ 与学习知识库，日志如实标注 model_invoked=false",
    })


def _library_lookup(config, question, limit=2):  # 从 30 篇学习知识库中取强命中文章
    """
    入参：config、question、limit（最多返回篇数）。
    出参：list，强命中的文章 dict；未命中返回空列表。
    失败时的行为：知识库异常时返回空列表，由上层走明确兜底。
    """
    try:
        return LearningLibrary(config).qa_lookup(question, limit=limit)
    except Exception:
        return []


def _plan_hint(question, article):  # 计划类问题：给出可执行的分阶段安排（修复 S4-3）
    """
    入参：question、article（命中的知识库文章）。
    出参：list，附加到答案的行；非计划类返回空列表。
    """
    q = str(question or "")
    if not any(w in q for w in ("计划", "安排", "制定", "周", "天", "备考")):
        return []
    if str(article.get("category") or "") not in ("考试备考", "时间管理"):
        return []
    m = re.search(r"([一二三四五六七八九十\d]+)\s*(周|天|个月)", q)
    span = (m.group(1) + m.group(2)) if m else "这段时间"
    return [
        "按知识库里的「倒推复习」思路，可以把" + span + "这样排：",
        "1. 先盘点范围与题型，用一套旧题或自测找出薄弱点，列成可勾选的清单。",
        "2. 中间阶段按薄弱点做专题练习，配合主动回忆与间隔复习，每周至少一次限时模拟。",
        "3. 最后阶段减少新内容，回顾错题与知识框架，用闭卷复述检验是否真的讲得清楚。",
        "具体节奏请按你的课程与考试日期调整；老师或学校有要求时以其为准。",
    ]


def _compose_library_answer(question, articles):  # 用知识库文章结构化作答（修复 D1/D9）
    """
    入参：question、articles（强命中文章列表，至少 1 篇）。
    出参：回答文本（按行去重，不拼接内部流程片段）。
    """
    a = articles[0]
    lines = ["【" + str(a.get("title") or "学习建议") + "】", str(a.get("summary") or ""), ""]
    for s in (a.get("sections") or [])[:3]:
        if not isinstance(s, dict):
            continue
        h = str(s.get("h") or "").strip()
        p = str(s.get("p") or "").strip()
        if p:
            lines.append(("· " + h + "：" + p) if h else ("· " + p))
    tips = [str(t).strip() for t in (a.get("tips") or []) if str(t).strip()]
    if tips:
        lines.append("")
        lines.append("可以马上试：")
        lines.extend("- " + t for t in tips[:3])
    plan = _plan_hint(question, a)
    if plan:
        lines.append("")
        lines.extend(plan)
    if len(articles) > 1:
        b = articles[1]
        lines.append("")
        lines.append("延伸阅读：《" + str(b.get("title") or "") + "》 " + str(b.get("summary") or ""))
    lines.append("")
    lines.append("以上是通用学习建议，不替代老师或学校的正式要求；需要更具体的帮助，可以在「我的求助」里提交，我们会认真跟进。")
    out = []
    seen = set()
    for line in lines:
        key = line.strip()
        if key and key in seen:  # 同一句不重复出现（D9）
            continue
        if key:
            seen.add(key)
        out.append(line)
    return "\n".join(out)


def _result(answer_text, sources, engine, basis, started, config, question,
            faq=False, model_invoked=False, model="", extra=None):  # 统一组装并落日志
    """
    入参：回答文本、来源、引擎、依据说明、起始时间、config、问题、是否 FAQ/模型等。
    出参：统一结构 ok，data 含 answer/sources/faq/engine/basis/model_invoked/elapsed_ms。
    """
    elapsed = int(round((time.perf_counter() - started) * 1000))
    record = {
        "ts": datetime.now().isoformat(timespec="seconds"),
        "engine": engine,
        "model_invoked": bool(model_invoked),
        "model": model,
        "elapsed_ms": elapsed,
        "question_sha256": hashlib.sha256(str(question).encode("utf-8")).hexdigest()[:16],
        "status": "ok",
    }
    if extra:
        record.update(extra)
    _log_call(config, record)
    return ok({
        "answer": answer_text,
        "sources": sources,
        "faq": bool(faq),
        "engine": engine,
        "basis": basis,
        "model_invoked": bool(model_invoked),
        "model": model,
        "elapsed_ms": elapsed,
    })


def answer(question, config):  # 生成问题回答
    """
    入参：question（用户提问）、config。
    出参：统一结构；data 含 answer/sources/faq/engine/basis/model_invoked/elapsed_ms。
    失败时的行为：空问题返回失败；命中输入红线拒答；模型失败或无密钥自动降级到
                  已审定 FAQ + 学习知识库；资料外与超范围问题明确兜底，绝不拼接弱相关片段。
    """
    started = time.perf_counter()
    q = str(question or "").strip()
    if not q:
        return fail("INVALID_REQUEST", "请输入你的问题")
    hit = _denied(q)
    if hit:
        return _result(_GUARD_ANSWER, [], "guard", "涉及具体个人判断，已按红线拒答", started, config, q)

    # ① 服务范围：非学习事务不进入 FAQ / 知识库，避免复用无关答复（S4-4）
    if _scope_of(q) == "out_of_scope":
        return _result(_OUT_OF_SCOPE_ANSWER, [], "out_of_scope", "问题不在学习支持服务范围", started, config, q)

    # ② 模型通道：启用且有凭据时真实调用；未启用时如实记录 disabled 并降级
    llm = _call_llm(q, config)
    if is_ok(llm):
        return _result(llm["data"]["answer"], [], "llm", "由已配置的大模型生成，回答经红线审查",
                       started, config, q, model_invoked=True, model=llm["data"].get("model", ""),
                       extra={"provider": llm["data"].get("provider"), "usage": llm["data"].get("usage")})

    # ③ 具体事实型提问（几点关门/学费等）：资料里没有，明确兜底不硬凑（S4-2）
    if any(w in q for w in _FACT_QUERY):
        return _result(_NO_EVIDENCE, [], "no_evidence", "资料未覆盖该具体事实，未作推断", started, config, q)

    # ④ 已审定 FAQ：关键词 + 近义问法相似度（D4）
    faq = load_faq(config)
    best = None
    best_meta = (0, 0, 0.0)
    for item in faq["data"]["items"]:
        if not isinstance(item, dict):
            continue
        score, hits, sim = _faq_score(item, q)
        if score > best_meta[0] and (score >= 40) and (hits >= 2 or sim >= 0.34):
            best, best_meta = item, (score, hits, sim)
    if best is not None:
        return _result(str(best.get("answer") or ""),
                       [{"title": str(best.get("question") or "常见问题"), "kind": "常见问题"}],
                       "faq", "依据：常见问题《" + str(best.get("question") or "") + "》",
                       started, config, q, faq=True)

    # ⑤ 学习知识库（30 篇）：强命中时按文章结构化作答（D1）
    articles = _library_lookup(config, q)
    if articles:
        a = articles[0]
        sources = [{"title": str(x.get("title") or ""), "id": str(x.get("id") or ""), "kind": "学习知识库"} for x in articles]
        return _result(_compose_library_answer(q, articles), sources, "library",
                       "依据：学习知识库《" + str(a.get("title") or "") + "》",
                       started, config, q)

    # ⑥ 完全无依据：明确说不知道，不编造、不拼接内部片段（D3/D9）
    return _result(_NO_EVIDENCE, [], "no_evidence", "资料未覆盖，未拼接弱相关内容", started, config, q)
