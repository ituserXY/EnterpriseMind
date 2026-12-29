# 接口与数据设计

[返回开发方案](development-plan.md) · 本页保留最初目标契约。当前字段和接口见 [OpenAPI 导出](openapi.json)，实现差异见[验证记录](verification.md)。

## 业务表和约束

主键使用 UUID，时间统一存 UTC，界面按用户时区显示。所有权限判断由服务端执行。表内 ID 仅用于定位记录。

| 表 | 核心字段 | 约束和索引 |
| --- | --- | --- |
| users、departments、memberships | login、status、user_id、department_id | login 唯一，成员关系联合唯一 |
| sessions | token_hash、user_id、expires_at、revoked_at | 只存令牌摘要，按到期时间清理 |
| knowledge_bases、grants | kb_id、subject_type、subject_id、permission、revision、cloud_allowed | 用户或部门授权，read 与 manage 分离 |
| documents | kb_id、code、title、active_version_id | 库内编号唯一，当前版本须属于同一文档 |
| versions | document_id、label、sha256、object_key、local_only、status、published_at | 文档与版本号唯一，部分唯一索引限制单个已发布版本 |
| chunks | version_id、generation、seq、heading、page、body、terms、embedding | 版本与代次及序号唯一，terms 用 GIN，向量初始为 vector(512) |
| jobs | version_id、state、attempts、lease_until、worker_id、error_code | 状态与租约索引，超时可回收 |
| conversations、messages | owner_id、conversation_id、role、content、client_request_id、status | 会话内用户请求 ID 唯一，按会话和时间分页 |
| citations | message_id、chunk_id、version_id、ordinal、span | 同一消息内引用序号唯一，保留来源关系 |
| runs、tool_events | request_id、provider、model、usage、state、tool、elapsed_ms、error | 记录输入输出 token、重试和平台请求号，禁存密钥、请求头和提示词 |
| feedback、drafts | owner_id、kb_id、message_id、reason、state、expires_at | 草稿仅本人确认，正式记录关联唯一草稿 |
| audit_events、idempotency_keys | actor_id、operation、resource_id、request_id、result、created_at | 审计仅追加。用户、操作、幂等键联合唯一，存请求摘要 |

数据库运行账号无迁移权限。管理接口与普通接口共用授权服务。检索 SQL 使用绑定参数，将授权库、当前版本和索引代次作为查询条件。后台工作进程仅能领取指定类型任务。管理员访问反馈正文时再次验证所有涉及的来源权限，无法核验则遮蔽。

## HTTP 契约

前缀为 /api/v1。浏览器使用同源 HttpOnly、Secure、SameSite 会话 Cookie，写请求附 CSRF 令牌。开发环境使用本地 HTTPS。生产优先接企业 OIDC，本地测试账号用 Argon2id 哈希，不预置公共密码。分页使用 cursor 和 limit，默认 20，最大 100。

| 方法与路径 | 关键入参 | 成功结果 |
| --- | --- | --- |
| POST /sessions，DELETE /sessions/current | 账号凭据或当前 Cookie | 200 当前身份，退出返回 204 |
| GET /me，GET /knowledge-bases | 当前身份 | 200 身份与有效库列表 |
| POST /knowledge-bases | name、code | 201 新库，系统管理员可用 |
| PUT /knowledge-bases/{id}/grants | revision、授权集合 | 200 递增修订号并撤销失效访问 |
| POST /knowledge-bases/{id}/documents | code、title | 201 文档 ID |
| POST /documents/{id}/versions | multipart 文件、label、幂等键 | 202 version_id 和 job_id |
| GET /jobs/{id}，POST /jobs/{id}/retry | 任务 ID | 200 进度或 202 重试任务 |
| GET /documents/{id}/versions | 文档 ID | 200 可管理的版本列表 |
| GET /versions/{id}/preview | 页码或章节 | 200 受控预览，草稿仅限对应管理员 |
| POST /versions/{id}/publish，POST /versions/{id}/withdraw | expected_active_id、reason | 200 当前版本及修订号，过期操作返回 409 |
| POST /conversations，GET /conversations | 标题、库范围或游标 | 201 新会话或 200 本人会话列表 |
| GET /conversations/{id}/messages，DELETE /conversations/{id} | 会话 ID | 200 可见消息或 204 删除 |
| POST /conversations/{id}/runs | question、kb_ids、client_request_id | 202 run_id 与事件地址 |
| GET /runs/{id}/events，POST /runs/{id}/cancel | Last-Event-ID 或 run_id | 200 SSE 事件或 202 已请求取消 |
| GET /citations/{id} | 引用 ID | 200 授权原文和定位，停用版本标记过期 |
| POST /feedback/drafts，POST /feedback/drafts/{id}/confirm | 来源、备注或确认凭据 | 201 草稿或正式反馈 |
| GET /feedback，PATCH /feedback/{id} | 状态、处理说明 | 200 有权限的列表或更新结果 |
| GET /admin/audit | 时间、操作、请求 ID | 200 审计分页，仅限授权人员 |

### 问答示例

创建运行时由前端生成唯一请求号。以下 ID 是虚构样例。

```json
{
  "question": "普通员工去上海出差，住宿费用上限是多少？",
  "kb_ids": ["5f676d39-4a81-43d8-a877-847ba71d7610"],
  "client_request_id": "8ad19289-419f-41c6-ae24-fcf47ac0bc2a"
}
```

SSE 事件依次为 queued、retrieving、generating、verified_part、done。需要补问时返回 clarification 和 done。异常时以 error 或 cancelled 结束，连接断开后可通过事件序号恢复，不能重复启动推理。每次读取时核对身份和运行归属。

```text
id: 4
event: verified_part
data: {"text":"上海住宿上限为每人每晚500元。[1]","citations":[{"ordinal":1,"title":"差旅标准","version":"V2","page":6,"id":"46aaadbe-4527-46a5-802c-533de13de5a7"}]}

id: 5
event: done
data: {"status":"answered","citation_count":1}
```

引用由服务器组装，前端不得把模型生成的任意链接当作原文。回答状态区分 answered、partial、need_clarification、no_evidence 和 conflict。无证据属于业务结果，不能掩盖数据库或模型不可用。

## 千问 AI 平台接口

仅后端向配置的 Base URL 追加 /chat/completions 并发送 POST。后端注入 Bearer 凭据和模型名，浏览器不能指定平台地址、密钥或模型。按 choices[0].message.content 提取文本，工具调用单独校验，usage 缺失时记为未知。浏览器继续使用应用的 SSE 接口。

PATCH /knowledge-bases/{id}/cloud-policy 仅允许系统管理员提交 revision、cloud_allowed 和审批依据。默认关闭，变更写审计并使策略缓存失效。平台鉴权失败映射为应用 503，用户无需重新登录。限流按[运维方案](operations.md)处理。

## 失败和并发处理

- 401 需要重新登录，403 操作无权，404 不存在或需隐藏的资源，409 版本冲突或幂等键内容不同，413 文件过大，422 内容不支持，429 队列满，503 推理服务不可用，504 执行超时。错误体只包含 code、message、request_id、retryable。
- 任务领取使用短事务及 FOR UPDATE SKIP LOCKED。领取后周期续租，租约到期可回收，旧进程提交结果时再次核对租约归属。临时失败最多重试两次，格式错误要求换文件。
- 相同用户重试同一请求得到原运行 ID。反馈确认绑定用户、草稿摘要和到期时间，修改后必须重新确认。确认事务同时消费凭据及写入反馈，双击只产生一条记录。
- 会话删除立即停止运行并禁止读取，后台按保留策略物理清除。文档权限撤销时隐藏整条受影响回答及其衍生摘要，断开相关事件流。历史版本失效时只显示过期标记和重新提问入口。
