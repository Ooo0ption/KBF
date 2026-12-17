export const pageGuides: Record<string, Record<string, string[]>> = {
zh: {
 settings:['查看 probes 与日志的本地目录，复制路径或打开文件夹。','点击查看日志，按异常筛选任务，展开查看阶段和请求耗时。','导出历史记录为 CSV 或 JSON，日志可单独导出；均不包含认证信息。'],
 local:['选择已发现的当前配置，选择要比较的参考模型。','点击“开始检测”进行预请求；查看预估费用后，执行正式检测。','任务详情可查看耗时并导出日志。套餐与 API 均按 OpenRouter 标准文本价格估算，不代表账单或套餐扣费。'],
 api:['填写或读取连接，确认请求模型与参考模型。','左侧预请求验证连通性与 Thinking 设置；右侧查看预估费用后执行正式检测。','按 OpenRouter 单价估算，超过预估仍会继续。可在问号里自设上限。'],
 manual:['选择参考模型，复制检测题到目标客户端的新对话。','复制完整回答，粘贴到本页并点击检验。','比较错误率与 CP99 阈值；结果仅为匹配测试，不证明模型身份。此页面不发送 API 请求。'],
 references:['点击“从 GitHub 更新”下载新参考。可展开“更新源”更换公开目录，↻ 只刷新本地文件。','展开模型家族，点击“用于检测”使用最新参考，也可导入本地文件。','重新校准与重建入口在参考库内；执行前查看预算与预估费用。'],
 maintenance:['选择重新校准或重建参考集，再设置采集连接与模型。','确认参考来源、请求预算和 OpenRouter 预估费用。','执行后查看任务状态；新参考只在完整生成并校准后发布。'],
 history:['选择记录查看错误率、CP99 阈值与检测方式。','在详情中查看预估开销、耗时和检测日志，也可导出报告。','重新分析只计算已有回答；旧版任务没有逐次耗时日志。'],
 clients:['选择客户端，确认本次转发的上游连接。','开启接入后验证请求，再对该连接执行检测。','完成后恢复原连接，再停止转发。'],
 help:['按主题展开完整说明。','各页右上角“使用说明”提供当前页面的简要步骤。','金额为 OpenRouter 价格估算；结果仅说明匹配程度。']
},
en: {
 settings:['View local probes and log folders; copy paths or open the folders.','Open logs, filter errors and expand a task for phases and request timings.','Export history as CSV or JSON and logs separately. Exports contain no authentication data.'],
 local:['Select a discovered current configuration and a reference model.','Review the estimate after preflight. The test can exceed it. Optional limits are available under Help.','Task details show timings and exportable logs. Both plans and APIs use OpenRouter standard text-price estimates, not actual billing.'],
 api:['Enter or load a connection and select the target and reference model.','Verify connectivity and Thinking settings on the left; review the estimate and run the audit on the right.','OpenRouter estimates do not stop a test. Set optional limits in the execution panel’s help menu.'],
 manual:['Select a reference and copy the probes into a new conversation in the target client.','Paste the complete answer here and run the check.','Compare the error rate with CP99. Matching does not establish model identity. This page sends no API requests.'],
 references:['Choose Update from GitHub to download new references. Expand Update source to change the public folder. The ↻ button reloads local files only.','Expand a family to use the latest reference for a model, or import a local file.','Recalibrate or rebuild within the library; review budgets and estimated costs first.'],
 maintenance:['Choose recalibration or rebuilding, then set the collection connection and model.','Confirm the reference source, request budget and OpenRouter estimate.','Review task status. New references appear only after generation and calibration complete.'],
 history:['Open a record to see the error rate, CP99 and detection method.','Details include estimated costs, timings and logs; reports can also be exported.','Reanalysis uses existing answers. Older tasks have no per-request timing logs.'],
 clients:['Select a client and confirm the upstream connection.','Enable access, verify traffic, then test this connection.','Restore the original connection before stopping forwarding.'],
 help:['Expand a topic for detailed instructions.','The top-right Usage guide gives short instructions for the current page.','Amounts are OpenRouter estimates; results describe matching only.']
}};
