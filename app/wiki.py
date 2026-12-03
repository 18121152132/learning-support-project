"""LLM Wiki 模块：由本地知识图谱生成结构化 Wiki 条目（定义/要点/关联/来源），只读落盘，零外部依赖。"""  # 模块说明：③ 知识库要求；Wiki 是规则解释材料，不构成学生行为证据
import json  # Wiki 文件序列化
from app.config_loader import abs_path, get  # 路径与版本只来自配置
from app.knowledge import load_graph  # 复用图谱加载
from app.response import fail, ok  # 统一返回结构
from app.store import now_iso  # 生成时间戳


def _edge_lines(node_id, graph):  # 列出节点的一跳关联
    """
    入参：node_id（节点编号）、graph（图谱 dict）。
    出参：中文关联描述字符串列表。
    失败时的行为：图结构异常时返回空列表，不抛异常。
    """
    lines = []  # 累积关联描述
    label_of = {str(n.get("id")): str(n.get("label", "")) for n in graph.get("nodes", [])}  # 编号到名称映射
    for edge in graph.get("edges", []):  # 遍历边
        src, dst = str(edge.get("source")), str(edge.get("target"))  # 两端编号
        if src == node_id:  # 本节点为起点
            lines.append(f"{edge.get('relation')} → {label_of.get(dst, dst)}")  # 出边描述
        elif dst == node_id:  # 本节点为终点
            lines.append(f"← {edge.get('relation')} {label_of.get(src, src)}")  # 入边描述
    return sorted(set(lines))[:8]  # 去重、排序、截断，避免条目过长


def build_wiki(config):  # 由图谱生成全部 Wiki 条目
    """
    入参：config（配置 dict）。
    出参：统一结构；data 含 wiki（version/generated_at/entries/source_graph）。
    失败时的行为：图谱不可用时透传失败；不读取外部模型、不改变业务事实。
    """
    loaded = load_graph(config)  # 读取图谱
    if not loaded["ok"]:  # 图谱不可用
        return loaded  # 透传错误
    graph = loaded["data"]["graph"]  # 取图谱
    entries = []  # 累积条目
    for node in graph["nodes"]:  # 逐节点生成条目
        kind = str(node.get("type", ""))  # 节点类型
        sections = {"定义": str(node.get("label", "")), "事实要点": str(node.get("text", "") or node.get("acceptance", "")), "来源": str(node.get("source_ref", ""))}  # 三段式正文
        if node.get("priority"):  # 有优先级
            sections["优先级"] = str(node.get("priority"))  # 追加优先级
        if node.get("owner"):  # 有责任人
            sections["责任人"] = str(node.get("owner"))  # 追加责任人
        relations = _edge_lines(str(node.get("id")), graph)  # 关联描述
        if relations:  # 有关联
            sections["关联"] = "；".join(relations)  # 追加关联段
        entries.append({"title": str(node.get("label") or node.get("id")), "node_id": str(node.get("id")), "kind": kind, "sections": sections})  # 条目
    wiki = {"version": get(config, "knowledge.wiki.version", "wiki-v1"), "generated_at": now_iso(), "source_graph": graph.get("version"), "forbid_as_behavior_evidence": True, "entries": entries}  # Wiki 成品，显式标注不得充当行为证据
    return ok({"wiki": wiki})  # 返回构建结果


def write_wiki(config, wiki):  # 原子写入 Wiki 文件
    """
    入参：config（配置 dict）、wiki（Wiki dict）。
    出参：统一结构；data 含 path、entry_count。
    失败时的行为：路径非法或磁盘不可写时返回 fail("WIKI_WRITE_FAILED")，保留原文件不破坏。
    """
    try:  # 捕获 IO 异常
        path = abs_path(config, "paths.knowledge_wiki")  # 路径只来自配置
        path.parent.mkdir(parents=True, exist_ok=True)  # 建目录
        tmp = path.with_suffix(".json.tmp")  # 临时文件
        tmp.write_text(json.dumps(wiki, ensure_ascii=False, indent=2), encoding="utf-8")  # 先写临时文件
        tmp.replace(path)  # 原子替换
        return ok({"path": str(path), "entry_count": len(wiki.get("entries", []))})  # 返回统计
    except Exception as exc:  # 写入失败
        return fail("WIKI_WRITE_FAILED", f"{type(exc).__name__}: {exc}")  # 原文件保持不变


def load_wiki(config):  # 读取已落盘 Wiki
    """
    入参：config（配置 dict）。
    出参：统一结构；data 含 wiki。
    失败时的行为：文件缺失返回 fail("KNOWLEDGE_WIKI_MISSING")，坏 JSON 返回 fail("KNOWLEDGE_WIKI_INVALID")，不回退生成。
    """
    try:  # 捕获 IO 与解析异常
        path = abs_path(config, "paths.knowledge_wiki")  # 路径只来自配置
        if not path.exists():  # 未构建
            return fail("KNOWLEDGE_WIKI_MISSING", "LLM Wiki 未构建，请先运行 python scripts/build_wiki.py")  # 明确指引
        wiki = json.loads(path.read_text(encoding="utf-8"))  # 读取
    except Exception as exc:  # 坏文件或路径异常
        return fail("KNOWLEDGE_WIKI_INVALID", f"{type(exc).__name__}: {exc}")  # 不猜测语义
    if not isinstance(wiki, dict) or not isinstance(wiki.get("entries"), list):  # 结构校验
        return fail("KNOWLEDGE_WIKI_INVALID", "Wiki 缺少 entries 列表")  # 拒绝半成品
    return ok({"wiki": wiki})  # 返回 Wiki


def wiki_list(config, keyword=None):  # 列出条目（可按关键字过滤）
    """
    入参：config（配置 dict）、keyword（可选过滤关键字）。
    出参：统一结构；data 含 entries（摘要）、count、version。
    失败时的行为：Wiki 不可用时透传失败；无命中返回空列表；不返回正文以控制体量。
    """
    loaded = load_wiki(config)  # 读取 Wiki
    if not loaded["ok"]:  # 不可用
        return loaded  # 透传
    keyword = str(keyword or "").strip()  # 关键字
    entries = loaded["data"]["wiki"]["entries"]  # 全部条目
    if keyword:  # 有过滤条件
        entries = [item for item in entries if keyword in item.get("title", "") or keyword in str(item.get("sections", {}))]  # 标题或正文命中
    summary = [{"title": item.get("title"), "node_id": item.get("node_id"), "kind": item.get("kind")} for item in entries]  # 只返回摘要
    return ok({"entries": summary, "count": len(summary), "version": loaded["data"]["wiki"].get("version")})  # 返回列表


def wiki_detail(config, node_id):  # 按节点编号取条目正文
    """
    入参：config（配置 dict）、node_id（节点编号）。
    出参：统一结构；data 含 entry。
    失败时的行为：空编号返回 fail("INVALID_REQUEST")；未找到返回 fail("WIKI_ENTRY_NOT_FOUND")；Wiki 不可用透传失败。
    """
    target = str(node_id or "").strip()  # 去空白
    if not target:  # 空编号
        return fail("INVALID_REQUEST", "节点编号不能为空")  # 卡住无主键查询
    loaded = load_wiki(config)  # 读取 Wiki
    if not loaded["ok"]:  # 不可用
        return loaded  # 透传
    for item in loaded["data"]["wiki"]["entries"]:  # 逐条查找
        if item.get("node_id") == target:  # 命中
            return ok({"entry": item})  # 返回完整条目
    return fail("WIKI_ENTRY_NOT_FOUND", f"未找到 Wiki 条目: {target}")  # 明确未找到
