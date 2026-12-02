# 旧衣捐赠点时段推荐接口与数据

地理距离与排队上界共同排序，保留样本模式、特征版本和估计区间。

## 请求与回复

`POST /api/textiles/dropoffs` 传入 `query`、整数 Unix 秒 `at`、可选 `request_id`、`limit`、`revision`、`previous` 和 `options`。`district` 选择查询区，示例用 `station`。`options.donation_drop_need` 可加边界条件。`donation_stream_filter` 只能选择发布配置登记的来源。完整可运行请求在 `sample_data/request.json`。

携带 `previous` 时，请求复查该已发回执，不再重新召回候选：系统逐站裁定原回执的时段现在是否仍可照走。已发回执的估时依据被冻结，迟到观测不得改写；某站读数被撤回只影响该站，不会连带收回其他站仍赶得上的时段。仅补报回执未涉及站点的排队读数，不会使同一 `request_id` 的重试变成冲突，重试仍返回原回执。

输出结果包含判定时刻、发布版、当前生效版、状态、候选脱落原因与结果凭据。每个 `donation_station` 都指向明确的行版本。业务测量字段可随记录携带 `remaining_bag_slots`、`intake_kilos`、`opening_length_minutes`、`dropoff_queue_minutes`。额外计算值 `mean_bag_allowance_kg` 的单位是 `kg/bag`，并注明规则版本和参与计算的观察批次。复查结果另带 `recheck`，列出 `examined`、仍可照走的 `followable` 与逐站 `dropped` 原因，`followable` 给出 `earliest_arrival`、`latest_departure` 与 `live_until`。

搜索尽量使用发布版与请求时刻确定的输入。相同请求标识携带不同内容或跨当前版本重放时返回 409。分页游标随目录版本失效。问答引用以 Unicode 字符位置切取原文。

## 发布与查询状态

持久化采用加锁、写入临时文件并同步后原子替换的 JSON。`base` 控制预期版本，`operation_id` 使写入可重试。`upsert` 写入完整行，`remove` 从目录中撤下，`ban` 是不可由回滚恢复的撤销。撤回的排队读数同样是永久性的：目录回滚不会让撤下的行重新参与估时，被撤下的标识也不能再次 `upsert`。`settings` 是合并进版本配置的完整顶层字段集合。普通有效窗口统一使用左闭右开区间。`POST /api/rollbacks` 需要 `base`、`to` 与 `operation_id`，回滚生成新版本。

`GET /healthz` 返回就绪状态和版本。`GET /routes` 返回已启用接口。读取请求须用 `application/json`，变更通过环境变量配置的操作员凭据授权。成功为 200，校验错误包含 `error` 与 `message`，过期游标和状态冲突为 409。
