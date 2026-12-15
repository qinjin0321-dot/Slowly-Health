# 慢一点 · Slowly-Health

个人健康习惯与护眼管理工具。

## 首次发布（待导入已审查源码包）

1. 在仓库 main 分支根目录上传原始 `Slowly-Health-V2.3-publish.zip`，不要解压或改名，不要上传实际使用中的健康数据。
2. 提交后，Actions 的 **Import V2.3 source and validate real updates** 工作流校验 ZIP SHA-256、导入白名单源码、执行自动测试、发布 v2.3.0 和 v2.3.1，再以合成记录真实联网验证升级与回退。如果 Actions 未自动启动，在 Actions 中选择该工作流手动 Run workflow（main）。
3. 工作流结束后，查看 [Releases](https://github.com/qinjin0321-dot/Slowly-Health/releases) 与 [Actions](https://github.com/qinjin0321-dot/Slowly-Health/actions)。只有真实验收成功才算更新链路打通。

后续版本通过 **Publish web release** 工作流发布，必须修改版本标识并通过测试。不上传 data、backup、runtime、config.local.json 或任何个人健康数据。
