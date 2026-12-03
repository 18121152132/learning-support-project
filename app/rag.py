"""RAG 检索增强模块：基于本地知识图谱做词袋检索，为零向量库、零外部中间件的只读检索。"""  # 模块说明：③ 知识库要求；检索结果只作规则解释上下文，绝不充当学生行为证据
import re  # 中文按字切分、英文按词切分
from app.config_loader import get  # RAG 参数只从配置读取
from app.knowledge import load_graph  # 复用图谱加载与校验，不重复实现
from app.response import fail, ok  # 统一返回结构


def tokenize(text):  # 把文本切成检索词元
    """
    入参：text（待切分文本）。
    出参：词元字符串列表（中文单字、英文小写单词、数字串）。
    失败时的行为：非字符串输入转空串处理，返回空列表，不抛异常。
    """
    raw = str(text) if text is not None else ""  # 容错：非字符串按空处理
    return [tok for tok in re.findall(r"[\u4e00-\u9fff]|[a-zA-Z]+|[0-9]+", raw.lower()) if tok]  # 中文逐字、英文整词、数字整串


def _node_text(node):  # 提取节点可检索文本
    """
    入参：node（图谱节点 dict）。
    出参：拼接后的检索文本字符串。
    失败时的行为：非字典输入返回空串，不抛异常。
    """
    if not isinstance(node, dict):  # 输入异常
        return ""  # 保守返回空
    return " ".join(str(node.get(field, "")) for field in ("label", "text", "acceptance", "type"))  # 只取已有字段


def build_chunks(config):  # 由图谱节点构造检索块
    """
    入参：config（配置 dict）。
    出参：统一结构；data 含 chunks（chunk_id/source_ref/text/tokens）。
    失败时的行为：图谱不可用或非法时透传 load_graph 的失败结构，不编造检索语料。
    """
    loaded = load_graph(config)  # 读取已校验图谱
    if not loaded["ok"]:  # 图谱不可用
        return loaded  # 透传错误，不静默构造空语料
    graph = loaded["data"]["graph"]  # 取图谱
    chunks = []  # 累积检索块
    for node in graph["nodes"]:  # 逐节点构造块（节点即天然语义块）
        text = _node_text(node)  # 节点文本
        if not text.strip():  # 空文本跳过
            continue  # 不产生空块
        chunks.append({"chunk_id": str(node.get("id")), "source_ref": str(node.get("source_ref", "")), "text": text[:400], "tokens": tokenize(text)})  # 一个节点一个块，token 预计算
    return ok({"chunks": chunks, "graph_version": graph.get("version")})  # 返回语料


def retrieve(config, query, top_k=None):  # 词袋相关性检索
    """
    入参：config（配置 dict）、query（查询字符串）、top_k（可选，覆盖配置命中数）。
    出参：统一结构；data 含 query/chunks（含 score）/count/graph_version。
    失败时的行为：空查询返回 fail("INVALID_REQUEST")；语料不可用时透传失败；无命中返回空列表。
    """
    word = str(query or "").strip()  # 去空白
    if not word:  # 空查询
        return fail("INVALID_REQUEST", "RAG 查询不能为空")  # 卡住无边界检索
    built = build_chunks(config)  # 构造语料
    if not built["ok"]:  # 语料不可用
        return built  # 透传错误
    q_tokens = set(tokenize(word))  # 查询词元集合
    if not q_tokens:  # 无可检索词元
        return ok({"query": word, "chunks": [], "count": 0, "graph_version": built["data"]["graph_version"]})  # 返回空结果
    limit = int(top_k if top_k is not None else get(config, "knowledge.rag.top_k", 5))  # 命中数只来自配置或显式入参
    scored = []  # 累积打分结果
    for chunk in built["data"]["chunks"]:  # 逐块计算重合度
        c_tokens = set(chunk["tokens"])  # 块词元集合
        overlap = q_tokens & c_tokens  # 交集
        if not overlap:  # 无重合
            continue  # 不入选
        score = len(overlap) / len(q_tokens | c_tokens)  # Jaccard 相似度，确定性可解释
        scored.append({"chunk_id": chunk["chunk_id"], "source_ref": chunk["source_ref"], "text": chunk["text"], "score": round(score, 4), "matched": sorted(overlap)})  # 记录命中词便于审计
    scored.sort(key=lambda item: (-item["score"], item["chunk_id"]))  # 分数降序、编号升序，保证结果稳定
    scored = scored[:limit]  # 截断到命中上限
    return ok({"query": word, "chunks": scored, "count": len(scored), "graph_version": built["data"]["graph_version"]})  # 返回检索结果
