# 学习支持与辅导协作智能体 · 本次工作成果

## 线上地址
https://learning-support-agent.app.workbuddy.host/?sharecode=QMWX2K5PS2

> 必须带 `?sharecode=QMWX2K5PS2`，去掉会返回「链接不完整」。

## 技术栈
FastAPI + Python 3.11+ + 自研 Harness 回放壳；零外部中间件；本地知识图谱 / RAG / LLM Wiki；六角色 RBAC + SaaS 多租户；HMAC 签名会话 + HttpOnly Cookie；原生 HTML/CSS/JS 三页面。所有响应统一为 `{ok, data, error}`。

## 本次版本内容（整体替换上一版）
- `web/landing.html`：落地页，面向使用者，不展示代码、接口路径与系统内部信息。
- `web/login.html`：注册 / 登录页。手机号为账号，密码需大于 6 位；账号密码不匹配、重复注册均有明确提示；不提供演示账号。
- `web/index.html`：单文件控制台（原生 HTML/CSS/JS，零框架零外部依赖）。按模块组织动作，顶部切换操作人与岗位；统一动作代理，页面不暴露内部接口路径；删除所有「处理结果」框，改用轻提示与详情弹窗。
- `app/auth.py`：注册、登录、退出、会话校验；PBKDF2-HMAC-SHA256 加盐哈希，手机号脱敏；会话内 `account_key` 用于数据归属隔离，不落明文手机号；双层角色 `user/admin`。
- `app/help_requests.py` + `app/api.py` 相关接口：**我的求助**有可提交入口，内容 2–1000 字并持久化（JSON 原子写入）；刷新/重进后仍在。普通用户只见自己的求助，管理员可查看全部完整内容；越权访问被拒绝。
- `app/learning_library.py` + `data/knowledge/library.json`：**学习知识库** 30 篇、7 分类，支持关键词加权检索、分类筛选、详情阅读、相关阅读；文章内可跳转百度/必应/中国知网等外部网页（`target="_blank" rel="noopener noreferrer"`）。
- `app/qa.py` + `data/knowledge/faq.json` + `data/prompts/qa_system.txt`：智能问答，命中「给学生打分/定性」类问法直接拒答；未配置密钥时降级为已审定 FAQ + 本地知识库检索。
- `技术方案/app/api.py`、`技术方案/web/index.html`：与运行版本同步的核心源码快照。
- `README.md`：同步到本次版本的功能、运行与验证说明。

## 业务红线（仍然生效）
只提示不自动执行；联系学生须人工确认且本人执行；知识库/RAG/问答仅作规则解释上下文，不构成行为证据；不自动联系学生、不自动评分/定性；越权拦截留痕；停止条件暂停试点；审计链可重建。

## 验证结果
- `python -m compileall -q app harness scripts server.py`：通过
- `scripts/verify.py`：63 项全过
- `scripts/verify_auth.py`：37 项全过（注册登录、求助持久化、账户隔离、管理员全量、越权拒绝）
- `scripts/verify_library.py`：20 项全过（检索排序、分类过滤、详情、外链白名单、门禁）
- `scripts/verify_stage1.py` / `verify_stage2.py`：通过
- `scripts/verify_harness.py` / `python -m harness --list`：20 条用例回放通过
- 前端脚本 `node --check`：通过
- 求助与知识库接口端到端实测：通过
- 线上复验：三次成功发布至同一分享链接

## 使用
打开线上地址进入落地页，注册或登录后进入控制台。在「提交求助」填写分类与内容并点「提交」；点「我的求助」的「查看」才展开本人求助记录（内容持久保存）；进入「知识库」可按关键词或分类查阅学习资料，并可跳转站外网页。管理员在管理入口可查看全部求助内容。
