"""认证模块验证：覆盖注册、弱密码提示、登录失败提示、会话校验与脱敏留痕。"""  # 模块说明：注册测试用临时账号文件副本，不污染真实账号
import copy  # 深拷贝配置，避免改动真实路径
import json  # 序列化结果检查回传是否含明文手机号
import shutil  # 复制账号文件到临时目录
import sys  # 把项目根加入模块搜索路径
import tempfile  # 临时目录
from pathlib import Path  # 路径处理

ROOT = Path(__file__).resolve().parent.parent  # 项目根目录
sys.path.insert(0, str(ROOT))  # 直接运行脚本时也能导入 app 包

from app.auth import AuthService, mask_phone  # 被测认证模块
from app.config_loader import load_config  # 配置加载
from app.help_requests import HelpRequestService  # 被测求助模块
from app.response import is_ok  # 统一结构判断

PASS = "Demo" + chr(64) + "2026"  # 演示口令，避免明文出现在命令行
config = load_config(str(ROOT / "config.yaml"))  # 加载配置
auth = AuthService(config)  # 真实账号的认证服务
checks = []  # 检查结果


def check(name, cond):  # 记录一条断言
    """
    入参：name（用例名）、cond（bool 结果）。
    出参：无。
    失败时的行为：不中断，累积失败项后由退出码体现。
    """
    checks.append((name, bool(cond)))  # 记录
    print(("[PASS] " if cond else "[FAIL] ") + name)  # 输出


check("手机号脱敏", mask_phone("13800000001") == "138****0001")  # 脱敏正确
weak = auth.validate_password("12345")  # 5 位弱密码
check("密码少于7位被拒", (not is_ok(weak)) and weak["error"]["code"] == "AUTH_WEAK_PASSWORD")  # 弱密码提示
check("弱密码提示含位数", "大于 6 位" in weak["error"]["msg"] and "5" in weak["error"]["msg"])  # 提示说明大于6位并含当前位数
check("强密码通过", is_ok(auth.validate_password(PASS)))  # 强密码通过

good = auth.login("13800000002", PASS)  # 正确登录
check("正确账号密码登录成功", is_ok(good))  # 成功
bad = auth.login("13800000002", "wrongpassword")  # 错误密码
check("账号密码不匹配登录失败", (not is_ok(bad)) and bad["error"]["code"] == "AUTH_BAD_CREDENTIALS")  # 失败提示
check("登录失败文案含密码错误", "密码" in bad["error"]["msg"])  # 明确提示
unknown = auth.login("13700009998", PASS)  # 未注册手机号（避开管理员号 13900000000）
check("未注册手机号登录失败", (not is_ok(unknown)) and unknown["error"]["code"] == "AUTH_BAD_CREDENTIALS")  # 不枚举账号

if is_ok(good):  # 会话相关断言
    token = good["data"]["token"]  # 取 token
    me = auth.verify(token)  # 校验
    check("会话校验通过且身份正确", is_ok(me) and me["data"]["actor"] == "林亦舟")  # 身份正确
    check("伪造会话被拒", not is_ok(auth.verify(token + "x")))  # 防篡改
    check("空会话被拒", not is_ok(auth.verify("")))  # 空会话

with tempfile.TemporaryDirectory() as td:  # 临时目录做注册测试
    tmp_acc = Path(td) / "accounts.json"  # 临时账号文件
    shutil.copy(ROOT / "data" / "state" / "accounts.json", tmp_acc)  # 复制真实账号作为初始状态
    tmp_cfg = copy.deepcopy(config)  # 复制配置
    tmp_cfg["paths"]["accounts_store"] = str(tmp_acc)  # 覆盖为绝对路径，pathlib 会直接采用
    reg = AuthService(tmp_cfg)  # 临时认证服务

    weak_reg = reg.register("13700000001", "12345", "12345")  # 弱密码注册
    check("注册时弱密码被拒", (not is_ok(weak_reg)) and weak_reg["error"]["code"] == "AUTH_WEAK_PASSWORD")  # 弱密码
    mismatch = reg.register("13700000001", PASS, "different")  # 两次不一致
    check("注册两次密码不一致被拒", (not is_ok(mismatch)) and mismatch["error"]["code"] == "AUTH_PASSWORD_MISMATCH")  # 不一致
    dup = reg.register("13800000002", PASS, PASS)  # 重复手机号
    check("注册重复手机号被拒", (not is_ok(dup)) and dup["error"]["code"] == "AUTH_PHONE_EXISTS")  # 重复
    new_user = reg.register("13700000001", PASS, PASS, "测试用户")  # 正常注册
    check("新手机号注册成功", is_ok(new_user))  # 成功
    check("新账号默认最小权限岗位", is_ok(new_user) and new_user["data"]["role"] == "叶书")  # 只读岗位
    after = reg.login("13700000001", PASS)  # 新账号登录
    check("新注册账号可登录", is_ok(after))  # 可登录
    raw = tmp_acc.read_text(encoding="utf-8")  # 读取临时账号文件
    check("账号文件无明文密码", PASS not in raw)  # 密码不落盘
    check("手机号仅脱敏回传", is_ok(new_user) and "13700000001" not in json.dumps(new_user["data"], ensure_ascii=False))  # 回传不含完整手机号
    check("新注册账号为普通用户", is_ok(new_user) and new_user["data"].get("user_type") == "user")  # 注册无法自我提权为管理员

# 双层角色：管理员 vs 普通用户
admin_pw = "Admin" + chr(64) + "2026"  # 管理员初始口令，避免明文出现在脚本
admin = auth.login("13900000000", admin_pw)  # 管理员登录
check("管理员登录成功", is_ok(admin))  # 成功
check("管理员账户类型正确", is_ok(admin) and admin["data"].get("user_type") == "admin")  # 类型 admin
if is_ok(admin):  # 登录成功才校验会话
    admin_sess = auth.verify(admin["data"]["token"])  # 校验会话
    check("管理员会话携带类型", is_ok(admin_sess) and admin_sess["data"].get("user_type") == "admin")  # 会话带 admin
    lst = auth.list_users(admin_sess["data"])  # 管理员列用户
    check("管理员可查看所有用户", is_ok(lst) and lst["data"]["total"] >= 7)  # 至少 7 个账号
    check("用户列表手机号脱敏", is_ok(lst) and "13800000002" not in json.dumps(lst["data"], ensure_ascii=False))  # 无明文手机号
    req = auth.user_requests(admin_sess["data"], "林亦舟")  # 查看指定用户
    check("管理员可查看用户求助概况", is_ok(req) and req["data"].get("name") == "林亦舟")  # 查询成功
    req_bad = auth.user_requests(admin_sess["data"], "不存在的人")  # 非法姓名
    check("非法用户查询被拒", not is_ok(req_bad))  # 拒绝任意姓名
# 普通用户不得访问管理接口
normal = auth.login("13800000002", PASS)  # 普通用户登录
if is_ok(normal):  # 登录成功
    normal_sess = auth.verify(normal["data"]["token"])  # 校验会话
    check("普通用户类型正确", normal_sess["data"].get("user_type") == "user")  # 类型 user
    denied = auth.list_users(normal_sess["data"])  # 越权访问
    check("普通用户访问管理列表被拒", not is_ok(denied) and denied["error"]["code"] == "FORBIDDEN")  # 拒绝并留痕
    denied2 = auth.user_requests(normal_sess["data"], "林亦舟")  # 越权查看
    check("普通用户查看他人求助被拒", not is_ok(denied2))  # 拒绝

# 求助入口与内容保存：临时文件验证，不污染真实求助记录
with tempfile.TemporaryDirectory() as td:  # 临时目录做求助持久化测试
    tmp_cfg = copy.deepcopy(config)  # 复制配置
    tmp_cfg["paths"]["help_requests_store"] = str(Path(td) / "help_requests.json")  # 覆盖求助文件路径
    help_svc = HelpRequestService(tmp_cfg)  # 临时求助服务
    content = "我想了解如何申请学习辅导，第二周提交作业后一直没有收到反馈。"  # 完整求助内容
    submitted = help_svc.submit(normal_sess["data"], content, "课程答疑")  # 普通用户提交
    check("用户可提交求助", is_ok(submitted))  # 提交成功
    check("提交返回含状态与编号", is_ok(submitted) and submitted["data"].get("status") == "待回复" and bool(submitted["data"].get("id")))  # 可见字段完整
    mine = help_svc.my_requests(normal_sess["data"])  # 本人查看
    check("本人可见完整求助内容", is_ok(mine) and any(r.get("content") == content for r in mine["data"]["items"]))  # 内容未截断
    reloaded = HelpRequestService(tmp_cfg)  # 新实例模拟刷新/重启后读取
    mine2 = reloaded.my_requests(normal_sess["data"])  # 再次查看
    check("刷新后求助内容仍在", is_ok(mine2) and mine2["data"]["total"] == 1)  # 持久化成功
    other_login = auth.login("13800000001", PASS)  # 另一普通用户
    if is_ok(other_login):  # 登录成功
        other_sess = auth.verify(other_login["data"]["token"])  # 校验会话
        other_mine = reloaded.my_requests(other_sess["data"])  # 查看自己的求助
        check("他人看不到我的求助内容", is_ok(other_mine) and other_mine["data"]["total"] == 0)  # 账户隔离
    if is_ok(admin):  # 管理员已有会话
        all_req = reloaded.admin_requests(admin_sess["data"])  # 管理员查看全部
        check("管理员可查看全部求助内容", is_ok(all_req) and any(r.get("content") == content for r in all_req["data"]["items"]))  # 内容可见
        denied3 = reloaded.admin_requests(normal_sess["data"])  # 普通用户越权
        check("普通用户查看全部求助被拒", (not is_ok(denied3)) and denied3["error"]["code"] == "FORBIDDEN")  # 拒绝

failed = [n for n, ok in checks if not ok]  # 汇总失败项
print(f"AUTH CHECKS: {len(checks) - len(failed)}/{len(checks)} passed")  # 输出统计
if failed:  # 有失败
    raise SystemExit(1)  # 失败退出码
