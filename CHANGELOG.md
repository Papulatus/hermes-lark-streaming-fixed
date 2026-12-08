# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

---

## [1.0.2] - 2026-12-09

### 修复

- **goal 自动继续的轮次重新把思考/工具收进面板，并恢复页脚。**

  1.0.1 的桥接用的是 `session_key`，但 Hermes 1.0 里两者格式对不上——实测：

  ```
  hook payload  session_id = '20261119_020809_71ef0126'   ← 裸会话号
  卡片建的 turn_id          = 'da72ea23-a1bd-4289-8279-…'  ← stream consumer 的 uuid4()
  建卡时存的 session_key    = agent:main:feishu:…          ← 第三种格式
  ```

  `lookup_by_session` 拿 session_key 去 `endswith/startswith` 比对，永远不成立，于是每条
  observe 事件都打 `no turn for source_id`、全部丢弃。表现正是用户看到的：**goal 第一轮
  卡片完整（17 个面板 + 页脚），之后每轮退化成一条裸 markdown 卡片，思考/工具/页脚全无**。

  修法：建卡时把 `HERMES_SESSION_ID` 一起记到 `CardSession.session_id`，`lookup_by_session`
  直接精确比对 hook payload 的 `session_id`。这是 1.0 里唯一同源的标识。

  仍然是精确匹配、不猜：session_id 对不上就丢弃，绝不写进别的回合的卡片。

## [1.0.1] - 2026-12-09

补上 1.0.0 漏掉的工具面板修复。

### 修复

- **`on_tool_start` 订阅真正落地。** 1.0.0 的 CHANGELOG 写了对齐 Hermes 1.0 的 `on_tool_start`，
  但那次改动只落在部署目录、没进仓库，发出去的包里仍然只有旧名 `pre_tool_call`——1.0 上
  `pre_tool_call` 只作审批策略门，普通工具调用不再触发，所以**工具面板依旧一整个不出现**
  （实测一整轮工具调用 0 个 tool 事件）。本版把订阅补进仓库源码并加了断言，避免再出现
  "改了部署副本、忘了提交源码"这类脱节。

## [1.0.0] - 2026-12-09

对齐 Hermes 1.0.0。**版本号规则从此镜像 Hermes**：`1.0.x` = 兼容 Hermes 1.0.0 的修复序列，
`1.x.0` 留给下一个 Hermes 小版本（Hermes 1.1.1 → 本插件 1.11.0），不再使用 `+fixed` 后缀。

### 修复（Hermes 1.0 破坏性变更导致）

- **工具与思考面板重新出现。** Hermes 1.0 把「工具开始」从 `pre_tool_call` 拆成了新增的
  `on_tool_start`（`tools/calls.py::_emit_on_tool_start_hook`，fail-open 观察者），
  `pre_tool_call` 退回成只在审批/守卫环节触发的策略门。插件只订阅旧名，于是普通工具调用
  **一个事件都收不到**——实测一整轮工具调用产生 0 个 tool 面板。现在两个名字都订阅：
  `on_tool_start` 覆盖 1.0+，`pre_tool_call` 兼容 0.23.x。

- **页脚恢复 model / context / tokens。** 之前靠 payload 的 `turn_id` 兜底来定位回合，但 1.0 的
  `turn_id` 是 `<session_id>:<iteration>`（`agent/stream_delivery.py::_stream_hook_base_payload`），
  而建卡用的是 stream consumer 自己的 `uuid4()`（`gateway/stream_consumer.py`）——**两个不同命名空间**。
  实测对照：

  ```
  hook  source_id = '20261117_020016_228e7968:202'
  卡片  turn id    = '66c474e9-3a03-494e-9de2-…'
  ```

  所以兜底从来没有成功过，事件全部被丢弃：页脚只剩本地计算的 `status`/`elapsed`，面板也不出现。
  改用 `payload["session_id"]` 作兜底，并在 `controller.lookup_by_session()` 里用建卡时记下的
  `session_key` 反查真正的回合。仍然不猜：session 对不上就丢弃，不会写进别人的卡片。

## [0.15.8+fixed] - 2026-12-08

### 修复

- **完成态卡片页脚不再缺数据（`model` / `context` / `tokens` 三个字段恢复）。**

  用户反馈"页脚没了部分数据"。实测卡片实体确认：页脚只剩 `✅ Completed · 52.4s`，而配置里
  要的是 5 个字段（`status, elapsed, context, model, tokens`）。

  前两个是本机算的，后三个**全靠 `post_api_request` 这一个事件**填。而 Hermes 把这个钩子放进了
  `_HOOK_TIMEOUT_BOUNDED_HOOKS`（超时保护），回调跑在工作线程上——**同步钩子一律正常**
  （`on_stream_start` / `on_stream_delta` / `pre_tool_call` 都不在名单里），只有 bounded 钩子取不到
  会话 contextvars：

  | 钩子 | 是否 bounded | 现象 |
  |---|---|---|
  | `on_stream_start` / `on_stream_delta` | 否 | 思考面板正常 |
  | `pre_tool_call` | 否 | 工具面板正常 |
  | `post_api_request` | **是** | source_id 退化成 `turn_id`，定位失败 |

  两处改动：

  1. `hooks._dispatch` 的支持平台改为**优先取 payload 的 `platform`**，`get_session_env` 只作兜底。
  2. `controller.find_source` 精确匹配失败时，**回连同步钩子记下的 `observer_turn_id`**——同步钩子
     先跑且环境变量可用，所以它总能先把这一字段写进回合。

  仍然不猜：`observer_turn_id` 为空、或 id 对不上任何回合时，事件照旧丢弃，不会把内容写进别人的卡片。

## [0.15.7+fixed] - 2026-12-08

### 修复

- **没有入站消息的轮次（goal 自动继续、后台任务、计划任务）现在也能显示工具与思考面板。**

  `hooks._dispatch` 取不到 `HERMES_SESSION_MESSAGE_ID` 就直接返回，而 `adapter.send_stream_frame` 建卡时用的是 `message_id or reply_to or turn_id` 兜底。两条路径的识别口径不一致，结果是：**卡片建得出来、answer 也照常流，但工具/思考面板永远填不进去**。

  实测 mini-wiki 的 goal 轮次，整轮 `read_file` / `search_files` / `execute_code` / `write_file` / `terminal` 调用过后，卡片停在 `seq=4`：

  ```
  13:31:00  CardKit card created: card_id=771680149291
  13:31:19  batch update seq=2 elements=1
  13:31:19  stream element seq=3 type=answer len=110
  13:33:23  stream element seq=4 type=answer len=226     ← 之后再无更新
  ```

  同一时段本机 default（正常轮次）的 seq 已到 36。用户看到的就是"只显示了卡片，其他东西都没有显示"。

  **改动**：hook 用与建卡相同的兜底（`payload["turn_id"]`）。若连它也取不到仍会放弃——宁可少画面板，也不能猜错回合把内容写进别人的卡片。

- `controller.observe` 在定位不到回合时记录一行诊断，把待匹配的 source_id 与现存回合的 source_id 一并打出来。这类"卡片在、面板全无"的故障此前没有任何日志线索。

## [0.15.6+fixed] - 2026-12-07

### 修复

- **思考面板的收起箭头不再在流式期间消失。**

  `build_reasoning_finalized_action` 用 `partial_update_element` 更新面板 header 的耗时文案，但 `partial_element.header` 是**整段替换**——只传 `title` 会把 `icon` / `icon_position` / `icon_expanded_angle` 一并抹掉。表现是"回答还没结束的时候，思考卡片右边没有收起图标，说完了才出现"（完成态走全量重建，图标那时才回来）。

  实测从卡片实体读出：`💭 Thought for 3.0s` 面板 `icon=NO`，而同卡的 `🛠️ Tool use` 面板 `icon=yes`——因为工具面板没走这条局部更新。

  现在把箭头抽成 `builder.panel_header_icon()`，局部更新时连同 `vertical_align` / `icon_position` / `icon_expanded_angle` 一起补齐；`_collapsible_panel` 也复用同一个函数，避免两处定义再次漂移。

- **状态通报（心跳、Provider 重试提示）并入当前轮次的思考面板。**

  `⏳ Working — N min`、`⏳ Provider temporarily unavailable — retrying in 17s` 这类"这一轮正在发生的事"此前要么走官方纯文本、要么（0.15.3 起）各自独立成一张卡片，两种都在思考面板**外面**，看着像思考内容漏了。现在 `send_or_update_status` 在能关联到当前轮次时走 `cards.interim()` 并入思考面板；只有 goal 自动继续、后台轮次这类没有入站消息的情况才退回静态卡片。

## [0.15.5+fixed] - 2026-12-07

### 修复

- **完成态元素超限不再直接放弃——那是页脚消失的原因。**

  完成态（`_do_complete_card`）是**唯一**渲染页脚的一步：它把流式卡片全量重建成最终形态，页脚就在这次重建里加上。而卡片写满的兜底（`_rotate_oversize_card` / 拆卡）只挂在流式阶段的 `_do_flush` 上，完成态此前**没有**任何超限处理——撞上飞书的元素上限就只能连试三次然后 `mark_failed`，卡片停在流式态，页脚凭空不见。

  实测 mini-wiki 的 goal 卡片：

  ```
  CardKit complete attempt 0 failed: code=300305   # 300305 = 元素总数超限
  CardKit complete attempt 1 failed: code=300305
  CardKit complete attempt 2 failed: code=300305
  ERROR CardKit complete failed after 3 attempts: card_id=7716438375381863367 seq=107
  ```

  **改动**：完成态撞上超限时，丢掉工具步骤的展开明细（`detail` / `result_block` / `error_block`）后重试——面板仍逐条列出步骤名、状态与耗时，页脚、面板标题和正文全部保留，牺牲的只是展开后的细节。重试上限从 3 提到 4，退避封顶在 4 秒。

### 说明

- 与 0.14.2 的关系：那版让**流式阶段**的写满能换卡续写，这版补上**完成态**这一段。

## [0.15.4+fixed] - 2026-12-07

### 修复

- **`show_reasoning` 配在 `extra.card` 里现在也能生效。**

  插件此前只读 Hermes 的 `display.show_reasoning` / `display.platforms.<id>.show_reasoning`，而开关在语义上属于卡片，用户自然会写进卡片段：

  ```yaml
  platforms:
    feishu:
      extra:
        card:
          show_reasoning: true      # ← 此前被忽略
  display:
    show_reasoning: false           # ← 此前只有这个生效
  ```

  结果就是「工具面板照常出现、思考面板一个都没有」——`show_tool_use` 与 `show_reasoning` 是两个独立开关，前者没配自然照常。表现上像插件坏了，实际上只是开关放错了命名空间。

  现在读取顺序为：`extra.card.show_reasoning` → `display.platforms.<id>.show_reasoning` → `display.show_reasoning`。卡片段排在最前，因为它就在卡片配置里，离用户最近。

### 说明

- 未配置 `extra.card.show_reasoning` 时行为完全不变，原有 `display.*` 配置照旧生效。

## [0.15.3+fixed] - 2026-12-07

### 修复

- **没有可关联卡片的轮次不再退回官方纯文本。** goal 自动继续、后台轮次、计划任务这类轮次**没有入站消息**，因此 `HERMES_SESSION_MESSAGE_ID` 为空，`cards.interim()` 找不到该更新哪张卡（它靠 `find_source(source_id)` 定位）。此前这两条路径直接调用官方 `send()`，于是消息在聊天里是普通 `text`，与插件其余输出长得不一样——看起来就是"插件没生效"。

  实测 mini-wiki 的 goal 模式：最近 30 条消息里有 8 条是 `text`，全部出自这两条回退，内容包括 `⏳ Working — 6 min — iteration 20/300` 这类心跳，以及若干段本应显示在卡片里的中间叙述。

  **改动**：`send()` 在 interim 分支取不到 `source_id`（或找不到卡片）时不再回退，继续走下面的静态卡片分支；`send_or_update_status()` 改为委托 `self.send()`，让 `⏳ Working` 这类状态心跳同样以卡片呈现。空内容仍然走官方路径——没有内容可渲染，发一张空卡没有意义。

### 说明

- 静态卡片是"插件渲染的简化卡片"（只有 markdown，没有页脚与思考/工具面板），因为这些轮次没有 API 用量数据可填。

## [0.15.2+fixed] - 2026-12-07

### 新增

- **只展开最新的面板：新的思考/工具面板一出现，紧邻的上一个自动收起**，不必等整轮回答结束。

  此前流式过程中每个 reasoning / tool 面板都以 `expanded=True` 建出来，一轮里几个面板会同时摊开，正文被挤到屏幕外；只有收尾重建卡片时才按 `panel_expanded` 一起处理。现在在新面板出现的同一批 `batch_update` 里，追加一条只带 `{"expanded": false}` 的 `partial_update_element`，把紧邻的上一个面板收起来。

  飞书的组件级局部更新允许"更新组件内容或属性"（官方流式更新文档·能力特性），`expanded` 属于属性，因此可以单独下发；只传 `expanded` 而不重复携带面板内容，避免浪费卡片体积配额、也不干扰仍在对目标面板进行的增量写入。

  同一批 flush 里刚 `add` 的面板也会被纳入，因为它的 add 动作排在这条 collapse 之前——先加后收正是所需顺序。

### 配置

- 新增 `platforms.feishu.extra.card.collapse_previous_panel`（默认 `true`）。设为 `false` 可恢复旧行为：流式期间所有面板保持展开，收尾时统一处理。

### 说明

- 与 `panel_expanded` 是两件事：后者只决定**收尾后**的那张完成态卡片里面板开还是合。

## [0.15.1+fixed] - 2026-12-07

### 修复

- **插件加载不再超时，Windows 用户无需任何配置即可使用。**

  Hermes 给每个插件的 `import + register()` 只有 `plugins.load_timeout_seconds` 的预算（**默认 10 秒**）。官方 `feishu` 插件是 `bundled` 来源、适配器惰性加载，不占这份预算；本插件是 `git` 来源，全部代码都在预算内跑。而 `lark_oapi` 在 Windows 上首次 import 就要 **10-14 秒**（10728 个 `.py` 文件被 Defender 实时逐个扫描），于是加载必然超时。

  超时的后果不是"慢"，而是**静默失效**：Hermes 把随后的 `register_platform()` 与全部 `register_hook()` 当作无效调用丢弃。

  ```
  Failed to load plugin 'hermes-lark-streaming': load timed out after 60s
  Plugin 'hermes-lark-streaming' called register_platform() after its load timed out; ignored
  ```

  结果是插件显示 `enabled`、平台也连上了，但走的全是官方适配器——没有卡片、没有页脚。这也是"插件时灵时不灵"在 Windows 上的另一副面孔。

  **修法**：`register()` 只登记工厂函数与包装函数，真正的 import 推迟到首次校验/连接时发生，那时已不在加载超时窗口内。实测插件模块 import 从 10-14 秒降到 **0.04 秒**，注册阶段 `lark_oapi` 不在 `sys.modules` 中。在一台 Windows 机器上删除 `plugins.load_timeout_seconds`（回到默认 10 秒）后验证：注册成功、`Gateway running with 1 platform(s)`、零条 "ignored" 记录。

- `__main__.legacy_files()` 不再整文件读取 Hermes 核心模块（改为只读文件头部），避免启动时无谓的 I/O。

### 说明

- 若你此前照文档调高了 `plugins.load_timeout_seconds`（或给 Hermes 目录加了 Defender 排除），现在都可以撤回：本版不再需要。

## [0.15.0+fixed] - 2026-12-06

### 修复

- **「插件时灵时不灵」的根因：平台名改为与官方 `feishu` 同名，注册时覆盖它的适配器。**

  上游用独立平台名 `feishu-streaming`（commit `eb186c1`，本意是「避免内置 feishu 抢注册」），实际结果是 Hermes **同时连接两个平台**去消费同一个飞书 app 的消息——谁先抢到谁处理。同一台机器上的实测：

  | 处理消息的平台 | 消息数 | 实际结果 |
  |---|---|---|
  | `feishu`（官方适配器） | **1547** | 普通消息，卡片与页脚全丢 |
  | `feishu-streaming`（本插件） | 12 | 正常流式卡片 |

  约 **98% 的回复没有卡片**，且时好时坏难以复现。这与「插件好像没生效」的现象完全吻合。

  改为注册 `feishu` 后，`platform_registry` 的 last-writer-wins 覆盖官方适配器（`resolve_plugin_load_order` 按 `requires_plugins` 依赖排序，本插件排在官方 `feishu` 之后，因此是我们胜出）。注册日志与 `Platform 'feishu' re-registered` 出现在**同一毫秒**，即为覆盖生效的第一手证据。

### 变更（破坏性）

- 平台身份由 `feishu-streaming` 改为 `feishu`。**使用者无需改动任何配置**（仍只配 `platforms.feishu`），也**不再需要**按旧文档去关闭 `platforms.feishu`。
- 若你为旧文档加过 `platforms.feishu-streaming` 段（或把它设成 `enabled: false`），请删除该段。
- 旧会话键 `...:feishu-streaming:...` 失效（Hermes 会记录 `Skipping invalid routing entry` 并跳过），新消息使用 `feishu:` 键；旧飞书线程不续。
- Cron 投递目标保持 `feishu:<chat_id>`，**不需要**改成 `feishu-streaming:<chat_id>`。

### 新增

- 插件注册时输出一条 INFO 日志，记录平台名与适配器类名，作为「同名覆盖是否生效」的第一手排查证据。

## [0.14.2+fixed] - 2026-12-06

### 修复

- **长任务的卡片写满后不再退化成普通消息**：识别飞书的卡片超限错误（`11310` 元素数量、`200860` 卡片体积、`300305` 元素总数），命中后自动**换卡续写**——封掉写满的旧卡，把尚未写入的内容重建到新卡上。此前插件只按元素数量判断（阈值 180），而长任务常常元素数远低于该值就先把卡片体积撑爆（实测 84 个元素即触发），更新被飞书拒绝后回答退回普通消息，页脚与思考面板一并丢失。
- 错误识别与飞书官方 `aamp` 实现对齐：在错误码之外再做一次大小写无关的文案匹配。飞书不同接口返回的码与文案并不一致（`11310` 是 `230099` 的子码，`200860`/`300305` 是独立码），只认码必然漏判。
- 换卡后的重跑设有上限（4 次），防止新卡立刻又被撑满时无限重跑。

### 说明

- 修复参考了飞书官方 `larksuite/aamp` 的 `isCardUpdateTooLargeError` / `rotateStreamCardAfterUpdateFailure` 策略。
- 新增 5 个测试覆盖错误识别与换卡行为；原有 403 个测试全部保持通过。

## [0.14.1+fixed] - 2026-12-06

上游 `0.14.0` 的兼容性修复分支（本仓库 `Papulatus/hermes-lark-streaming-fixed`）。插件 ID、配置项与卡片行为与上游保持一致，仅修复加载兼容性——从上游切换过来只需更换安装地址。

### 修复

- **兼容 Hermes >= 0.23.6（致命）**：飞书移出内核后，官方模块路径由 `plugins.platforms.feishu` 变为 `hermes_plugins.feishu`。原先的硬 import 使插件在加载阶段即失败，日志报 `Failed to load plugin 'hermes-lark-streaming': No module named 'plugins.platforms.feishu'`，飞书流式卡片完全失效。现改为**双路径回退**——优先 `hermes_plugins.feishu`，回退 `plugins.platforms.feishu`——新旧 Hermes 均可加载。
- 官方适配器的辅助接口（`FeishuAdapter._load_settings`、`feishu_deps_present`、`check_feishu_requirements`、`interactive_setup`、`_apply_yaml_config`）在官方插件 v2.0.0 中签名未变，注册逻辑无需改动；本修复只涉及 import 解析，不改动任何渲染行为。
- 版本号改用 `<上游 patch+1>+fixed` 形式，本分支首版为 `0.14.1+fixed`。写 `+fixed` 而非 `-fixed`：后者不符合 PEP 440，会让 Hermes 的版本比较（`packaging.version.Version`）抛异常，使 `plugins check-updates` 恒返回「未知」。

### 说明

- **官方 `feishu` 插件必须保持启用**：本插件复用其适配器基类与连接能力，只替换展示层；禁用官方插件会连带使本插件失效。正确组合为官方 `feishu` 启用 + 本插件启用 + 其它独立平台 ID 的卡片插件禁用。
- 已在真实飞书环境验收：Hermes 0.23.6 下加载、卡片创建、流式更新、思考面板折叠、五字段页脚（`status`/`elapsed`/`context`/`model`/`tokens`）渲染均正常；覆盖 macOS 宿主与 Linux 容器两种部署。

## [0.14.0] - 2026-11-02

### 变更

- 要求 Hermes `>= 0.22.0`，改用原生平台注册、流式帧、观察 Hook 和独立发送器，保留 `feishu` 平台身份及既有卡片渲染。(#119)
- 移除全部 AST 注入、源码备份/恢复及旧补丁命令；升级前须使用旧发行包卸载注入。
- 卡片样式配置移至 `platforms.feishu.extra.card`；上下文占用使用宿主真实用量（含缓存输入），默认单行页脚为 `status`、`elapsed`、`context`、`model`。
- 工具面板不再展示成功结果正文，参数与错误摘要限制为 200 字。
- 安装说明收敛到 README，升级步骤移至 MIGRATION.md；保留既有截图，移除每日 upstream main 检查，改用固定宿主版本 CI。

### 新增

- CardKit 序号冲突有限重试，同一操作复用幂等 ID；增加真实飞书出站验收脚本。
- 增加回合隔离、原生注册/流式消费、独立投递和渲染回归测试；发布前检查 Hermes 0.22.0 和 0.22.5。

### 修复

- 移除按卡龄清理活动回合的 TTL，避免长任务被新消息中断并吞掉后续正文。
- 修复默认光标及结构更新导致的重复流式，以及思考文本混入正文的问题。
- 修复刷新请求期间新正文、思考或图片就绪状态被覆盖、图片上传后不刷新，以及删除卡片后继续更新的问题。
- 修复工具结果晚于正文时重复创建面板、重复开始事件不幂等，以及澄清结束后原卡片工具状态与等待提示不更新的问题。
- 修复命令参数脱敏保留原值的问题；验收脚本检查停止卡片的实际收尾结果，避免误报成功。

### Changed

- Require Hermes `>= 0.22.0` and use native platform registration, stream frames, observation hooks, and a standalone sender while preserving the `feishu` identity and existing card renderer. (#119)
- Remove all AST injection, core-source backup/restore logic, and legacy patch commands. Remove old injections with the OLD release before upgrading.
- Move card settings to `platforms.feishu.extra.card`. Show context usage from actual host metrics, including cached input; the default single-line footer contains `status`, `elapsed`, `context`, and `model`.
- Hide successful tool-result bodies and limit argument and error summaries to 200 characters.
- Consolidate installation instructions in README and upgrade steps in MIGRATION.md. Retain existing screenshots and replace daily upstream-main checks with CI against pinned host versions.

### Added

- Add bounded CardKit sequence-conflict retries that reuse the same operation ID, plus a real Feishu outbound smoke script.
- Add regression tests for turn isolation, native registration/stream consumption, standalone delivery, and rendering. Check Hermes 0.22.0 and 0.22.5 before publishing.

### Fixed

- Remove age-based active-turn TTL cleanup so new messages cannot terminate long tasks and silently discard later output.
- Fix repeated streaming caused by cursors and structural updates, and prevent reasoning text from leaking into answers.
- Preserve answer, reasoning, and image-ready updates arriving during API requests; refresh uploaded images and stop updating deleted cards.
- Fix duplicate panels for late tool results, make repeated tool-start events idempotent, and update the original card's tool status and waiting prompt after clarification ends.
- Fix command-argument redaction retaining original values. Verify stop-card completion in the smoke script to avoid false success reports.

## [0.13.0] - 2026-09-22

### 变更

- 要求 Hermes `>= 0.21.1` 的 split gateway/cron 布局，移除旧的单文件注入路径。
- 固定 Hermes 0.21.1 测试源码清单，复用 Git 忽略的本地缓存，并校验源文件哈希。
- 精简流式卡片初始构建和会话清理逻辑，删除未使用的接口与分支。
- 缓存 AST 和测试编译结果，降低兼容性测试耗时。

### Changed

- Require Hermes `>= 0.21.1` split gateway/cron layout and remove the legacy monolithic injection path.
- Pin the Hermes 0.21.1 fixture manifest, reuse the Git-ignored local cache, and verify source hashes.
- Simplify initial streaming-card construction and session cleanup by removing unused APIs and branches.
- Cache AST indexes and compiled test fixtures to reduce compatibility-test time.

## [0.12.0] - 2026-07-31

### 新增

- 新增 `streaming.width_mode`，可选 `default`、`compact`、`fill`，控制流式卡片与完成态卡片的宽度模式。(#81) 感谢 @DarkMagicCK.
- 新增 `display.platforms.feishu.show_tool_use`（可回退到 `display.show_tool_use`）开关，可在流式和完成态卡片中隐藏工具调用面板；默认开启以保持兼容。(#91) 感谢 @DongCarzy.

### 修复

- 适配 Hermes 0.19 运行时：支持 TurnRunner 上下文与多个流式回调，修复 `/stop`、中断、队列 follow-up 的卡片生命周期及原生重复投递问题。(#93)
- Gateway 事件循环不可用时，cron 任务仍可独立发送 Feishu/Lark 卡片，并保证并发 worker 只初始化一次客户端。(#94)
- 按 Hermes profile 隔离流式控制器与凭据，支持嵌套 gateway 平台配置和 Lark 域名。
- 修复 CardKit 回复失败时的重建重试，并正确处理同消息 ID 的 follow-up 会话重入。(#96)

### Added

- Add `streaming.width_mode` with `default`, `compact`, and `fill` options to control the width of streaming and completion cards. (#81) Thanks @DarkMagicCK.
- Add `display.platforms.feishu.show_tool_use` with a `display.show_tool_use` fallback to hide tool-use panels in both streaming and completion cards. It defaults to enabled for backward compatibility. (#91) Thanks @DongCarzy.

### Fixed

- Adapt to Hermes 0.19: support TurnRunner contexts and multiple stream callbacks, and fix card lifecycle handling for `/stop`, interrupts, queued follow-ups, and duplicate native delivery. (#93)
- Allow cron jobs to deliver Feishu/Lark cards without an available gateway event loop, while safely initializing the client once across concurrent workers. (#94)
- Isolate streaming controllers and credentials by Hermes profile, including nested gateway platform configuration and the Lark domain.
- Retry CardKit rebuilds after reply failures and correctly handle same-message-ID follow-up session re-entry. (#96)

## [0.11.2] - 2026-07-01

### 修复

- 修复 Telegram 消息重复发送两遍的问题。(#76)
- 修复长回答 / 多工具调用时 CardKit `300313` 报错死循环、卡片卡住并回退纯文本的问题。(#49, #63)

### Fixed

- Fix Telegram messages being delivered twice. (#76)
- Fix the CardKit `300313` death-loop that froze the card and fell back to plain text on long answers / many tool calls. (#49, #63)

## [0.11.0] - 2026-06-18

### 新增

- `status` 命令自动检测并展示 Hermes 的 Python 解释器路径与安装目录，并在 CLI 运行于非 Hermes 解释器时给出警告。(#73)
- 新增 `INSTALL.md` 结构化安装指南（定位 Python → 安装 → 验证 → 配置凭据 → 注入 → 重启），覆盖 Feishu 与 Lark/Larksuite，供 AI agent 或人按步执行。
- README 安装章节简化为指向 `INSTALL.md`，AI agent 的 curl 目标改为 `INSTALL.md`。(#73)

### 变更

- 以 `which hermes` 作为定位 Hermes 的主信号（解析 CLI wrapper 的 exec 行或 shebang 反推 venv Python），`_code_roots` 作为多候选根兜底，覆盖 per-user、root-mode（`/usr/local/lib/hermes-agent`）、自定义 `HERMES_HOME` 等安装布局。(#73)
- 将 `HERMES_HOME` 解析收敛为 `config.hermes_home()` 单一来源，patcher 与 config 不再各自独立计算；运行时 `HERMES_HOME` 变化立即生效。(#73)

### 修复

- 修复标准布局下模块路径定位丢包名前缀的隐患（曾解析为 `hermes-agent/run.py` 而非 `hermes-agent/gateway/run.py`）。(#73)

### Added

- The `status` command now auto-detects and reports Hermes's Python interpreter path and install directory, warning when the CLI runs under a different interpreter. (#73)
- New `INSTALL.md` structured installation guide (locate Python → install → verify → configure credentials → inject → restart), covering Feishu and Lark/Larksuite, designed for AI agents or humans to execute step by step.
- README install sections simplified to point at `INSTALL.md`; the AI agent curl target changed to `INSTALL.md`. (#73)

### Changed

- Adopt `which hermes` as the primary signal for locating Hermes (parses the CLI wrapper's exec line or shebang to recover the venv Python), with `_code_roots` as a multi-candidate fallback covering per-user, root-mode (`/usr/local/lib/hermes-agent`), and custom `HERMES_HOME` layouts. (#73)
- Consolidate `HERMES_HOME` resolution into a single `config.hermes_home()` source so the patcher and config no longer compute it independently; runtime `HERMES_HOME` changes take effect immediately. (#73)

### Fixed

- Fix a latent path-resolution bug where the standard layout dropped the package prefix (resolving to `hermes-agent/run.py` instead of `hermes-agent/gateway/run.py`). (#73)

---

## [0.10.8] - 2026-06-18

### 修复

- 修复自托管 / 国际版（Larksuite）场景下 `base_url` 配置不生效的问题，请求现在正确路由到自定义域名。(#69)
- 修复多次拆卡时分片密封计数异常的问题。(#67)

### Fixed

- Fix `base_url` config being ignored for self-hosted / Larksuite (international) deployments; requests now route to the configured domain. (#69)
- Fix incorrect segment sealing count during multi-split card rollover. (#67)

---

## [0.10.5] - 2026-06-10

### 新增

- Cron 推送卡片支持 header，显示任务名称和运行时间。修复 #57. (#59)

### 修复

- 自动发现 pip 安装的 Hermes 模块路径，不再依赖 git clone 标准目录布局。修复 #55. (#58)

### Added

- Cron delivery cards now support an optional header showing task name and run time. Fixes #57. (#59)

### Fixed

- Auto-discover Hermes module paths for pip-installed scenarios, no longer requiring the standard git-clone directory layout. Fixes #55. (#58)

---

## [0.10.3] - 2026-06-09

### 新增

- Queued follow-up hooks：支持 Hermes queue 模式下连续消息的卡片生命周期管理，正确传递 completion ID。(#53)

### 修复

- 重试飞书 CardKit 瞬态服务端错误（1663、300000），扩展 gateway timeout 2200 的重试范围至所有 CardKit 操作。(#52)
- 去重 cron 卡片推送到同一 chat_id 的情况。

### Added

- Queued follow-up hooks for streaming card lifecycle under Hermes queue busy mode, propagating completion ID correctly. (#53)

### Fixed

- Retry transient Feishu CardKit server errors (1663, 300000) in addition to gateway timeout 2200 across all CardKit operations. (#52)
- Deduplicate cron card delivery to the same chat_id.

---

## [0.10.0] - 2026-06-05

### 新增

- 卡片外观配置：Header/Footer 开关、正文/Footer 文字大小，流式阶段和完成态均生效。(#18, #47)

  ```yaml
  streaming:
    header:
      enabled: true      # 卡片 header，默认 false
    body:
      text_size: heading  # 正文文字大小，默认 normal_v2
    footer:
      enabled: true       # 卡片 footer，默认 true
      text_size: notation # Footer 文字大小，默认 notation
  ```

  文字大小有效值见[飞书文档](https://open.feishu.cn/document/feishu-cards/card-json-v2-components/content-components/plain-text)。

- Batch update 诊断日志，用于排查 300313 错误。(#49)

### Added

- Card style configuration: `streaming.header.enabled`, `streaming.footer.enabled`, `streaming.body.text_size`, `streaming.footer.text_size`, applied in both streaming and completion phases. (#18, #47)

  ```yaml
  streaming:
    header:
      enabled: true      # card header, default false
    body:
      text_size: heading  # answer body text size, default normal_v2
    footer:
      enabled: true       # card footer, default true
      text_size: notation # footer text size, default notation
  ```

  See [Feishu docs](https://open.feishu.cn/document/feishu-cards/card-json-v2-components/content-components/plain-text?lang=en-US) for valid `text_size` values.

- Diagnostic logging for CardKit batch update failures to aid 300313 troubleshooting. (#49)

---

## [0.9.5] - 2026-06-03

### 修复

- 修复多个 dirty tool segment 同时增长时跨段阈值溢出导致卡片超限的问题。修复 #45. (#46)
- 消除纯 answer 流式阶段冗余的 batch_update 调用：用 tool step 内容快照比较替代 tool_end_offset > 0 条件，正确清理 open tool segment 的 dirty 标志。

### Fixed

- Fix multiple dirty tool segments growing simultaneously causing element threshold overflow. Fixes #45. (#46)
- Eliminate redundant batch_update calls during pure answer streaming by replacing tool_end_offset > 0 guard with content-level snapshot comparison for open tool segment dirty clearing.

---

## [0.9.3] - 2026-06-02

### 修复

- 修复卡片拆分后新卡片中段元素未正确创建的问题。(#44)

### Fixed

- Fix segment elements not being created in the new card after card split. (#44)

---

## [0.9.2] - 2026-06-01

### 修复

- CardKit 创建失败时正确回退纯文本回复，瞬态网关超时自动重试。(#40)
- 运行时加固：原子写入防止崩溃损坏文件、`on_feishu_normalize` 容错、`get_controller` 线程安全单例。(#42)

### Fixed

- Properly fall back to plain text when CardKit creation fails; retry transient gateway timeouts. (#40)
- Runtime hardening: atomic writes prevent crash corruption, `on_feishu_normalize` error handling, thread-safe `get_controller` singleton. (#42)

---

## [0.9.0] - 2026-05-29

### Highlights

- 后台任务卡片推送：`/background`（`/btw`）任务完成后以 CardKit v2.0 卡片形式推送，支持话题内回复。修复 #38. (#39)
- 升级：
  ```bash
  cd hermes-lark-streaming
  git pull
  HERMES_PYTHON=~/.hermes/hermes-agent/venv/bin/python3
  $HERMES_PYTHON -m hermes_lark_streaming uninstall
  $HERMES_PYTHON -m hermes_lark_streaming install
  hermes gateway restart
  ```

### Highlights

- Background task card delivery: `/background` (`/btw`) task results delivered as CardKit v2.0 cards with topic-aware reply. Fixes #38. (#39)
- Upgrade:
  ```bash
  cd hermes-lark-streaming
  git pull
  HERMES_PYTHON=~/.hermes/hermes-agent/venv/bin/python3
  $HERMES_PYTHON -m hermes_lark_streaming uninstall
  $HERMES_PYTHON -m hermes_lark_streaming install
  hermes gateway restart
  ```

---

## [0.8.4] - 2026-05-28

### 变更

- 内部模块重构：重组子包结构、引入 StrEnum/TypedDict、移除旧版 hook
- 卡片内 markdown 表格渲染上限从 3 提升至 5

### Changed

- Internal refactor: reorganize sub-packages, introduce StrEnum/TypedDict, remove legacy hook
- Raise markdown table rendering limit in cards from 3 to 5

---

## [0.8.0] - 2026-05-27

### 变更

- 移除非线性模式，简化插件逻辑
- 移除 `streaming.linear` 配置项，所有会话统一走 CardKit 流式路径
- CardKit 创建失败时直接交回 gateway 默认回复，不再降级到 IM PATCH

### Changed

- Remove non-linear mode to simplify plugin logic
- Remove `streaming.linear` config option; all sessions now use CardKit streaming path
- CardKit creation failure now yields to gateway default reply instead of falling back to IM PATCH

---

## [0.7.3] - 2026-05-26

### 修复

- 修复短回复场景下 CardKit 卡片未正确收尾的异步竞态问题。修复 #32. (#34)
- 修复 Clarify 工具面板重复显示问题文本为原始代码块。修复 #33. (#35)

### Fixed

- Fix CardKit completion race condition in short-reply scenarios where streaming card may not finalize correctly. Fixes #32. (#34)
- Fix Clarify tool panel rendering question text as redundant raw code block. Fixes #33. (#35)

## [0.7.1] - 2026-05-26

### 新增

- 支持 `HERMES_HOME` 环境变量自定义安装路径，与 Hermes 主程序保持一致。修复 #30. (#31)

### Added

- Support `HERMES_HOME` environment variable for custom installation path, aligning with Hermes's own `hermes_constants.get_hermes_home()`. Fixes #30. (#31)

## [0.7.0] - 2026-05-22

### Highlights

- Cron 卡片推送：定时任务结果以飞书 CardKit v2.0 卡片形式发送，保留 Markdown 渲染。修复 #15. (#20)

### 新增

- 完成态面板折叠配置：`streaming.panel_expanded` 控制推理面板和工具面板在完成态卡片中的展开/折叠，默认折叠。修复 #28. (#29)

### 变更

- 线性模式完成态卡片中工具面板和推理面板默认折叠
- 非线性模式完成态卡片中推理面板默认折叠（此前为展开）

### Highlights

- Cron card delivery: scheduled job results sent as Feishu CardKit v2.0 cards, preserving Markdown rendering. Fixes #15. (#20)

### Added

- `streaming.panel_expanded` config option to control reasoning and tool panel state in completion cards, collapsed by default. Fixes #28. (#29)

### Changed

- Tool and reasoning panels in linear completion card now collapsed by default
- Reasoning panel in non-linear completion card now collapsed by default (previously expanded)

---

## [0.6.8] - 2026-05-22

### 修复

- 修复飞书引用消息的虚假 thread_id 导致卡片回复到错误消息的问题
- 新增 NORMALIZE hook，在消息处理前修正飞书引用消息的 thread_id
- 引入 anchor_id 机制，分离会话标识和卡片投递目标

### Fixed

- Fix card replying to the quoted message instead of the user's new message on Feishu quote
- Add NORMALIZE hook to clear false thread_id on Feishu quoted messages before processing
- Introduce anchor_id mechanism to separate session identity from card delivery target

---

## [0.6.7] - 2026-05-22

### 变更

- 线性模式默认开启（`streaming.linear` 默认值改为 `true`）

### 修复

- 修复飞书群聊中引用消息时，卡片仅显示 Done. 的问题。修复 #24. (#25)
- 需要重新安装插件：
  ```bash
  HERMES_PYTHON=~/.hermes/hermes-agent/venv/bin/python3
  $HERMES_PYTHON -m pip install -e .
  $HERMES_PYTHON -m hermes_lark_streaming uninstall
  $HERMES_PYTHON -m hermes_lark_streaming install
  ```

### Changed

- Linear mode now enabled by default (`streaming.linear` defaults to `true`)

### Fixed

- Fix Feishu quoted messages showing only Done. in the card. Fixes #24. (#25)
- Requires reinstall:
  ```bash
  HERMES_PYTHON=~/.hermes/hermes-agent/venv/bin/python3
  $HERMES_PYTHON -m pip install -e .
  $HERMES_PYTHON -m hermes_lark_streaming uninstall
  $HERMES_PYTHON -m hermes_lark_streaming install
  ```

---

## [0.6.5] - 2026-05-22

### Highlights

- 线性模式多卡拆分：长对话自动在飞书卡片元素接近 200 上限时拆分为多张卡片，数据完整不丢失
- 超长工具调用拆分：单个工具面板步骤过多时按 step 边界拆分到多张卡片

### 修复

- 修复长对话导致飞书卡片元素超限（300305）的问题。修复 #21. (#23)
- 修复长输出底部 markdown 表格失效的问题。修复 #14. (#23)

### Highlights

- Linear mode multi-card split: automatically splits into multiple cards when approaching Feishu's 200-element limit, preserving all data
- Oversized tool call split: splits tool panels with too many steps across cards at step boundaries

### Fixed

- Fix long conversations exceeding Feishu card element limit (300305). Fixes #21. (#23)
- Fix markdown tables at bottom of long outputs not rendering. Fixes #14. (#23)

---

## [0.6.2] - 2026-05-21

### 修复

- 延迟自我进化消息（background review）到卡片完成后再发送，避免流式卡片被新消息打断。需要重新安装插件：
  ```bash
  HERMES_PYTHON=~/.hermes/hermes-agent/venv/bin/python3
  $HERMES_PYTHON -m pip install -e .
  $HERMES_PYTHON -m hermes_lark_streaming uninstall
  $HERMES_PYTHON -m hermes_lark_streaming install
  ```

### 变更

- 线性模式 flush 从 3 步（step1 reasoning/answer → step2 text → step3 tool）合并为 2 步（step1 按 segment 顺序处理所有结构性变更 → step2 text），减少 1 次 API 调用。
- `print_frequency_ms` 从 35 调整为 15，提升打字机渲染流畅度。

### Fixed

- Defer self-evolution messages (background review) until card completion, preventing streaming card from being interrupted by new messages. Requires reinstall:
  ```bash
  HERMES_PYTHON=~/.hermes/hermes-agent/venv/bin/python3
  $HERMES_PYTHON -m pip install -e .
  $HERMES_PYTHON -m hermes_lark_streaming uninstall
  $HERMES_PYTHON -m hermes_lark_streaming install
  ```

### Changed

- Linear mode flush merged from 3 steps into 2, process structural changes in segment order, reducing API calls.
- `print_frequency_ms` adjusted from 35 to 15 for smoother typewriter rendering.

---

## [0.6.0] - 2026-05-20

### Highlights

- 线性模式：按事件顺序动态渲染思考、工具调用、回答内容（推理、工具调用不再收纳置顶）
  ![linear](assets/linear.jpg)
- 开启方式：在 `~/.hermes/config.yaml` 中添加：
  ```yaml
  streaming:
    enabled: true
    linear: true
  ```
- 注意：线性模式将在稳定后作为默认模式

### 新增

- `LinearState` 扁平段管理器，按事件顺序管理 reasoning / answer / tool 段。
- `_do_linear_flush` 三步流水线：batch 创建元素 → stream 文本 → batch 更新 tool 面板。
- `build_linear_complete_card` 按段顺序渲染完成态卡片。

### Highlights

- Linear single-card mode: dynamically renders reasoning / answer / tool elements within one CardKit v2.0 card in event arrival order, supporting multi-round conversations with typewriter effect throughout.
  ![linear](assets/linear.jpg)
- Enable by adding to `~/.hermes/config.yaml`:
  ```yaml
  streaming:
    enabled: true
    linear: true
  ```
- Note: Linear mode will become the default mode once stabilized

### Added

- `LinearState` flat segment manager for reasoning / answer / tool segments in event arrival order.
- `_do_linear_flush` three-step pipeline: batch create elements → stream text → batch update tool panels.
- `build_linear_complete_card` renders completion card in segment order.

---

## [0.5.2] - 2026-05-15

### 变更

- 拆分 `cardkit.py`（646 行）为 `cardkit.py` + `cardkit_md.py` + `cardkit_i18n.py`，按职责分离。
- 拆分 `controller.py`（797 行）为 `controller.py` + `controller_mixin.py`，异步卡片操作提取为 `ControllerMixin`。

### 修复

- `show_reasoning` 配置项改为每次访问时重新读取配置文件，支持运行时热更新，无需重启。

### Changed

- Split `cardkit.py` (646 lines) into `cardkit.py` + `cardkit_md.py` + `cardkit_i18n.py` by responsibility.
- Split `controller.py` (797 lines) into `controller.py` + `controller_mixin.py`, extracting async card operations into `ControllerMixin`.

### Fixed

- `show_reasoning` config now re-reads the config file on every access, allowing runtime hot-reload without restart.

---

## [0.5.0] - 2026-05-15

### Highlights

- 原生推理流式展示：实时展示模型原生推理过程，打字机效果逐字输出。
  ![reasoning](assets/reasoning.jpg)

  开启方式（二选一）：
  - 在 `~/.hermes/config.yaml` 中配置 `display.platforms.feishu.show_reasoning: true`
  - 在对话中发送 `/reasoning on` 即可开启

### 新增

- 新增第 8 个 hook `on_reasoning_delta`，注入 `agent.reasoning_callback`，接收模型原生推理增量。
- `Config.show_reasoning` 配置项，支持平台级（`display.platforms.feishu.show_reasoning`）和全局（`display.show_reasoning`）两级配置。
- `build_streaming_card_v2` 新增 `show_reasoning` 参数，启用时预置空 reasoning 面板。
- reasoning 面板标题：空内容时显示"Thinking/思考中"，有内容后切换为"Thought/思考"。

### 变更

- 统一三处卡片元素顺序为 reasoning → tool → answer。
- `_build_reasoning_panel` 新增 `expanded`、`element_id` 参数，标题改为 `plain_text` + `text_color: grey` + `text_size: notation`，与工具面板风格一致。
- IM fallback 路径 reasoning 展示条件从 `if reasoning_text and not text` 改为 `if reasoning_text`，始终展示推理内容。

### Highlights

- Native reasoning streaming: display model's native reasoning process in real-time with typewriter effect.
  ![reasoning](assets/reasoning.jpg)

  Enable (either option):
  - Set `display.platforms.feishu.show_reasoning: true` in `~/.hermes/config.yaml`
  - Send `/reasoning on` in the conversation to enable

### Added

- Add 8th hook `on_reasoning_delta` that injects `agent.reasoning_callback` to receive native reasoning deltas.
- `Config.show_reasoning` property with platform-level (`display.platforms.feishu.show_reasoning`) and global (`display.show_reasoning`) fallback.
- `build_streaming_card_v2` gains `show_reasoning` param — when enabled, pre-adds an empty reasoning panel.
- Reasoning panel title shows "Thinking" when empty, switches to "Thought" when content arrives.

### Changed

- Unify element order to reasoning → tool → answer across all card builders.
- `_build_reasoning_panel` gains `expanded` and `element_id` params; title changed to `plain_text` + `text_color: grey` + `text_size: notation` to match tool panel style.
- IM fallback reasoning display condition changed from `if reasoning_text and not text` to `if reasoning_text` — always show reasoning content.

---

## [0.4.5] - 2026-05-12

### 修复

- 修复 `_do_update_card` 在流式模式关闭后仍调用 `cardkit_stream_element`，产生大量 300309 错误刷屏日志的问题。修复 #7. (#9) 感谢 @Mxin-9527.
- 修复 `_do_complete` 重试全失败后会话状态被错误设为 `COMPLETED`，应为 `FAILED`。修复 #7. (#9)
- 修复 markdown 表格降级未应用到所有渲染路径的问题。 (#8) 感谢 @Bandersnatch0x.

### 变更

- 新增 ruff lint/format 和 mypy 类型检查，统一代码风格。 (#6)

### Fixes

- Fix `_do_update_card` calling `cardkit_stream_element` after streaming mode closed, causing excessive 300309 errors in logs. Fixes #7. (#9) Thanks @Mxin-9527.
- Fix `_do_complete` incorrectly setting session state to `COMPLETED` after all retries failed — should be `FAILED`. Fixes #7. (#9)
- Fix markdown table downgrade not applied to all render paths. (#8) Thanks @Bandersnatch0x.

### Changed

- Add ruff lint/format and mypy type checking for consistent code style. (#6)

---

## [0.4.3] - 2026-05-12

### 修复

- 修复 `message_id` 为 `None` 时 `on_message_started` 崩溃（`TypeError: 'NoneType' object is not subscriptable`），导致后续所有流式卡片失效直到重启。修复 #4. (#5) 感谢 @gitteeee.
- 修复 `_prune_stale_sessions` 遇到 `None` 键时崩溃的问题。修复 #4. (#5)

### Fixed

- Fix `on_message_started` crash when `message_id` is `None` (`TypeError: 'NoneType' object is not subscriptable`), which broke all subsequent streaming cards until gateway restart. Fixes #4. (#5) Thanks @gitteeee.
- Fix `_prune_stale_sessions` crash when encountering `None` keys in session map. Fixes #4. (#5)

---

## [0.4.2] - 2026-05-11

### 变更

- 优化流式卡片打字机渲染频率（35ms/字），减少文字积压导致的突然上屏。
- 清理流式卡片构建函数中的冗余代码。

### Changes

- Optimized streaming card typewriter rendering frequency (35ms/char) to reduce sudden text appearance.
- Cleaned up redundant code in streaming card builder.

## [0.4.1] - 2026-05-11

### 变更

- Footer 默认布局改为单行紧凑模式（`[[status, elapsed, context, model]]`），`show_label` 默认改为 `false`。
- 重构 README 章节，调整顺序并合并降级策略到工作原理，新增更新章节。

### 新增

- 新增 GitHub Actions release workflow，推送 `v*` tag 时自动从 CHANGELOG.md 提取内容创建 release。

### Changed

- Footer default layout changed to single-row compact mode (`[[status, elapsed, context, model]]`), `show_label` default changed to `false`.
- Restructured README sections, merged degradation strategy into How It Works, added Update section.

### Added

- Add GitHub Actions release workflow that auto-creates releases from CHANGELOG.md on `v*` tag push.

---

## [0.4.0] - 2026-05-10

### 重要修复

- 修复工具调用后卡片输出丢失流式效果：长空闲恢复时节流定时器被反复重设，导致文字累积但从未推送到卡片。
- 修复完成态卡片丢失工具调用前的文字：多轮对话中完成态只保留了最后一轮内容，工具调用前的文字被丢弃。

### 新增

- 新增 `update_card`、`tool_update`、`do_complete` 的 info 级别日志，方便排查流式输出问题。

### Fixes

- Fix card losing streaming effect after tool calls: throttle timer was endlessly rescheduled during long-gap recovery, causing text to accumulate but never flush to the card.
- Fix completion card losing text before tool calls: in multi-turn conversations, only the last turn's content was kept, discarding earlier text.

### Added

- Add info-level logs for `update_card`, `tool_update`, and `do_complete` events to aid streaming output debugging.

---

## [0.3.0] - 2026-05-09

### Highlights

- 消息打断处理：用户发送新消息可中断正在生成的回复，支持嵌套中断（A→B→C）
  ![interrupt](assets/interrupt.jpg)

### 新增

- 新增第 7 个 hook `on_message_interrupted`，处理用户发送新消息打断正在处理的回复。
- `_interrupt_map` 机制：中断时映射旧消息 ID → 新消息 ID，`on_completed` 通过重定向将旧消息的完成结果传递给新会话。
- 支持嵌套中断（A→B→C），自动更新映射链。

### 修复

- 修复消息打断时旧卡片未终止、新卡片未创建的问题。

### Highlights

- Message interrupt handling: send a new message to interrupt the ongoing reply, with nested interrupt support (A→B→C)
  ![interrupt](assets/interrupt.jpg)

### Added

- Add 7th hook `on_message_interrupted` for handling message interrupts when user sends a new message while agent is still processing.
- `_interrupt_map` mechanism: maps old message ID → new message ID on interrupt, `on_completed` redirects the old message's completion to the new session.
- Support nested interrupts (A→B→C) with automatic chain update.

### Fixed

- Fix old card not terminated and new card not created on message interrupt.

---

## [0.2.0] - 2026-05-09

### 新增

- 使用 CardKit batch_update API 延迟渲染工具面板，首次工具调用时插入，后续事件仅局部更新，避免重建整个卡片。
- 新增 patcher 测试，基于 Hermes 环境中的真实 run.py 执行注入/移除/幂等性/备份恢复测试。

### 修复

- 修复 `tool_panel_added` 标志在 API 调用前被设置，导致失败后无法正确重试的问题。
- 修复模型在同次响应中先输出文本再调用工具时，工具面板不更新的问题。
- 修复卡片创建失败时未正确让出给 gateway 默认回复的问题。

### Added

- Use CardKit batch_update API to lazy-render tool panel — insert on first tool event, then update element locally, avoiding full card rebuilds.
- Add patcher tests using real run.py from Hermes environment for inject/remove/idempotency/backup-restore coverage.

### Fixed

- Fix `tool_panel_added` flag being set before API call, preventing correct retry on failure.
- Fix tool panel not updating when model outputs text before tool calls in the same streaming response.
- Fix card creation failure not yielding to gateway default reply.

---

## [0.1.1] - 2026-05-08

### 新增

- 新增 `AGENTS.md`，包含架构概览与开发指南。

### 变更

- 精简 `optimize_markdown_style`，移除不必要的 `<br>` 间距逻辑（连续标题、表格、代码块前后填充）。空行压缩已足够适配 CardKit 渲染。
- 移除 5 个模块中的冗余代码。

### Added

- Add `AGENTS.md` with architecture overview and development guide.

### Changed

- Simplify `optimize_markdown_style` by removing unnecessary `<br>` spacing logic (consecutive headers, tables, code-block padding). Blank-line compression is sufficient for CardKit rendering.
- Remove redundant code across 5 modules.

---

## [0.1.0] - 2026-05-08

### 新增

- `hermes-lark-streaming` 初始版本 — 基于飞书 CardKit v2.0 的 Hermes Gateway 实时流式卡片插件。
- 通过 CardKit `streaming_mode` 实现打字机效果的流式输出。
- 展示推理/思考内容。
- 实时工具调用状态追踪，含图标、结果块和错误块。
- CardKit 流式失败或频控时自动降级到 IM PATCH。
- 完成态卡片，页脚展示元数据（耗时、模型、token 用量、上下文窗口）。
- `UnavailableGuard` — 源消息被删除或撤回时自动终止后续更新。
- `ImageResolver` — 异步识别 markdown 图片 URL，下载并上传为飞书 `img_key`。
- AST 注入 6 个 hook 到 `gateway/run.py`（`on_message_started`、`on_answer_delta`、`on_thinking_delta`、`on_tool_updated`、`on_message_completed`、`on_message_aborted`）。
- CLI 命令：`install`、`uninstall`、`verify`、`status`、`restore`。

### 变更

- 在 README 中明确说明插件必须安装到 Hermes 自身的 Python 虚拟环境中（`~/.hermes/hermes-agent/venv/bin/python3`），而非系统 Python。避免 gateway 启动后因找不到插件而失败。

### 修复

- 移除 `strip_reasoning_tags()` 末尾的 `.strip()`，保留换行符以支持 CardKit 流式渲染。Markdown 格式（加粗、代码块、表格、列表）现在在流式阶段即可正确渲染，不再仅在全量更新后正常显示。

### Added

- Initial release of `hermes-lark-streaming` — a real-time streaming card plugin for Hermes Gateway via Feishu/Lark CardKit v2.0.
- Streaming output with typewriter effect via CardKit `streaming_mode`.
- Display reasoning/thinking content.
- Live tool-use status tracking with icons, result blocks, and error blocks.
- Auto fallback from CardKit streaming to IM PATCH on creation failure or rate limiting.
- Completion card with footer metadata (duration, model, tokens, context usage).
- `UnavailableGuard` — auto-terminates updates when the source message is deleted or recalled.
- `ImageResolver` — asynchronously detects markdown image URLs, downloads, uploads to Feishu, and replaces with `img_key`.
- AST injection of 6 hooks into `gateway/run.py` (`on_message_started`, `on_answer_delta`, `on_thinking_delta`, `on_tool_updated`, `on_message_completed`, `on_message_aborted`).
- CLI commands: `install`, `uninstall`, `verify`, `status`, `restore`.

### Changed

- Clarify in README that the plugin must be installed into Hermes's own Python venv (`~/.hermes/hermes-agent/venv/bin/python3`), not the system Python. This prevents the gateway from failing to load the plugin at runtime.

### Fixed

- Remove trailing `.strip()` in `strip_reasoning_tags()` to preserve newlines for CardKit streaming. Markdown formatting (bold, code blocks, tables, lists) now renders correctly during the streaming phase, not just after completion.
