# 本地 MVP 数据架构

## 设计边界

- SQLite 保存账号、项目、任务、节点关系、审核状态和对话。
- 本地 storage 保存 FITS、配置、结果图、Markdown 和日志。
- `node_id` 由平台后端在算法请求前生成。
- 算法端不能生成或修改 `node_id`、`parent_node_id`。
- `result_nodes` 是项目级历史；`fit_tasks` 只记录某次操作引用了哪些节点。
- Accept/Refine 是任务审核状态，不写入不可变的拟合内容。

## 主要关系

```text
users
  └─ projects
      └─ galaxy_targets
          ├─ source_versions
          └─ result_nodes ──parent_node_id──> result_nodes

fit_tasks
  └─ fit_task_targets
      ├─ fit_runs
      ├─ result_nodes
      └─ fit_task_reviews
          └─ review_conversations       # 每个根 fit_task 唯一一条
              └─ review_messages
```

## 一次批量拟合

1. 创建一条 `fit_tasks`。
2. 每个选中的星系创建一条 `fit_task_targets`。
3. 后端组合 `common_instruction + target_instruction`，保存为不可变的 `effective_instruction`。
4. 后端为每个目标创建首个 Pending `result_node` 和 `fit_run`。
5. 后端把 `node_id`、`parent_node_id`、输入路径和回调地址传给 communication service。
6. 每轮回调成功后，当前节点变成 Success；如果还有下一轮，平台生成新节点并在响应中返回新目录。
7. 工作流结束后，将最终成功节点写入 `fit_task_targets.ai_selected_node_id`。
8. 批量审核默认将 `review_result_node_id` 指向 AI 选择节点。

## Accept 与 Refine

任务入口语义：

- 从“数据管理”创建的新 Fit Task 始终以当前 `source_version_id` 为起点，首个节点的 `parent_node_id=NULL`；它与已有拟合链并列，是一条全新的分支。
- “重新拟合失败目标”对普通任务仍从源数据重试；若失败的是一次 Refine 执行，则保留该 Refine 已明确选择的起点。
- Refine 不通过自然语言猜测父节点。用户在审核页当前选中的成功节点是唯一权威起点，提交后写入 `refine_from_node_id`，新节点的 `parent_node_id` 与之相同。
- 因此，当已有第 4 轮但用户选择第 2 轮 Refine 时，新结果从第 2 轮分叉，其 `round_index=3`；原第 3、4 轮保持不变。

Accept 在一个事务中：

1. 更新 `fit_task_reviews.review_status=Accept`；
2. 更新 `galaxy_targets.accepted_node_id`；
3. 追加 `review_events`。

Refine：

1. 更新 `fit_task_reviews.review_status=Refine`；
2. 将当前节点保存为 `refine_from_node_id`；
3. 后续点击“重新拟合 Refine 目标”时创建新的 `fit_task`，并将该字段作为 `base_node_id`。

## 本地目录兼容

```text
runtime/storage/{username}/{project_name}/{galaxy_id}/
├── source_versions/{source_version_id}/
├── raw/
└── {node_id}/
    ├── input/
    └── output/
```

`raw/` 是提交任务时从指定 source version 物化出来的工作副本；不可变原始版本仍在
`source_versions`。节点目录之所以直接位于 galaxy 下面，是为了兼容现有
communication service 对 `{galaxy}/{node}/input` 的路径解析。
