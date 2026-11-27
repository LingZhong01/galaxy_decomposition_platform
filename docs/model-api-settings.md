# 用户模型 API 设置

平台在账号菜单中提供“模型设置”。每个用户可分别配置以下三种用途：

| 用途 | 支持的 API 格式 | 未启用用户配置时 |
| --- | --- | --- |
| 拟合 Agent 主流程 | Anthropic compatible | 使用平台内置 Claude/GLM 配置 |
| MCP 图像分析 | OpenAI compatible、Gemini native、Vertex Service Account | 使用 Communication Service 内置 VLM 配置 |
| 批量审核对话 | Anthropic compatible、OpenAI compatible、Gemini native | 使用审核对话服务内置 Claude/GLM 配置 |

## 启用规则

1. 未填写配置时使用平台内置配置。
2. 仅保存但尚未测试时，仍使用平台内置配置。
3. 连接测试失败时，仍使用平台内置配置。
4. 只有“测试并启用”成功后，新请求才使用该用户配置。
5. 用户再次修改 URL、Key、模型名或 API 格式后，配置自动回到未测试状态。
6. 已经提交的 Fit Task 保存加密的配置快照，不因用户后续修改设置而变化。

API Key 在平台数据库中加密保存，列表接口和前端不会返回明文。

## URL 填写

- Anthropic compatible：填写服务根地址；也兼容粘贴以 `/v1/messages` 结尾的完整地址。
- OpenAI compatible：填写通常以 `/v1` 结尾的 API 根地址；也兼容粘贴以 `/chat/completions` 结尾的完整地址。
- Gemini native：可填写 `https://generativelanguage.googleapis.com`，也兼容带 `/v1beta` 或 `/v1beta/openai` 的地址，平台会统一归一化。
- Vertex Service Account：API URL 填写区域入口（例如 `https://us-central1-aiplatform.googleapis.com`），凭据框粘贴完整 Service Account JSON，模型名可填写 `gemini-2.5-flash` 或带 `google/` 前缀的名称。平台使用 `project_id`、`client_email`、`private_key` 和 `token_uri` 换取短期 OAuth token，再调用 Vertex OpenAI-compatible 端点。

拟合 Agent 主流程目前由 Claude CLI 执行并依赖 Anthropic 工具调用协议，因此不提供 OpenAI/Gemini native 选项；MCP 分析和审核对话已在请求适配层兼容上述格式。Service Account 私钥属于长期凭据，应限制文件权限并定期轮换。
