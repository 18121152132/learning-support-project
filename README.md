# 学习支持与辅导协作智能体系统

## 项目简介

面向学习者的学习支持协作系统，提供 **智能问答、我的求助、学习知识库** 三块服务；工作人员端可人工回复求助并推进处理状态。

- 选题方向：学习支持与辅导协作
- 技术栈：FastAPI + Python 3.11+ + 原生 HTML/CSS/JS + harness 回放壳（用户指定，不替换）
- 存储：JSON 文件原子写入 + 进程内锁，零数据库、零外部中间件
- 认证：手机号 + 密码（PBKDF2-HMAC-SHA256 加盐哈希）、HMAC 签名会话 + HttpOnly Cookie、手机号脱敏
- 面向顾客：页面不显示代码、接口路径与系统内部信息；统一响应结构 `{"ok": bool, "data": ..., "error": {"code","msg"}}`

## 运行步骤

```bash
# 1. Python 3.11+
python -V

# 2. 安装依赖
python -m pip install -r requirements.txt

# 3. 初始化账号（首次运行自动创建 data/state 与 accounts.json）
python scripts/init_accounts.py

# 4. 启动服务
python server.py

# 5. 浏览器打开
# http://127.0.0.1:8765/
```

线上部署时平台注入 `PORT` 环境变量，服务自动绑定 `0.0.0.0`。配置文件为项目根 `config.yaml`，可用 `LSA_CONFIG` 指定其他路径。

使用流程：首页 → 立即注册（手机号 + 大于 6 位密码）→ 登录 → 工作台（智能问答 / 我的求助 / 知识库）。管理员登录后多出「用户管理」，可查看全部求助、人工回复、推进状态。

## 依赖清单

| 依赖 | 版本 | 用途 |
| --- | --- | --- |
| Python | ≥ 3.11 | 运行时（启动时校验，低于版本直接拒启） |
| fastapi | ≥ 0.110, < 1.0 | Web 框架 |
| uvicorn | ≥ 0.27, < 1.0 | ASGI 服务器 |

其余模块（配置解析、JSON 原子存储、密码哈希、会话签名、审计链、RAG 检索、harness 回放）全部使用 Python 标准库。前端为零构建的原生 HTML/CSS/JS。

大模型通道为可选项：未配置时自动走「已审定 FAQ → 学习知识库 → 明确兜底」，不依赖任何外部服务。

## 部署地址

- 线上体验：https://learning-support-agent.app.workbuddy.host/?sharecode=QMWX2K5PS2
- 源码仓库：https://github.com/18121152132/learning-support-project
- 站内说明页：`/about`（项目简介、运行步骤、依赖清单、部署地址、测试方法、已知局限六件套）

分享链接由 WorkBuddy 平台提供，带 `sharecode` 可正常打开；去掉分享码时平台可能返回访问受限提示。

## 测试方法

```bash
python scripts/verify.py            # 主流程与红线回归
python scripts/verify_auth.py       # 注册登录、求助持久化、账户隔离、管理员权限
python scripts/verify_library.py    # 学习知识库检索、详情、外链（20 项）
python scripts/verify_stage1.py     # 阶段一校验
python scripts/verify_stage2.py     # 阶段二校验
python -m harness                  # 隔离回放 + 红线门禁
```
前端脚本语法用 `node --check` 校验（先从 `web/index.html` 提取 `<script>` 内容）。自测报告不通过项以一次性端到端 HTTP 脚本复测，结果随交付说明给出。

另可用真实 uvicorn 服务 + `http.client` 做端到端 HTTP 验证（见 `scripts/verify_auth.py` 的启动方式）。

## 已知局限

1. **线上默认离线、本机已验证真实模型调用**：`llm_qa.enabled=false` 时回答来自已审定 FAQ 与本地 30 篇学习知识库，`engine` 如实标注为 `faq` / `library` / `no_evidence` / `out_of_scope` / `guard`，`model_invoked=false`；每次问答写脱敏日志到 `data/state/qa_calls.jsonl`。模型通道支持 `openai`（兼容 chat/completions）与 `ollama`（原生 `/api/chat`，自动关闭思考以保证正文非空）两种 provider，可用环境变量注入：`LSA_QA_ENABLED` / `LSA_QA_PROVIDER` / `LSA_QA_BASE_URL` / `LSA_QA_MODEL` / `LSA_QA_API_KEY` / `LSA_QA_API_KEY_REQUIRED` / `LSA_QA_TIMEOUT`。本机 Ollama `qwen3.5:4b` 已真实调用并留证，见 `docs/模型调用证据.md`；线上沙箱访问不到测试机 `127.0.0.1`，故线上默认离线，如需线上真实调用请注入公网可达的云端 API。管理员可在「用户管理 → 问答通道状态」查看生效配置与最近调用记录。
2. 知识库只覆盖通用学习方法与流程，不包含具体学校的实时信息（馆舍开放时间、收费标准等），资料外问题会明确兜底。
3. 系统不含真实学生行为数据，不对任何个人做评价、打分或定性。
4. 演示级账号与会话基于本机文件存储，未接组织统一认证与并发数据库。
5. 外部网页由第三方网站提供，点开后会离开本系统（仅做跳转，不在服务端抓取）。

## 服务红线

- 不自动联系学生：任何联系必须由工作人员人工确认。
- 不评分、不定性：敏感属性不用于判断，模型输出另做文本级红线扫描。
- 不编造：资料里没有依据时如实说明，不拼接弱相关内容凑答案。
- 求助状态只能由工作人员人工推进，系统不自动替用户做决定。
- 知识库与规则文本不构成任何个人的行为证据。

## 本轮修复（对应自测报告 D1–D9）

| 缺陷 | 修复 |
| --- | --- |
| D1 智能问答答非所问 | 问答接入 30 篇学习知识库，按文章标题/摘要/段落/建议结构化作答，并给出依据标注 |
| D2 未检出大模型调用 | 模型通道支持 `openai` / `ollama` 两种 provider 与环境变量注入；本机 Ollama `qwen3.5:4b` 已真实调用（3296 / 2181 ms，含 token 用量与换问法对比），红线 system 与输出审查保留，日志与配置说明见 `docs/模型调用证据.md`；线上默认离线并如实标注 `model_invoked=false` |
| D3 资料外问题不兜底 | 强命中门槛 + 事实型问题与超范围问题明确兜底，不再拼接内部流程片段 |
| D4 近义问法失效 | FAQ 增加 `aliases`，用中文二元切分相似度匹配近义表述 |
| D5 无人工处理端 | 新增工作人员回复接口与前端处理表单，状态可推进 待回复 → 处理中 → 已回复 / 已关闭，回复对提交者可见 |
| D6 无 README / 文档入口 | 新增本 README 与站内 `/about` 说明页；落地页、登录页、控制台导航与页头均有入口 |
| D7 空输入无反馈 | 发送按钮随输入置灰，空输入点击给出明确提示 |
| D8 错误路径裸 JSON | 浏览器访问 404 返回友好页面并可返回首页；接口调用仍保持统一 JSON 契约 |
| D9 回答重复冗长 | 移除弱相关片段拼接，答案按行去重 |

另修复 `scripts/init_accounts.py` 首次运行报 `FileNotFoundError` 的问题。
