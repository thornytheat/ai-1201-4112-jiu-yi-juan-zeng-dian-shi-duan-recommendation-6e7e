# 旧衣捐赠点时段推荐变更回执

`sample_data/request.json` 是完整查询实例。`sample_data/field_catalog.json` 包含初始目录和演练变更。选择任一已记录的行更正，会在后续回执里看到该行的新版本。

运维需要对比 `textile_intake` 数据时，先查看 `release`、`live_release` 和记录的 `row_version`，再检查观察证据的 `rules_revision`。目录回滚可以恢复正常旧索引，永久撤回保持生效。

复查已发回执时，用原回执的 `request_id` 作为 `previous` 再发请求。系统不会重新召回，而是逐站裁定原回执的时段：`recheck.followable` 列出仍赶得上的站点及其最晚出发时刻，`recheck.dropped` 给出被收回站点和原因。已发回执的估时依据冻结，迟到观测不改写它；某站读数被撤回只收回该站，不连带其他站。只补报回执未涉及站点的排队读数时，用同一 `request_id` 重试仍返回原回执。
