# EnterpriseMind 内网发布与回滚手册

## 部署条件

推荐单台 Linux 试点机，Docker Engine 与 Compose v2、可信域名与 TLS 证书、可持久化且加密的数据库卷、独立备份位置、age 和具备审批权限的责任人。网关只向企业内网开放。应用仅允许访问批准的千问 API 域名，外联限制必须由宿主机或企业出口实施。Compose 将数据库和入库进程放在内部网络，但普通 Docker 网络本身不能限制所有目的域名。

生产使用 PostgreSQL 16 加 pgvector，SQLite 模式仅供本机开发。初始化容器使用迁移账号，业务容器使用 em_app。审计表只授予业务角色追加和读取权限。服务账号仍有数据库级资料访问能力，库级阅读权限由应用实现。不要把敏感数据放入公共仓库、演示库或公共 CI。

## 第一次安装

1. 检出通过验证的提交。将 .env.example 复制为 .env，限制为仅部署账号可读。分别生成三个不同的随机十六进制字符串，建议每个 32 字节。分别配置 DB_OWNER_PASSWORD、APP_DB_PASSWORD、ADMIN_PASSWORD。数据库连接串只接受已正确编码的密码，优先用十六进制。DASHSCOPE_API_KEY 可留空。密钥变化必须协调数据库角色密码更新，已有卷不会重新执行初始化脚本。
2. 在 deploy/tls 下放置 fullchain.pem、privkey.pem，确保证书对应服务域名。把企业签发证书与私钥留在部署机。构建时不要向 Docker 传递任何密钥作为 build-arg。
3. 在联网构建机准备 Python 3.12 和 python-dotenv，运行 scripts/download_model.py。把已验证的 models/bge-small-zh-v1.5 目录放入目标机仓库根目录，确保容器 UID 10001 可读。下载源是 [Xenova 的 BGE ONNX 转换](https://huggingface.co/Xenova/bge-small-zh-v1.5)，编码器摘要和版本已写入脚本。
4. 记录发布提交、镜像摘要与模型摘要。以实际版本号作为 RELEASE。若通过内网镜像仓库分发，先导入镜像并核对摘要。

```bash
export RELEASE=$(git rev-parse --short HEAD)
docker compose config -q
docker compose build api
docker compose up -d --no-build
docker compose ps -a
docker compose logs --tail 60 migrate api worker
```

迁移容器完成后应以 0 退出。API 就绪后网关启动。使用公司 CA 从终端访问 /health/ready，验证 ok 为 true 且 encoder 为 bge。不得为解决证书错误关闭校验。切换上线前验证账号、授权、新建文档、发布、问答、引用、撤权、断网和恢复。

## 千问试点

1. 在平台核实地域和模型授权，按[千问指南](operations.md)配置服务端凭据。独立的 scripts/smoke_qwen.py --send 只支持北京，调用一次真实 API，使用合成资料。保留状态与 token 数，不留密钥和请求头。
2. 在系统管理中为合成试点库启用云端，填写批准依据。对已获准外发的版本取消“仅限内网”后上传并发布。选择该库单独问答，检查执行记录、引用、平台调用统计。混选受限库后重复，平台调用次数必须不变。
3. 用户可读和允许外发分别控制。系统会拦截部分敏感标志并遮蔽邮箱、IP 和长数字，规则不能识别所有个人信息或商业秘密。真实资料必须由企业自行审批和分类。临时停止云端时关闭库策略，必要时撤销平台密钥并重建 API 容器。
4. DAILY_CALL_LIMIT 按 UTC 日统计请求次数，重试也计入。该限制无法替代金额预算。平台侧另设额度、用量告警和受限权限。取消会丢弃尚未完成的回答，已发往平台的请求仍可能产生费用。

## 备份与恢复

原文、片段、引用、授权及会话都在同一个数据库中。模型文件与 TLS、密钥和镜像清单另行保管。按企业要求配置加密磁盘及独立备份介质，部署账号需要备份目录写入权限。禁止将密钥与备份存放在一起。

```bash
export AGE_RECIPIENT="$(age-keygen -y /secure/backup-identity)"
sh deploy/backup.sh
export AGE_IDENTITY=/secure/backup-identity
sh deploy/restore-check.sh backups/enterprise-YYYYMMDDTHHMMSSZ.dump.age
```

脚本按 UTC 生成文件名，恢复时使用上一步的实际路径。备份包含 SHA-256 校验文件。恢复脚本只创建新的 verify_ 时间戳库，校验有效版本指针与原文摘要，不覆盖业务库。演练库仍含业务数据，必须限制访问并由 DBA 按规定销毁。切换到恢复库前需重新授予应用角色权限、废止旧会话、核对恢复点之后的删除和权限撤销记录，并以隔离的 API 实例验证问答。不应把恢复演练库直接暴露给用户。

建议每日备份、每月演练，备份同步到独立存储。保留期和恢复目标需由企业确认。仓库提供脚本，日程、异地同步、日志集中采集及告警接收人由部署环境配置。

## 升级和故障处置

- 发布前冻结写入并验证备份，记录原镜像及数据库版本。发布后先放行试点部门。观察 429、认证失败、检索命中、任务堆积及模型错误。系统管理可看 UTC 日用量和最近 150 条操作。基础设施需另监测容器状态、CPU、存储、证书到期与 worker 存活。
- 应用版本回退仅在数据库兼容时使用。切回原 RELEASE，确认镜像存在，然后运行 docker compose up -d --no-build --force-recreate api worker gateway。数据库不兼容时停止写入，在独立实例恢复并核验后切流。不要删除数据卷。
- 无依据时提示补充资料。模型不可用时回退至授权原文。权限或数据库不可用时拒绝查询。如发现疑似泄露，立即停止外发、封存审计、轮换凭据并由责任人开展调查。
- 初始管理员使用 ADMIN_PASSWORD 初始化一次。登录后点击头像旁账号更改密码，所有原会话将失效。Compose 环境密钥仅适合受控单机，能操作 Docker 的用户也能读取环境变量。扩大使用范围前接入企业密钥托管服务。
