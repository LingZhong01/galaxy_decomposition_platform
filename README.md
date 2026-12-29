# 星系成分拟合数据交互平台 V4 Local

平台使用本地账号，在同一个工作台管理单波段 GALFIT 和多波段 GalfitS 数据。上传时选择数据类型，后续原图预览、拟合工具和结果展示都沿用该类型。

| 新建任务 | 拟合工具 | 真实拟合所需配置 | 默认最大轮次 |
|---|---|---|---|
| 单波段 | GALFIT | `.feedme` | 3 |
| 多波段 | GalfitS | 每个目标一份 `.lyric` | 8 |

单条和批量拟合使用相同的默认值。可手动设置 1–30 轮，也可选择“AI 自行决定”（API 传 `fit_max_round=0`）。上限包含验证轮次，Agent 可以提前结束。任务显示“已完成”只说明流程结束，仍需查看残差、物理校验和审核结论。

## 拟合模式

上传的 `galaxy_structure.txt` 默认填入数据列表的“限定成分”（`expert_components`），例如 `bulge(sersic,psf), disk(sersic), bar(sersic)`。括号内是允许的候选模型。清空后使用普通模式。其他特定拟合要求单独保存，不影响模式选择。单个和批量新建任务均按星系自动选择工作流，同一批次可以同时包含普通和专家目标。

升级时，历史星系的“限定成分”默认留空。原有说明（包括过去从 `galaxy_structure.txt` 导入的成分组合）完整保留在“其他特定拟合要求”中，继续使用普通模式。需要切换到专家模式时，可手动填写限定成分。

| 数据类型 | 普通模式 | 专家模式 |
| --- | --- | --- |
| 单波段 | `workflow_galfit.md` | `workflow_galfit_s1.md` |
| 多波段 | `workflow_galfits.md` | `workflow_galfits_s1.md` |

多波段拟合阶段和轮次单独设置。重新开始和失败重试沿用执行时保存的成分。审核 Refine 时逐个星系选择普通或专家模式，默认沿用上次执行的设置，可修改本轮限定成分，不回写数据列表，手动直接拟合不调用 Agent。历史任务默认使用普通模式。在运行记录的准备阶段可以核对工作流文件名。

升级时先更新 communication_service 和 MCP 工作流目录，再更新平台。平台启动时会自动给已有任务表补充模式和成分字段。

## 上传与拟合

在“数据管理”中选择项目和数据类型，上传 ZIP。一个压缩包可以包含多个同层级的星系目录。以下两个示例分别打包。

**单波段**的 FITS 文件放在 `GalaxyID/raw/` 下。仅导入数据时可以省略 `.feedme`，调用真实拟合服务前需提供配置及其引用的文件。

```text
GALAXY_1/
├── initial.feedme
├── galaxy_structure.txt       # 可选，限定成分组合
└── raw/
    ├── image.fits
    ├── sigma.fits
    ├── psf.fits
    └── mask.fits
```

**多波段**的 `.lyric` 使用 UTF-8，至少声明两个不同波段。每个波段需要图像和 PSF，文件引用按 `[文件名, HDU]` 填写。若引用 sigma 或 mask，也要上传对应文件。同一目标内被引用的 FITS 文件名必须唯一。平台也接受 FITS 与 `.lyric` 并列的布局。

```text
KILOGAS_135/
├── initial.lyric
├── initial.prior              # 可选，先验配置
├── galaxy_structure.txt       # 可选，例如 bulge(sersic), disk(sersic)
└── raw/
    ├── image_g.fits
    ├── psf_g.fits
    ├── image_r.fits
    └── psf_r.fits
```

1. 点击某一行的“拟合”，或勾选同一项目、同一数据类型的目标后点击“批量拟合”。单个目标使用自身的拟合要求，多个目标还可以填写统一要求。
2. 默认任务名采用北京时间。单目标使用 `YYYY-MM-DD_星系ID`，批量使用 `YYYY-MM-DD_HH-MM-SS_批量拟合`，同日重复时追加 `-1`、`-2` 等序号。
3. 在“拟合任务”查看实时运行记录、各轮结果与文件。多波段 Agent 参考原图、初始 `.lyric` 和拟合说明安排首轮，再根据残差决定后续步骤。放大结果图后可继续缩放、拖动。
4. 审核时可切换历史节点、接受结果（Accept）或提出修改（Refine）。同一根任务共用审核对话。审核重拟合可选择历史节点作为起点，默认由 Agent 决定轮次。

多波段新任务默认选择“全部阶段”，依次完成 Image、SED 和 Image-SED 联合拟合。也可以选择“仅 Image”或“拟合至 SED”。SED 使用分析报告中最佳图像轮次的配置和输出，联合拟合使用 SED 生成的新 `.lyric`。默认总上限 8 轮，全部阶段最多使用 6 轮图像拟合，后两阶段各预留 1 轮。选择“拟合至 SED”时为 SED 预留 1 轮。完成后默认展示最后一个所选阶段的结果，图像阶段报告仍记录最佳图像轮次。

“重新拟合失败目标”只重试失败目标。“重新开始”会从源数据重新执行已停止的目标。两者沿用原任务的阶段和轮次设置，旧任务不会自动改成 8 轮。

## 本地快速启动

在仓库根目录使用 Bash 和 Python 3.11。以下命令创建独立的模拟环境，适合检查上传、任务和审核界面。模拟模式不会运行真实拟合或启动对话服务。

```bash
# 确认 python3 指向 Python 3.11
python3 --version
python3 -m venv runtime/venv
source runtime/venv/bin/activate
python -m pip install -r requirements.txt
export PLATFORM_RUNTIME_ROOT="$PWD/runtime/demo"
export PLATFORM_STORAGE_ROOT="$PLATFORM_RUNTIME_ROOT/storage"
export PLATFORM_DB_PATH="$PLATFORM_RUNTIME_ROOT/platform.sqlite3"
export FIT_EXECUTION_MODE=mock
export BOOTSTRAP_ADMIN_ENABLED=true BOOTSTRAP_ADMIN_USERNAME=admin
read -rsp '设置首次登录的管理员密码：' BOOTSTRAP_ADMIN_PASSWORD
echo
export BOOTSTRAP_ADMIN_PASSWORD
python -m uvicorn app.main:app --host 127.0.0.1 --port 4173
```

打开 <http://127.0.0.1:4173>，首次登录后修改密码。已有账号不会被启动变量重置。已有数据库可设置 `BOOTSTRAP_ADMIN_ENABLED=false`。生产环境应使用 HTTPS 并设置 `SESSION_COOKIE_SECURE=true`。

## 本地真实拟合

| 服务 | 默认端口 | 职责 |
|---|---|---|
| Platform | 4173 | 网页、账号、数据、任务、审核及拟合回调 |
| Communication Service | 8010 | Agent 调度、MCP、GALFIT 和 GalfitS 执行 |
| Chat Service | 8030 | 审核对话和任务上下文 |

真实拟合依赖独立的 `../agent/communication_service` 工程、MCP、拟合程序和模型凭据。多波段还需要 GalfitS Python 环境及包含 `templates/` 的数据目录。平台的 `requirements.txt` 仅安装平台依赖。

现有开发机可在三个终端分别执行下列脚本。脚本内含开发机绝对路径，迁移时请检查工作目录、存储位置、模型配置路径和服务地址。已经由 systemd 管理的实例无需重复启动。

```bash
../agent/communication_service/start-local.sh
./scripts/start-chat.sh
./scripts/start-platform.sh
```

`start-platform.sh` 默认启用 `FIT_EXECUTION_MODE=remote`。直接运行 Uvicorn 时默认是 `mock`。根目录的 `.env.example` 仅供参考，启动脚本不会自动加载它。模拟环境和真实环境请使用不同终端和数据目录。

- `COMMUNICATION_SERVICE_URL` 和 `CHAT_SERVICE_URL` 分别指向拟合与对话服务。
- `PLATFORM_PUBLIC_URL` 必须能从拟合服务访问。平台通过 `/api/local-fit-requests` 提交目标，拟合服务通过 `/api/fitting/callbacks` 回传结果。
- `MODEL_SETTINGS_KEY_FILE` 指向平台与拟合服务共用的加密密钥。审核对话默认读取 Communication Service 的 `.env`，也可通过 `CHAT_MODEL_ENV_FILE` 指定。

## Docker 部署与配置

参见 [Docker 构建、GPU 部署及可选 DNS 配置](deploy/docker/README.md)。三个容器由 Compose 管理，网页和审核对话共用平台镜像，Agent 使用独立镜像。基础配置仅启用单波段。多波段需叠加 `docker-compose.galfits.yml`，配置 NVIDIA 容器运行环境，并将 `GALFITS_DATA_DIR` 指向包含 `templates/` 的父目录。

| 部署目录中的文件 | 管理内容 |
|---|---|
| `.env` | Compose 变量，包括镜像标签、挂载路径、回调地址和模板目录 |
| `runtime.env` | Agent 和审核对话的默认模型、API 地址和凭据，见 [示例](deploy/docker/runtime.env.example) |
| `docker-compose.prod.yml` | 服务、端口、环境变量、数据卷与健康检查 |
| `docker-compose.galfits.yml` | 启用多波段、GPU 和 GalfitS 环境，默认将全局拟合并发设为 1 |
| `docker-compose.model-dns.yml` | 可选，为 Agent 和对话容器配置内网模型域名及 DNS |

**现有 agentserver 实例**使用 `/srv/astro-workbench/releases/4.2.0-20261221/docker/`，宿主机 8184 映射到平台容器 4173。该实例的 DNS 设置已写入生产 Compose 文件。切换发布目录后，可用下面的命令查找当前配置。

```bash
docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' astro-workbench-v4-platform-1
docker inspect -f '{{index .Config.Labels "com.docker.compose.project.config_files"}}' astro-workbench-v4-platform-1
```

在该实例的部署目录中运行 `./compose.sh ps` 查看状态。修改 `runtime.env` 后，等拟合和对话结束再运行 `./compose.sh up -d --force-recreate agent-runtime chat-service`。该脚本是服务器上的部署包装脚本。新部署请使用仓库 Docker 文档中的 Compose 命令，并保持每次使用的配置文件列表一致。

## 模型设置

账号菜单里的三个用途可分别设置。已保存的个人配置优先，删除对应配置后恢复平台默认值。连接测试用于诊断，失败不会自动切回默认模型。

| 用途 | 个人配置支持的 API 格式 |
|---|---|
| 拟合 Agent 主流程 | Anthropic、OpenAI 兼容接口（需要工具调用能力） |
| MCP 图像分析 | OpenAI 兼容接口、Gemini、Vertex Service Account（需要图像输入能力） |
| 批量审核对话 | Anthropic、OpenAI 兼容接口、Gemini |

详见 [模型 URL、配置生效时机与凭据管理](docs/model-api-settings.md)。排查 404 时，分别检查平台、Agent 和对话容器对模型域名的解析结果。网页连接测试成功也可能遇到容器间 DNS 差异。

## 持久化与验证

本地启动脚本默认将数据库放在 `runtime/platform.sqlite3`，星系文件放在 `../agent/oss_simulation_database`。Docker 默认把宿主机 `/srv/astro-workbench/data` 挂载到 `/data`。

```text
/data/
├── platform/platform.sqlite3
├── platform/model-settings.key
├── communication/communication_service.sqlite3
└── storage/{用户名}/{项目名}/{星系ID}/
    ├── source_versions/{源版本ID}/
    ├── raw/
    └── {节点ID}/
        ├── node.json
        ├── input/
        └── output/
```

备份或迁移时请保留两份数据库、源数据、节点文件和原加密密钥。单独备份部署配置，避免将密钥、数据或含凭据的环境文件提交到 Git。

```bash
# 在本地平台主机检查服务。若使用宿主机端口映射，请替换 4173。
curl -fsS http://127.0.0.1:4173/health
curl -fsS http://127.0.0.1:4173/api/health

# 在已安装平台依赖的开发环境中运行测试
python -m pip install pytest
python -m pytest -q tests
```

`/health` 中的 `single_band_only=false` 表示平台允许多波段上传。验证实际拟合还需检查 Agent、GPU、模板及模型接口，并在运行记录中确认成功的 `fit_round_finished` 事件。
