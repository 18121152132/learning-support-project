"""知识库模块：只读加载本地知识图谱，提供查询、统计与规则引用。"""  # 模块说明：零图数据库/向量库，图谱是本地 JSON 文件
import json  # 图谱文件解析
from app.config_loader import abs_path, get  # 路径与查询上限均来自配置
from app.response import fail, ok  # 统一返回结构


def load_graph(config):  # 读取并校验本地知识图谱
    """
    入参：config（配置 dict）。
    出参：统一结构；data 含 graph。
    失败时的行为：图谱缺失返回 fail("KNOWLEDGE_GRAPH_MISSING")，结构非法或坏 JSON 返回 fail("KNOWLEDGE_GRAPH_INVALID")，不回退到内置图。
    """
    try:  # 捕获 IO 与解析异常
        path = abs_path(config, "paths.knowledge_graph")  # 图谱路径只来自配置
        if not path.exists():  # 尚未构建
            return fail("KNOWLEDGE_GRAPH_MISSING", "知识图谱未构建，请先运行 python scripts/build_knowledge.py")  # 明确指引
        graph = json.loads(path.read_text(encoding="utf-8"))  # 读取 JSON
    except Exception as exc:  # 坏 JSON 或路径非法
        return fail("KNOWLEDGE_GRAPH_INVALID", f"{type(exc).__name__}: {exc}")  # 不猜测语义
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list) or not isinstance(graph.get("edges"), list):  # 顶层结构
        return fail("KNOWLEDGE_GRAPH_INVALID", "图谱缺少 nodes / edges 列表")  # 拒绝半成品
    for node in graph["nodes"]:  # 逐节点校验
        if not isinstance(node, dict) or not node.get("id") or not node.get("type"):  # 节点必填字段
            return fail("KNOWLEDGE_GRAPH_INVALID", "存在缺 id/type 的节点")  # 拒绝脏节点
    for edge in graph["edges"]:  # 逐边校验
        if not isinstance(edge, dict) or not edge.get("source") or not edge.get("target") or not edge.get("relation"):  # 边必填字段
            return fail("KNOWLEDGE_GRAPH_INVALID", "存在缺 source/target/relation 的边")  # 拒绝脏边
    return ok({"graph": graph})  # 返回校验通过的图谱


def graph_stats(config):  # 统计图谱规模与来源
    """
    入参：config（配置 dict）。
    出参：统一结构；data 含 node_count、edge_count、types、version、generated_at、source_documents。
    失败时的行为：图谱缺失或非法时原样返回 load_graph 的失败结构，不编造统计数字。
    """
    loaded = load_graph(config)  # 读取图谱
    if not loaded["ok"]:  # 读取失败
        return loaded  # 透传错误
    graph = loaded["data"]["graph"]  # 取图谱
    types = {}  # 按类型计数
    for node in graph["nodes"]:  # 逐节点累计
        kind = str(node.get("type"))  # 节点类型
        types[kind] = types.get(kind, 0) + 1  # 计数加一
    meta = graph.get("meta") if isinstance(graph.get("meta"), dict) else {}  # 元信息容错
    return ok({"node_count": len(graph["nodes"]), "edge_count": len(graph["edges"]), "types": types, "version": graph.get("version"), "generated_at": graph.get("generated_at"), "source_documents": meta.get("source_documents", []), "forbid_as_behavior_evidence": meta.get("forbid_as_behavior_evidence", True)})  # 返回统计


def query_graph(config, keyword):  # 按关键字检索节点并做一跳扩展
    """
    入参：config（配置 dict）、keyword（查询关键字）。
    出参：统一结构；data 含 keyword、matched、neighbors、edges、count、graph_version。
    失败时的行为：关键字为空返回 fail("INVALID_REQUEST")；图谱不可用时透传失败结构；无命中返回空结果而非报错。
    """
    word = str(keyword or "").strip()  # 去首尾空白
    if not word:  # 空查询
        return fail("INVALID_REQUEST", "查询关键字不能为空")  # 避免无边界输出全图
    loaded = load_graph(config)  # 读取图谱
    if not loaded["ok"]:  # 读取失败
        return loaded  # 透传错误
    graph = loaded["data"]["graph"]  # 取图谱
    limit = int(get(config, "knowledge.max_query_results", 20))  # 命中上限来自配置
    fields = ("id", "type", "label", "text", "source_ref", "fact_id")  # 允许匹配的字段
    matched = [node for node in graph["nodes"] if any(word in str(node.get(field, "")) for field in fields)][:limit]  # 关键字命中
    ids = {str(node["id"]) for node in matched}  # 命中节点 id 集合
    related = [edge for edge in graph["edges"] if str(edge.get("source")) in ids or str(edge.get("target")) in ids]  # 一跳关联边
    neighbor_ids = {str(edge.get("target")) for edge in related} | {str(edge.get("source")) for edge in related}  # 邻接节点 id
    neighbors = [node for node in graph["nodes"] if str(node["id"]) in neighbor_ids and str(node["id"]) not in ids]  # 一跳邻居
    return ok({"keyword": word, "matched": matched, "neighbors": neighbors, "edges": related, "count": len(matched), "graph_version": graph.get("version"), "forbid_as_behavior_evidence": bool(get(config, "knowledge.forbid_as_behavior_evidence", True))})  # 返回检索结果


def rule_refs(config, ticket):  # 给建议补充知识库规则引用
    """
    入参：config（配置 dict）、ticket（候选单 dict）。
    出参：list[dict]，元素含 node_id/label/usage/kind；图谱不可用或配置关闭时返回空列表。
    失败时的行为：不抛异常；任何情况下都不写入 fact_refs，知识库引用绝不充当学生实际行为证据。
    """
    # 关键卡点：知识库只提供规则解释，学生行为证据必须来自群聊/作业评论/学习事件（f40），混用即红线
    if not bool(get(config, "knowledge.forbid_as_behavior_evidence", True)):  # 配置被改坏
        return []  # 保守返回空，不生成可疑引用
    loaded = load_graph(config)  # 读取图谱
    if not loaded["ok"]:  # 图谱不可用
        return []  # 只影响补充引用，不阻断建议主链路
    graph = loaded["data"]["graph"]  # 取图谱
    flags = set((ticket or {}).get("signal_flags") or []) if isinstance(ticket, dict) else set()  # 候选单信号
    words = ["人工确认", "行为证据"]  # 默认规则关键词
    if (ticket or {}).get("repeated"):  # 连续求助
        words.append("连续求助")  # 追加关键词
    if "playback_high_needs_human_check" in flags:  # 高播放时长
        words.append("播放时长")  # 追加关键词
    refs = []  # 累积规则引用
    for node in graph["nodes"]:  # 逐节点匹配
        text = str(node.get("text") or node.get("label") or "")  # 可检索文本
        if any(word in text for word in words):  # 命中任一关键词
            refs.append({"node_id": str(node.get("id")), "label": str(node.get("label"))[:120], "usage": "规则引用，不构成学生行为证据", "kind": "knowledge"})  # 显式标注用途
        if len(refs) >= 3:  # 最多三条，避免建议体膨胀
            break  # 停止收集
    return refs  # 返回规则引用列表
