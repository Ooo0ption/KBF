// Local feature guides. Field-specific instructions live beside the inputs.
export const helpSections = {
  zh: [
    {id:'chat',title:'对话检测',paragraphs:[
      '将检测题目发送给目标模型，再把模型回答粘贴回本产品，与所选参考进行比较。'
    ],steps:['选择参考模型和版本，点击「复制完整题目」。','在目标聊天中发送题目，复制模型的回答。','将回答粘贴到输入框，点击「检查回答」，根据提示修正问题。','点击「检验」，查看匹配程度、错误率和 CP99 参考阈值。']},
    {id:'api',title:'API 检测',paragraphs:[
      '填写 API 连接信息，由程序自动发送题目、收集回答，并与所选参考进行比较。'
    ],steps:['填写 API 地址、Key、模型标识和接口协议，或选择已保存连接；选择参考模型和版本。','在问号中设置请求和 Token 总预算；金额自动按 OpenRouter 价格预估。','点击「预请求验证连接」立即发送样本请求，优先关闭推理，必要时请求 Minimal 或 Low。预请求可能产生费用。','查看右侧的预估费用和剩余预算，点击「执行正式检测」立即开始。完成后可在历史记录中查看或导出报告。']},
    {id:'clients',title:'客户端接入',paragraphs:[
      '读取 Codex 或 Claude Code 当前连接，将模型请求临时转入本产品，检测后恢复原连接。当前支持 API Key 配置。',
      '界面分别显示配置是否已接管、是否收到客户端请求及最近请求状态。原来使用本地转发时，只补齐真实上游信息，原配置仍保留用于恢复。'
    ],steps:['选择客户端，查看自动读取的原地址和模型。','复用已有连接或在本页补齐缺失的上游地址、模型和 Key，核对本次测试路径。','点击「开启客户端接入」，确认原连接与本次上游后，重启客户端并发送一条消息。','点击「检测本次上游」或「检测当前连接」，在本页核对请求模型、选择比较参考和版本，计算预估并确认费用后开始任务。完成后恢复原连接、重启客户端，再停止转发。']},
    {id:'cost',title:'请求、Token 和费用',paragraphs:[
      '请求上限控制最多发送几次 API 请求，包括重试；不是题目数量。Token 预算控制文本处理额度，不是金额。',
      '套餐与 API 一律按 OpenRouter 标准文本价格估算，不代表账单；模型别名无法匹配时按所选参考模型估算并标注，缺少价格或用量时显示未知。',
      '达到预算或点击停止后，不再发送后续请求。已经发送的请求仍可能计费，实际扣费以服务商账单为准。',
      '浏览、复制题目、查看历史和离线费用计算不调用模型；API 预请求验证会调用模型并计入总预算。对话模式中，目标聊天软件回答题目会消耗它自己的额度。'
    ],steps:[]},
    {id:'results',title:'结果与历史记录',paragraphs:[
      '匹配度为有效回答中与参考答案一致的比例；错误率为不一致的比例。',
      '右侧 CP99 p₀ 是参考自测错误率的 99% 置信上界。本次错误率高于该值时显示红色，否则显示绿色；颜色不是模型替换的确定性结论。',
      '失败、取消、回答不足或缺少有效校准时不展示匹配分数，保持中性状态。',
      '连接结果说明是否收到模型回答，匹配程度说明与参考答案的比较结果。历史记录保存本次使用的参考、结果和用量。离线重新分析只重算已保存的回答数值，不再次请求模型。'
    ],steps:[]},
    {id:'references',title:'参考库、重新校准与重建参考',paragraphs:[
      '参考库按模型家族折叠展示，每个模型展示最新参考；编号排序仅用于排列，旧版本仍可在检测页选择。参考保存比较用的题目和对照答案。「用于检测」可选择对话检测或 API 检测，并带入该参考。导入参考 JSON 可添加已有参考，不调用模型。',
      '「参考维护」提供重新校准和重建参考集。参考库中的「重新校准」「重建参考集」会打开对应的维护操作。采集连接可选择直接 API 或已开启的客户端转发。',
      '重新校准保留原题目和参考答案，采集新回答并新增一条自测记录，不覆盖旧数据。重建参考集让所选模型生成候选题，按多组答题设置验证答案稳定性，筛掉不合格题目，再自测并保存为新版本。两者都会调用模型，需要填写来源、设置预算、计算预估并确认执行；旧记录保留。',
      '例如：已有一套模型 A 的题目，用你信任的 API 重新回答这套题，是重新校准；重新制作一套题，是重建参考。两种操作都保留旧记录。',
      '导出参考可以把题目、对照记录和来源信息带到另一台电脑。想分享一次检测结论，请到历史记录导出报告。'
    ],steps:[]},
    {id:'errors',title:'检测失败时怎么办？',paragraphs:[
      '认证失败：检查 Key 是否正确、是否有调用权限。连接失败：检查 API 地址和网络。协议不兼容：核对服务商要求的协议、模型标识和参数支持。',
      '回答不足或编号冲突：查看缺失项，追加对应编号的回答，不要把一段从 1 重新编号的续写直接拼在后面。',
      '缺少有效自测数据时，选择有自测数据的参考，或到「参考维护」重新校准。普通检测不需要先进行参考维护。',
      '预算停止：先查看已完成进度和用量，再决定是否增加预算重新检测。客户端尚未恢复时，先到客户端接入处理恢复提示。'
    ],steps:[]},
    {id:'privacy',title:'保存和分享数据',paragraphs:[
      '草稿、探测回答、历史和参考保存在本机。普通工作对话和代码不默认保存，请求观察只显示有限的会话信息。',
      '保存的 Key 和恢复凭据使用系统加密：macOS 使用钥匙串保护密钥，Windows 使用系统凭据保护。不要在截图、名称或来源说明中公开完整 Key。',
      '分享检测结果用历史报告；迁移题目和对照记录用参考导出。报告和参考文件都不会附带保存的 API Key。'
    ],steps:[]}
  ],
  en: [
    {id:'chat',title:'Conversation test',paragraphs:[
      'Send the probes to the target model, then paste its replies back into this app for comparison with the selected reference.'
    ],steps:['Choose a reference model and version, then click Copy all probes.','Send the probes in the target chat and copy the model’s replies.','Paste the replies into the input box, click Check answers, and fix any issues shown.','Click Evaluate to see matching degree, error rate and the CP99 reference threshold.']},
    {id:'api',title:'API test',paragraphs:[
      'Enter an API connection. The app sends probes, collects replies, and compares them with the selected reference.'
    ],steps:['Enter the API URL, key, model identifier and protocol, or choose a saved connection; select a reference model and version.','Set request and token budgets in the question-mark panel. Costs use OpenRouter prices automatically.','Click Verify with preflight to immediately send a sample and check connectivity. The app requests reasoning off where possible, then tries Minimal or Low. The sample may incur charges.','Review the estimate and remaining budget, then click Run full test to start immediately. Open History to view or export the report.']},
    {id:'clients',title:'Client access',paragraphs:[
      'Read the current Codex or Claude Code connection, route model requests through this app temporarily, then restore the original connection. API-key configurations are supported.',
      'Configuration takeover, observed client requests and latest request status are shown separately. If the original uses a local relay, supply the real upstream while retaining original settings for restoration.'
    ],steps:['Choose a client and review its detected original URL and model.','Reuse an existing connection or complete missing upstream URL, model and key here; review the test route.','Click Connect client, confirm original and selected connections, then restart the client and send a message.','Click the test button, review the requested model, select the comparison reference and version, calculate the estimate and approve costs on this page. Finish by restoring the original connection, restarting the client, then stopping the relay.']},
    {id:'cost',title:'Requests, tokens and costs',paragraphs:[
      'Request limit bounds API calls, including retries; it is not a probe count. Token budget bounds text-processing allowance, not money.',
      'All plans and APIs use OpenRouter standard text-price estimates, not bills. Unmatched aliases use the selected reference with an explicit label. Missing prices or usage remain unknown.',
      'Reaching a budget or stopping a task prevents future calls. Already sent calls may still be billed; use the provider’s bill for actual charges.',
      'Browsing, copying probes, history and offline estimates make no model calls. API preflight verification calls the model and counts against the total budget. In conversation mode, the target chat may charge for answering probes.'
    ],steps:[]},
    {id:'results',title:'Results and history',paragraphs:[
      'Matching degree is the proportion of valid replies agreeing with the reference. Error rate is the proportion that differs.',
      'CP99 p₀ is the 99% upper confidence bound on reference self-test error. Red means observed error exceeds the bound; otherwise green. This is not a definitive identity verdict.',
      'Failures, cancellation, insufficient replies and missing calibration show no score and use a neutral state.',
      'Connection result shows whether a model reply was received, separately from the matching degree. History records the reference, result and usage. Offline analysis recalculates stored numeric answers without calling the model again.'
    ],steps:[]},
    {id:'references',title:'References, recalibration and rebuilding',paragraphs:[
      'References are grouped in collapsible model families, with the latest reference per model. Numeric version sorting is for display only; older versions remain selectable in tests. References contain probes and comparison answers. Use for testing offers Conversation test or API test and carries the selected reference into that mode. Import reference JSON adds an existing reference without model calls.',
      'Reference maintenance has separate recalibration and rebuild operations. The matching buttons in References open this page. Choose a direct API connection or an already connected client relay for collection.',
      'Recalibration keeps original probes and reference answers, collecting fresh replies as an additional self-test record without overwriting old data. Rebuilding asks the selected model for candidate probes, checks answer stability across configurations, filters unsuitable probes, then self-tests and publishes a new version. Both call models and require a source description, budgets, an estimate and execution approval. Existing records remain.',
      'Example: you already have probes for model A. Answering them again through a trusted API is recalibration; making new probes is rebuilding. Both retain old records.',
      'Export a reference to move probes, baseline records and source information to another computer. To share one test’s conclusion, export a report from History.'
    ],steps:[]},
    {id:'errors',title:'What to do when a test fails',paragraphs:[
      'Authentication: check the key and access. Connection: check URL and network. Protocol: check the provider’s format, model identifier and parameter support.',
      'Insufficient replies or numbering conflicts: inspect missing items and append their original numbers. Do not append a continuation renumbered from 1.',
      'If a reference lacks valid self-test data, choose a reference with self-test data or recalibrate it in Reference maintenance. Ordinary tests do not require reference maintenance first.',
      'Budget reached: review completed progress and usage before choosing a higher budget and a new run. Resolve unfinished takeover in Client access first.'
    ],steps:[]},
    {id:'privacy',title:'Saving and sharing data',paragraphs:[
      'Drafts, probe replies, history and references stay on this computer. Ordinary work conversations and code are not stored by default; request observation shows limited session information.',
      'Saved keys and recovery credentials use system encryption, backed by Keychain on macOS and system credential protection on Windows. Do not expose complete keys in screenshots, labels or source notes.',
      'Use History reports to share test results and reference exports to move probes and baseline records. Neither includes your saved API keys.'
    ],steps:[]}
  ]
};
