"""本地 Ollama 验证脚本：python scripts/verify_local_model.py，覆盖离线、失败不静默、显式降级与真实本地生成。"""  # 模块说明：无 Ollama 时自动跳过真实生成，仍返回 0
import copy  # 深拷贝配置，只在内存里改模型开关
import json  # 解析健康探测响应
import sys  # 导入路径与退出码
import urllib.request  # 探测本地模型服务
from pathlib import Path  # 定位项目根

ROOT = Path(__file__).resolve().parent.parent  # 项目根目录
sys.path.insert(0, str(ROOT))  # 保证从任意目录运行都能导入 app 包
from app.advisor import build_suggestion  # 建议生成（离线与模型两条路径）
from app.config_loader import get, load_config  # 配置加载
from app.response import data_of, is_ok  # 统一返回结构

PASSED = []  # 累计通过的检查项
GOOD_REF = {"source_ref": "GC-001", "event_time": "2026-10-28T09:10:00", "channel": "group_chat"}  # 合法行为证据样本
TICKET = {"biz_id": "HELP-241028-072", "repeated": True, "request_count": 2, "signal_flags": ["playback_high_needs_human_check"], "fact_refs": [GOOD_REF]}  # 合成候选单


def check(name, condition, detail=""):  # 断言并打印一项检查结果
    """
    入参：name（检查项名称）、condition（布尔结果）、detail（失败时补充说明）。
    出参：无。
    失败时的行为：任一检查不通过即抛 AssertionError，脚本以非零码退出，不静默跳过。
    """
    if not condition:  # 结果不为真
        raise AssertionError(f"{name} 未通过: {detail}")  # 立即失败
    PASSED.append(name)  # 记录通过项
    print(f"[PASS] {name}")  # 输出通过项


def probe(config):  # 探测本地模型健康地址
    """
    入参：config（配置 dict）。
    出参：健康响应 dict 或 None（不可达、未配置或响应非法）。
    失败时的行为：不抛异常，统一返回 None 由主流程跳过真实生成。
    """
    url = str(get(config, "model.health_url", "") or "")  # 健康地址来自配置
    if not url:  # 未配置
        return None  # 跳过
    try:  # 捕获连接异常
        with urllib.request.urlopen(url, timeout=3) as response:  # 短超时探测
            payload = json.loads(response.read().decode("utf-8"))  # 解析响应
        return payload if isinstance(payload, dict) else None  # 只接受对象响应
    except Exception:  # 超时、拒绝或坏 JSON
        return None  # 明确不可达


def main():  # 执行本地模型全部验证项
    """
    入参：无。
    出参：int 退出码（全部通过为 0）。
    失败时的行为：任一检查失败抛 AssertionError，打印失败项并以非零码退出；本机无 Ollama 时跳过真实生成并保持 0。
    """
    config = load_config(str(ROOT / "config.yaml"))  # 读取唯一配置
    try:  # 收口所有断言
        check("模型地址与名称来自配置且默认离线", bool(get(config, "model.base_url")) and bool(get(config, "model.model_name")) and get(config, "model.enabled") is False)  # ⑤ 部署配置
        check("本地部署无需密钥", get(config, "model.api_key_required") is False and get(config, "model.provider") == "ollama")  # 本地鉴权边界
        offline = build_suggestion(TICKET, config)  # 离线规则路径
        check("离线规则建议可生成且附行为证据", is_ok(offline) and bool(data_of(offline)["suggestion"]["fact_refs"]), str(offline.get("error")))  # f40
        suggestion = data_of(offline)["suggestion"]  # 取建议
        check("离线建议标明来源并附知识库规则引用", suggestion["model_provider"] == "offline_rule" and len(suggestion["knowledge_refs"]) >= 1)  # 来源可追溯
        broken = copy.deepcopy(config)  # 构造不可达模型配置
        broken["model"]["enabled"] = True  # 打开模型
        broken["model"]["base_url"] = "http://127.0.0.1:1/api/generate"  # 指向必然拒绝的本地端口
        failed = build_suggestion(TICKET, broken)  # 调用失败路径
        check("模型失败不静默降级", not is_ok(failed) and failed["error"]["code"] == "MODEL_ERROR", str(failed))  # 不冒充模型输出
        fallback = copy.deepcopy(broken)  # 构造显式降级配置
        fallback["model"]["offline_fallback"] = True  # 打开显式降级
        degraded = build_suggestion(TICKET, fallback)  # 调用降级路径
        check("显式降级必须标注非模型输出", is_ok(degraded) and data_of(degraded)["suggestion"]["model_provider"] == "explicit_rule_fallback" and "不是模型输出" in data_of(degraded)["suggestion"]["text"])  # 不冒充
        tags = probe(config)  # 探测本机 Ollama
        if tags is None:  # 无本地服务
            print("SKIP 真实生成：本机 Ollama 不可达（离线链路已全过）")  # 明确跳过
            print(f"LOCAL MODEL OK: {len(PASSED)}")  # 输出总计
            return 0  # 不算失败
        names = [str(item.get("name")) for item in (tags.get("models") or []) if isinstance(item, dict)]  # 已安装模型名
        check("本机 Ollama 已就绪", bool(names), str(tags)[:120])  # 服务可用
        live = copy.deepcopy(config)  # 构造真实生成配置
        live["model"]["enabled"] = True  # 打开模型
        live["model"]["max_tokens"] = 128  # 保留足够 token，避免思考型模型截断正文
        generated = build_suggestion(TICKET, live)  # 真实调用本地模型
        check("真实本地模型生成建议成功", is_ok(generated), str(generated.get("error")))  # 端到端
        made = data_of(generated)["suggestion"]  # 取模型建议
        check("模型建议仍附行为证据且只提示", bool(made["fact_refs"]) and made["mode"] == "suggestion_only" and bool(made["text"].strip()))  # f40/f05
        check("模型建议标明本地模型来源", str(made["model_provider"]).startswith("ollama:"))  # 来源可追溯
        print("生成文本: " + made["text"][:200].replace("\n", " "))  # 展示模型输出供人工核对
        print("本机模型: " + ", ".join(names))  # 展示已装模型
        print(f"LOCAL MODEL OK: {len(PASSED)}")  # 输出总计
        return 0  # 全部通过
    except AssertionError as exc:  # 任一检查失败
        print(f"LOCAL MODEL VERIFY FAILED: {exc}")  # 输出失败项
        return 1  # 非零退出码


if __name__ == "__main__":  # 作为脚本运行时执行
    sys.exit(main())  # 以 main 返回值作为退出码
