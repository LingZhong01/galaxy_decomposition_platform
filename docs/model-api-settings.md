# 用户模型 API 设置

平台在账号菜单中提供“模型设置”。每个用户可分别配置以下三种用途：

| 用途 | 支持的 API 格式 | 未启用用户配置时 |
| --- | --- | --- |
| 拟合 Agent 主流程 | Anthropic compatible、OpenAI compatible | 使用平台内置 Claude/GLM 配置 |
| MCP 图像分析 | OpenAI compatible、Gemini native、Vertex Service Account | 使用 Communication Service 内置 VLM 配置 |
| 批量审核对话 | Anthropic compatible、OpenAI compatible、Gemini native | 使用审核对话服务内置 Claude/GLM 配置 |

## 启用规则

1. 每个用途独立选择配置。保存个人配置后，后续请求优先使用该配置。删除该用途的个人配置后恢复平台默认值。
2. 修改并保存后，最近测试状态会重置。连接测试仅用于诊断，未测试或测试失败都不会自动切回平台默认模型。
3. 平台向拟合服务提交目标时，读取任务所有者当前的拟合 Agent 和 MCP 配置并加密传递。运行中的请求沿用提交时的配置，重新提交失败目标时会重新读取。
4. 审核对话在发送新消息时读取当前用户的对话配置。切换模型后保留平台中的历史对话。

API Key 在平台数据库中加密保存，列表接口和前端不会返回明文。

## URL 填写

- Anthropic compatible：填写服务根地址；也兼容粘贴以 `/v1/messages` 结尾的完整地址。
- OpenAI compatible：填写通常以 `/v1` 结尾的 API 根地址；也兼容粘贴以 `/chat/completions` 结尾的完整地址。
- Gemini native：可填写 `https://generativelanguage.googleapis.com`，也兼容带 `/v1beta` 或 `/v1beta/openai` 的地址，平台会统一归一化。
- Vertex Service Account：API URL 填写区域入口（例如 `https://us-central1-aiplatform.googleapis.com`），凭据框粘贴完整 Service Account JSON，模型名可填写 `gemini-2.5-flash` 或带 `google/` 前缀的名称。平台使用 `project_id`、`client_email`、`private_key` 和 `token_uri` 换取短期 OAuth token，再调用 Vertex OpenAI-compatible 端点。

## 工具调用与图像输入

拟合 Agent 使用 Claude CLI 编排工具。选择 OpenAI 兼容格式时，Communication Service 通过模型桥接将请求转换为 Chat Completions。应选择支持工具调用的模型。简单文本测试通过后，仍需用拟合任务验证工具调用。

MCP 图像分析应使用支持图像输入的模型。若收到仅支持文本的错误，请核对实际接收图像的模型和工具。Service Account 私钥属于长期凭据，应限制文件权限并定期轮换。
