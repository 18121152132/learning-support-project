"""服务入口：FastAPI + uvicorn，全部启动参数与阈值来自 config.yaml。"""  # 模块说明：不内置模型地址、密钥、端口或日志级别
# 用法：python server.py（可用 LSA_CONFIG 指定配置文件路径）
import os  # 读取配置文件路径环境变量
import sys  # 控制台编码、Python 版本与退出码

import uvicorn  # 用户指定技术栈的 ASGI 服务器

from app.api import create_app  # FastAPI 应用工厂
from app.config_loader import ConfigError, get, load_config  # 配置加载与配置错误
from app.service import AgentService  # 业务编排服务
from pathlib import Path  # 构造默认配置文件绝对路径


def check_runtime(config):  # 校验运行时 Python 版本
    """
    入参：config（配置 dict）。
    出参：无（校验通过即返回 None）。
    失败时的行为：低于配置的最低版本时抛 ConfigError，直接拒启，不用兼容层假装可用。
    """
    major = int(get(config, "runtime.python_min_major", 3))  # 最低主版本号来自配置
    minor = int(get(config, "runtime.python_min_minor", 11))  # 最低次版本号来自配置
    if sys.version_info < (major, minor):  # 当前解释器过旧
        raise ConfigError(f"需要 Python {major}.{minor}+，当前为 {sys.version.split()[0]}")  # 拒启
    return None  # 校验通过


def main():  # 启动 FastAPI 服务
    """
    入参：无（配置文件路径来自环境变量 LSA_CONFIG，缺省为项目根 config.yaml）。
    出参：无（阻塞运行直到 Ctrl+C）。
    失败时的行为：配置非法、版本不符或端口占用时打印错误并以退出码 1 结束，不降级为内存态。
    """
    if hasattr(sys.stdout, "reconfigure"):  # 兼容非标准 stdout
        sys.stdout.reconfigure(encoding="utf-8")  # Windows 控制台统一按 UTF-8 输出
    default_path = Path(__file__).resolve().parent / "config.yaml"  # 默认配置文件位置
    config_path = os.environ.get("LSA_CONFIG", str(default_path))  # 允许部署方覆盖配置路径
    try:  # 捕获配置与运行时错误
        config = load_config(config_path)  # 读取唯一配置文件
        check_runtime(config)  # 校验 Python 3.11+
        service = AgentService(config)  # 建立存储、审计与服务
        app = create_app(service, config)  # 建立 FastAPI 应用
        # 关键卡点：发布沙箱只暴露一个端口并注入 PORT，必须绑定 0.0.0.0 才能被反向代理访问
        injected_port = os.environ.get("PORT", "")  # 沙箱注入的端口；本地运行时为空
        if injected_port:  # 存在注入端口，视为部署环境
            host = "0.0.0.0"  # 绑定所有网卡，允许反向代理转发
            port = int(injected_port)  # 使用沙箱指定端口
        else:  # 本地运行环境
            host = str(get(config, "service.host", "127.0.0.1"))  # 监听地址来自配置
            port = int(get(config, "service.port", 8765))  # 监听端口来自配置
        log_level = str(get(config, "asgi.log_level", "warning"))  # 日志级别来自配置
        access_log = bool(get(config, "asgi.access_log", False))  # 访问日志开关来自配置
        lifespan = str(get(config, "asgi.lifespan", "off"))  # 生命周期开关来自配置
        asgi_server = str(get(config, "asgi.server", "uvicorn"))  # ASGI 服务器名称来自配置
        if asgi_server != "uvicorn":  # 用户只允许该服务器
            raise ConfigError(f"未授权的 ASGI 服务器: {asgi_server}")  # 不自行替换框架
    except Exception as exc:  # 配置或绑定失败
        print(f"启动失败: {type(exc).__name__}: {exc}")  # 输出可读错误，不泄漏密钥
        sys.exit(1)  # 以失败码退出
    print(f"服务已启动: http://{host}:{port}  框架: FastAPI/{asgi_server}  配置版本: {get(config, 'service.config_version')}")  # 打印启动信息
    print("健康检查: GET /health  业务接口: " + str(get(config, "api.prefix")) + "/*  回放: python -m harness  自测: python scripts/verify.py")  # 打印自测入口
    uvicorn.run(app, host=host, port=port, log_level=log_level, access_log=access_log, lifespan=lifespan)  # 阻塞运行


if __name__ == "__main__":  # 仅作为脚本运行时启动
    main()  # 调用入口函数
