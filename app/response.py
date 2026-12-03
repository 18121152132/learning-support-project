"""统一返回结构模块：所有对外接口只能返回 {"ok": bool, "data": ..., "error": {...}}。"""  # 模块说明：契约由本模块唯一定义
# 只依赖标准库，错误码与错误消息由调用方传入，不在此处硬编码业务文案


def ok(data):  # 构造成功返回
    """
    入参：data（任意可序列化对象，业务结果）。
    出参：统一结构 dict，ok=True、data=业务结果、error=None。
    失败时的行为：不校验 data 内容；序列化失败由接口层转成 INVALID_RESPONSE 错误结构。
    """
    return {"ok": True, "data": data, "error": None}  # 成功时 error 固定为 None，结构与失败保持一致


def fail(code, msg):  # 构造失败返回
    """
    入参：code（错误码字符串）、msg（可直接展示的错误消息）。
    出参：统一结构 dict，ok=False、data=None、error={"code": str, "msg": str}。
    失败时的行为：不抛异常；把 code/msg 强制转字符串，保证结构永远合法。
    """
    return {"ok": False, "data": None, "error": {"code": str(code), "msg": str(msg)}}  # 错误体恒定含 code 与 msg


def is_ok(result):  # 判断统一结构是否成功
    """
    入参：result（统一结构 dict）。
    出参：bool。
    失败时的行为：结构不合法时返回 False，按失败处理，不抛异常。
    """
    return isinstance(result, dict) and result.get("ok") is True  # 严格判断布尔真，避免把字符串当成功


def data_of(result):  # 取出成功结构里的业务数据
    """
    入参：result（统一结构 dict）。
    出参：data 字段值；失败或结构非法时返回 None。
    失败时的行为：返回 None，不抛异常，便于编排层用同一套判断。
    """
    return result.get("data") if isinstance(result, dict) else None  # 非字典输入安全降级


def error_of(result):  # 取出失败结构里的错误信息
    """
    入参：result（统一结构 dict）。
    出参：error 字段值 dict 或 None。
    失败时的行为：结构非法或成功时返回 None。
    """
    return result.get("error") if isinstance(result, dict) else None  # 非字典输入安全降级


def wrap_exception(exc, code="INTERNAL_ERROR"):  # 把未预期异常收口为统一结构
    """
    入参：exc（异常对象）、code（可指定的错误码，默认 INTERNAL_ERROR）。
    出参：失败结构 dict。
    失败时的行为：本身不抛异常；异常文本写入 msg，避免把堆栈泄漏给调用方。
    """
    return fail(code, f"{type(exc).__name__}: {exc}")  # 只暴露异常类型与文本，便于定位又不泄漏内部路径
