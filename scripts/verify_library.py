"""学习知识库验证：覆盖分类规模、关键词检索、分类过滤、详情与外链。"""  # 模块说明：使用真实知识库数据，不调用外部网页
import sys  # 模块搜索路径
from pathlib import Path  # 项目路径

ROOT = Path(__file__).resolve().parent.parent  # 项目根目录
sys.path.insert(0, str(ROOT))  # 直接运行脚本时也能导入 app 包

from app.config_loader import load_config  # 配置加载
from app.learning_library import LearningLibrary  # 被测知识库
from app.response import is_ok  # 统一结构判断

config = load_config(str(ROOT / "config.yaml"))  # 加载配置
library = LearningLibrary(config)  # 构造知识库
session = {"actor": "林亦舟", "role": "林亦舟", "user_type": "user"}  # 模拟已登录用户
checks = []  # 检查结果


def check(name, cond):  # 记录一条断言
    """
    入参：name（用例名）、cond（bool 结果）。
    出参：无。
    失败时的行为：不中断，累积失败项后由退出码体现。
    """
    checks.append((name, bool(cond)))  # 记录
    print(("[PASS] " if cond else "[FAIL] ") + name)  # 输出


all_items = library.search(session)  # 空关键词返回全部
check("知识库可加载", is_ok(all_items))  # 文件与结构正常
check("知识库覆盖至少 25 篇内容", is_ok(all_items) and all_items["data"]["total"] >= 25)  # 内容规模
check("空关键词返回全部分类内容", is_ok(all_items) and len(all_items["data"]["items"]) >= 25)  # 默认浏览

feynman = library.search(session, "费曼")  # 关键词检索
check("关键词“费曼”命中对应文章", is_ok(feynman) and any(x["id"] == "feynman-technique" for x in feynman["data"]["items"]))  # 标题命中

listening = library.search(session, "英语听力")  # 多字关键词
check("关键词“英语听力”有结果", is_ok(listening) and listening["data"]["total"] >= 1)  # 命中
check("听力结果排在前面", is_ok(listening) and listening["data"]["items"][0]["id"] == "english-listening")  # 排序合理

math = library.search(session, "", "学科学习")  # 分类过滤
check("分类过滤只返回该分类", is_ok(math) and math["data"]["total"] > 0 and all(x["category"] == "学科学习" for x in math["data"]["items"]))  # 分类正确

none = library.search(session, "不存在的内容")  # 泛词误命中测试
check("无关关键词不返回结果", is_ok(none) and none["data"]["total"] == 0)  # 不靠正文泛词硬凑
check("无结果时提供搜索建议", is_ok(none) and len(none["data"]["suggestions"]) >= 3)  # 建议可用

detail = library.detail(session, "active-recall")  # 文章详情
check("文章详情可读取", is_ok(detail))  # 成功
check("详情包含正文段落", is_ok(detail) and len(detail["data"]["article"]["sections"]) >= 2)  # 内容完整
check("详情包含学习建议", is_ok(detail) and len(detail["data"]["article"]["tips"]) >= 3)  # 建议完整
check("详情包含外部网页", is_ok(detail) and len(detail["data"]["article"]["external"]) >= 1)  # 外链入口
check("外部网页仅允许 http/https", is_ok(detail) and all(x["url"].startswith(("https://", "http://")) for x in detail["data"]["article"]["external"]))  # 协议安全
check("详情提供相关阅读", is_ok(detail) and len(detail["data"]["related"]) >= 1)  # 相关推荐
bad_detail = library.detail(session, "not-exist")  # 不存在的编号
check("不存在的文章被拒绝", (not is_ok(bad_detail)) and bad_detail["error"]["code"] == "LIBRARY_NOT_FOUND")  # 明确失败

external = all_items["data"]["external_searches"]  # 站外搜索入口
check("站外搜索入口齐全", len(external) >= 3)  # 至少三个
check("站外搜索链接可跳转", all(x["url"].startswith("https://") for x in external))  # HTTPS
check("站外搜索携带关键词", __import__("urllib.parse", fromlist=["quote"]).quote("学习方法") in external[0]["url"])  # 默认词编码在链接中

anonymous = library.search({})  # 未登录
check("未登录不可使用知识库", (not is_ok(anonymous)) and anonymous["error"]["code"] == "UNAUTHENTICATED")  # 门禁

failed = [n for n, ok in checks if not ok]  # 汇总失败项
print(f"LIBRARY CHECKS: {len(checks) - len(failed)}/{len(checks)} passed")  # 输出统计
if failed:  # 有失败
    raise SystemExit(1)  # 失败退出码
