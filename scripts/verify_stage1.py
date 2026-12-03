"""阶段1验证脚本：python scripts/verify_stage1.py，验证配置、统一结构、权限与安全审查。"""  # 模块说明：不写任何状态文件
# 只依赖标准库与 app 基座模块
import sys  # 设置导入路径与退出码
from pathlib import Path  # 定位项目根与 config.yaml

ROOT = Path(__file__).resolve().parent.parent  # 项目根目录
sys.path.insert(0, str(ROOT))  # 保证从任意目录运行都能导入 app 包
from app.config_loader import get, load_config  # 配置加载
from app.rbac import check_permission  # 权限矩阵
from app.response import fail, is_ok, ok  # 统一返回结构
from app.security import mask_sensitive, review_suggestion  # 安全审查


def main():  # 执行阶段1全部断言
    """
    入参：无。
    出参：int 退出码（全部通过为 0）。
    失败时的行为：任一断言失败抛 AssertionError，脚本以非零码退出，不静默跳过。
    """
    config = load_config(str(ROOT / "config.yaml"))  # 读取唯一配置文件
    assert len(get(config, "roles", {})) == 6  # 六角色权限表齐全
    assert isinstance(get(config, "service.port"), int)  # YAML 子集解析出整数端口
    assert get(config, "model.provider") == "ollama" and get(config, "model.enabled") is False  # 本地部署 provider 且默认离线
    assert get(config, "model.base_url") and get(config, "model.health_url") and get(config, "model.model_name")  # 地址/健康地址/模型名均由配置提供
    assert get(config, "model.api_key_required") is False and get(config, "model.api_key_env") == "LSA_MODEL_API_KEY"  # 本地部署无需密钥
    code_text = "".join(path.read_text(encoding="utf-8") for path in (ROOT / "app").glob("*.py"))  # 扫描业务代码全文
    assert "11434" not in code_text and "qwen3.5" not in code_text  # 模型地址与模型名不写死在代码里
    assert get(config, "knowledge.version") == "kg-v1" and get(config, "knowledge.forbid_as_behavior_evidence") is True  # 知识库禁止充当行为证据
    assert get(config, "paths.knowledge_graph") and get(config, "paths.prompt_template")  # 图谱与提示词模板路径来自配置
    assert ok({"a": 1}) == {"ok": True, "data": {"a": 1}, "error": None}  # 成功结构
    assert fail("X", "y") == {"ok": False, "data": None, "error": {"code": "X", "msg": "y"}}  # 失败结构
    assert not is_ok(check_permission(config, "唐映秋", "唐映秋", "professional_signoff"))  # 课程运营员不得代签
    assert not is_ok(check_permission(config, "ai", "ai_agent", "contact_student"))  # 系统角色不得自动联系学生
    assert not is_ok(review_suggestion({"biz_id": "B-1", "text": "无证据"}, config))  # 无行为证据建议被拦
    assert not is_ok(review_suggestion({"biz_id": "B-2", "gender": "x"}, config))  # 敏感属性建议被拦
    assert mask_sensitive({"keep": 1, "password": "p"}, config) == {"keep": 1}  # 审计脱敏生效
    print("STAGE1 OK: 配置/统一结构/权限/安全审查 全部通过")  # 输出结果
    return 0  # 返回成功退出码


if __name__ == "__main__":  # 作为脚本运行时执行
    sys.exit(main())  # 以 main 返回值作为退出码
