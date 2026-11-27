# Astro Workbench 4.0 Local MVP

独立于旧原型的新工程，当前实现：

- 用户登录、管理员账号管理、首次登录强制改密；
- 星系源数据上传与 source version 管理；
- 数据列表和完整拟合历史；
- 单目标/批量目标统一的 `fit_task`；
- 对接现有 `communication_service /api/local-fit-requests`；
- 后端生成 `node_id`，并在逐轮 callback 中分配下一节点；
- 批量任务结果审核、Accept/Refine、人工切换历史节点；
- 每个根 `fit_task` 共用一条持久化审核对话；进入审核时预热完整任务上下文；
- 对话上下文包含任务内全部节点的非 FITS 输入/输出文件，FITS 仍由 source version 统一引用；
- 审核对话通过 Claude CLI 复用 communication service 的 GLM 网关配置；
- Refine 目标可从审核页单独重拟合，也可从拟合记录页批量重拟合；执行归入原根 Fit Task，审核对话会转为目标级拟合要求；
- 审核重拟合使用 `fit_max_round=0` 表示平台不设科学轮次上限，由 Agent/MCP 决定停止；
- 对话模型作为独立进程运行。

自定义模型参数拟合暂未实现。

## 运行结构

```text
浏览器
  └─ Platform API :4173
       ├─ SQLite                 关系、状态、登录、对话
       ├─ oss_simulation_database FITS、配置、节点和拟合产物
       ├─ communication :8010    现有拟合服务，可选
       └─ chat service :8030     独立自然语言服务，可选
```

`scripts/start-platform.sh` 默认使用 `FIT_EXECUTION_MODE=remote`，并调用现有
communication service。需要只运行界面闭环时，可在启动前显式设置
`FIT_EXECUTION_MODE=mock`。

## 启动

```bash
cd /mnt/data/galaxy_decomposition_evaluation/code/platform_v4_local

# 可选：导入 6 个实际 KILOGAS 示例目标和历史拟合结果
python3 scripts/import_demo.py

# 主平台（对外监听，回调地址使用服务器 IP）
./scripts/start-platform.sh

# 另一个终端启动独立对话服务
./scripts/start-chat.sh
```

访问：<http://10.15.48.208:4173>

本地已有数据库会保留原账号。全新数据库使用环境变量创建初始管理员：

```text
BOOTSTRAP_ADMIN_USERNAME
BOOTSTRAP_ADMIN_DISPLAY_NAME
BOOTSTRAP_ADMIN_PASSWORD
```

部署前必须修改初始密码；通过 HTTPS 对外服务时设置
`SESSION_COOKIE_SECURE=true`。管理员登录后可在右上角“账号管理”中创建、停用用户和重置临时密码。

## 接入真实拟合服务

```bash
export FIT_EXECUTION_MODE=remote
export COMMUNICATION_SERVICE_URL=http://10.15.48.208:8010
export PLATFORM_PUBLIC_URL=http://10.15.48.208:4173
./scripts/start-platform.sh
```

上传的单波段目标需要包含 `.feedme`；多波段接口后续扩展时需要 `.lyric`。

## 本地持久化

```text
runtime/platform.sqlite3
../agent/oss_simulation_database/{username}/{project_name}/{galaxy_id}/
├── source_versions/{source_version_id}/
├── raw -> source_versions/.../raw/ # 当前源数据目录引用，不重复保存 FITS
└── {node_id}/
    ├── node.json                # 当前节点 metadata 快照
    ├── input/
    └── output/
```

节点的逻辑归属与历史关系在 SQLite 中维护；物理目录采用现有
`communication_service` 能直接识别的 `{galaxy_id}/{node_id}/input|output`
形式。源数据原始版本仍保存在 `source_versions`，不会因 `raw/` 物化而丢失。

## 主要环境变量

| 变量 | 默认值 |
|---|---|
| `PLATFORM_DB_PATH` | `runtime/platform.sqlite3` |
| `PLATFORM_STORAGE_ROOT` | 启动脚本设为 `../agent/oss_simulation_database` |
| `FIT_EXECUTION_MODE` | 启动脚本设为 `remote` |
| `COMMUNICATION_SERVICE_URL` | `http://127.0.0.1:8010` |
| `PLATFORM_PUBLIC_URL` | `http://127.0.0.1:4173` |
| `CHAT_SERVICE_URL` | `http://127.0.0.1:8030` |
