"""LLM Wiki 构建脚本：python scripts/build_wiki.py，由本地图谱生成结构化 Wiki 条目并落盘。"""  # 模块说明：零外部模型、零中间件，$ 与图谱同源
import os  # 读取配置路径环境变量
import sys  # 导入路径与退出码
from pathlib import Path  # 定位项目根

ROOT = Path(__file__).resolve().parent.parent  # 项目根目录
sys.path.insert(0, str(ROOT))  # 保证从任意目录运行都能导入 app 包
from app.config_loader import load_config  # 配置加载
from app.response import data_of, is_ok  # 统一返回结构
from app.wiki import build_wiki, write_wiki  # Wiki 构建与落盘


def main():  # 构建入口
    """
    入参：无（配置路径来自环境变量 LSA_CONFIG，缺省为项目根 config.yaml）。
    出参：int 退出码（成功为 0）。
    失败时的行为：配置或构建异常时打印错误码并返回 1，不输出不完整 Wiki。
    """
    config = load_config(os.environ.get("LSA_CONFIG", str(ROOT / "config.yaml")))  # 读取唯一配置
    built = build_wiki(config)  # 生成 Wiki
    if not is_ok(built):  # 构建失败
        print(f"Wiki 构建失败: {built['error']['code']}: {built['error']['msg']}")  # 输出错误
        return 1  # 非零退出
    written = write_wiki(config, data_of(built)["wiki"])  # 落盘
    if not is_ok(written):  # 落盘失败
        print(f"Wiki 落盘失败: {written['error']['code']}: {written['error']['msg']}")  # 输出错误
        return 1  # 非零退出
    info = data_of(written)  # 取统计
    print(f"LLM WIKI OK: {info['entry_count']} entries -> {info['path']}")  # 打印结果
    return 0  # 成功


if __name__ == "__main__":  # 作为脚本运行
    sys.exit(main())  # 以 main 返回值退出
