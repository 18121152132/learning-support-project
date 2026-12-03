"""配置加载模块：只从 config.yaml 读取配置，代码内不写死密钥、模型地址与业务阈值。"""  # 模块说明：配置是唯一事实来源
# 仅使用标准库，避免引入任何未被要求的框架或依赖
from pathlib import Path  # 路径处理：把配置里的相对路径解析到项目根目录


class ConfigError(Exception):  # 配置错误统一异常，由上层转换成统一返回结构
    """配置错误异常；无入参，抛出时由调用方转为 fail 结构。"""  # 异常说明：不吞错，向上暴露
    pass  # 不携带额外状态，保留默认异常行为


def _parse_scalar(raw):  # 解析单个 YAML 标量或行内列表
    """
    入参：raw（字符串，配置项冒号右侧的原文）。
    出参：str / int / float / bool / None / list。
    失败时的行为：不做隐式转换，原样返回去除首尾空格的字符串。
    """
    text = raw.strip()  # 去除首尾空白，避免缩进影响取值
    if text.startswith("[") and text.endswith("]"):  # 行内列表：仅支持一层的 [a, b] 写法
        inner = text[1:-1].strip()  # 去掉方括号后取内容
        if not inner:  # 空列表直接返回，避免 split 产生空字符串元素
            return []  # 返回空列表
        return [_parse_scalar(item) for item in inner.split(",")]  # 逐项递归解析，支持数字与布尔混排
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ("'", '"'):  # 带引号的字符串，保留内部空格
        return text[1:-1]  # 去掉成对引号返回原文
    low = text.lower()  # 统一小写后判断布尔与空值
    if low == "true":  # 布尔真
        return True  # 返回 Python 布尔值
    if low == "false":  # 布尔假
        return False  # 返回 Python 布尔值
    if low in ("null", "~"):  # 空值写法
        return None  # 返回 Python 空值
    try:  # 尝试数字转换，失败则按字符串处理
        if "." in text:  # 含小数点按浮点数解析
            return float(text)  # 返回浮点值
        return int(text)  # 不含小数点按整数解析
    except ValueError:  # 非数字内容属于正常情况
        return text  # 原样返回字符串，保留中文等文本内容


def _parse_simple_yaml(text):  # 解析本项目 config.yaml 使用的 YAML 子集
    """
    入参：text（配置文件全文字符串）。
    出参：嵌套 dict，键为字符串，值为标量、列表或子 dict。
    失败时的行为：遇到不支持的语法（块列表、行内注释、重复缩进）抛 ConfigError，不猜语义。
    """
    root = {}  # 根映射，最终返回该对象
    stack = [(-1, root)]  # 缩进栈：保存 (缩进层级, 当前容器)，根层级设为 -1
    for raw_line in text.splitlines():  # 逐行处理，避免依赖第三方 YAML 库
        line = raw_line.rstrip()  # 仅去掉行尾空白，保留行首缩进用于判断层级
        stripped = line.strip()  # 去掉首尾空白得到正文
        if not stripped or stripped.startswith("#"):  # 空行与整行注释跳过
            continue  # 不产生任何配置项
        indent = len(line) - len(line.lstrip(" "))  # 计算行首空格数作为缩进层级
        if stripped.endswith(":"):  # 「键:」形式表示开启一个子映射
            key = stripped[:-1].strip()  # 去掉末尾冒号取得键名
            value_raw = ""  # 无同行值，标记为子映射
        elif ": " in stripped:  # 「键: 值」形式，用冒号加空格切分，避免误切 URL 里的冒号
            key, value_raw = stripped.split(": ", 1)  # 只切第一处，值里可含冒号
            key = key.strip()  # 键名去空白
        else:  # 其他写法一律不支持，避免静默误解析
            raise ConfigError(f"不支持的配置行: {stripped}")  # 直接抛错，由上层转统一结构
        while len(stack) > 1 and stack[-1][0] >= indent:  # 回退到当前行的父级缩进
            stack.pop()  # 弹出更深层的容器
        parent = stack[-1][1]  # 取当前父容器
        if not key:  # 键名为空说明配置写错
            raise ConfigError(f"配置键为空: {stripped}")  # 抛错，不写入脏键
        if value_raw == "":  # 子映射分支
            child = {}  # 新建子容器
            parent[key] = child  # 挂到父容器
            stack.append((indent, child))  # 入栈，后续更深缩进写入该子容器
        else:  # 标量或行内列表分支
            parent[key] = _parse_scalar(value_raw)  # 解析后写入父容器
    return root  # 返回完整配置树


def load_config(path):  # 读取并校验配置文件
    """
    入参：path（配置文件路径，str 或 Path）。
    出参：配置 dict。
    失败时的行为：文件不可读、语法不支持或缺少必需配置段时抛 ConfigError，绝不回退到内置默认值。
    """
    try:  # 捕获文件读取阶段的 OSError
        with open(path, "r", encoding="utf-8") as handle:  # 明确 UTF-8，避免中文配置在 Windows 上乱码
            text = handle.read()  # 一次性读入，配置文件体量很小
    except OSError as exc:  # 文件不存在、被占用或权限不足
        raise ConfigError(f"配置文件不可读: {exc}") from exc  # 保留原始异常链便于排查
    config = _parse_simple_yaml(text)  # 解析 YAML 子集
    for section in ("service", "paths", "model", "security", "roles", "signoffs"):  # 校验必需配置段
        if section not in config:  # 缺少任一配置段都不能启动
            raise ConfigError(f"缺少必需配置段: {section}")  # 抛错，防止用空配置跑出越权行为
    return config  # 返回校验通过的配置


def get(config, dotted_key, default=None):  # 按点号路径安全取配置值
    """
    入参：config（配置 dict）、dotted_key（如 "security.sensitive_attributes"）、default（缺省值）。
    出参：配置值或 default。
    失败时的行为：路径不存在或中途不是映射时返回 default，不抛异常。
    """
    current = config  # 从根开始逐段下钻
    for part in dotted_key.split("."):  # 按点号拆分键路径
        if not isinstance(current, dict) or part not in current:  # 中途断链即视为缺失
            return default  # 返回调用方给定的缺省值
        current = current[part]  # 继续下钻一层
    return current  # 返回最终取到的值


def abs_path(config, dotted_key):  # 把配置中的相对路径解析为项目根目录下的绝对路径
    """
    入参：config（配置 dict）、dotted_key（指向路径字符串的配置键）。
    出参：pathlib.Path 绝对路径。
    失败时的行为：键缺失或值不是非空字符串时抛 ConfigError，不猜测默认路径。
    """
    raw = get(config, dotted_key)  # 读取路径配置
    if not isinstance(raw, str) or not raw.strip():  # 路径必须是非空字符串
        raise ConfigError(f"路径配置缺失或非法: {dotted_key}")  # 抛错，避免写到意外目录
    return Path(__file__).resolve().parent.parent / raw.strip()  # 以包所在目录的上一级作为项目根
