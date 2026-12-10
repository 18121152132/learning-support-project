"""学习知识库模块：分类文章、关键词检索、详情与外链资源。"""  # 模块说明：只依赖标准库与本包模块，不抓取外部网页
import json  # 知识库文件读写
import re  # 关键词分词
from pathlib import Path  # 知识库路径
from urllib.parse import quote  # 外链搜索关键词编码

from app.config_loader import get  # 路径来自 config.yaml
from app.response import fail, is_ok, ok  # 统一返回结构

_FALLBACK_SEARCHES = ("学习方法", "时间管理", "论文写作", "英语听力", "考试复习")  # 无结果时给用户的搜索建议


class LearningLibrary:  # 学习知识库服务
    """学习知识库；内容来自本地 JSON，外链只做跳转，不在服务端抓取第三方页面。"""  # 类说明：零外部依赖，登录用户可用

    def __init__(self, config):  # 初始化依赖
        """
        入参：config（配置 dict）。
        出参：无（构造 LearningLibrary 实例）。
        失败时的行为：路径非法由 pathlib 抛异常，由接口层统一收口。
        """
        self.path = Path(__file__).resolve().parent.parent / str(get(config, "paths.learning_library", "data/knowledge/library.json"))  # 知识库文件路径来自配置

    def _load(self):  # 读取知识库
        """
        入参：无。
        出参：统一结构；成功时 data 含 articles 列表。
        失败时的行为：文件缺失或结构异常返回 LIBRARY_UNAVAILABLE，不编造内容。
        """
        try:  # 捕获读盘与解析异常
            if not self.path.exists():  # 文件缺失
                return fail("LIBRARY_UNAVAILABLE", "学习知识库暂不可用")  # 明确失败
            raw = json.loads(self.path.read_text(encoding="utf-8"))  # 读取 JSON
            articles = raw.get("articles") if isinstance(raw, dict) else None  # 取文章列表
            if not isinstance(articles, list):  # 结构校验
                return fail("LIBRARY_UNAVAILABLE", "学习知识库格式异常")  # 拒绝半成品
            return ok({"articles": articles})  # 返回文章列表
        except Exception as exc:  # 坏 JSON 或路径异常
            return fail("LIBRARY_UNAVAILABLE", f"{type(exc).__name__}: {exc}")  # 不泄漏文件内容

    def _require_login(self, session):  # 登录门禁
        """
        入参：session（verify 成功后的统一结构 data）。
        出参：bool，是否为有效登录用户。
        失败时的行为：不抛异常，空身份返回 False。
        """
        return bool(str((session or {}).get("actor") or ""))  # 有姓名即视为有效会话

    def _tokens(self, keyword):  # 关键词切分
        """
        入参：keyword（用户输入）。
        出参：list，去重后的检索片段。
        失败时的行为：空输入返回空列表，不抛异常。
        """
        text = str(keyword or "").strip().lower()  # 统一大小写
        if not text:  # 空关键词
            return []  # 不产生片段
        tokens = [text] if len(text) >= 2 else []  # 完整短语优先
        for chunk in re.findall(r"[\u4e00-\u9fff]+", text):  # 中文连续片段
            if len(chunk) >= 2:  # 两字以上才切片，避免单字误命中
                tokens.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))  # 二元片段覆盖中文检索
        tokens.extend(re.findall(r"[a-z0-9]{2,}", text))  # 英文与数字词
        seen = set()  # 去重集合
        result = []  # 去重结果
        for token in tokens:  # 保持原顺序
            if token and token not in seen:  # 未出现过
                seen.add(token)  # 记录
                result.append(token)  # 保留
        return result  # 返回片段

    def _haystack(self, article):  # 汇总可检索文本
        """
        入参：article（文章对象）。
        出参：dict，分字段的小写文本。
        失败时的行为：字段缺失按空串处理，不抛异常。
        """
        sections = article.get("sections") or []  # 正文段落
        content = " ".join(str(s.get("p") or "") for s in sections if isinstance(s, dict))  # 拼接正文
        tips = " ".join(str(t) for t in (article.get("tips") or []))  # 拼接建议
        tags = " ".join(str(t) for t in (article.get("tags") or []))  # 拼接标签
        return {  # 分字段文本，便于加权
            "title": str(article.get("title") or "").lower(),  # 标题
            "tags": tags.lower(),  # 标签
            "category": str(article.get("category") or "").lower(),  # 分类
            "summary": str(article.get("summary") or "").lower(),  # 摘要
            "content": (content + " " + tips).lower(),  # 正文与建议
        }  # 返回字段文本

    def _score(self, article, keyword):  # 计算相关度
        """
        入参：article（文章对象）、keyword（关键词）。
        出参：int，相关度分数；0 表示不匹配。
        失败时的行为：空关键词返回 1，表示全部可见。
        """
        tokens = self._tokens(keyword)  # 切分关键词
        if not tokens:  # 空关键词
            return 1  # 全部保留
        fields = self._haystack(article)  # 取字段文本
        score = 0  # 总分
        strong = 0  # 标题/标签/分类命中分，避免正文泛词造成误命中
        for token in tokens:  # 逐片段加权
            if token in fields["title"]:  # 标题命中
                score += 10  # 最高权重
                strong += 10  # 强相关
            if token in fields["tags"]:  # 标签命中
                score += 7  # 次高权重
                strong += 7  # 强相关
            if token in fields["category"]:  # 分类命中
                score += 6  # 分类权重
                strong += 6  # 强相关
            if token in fields["summary"]:  # 摘要命中
                score += 4  # 摘要权重
            if token in fields["content"]:  # 正文命中
                score += 2  # 正文权重
        full = str(keyword or "").strip().lower()  # 完整关键词
        if full and full in fields["title"]:  # 完整短语命中标题额外加分
            score += 12  # 提升精确匹配
        if strong <= 0:  # 只在摘要/正文出现泛词时视为不匹配
            return 0  # 避免“内容”等泛词召回大量无关文章
        return score  # 返回分数

    def _card(self, article):  # 列表卡片字段
        """
        入参：article（完整文章）。
        出参：dict，列表展示所需字段。
        失败时的行为：字段缺失回退为空值，不抛异常。
        """
        return {  # 只返回列表需要的内容
            "id": str(article.get("id") or ""),  # 文章编号
            "title": str(article.get("title") or ""),  # 标题
            "category": str(article.get("category") or ""),  # 分类
            "tags": [str(t) for t in (article.get("tags") or [])],  # 标签
            "summary": str(article.get("summary") or ""),  # 摘要
            "external_count": len(self._external_links(article)),  # 外链数量，提示可继续查阅网页
        }  # 卡片字段组装完成

    def _external_links(self, article):  # 过滤安全外链
        """
        入参：article（文章对象）。
        出参：list，仅保留 http/https 链接。
        失败时的行为：缺字段返回空列表，不抛异常。
        """
        links = []  # 安全链接
        for item in article.get("external") or []:  # 遍历外链
            if not isinstance(item, dict):  # 非对象跳过
                continue  # 继续下一条
            url = str(item.get("url") or "").strip()  # 链接地址
            if url.startswith("https://") or url.startswith("http://"):  # 只允许网页协议
                links.append({"title": str(item.get("title") or "打开网页"), "url": url})  # 保留标题与地址
        return links  # 返回安全外链

    def _external_searches(self, keyword):  # 站外搜索入口
        """
        入参：keyword（关键词）。
        出参：list，搜索引擎跳转链接。
        失败时的行为：关键词为空时使用默认学习主题，不抛异常。
        """
        word = str(keyword or "").strip() or "学习方法"  # 默认搜索学习主题
        q = quote(word)  # URL 编码
        return [  # 常用搜索与学术搜索入口
            {"name": "百度", "url": "https://www.baidu.com/s?wd=" + q},  # 百度网页搜索
            {"name": "Bing", "url": "https://www.bing.com/search?q=" + q},  # Bing 网页搜索
            {"name": "维基百科", "url": "https://zh.wikipedia.org/w/index.php?search=" + q},  # 百科知识
            {"name": "百度学术", "url": "https://xueshu.baidu.com/s?wd=" + q},  # 学术资料
        ]  # 返回站外搜索

    def search(self, session, keyword="", category="", limit=30):  # 关键词检索
        """
        入参：session（登录会话）、keyword（关键词）、category（分类）、limit（返回上限）。
        出参：统一结构；data 含 items/total/external_searches/suggestions。
        失败时的行为：未登录或知识库不可用时返回失败结构；关键词无命中时返回空列表与建议。
        """
        if not self._require_login(session):  # 未登录
            return fail("UNAUTHENTICATED", "请先登录后使用学习知识库")  # 统一失败
        loaded = self._load()  # 读取知识库
        if not is_ok(loaded):  # 知识库异常
            return loaded  # 透传失败
        kw = str(keyword or "").strip()  # 关键词
        cat = str(category or "").strip()  # 分类
        scored = []  # 命中结果
        for index, article in enumerate(loaded["data"]["articles"]):  # 遍历文章
            if not isinstance(article, dict):  # 非对象跳过
                continue  # 继续
            if cat and str(article.get("category") or "") != cat:  # 分类过滤
                continue  # 不匹配
            score = self._score(article, kw)  # 计算相关度
            if kw and score <= 0:  # 有查询词但不匹配
                continue  # 跳过
            scored.append((score, index, article))  # 记录分数与稳定顺序
        scored.sort(key=lambda x: (-x[0], x[1]))  # 相关度优先，其次保持原有顺序
        items = [self._card(item[2]) for item in scored[:max(1, int(limit))]]  # 截断并转卡片
        suggestions = list(_FALLBACK_SEARCHES) if not items else []  # 无结果时给搜索建议
        return ok({"items": items, "total": len(scored), "keyword": kw, "category": cat, "external_searches": self._external_searches(kw), "suggestions": suggestions})  # 返回检索结果与站外入口

    def qa_lookup(self, question, limit=2):  # 供智能问答使用：只返回强命中的完整文章
        """
        入参：question（用户问题）、limit（最多返回篇数）。
        出参：list，强命中文章 dict（含 sections/tips）；无命中返回空列表。
        失败时的行为：知识库不可用时返回空列表，不抛异常；门槛与列表检索一致，避免正文泛词误召回。
        """
        loaded = self._load()  # 读取知识库
        if not is_ok(loaded):  # 知识库异常
            return []  # 交给问答层明确兜底
        kw = str(question or "").strip()  # 问题原文作为检索词
        if not kw:  # 空问题
            return []  # 不返回全部文章
        scored = []  # 命中结果
        for index, article in enumerate(loaded["data"]["articles"]):  # 遍历文章
            if not isinstance(article, dict):  # 非对象跳过
                continue  # 继续
            score = self._score(article, kw)  # 复用加权检索（内部已要求标题/标签/分类强命中）
            if score >= 10:  # 至少一次强命中，弱相关不进入问答
                scored.append((score, index, article))  # 记录分数与稳定顺序
        scored.sort(key=lambda x: (-x[0], x[1]))  # 相关度优先
        return [x[2] for x in scored[:max(1, int(limit))]]  # 返回完整文章供结构化作答

    def detail(self, session, article_id):  # 文章详情
        """
        入参：session（登录会话）、article_id（文章编号）。
        出参：统一结构；data 含 article 与 related。
        失败时的行为：未登录、知识库异常或编号不存在时返回对应失败结构。
        """
        if not self._require_login(session):  # 未登录
            return fail("UNAUTHENTICATED", "请先登录后使用学习知识库")  # 统一失败
        loaded = self._load()  # 读取知识库
        if not is_ok(loaded):  # 知识库异常
            return loaded  # 透传
        target = str(article_id or "").strip()  # 文章编号
        articles = [a for a in loaded["data"]["articles"] if isinstance(a, dict)]  # 有效文章
        article = next((a for a in articles if str(a.get("id") or "") == target), None)  # 精确匹配
        if not article:  # 不存在
            return fail("LIBRARY_NOT_FOUND", "没有找到这篇知识内容")  # 明确失败
        related = [self._card(a) for a in articles if str(a.get("category") or "") == str(article.get("category") or "") and str(a.get("id") or "") != target][:4]  # 同分类推荐
        detail = {  # 详情字段
            "id": str(article.get("id") or ""),  # 编号
            "title": str(article.get("title") or ""),  # 标题
            "category": str(article.get("category") or ""),  # 分类
            "tags": [str(t) for t in (article.get("tags") or [])],  # 标签
            "summary": str(article.get("summary") or ""),  # 摘要
            "sections": [  # 正文段落
                {"h": str(s.get("h") or ""), "p": str(s.get("p") or "")}
                for s in (article.get("sections") or []) if isinstance(s, dict)
            ],  # 段落过滤
            "tips": [str(t) for t in (article.get("tips") or [])],  # 学习建议
            "external": self._external_links(article),  # 安全外链
        }  # 详情组装完成
        return ok({"article": detail, "related": related})  # 返回详情与推荐
