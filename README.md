# Hermes Lark Streaming (fixed)

[![Python](https://img.shields.io/badge/python-%E2%89%A53.11-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[English](README.en.md)

![Hermes Lark Streaming](assets/cover.jpg)

> **本仓库是 [`Papulatus/hermes-lark-streaming-fixed`](https://github.com/Papulatus/hermes-lark-streaming-fixed)，基于上游 [`Cheerwhy/hermes-lark-streaming`](https://github.com/Cheerwhy/hermes-lark-streaming) `0.14.0` 的兼容性修复分支。**
>
> 上游插件在 Hermes 0.23.6 起**无法加载**（原因见[与上游的差异](#与上游的差异)）。本分支修好了这个问题，且**插件 ID、配置项、卡片行为与上游完全一致**——升级只需换安装地址，不必重新配置。

Hermes 飞书 / Lark CardKit 2.0 流式卡片插件。0.14.0 起通过 Hermes 原生平台接口接入，在 Gateway 进程内运行。

- 保留内置飞书的连接、用户权限、配对、群策略、附件、话题和审批
- AI 回复持续更新到卡片，保留思考、工具状态、图片解析和长内容拆卡
- 在线与独立 Cron、后台任务结果使用卡片投递
- 卡片失败时交回内置回复链路
- 不修改 Hermes 源码，不使用 AST 注入、monkey-patch 或 sidecar

## 与上游的差异

本分支基于上游 `0.14.0`，**只做兼容性修复**，不改变任何卡片行为、配置项或插件 ID。

| 项目 | 上游 0.14.0 | 本分支 0.14.1+fixed |
| --- | --- | --- |
| Hermes **0.23.6+** 能否加载 | ✗ 加载即失败 | ✓ |
| 旧版 Hermes（< 0.23.6） | ✓ | ✓（双路径回退，行为不变） |
| 插件 ID | `hermes-lark-streaming` | 相同（升级无需重装/重配） |
| 配置项与卡片渲染 | — | 完全一致 |

### 平台身份：**刻意与官方 `feishu` 同名**

插件注册的平台名就是 **`feishu`**——刻意和官方 `feishu` 插件同名，注册时**覆盖**它的适配器。

**为什么要同名**：上游曾用独立名字 `feishu-streaming`（commit `eb186c1`，本意是「避免内置 feishu 抢注册」），但那样 Hermes 会**同时连接两个平台**，而两者消费的是同一个飞书 app 的消息——谁先抢到谁处理，完全看运气。同一台机器上的实测：

| 走哪个平台 | 消息数 | 实际结果 |
|---|---|---|
| `feishu`（官方适配器） | **1547** | 普通消息，卡片、页脚全丢 |
| `feishu-streaming`（本插件） | 12 | 正常流式卡片 |

也就是**约 98% 的回复丢掉了卡片和页脚**，而且时好时坏、很难复现——这正是「插件好像时灵时不灵」的根因。

**怎么修好的**：注册同名平台，靠 Hermes 的 last-writer-wins 覆盖官方适配器（`resolve_plugin_load_order` 按 `requires_plugins` 依赖排序，本插件排在官方 `feishu` 之后，所以是我们胜出）。日志里两行**同一毫秒**出现，是覆盖生效的第一手证据：

```
INFO hermes_lark_streaming.plugin: register(): platform='feishu' adapter=FeishuStreamingAdapter — same-name registration overrides the official feishu adapter
INFO gateway.platform_registry: Platform 'feishu' re-registered (was plugin, now plugin)
```

**因此你不需要改任何配置**：

- 只配 `platforms.feishu`、凭据、`platforms.feishu.extra.card` —— 全部照旧有效
- **官方 `feishu` 插件必须保持启用**（本插件复用它的适配器基类、凭据加载与 WS 连接）
- Cron 投递目标仍是 `feishu:<chat_id>`，**不必**改成 `feishu-streaming:`
- 装完即用，没有额外配置步骤

> **从更早版本升级**：如果你的配置里为旧文档加过 `platforms.feishu-streaming` 段或把它设成 `enabled: false`，请删掉——该平台名已不再注册。旧会话键 `...:feishu-streaming:...` 会被 Hermes 跳过（日志里是 `Skipping invalid routing entry`），新消息走 `feishu:` 键。

### 加载预算：为什么你不需要动任何配置（尤其 Windows）

Hermes 给每个插件的 `import + register()` 只留 `plugins.load_timeout_seconds` 的预算，**默认只有 10 秒**。官方 `feishu` 插件是 `bundled` 来源、适配器惰性加载，不占这份预算；本插件是 `git` 来源，整份代码都在预算里跑。

问题出在 `lark_oapi`：在 Windows 上它**首次 import 就要 10-14 秒**（10728 个 `.py` 文件被 Defender 实时逐个扫描），于是插件加载撞上超时。**后果不是变慢，而是静默失效**——Hermes 把随后的 `register_platform()` 与全部 `register_hook()` 当作无效调用丢掉：

```
Failed to load plugin 'hermes-lark-streaming': load timed out after 60s (import + register() never returned)
Plugin 'hermes-lark-streaming' called register_platform() after its load timed out; ignored
```

结果插件显示 `enabled`、平台也连着，但每条回复都走官方适配器——没有卡片、没有页脚。

**0.15.1+fixed 起已在插件内修好**：`register()` 只登记工厂函数，真正的 import 推迟到首次校验/连接时（那时已不在超时窗口内）。实测插件模块 import 从 10-14 秒降到 **0.04 秒**，在**默认 10 秒**预算下注册成功、零条 ignored 记录。

所以：

- **不要**为了这个插件去调 `plugins.load_timeout_seconds`
- **不要**为了这个插件去给 Hermes 目录加 Defender 排除
- 若你此前照旧版文档做过上述任一项，现在都可以撤回

### 面板行为：流式时只展开最新的那个

一轮回答里往往有好几个思考/工具面板。**0.15.2+fixed 起，新面板一出现，紧邻的上一个就自动收起**，不用等整轮结束——正文始终留在屏幕可见范围内。

实现方式是在新增面板的同一批 `batch_update` 里追加一条只带 `{"expanded": false}` 的 `partial_update_element`。飞书的组件级局部更新允许更新组件的**属性**（官方流式更新文档·能力特性），`expanded` 正是属性；只传它而不重发面板内容，既省卡片体积配额，也不会打断目标面板仍在进行的增量写入。

两个相关选项容易混：

| 选项 | 作用 | 默认 |
|---|---|---|
| `collapse_previous_panel` | **流式过程中**只让最新面板展开，旧的自动收起 | `true` |
| `panel_expanded` | **收尾后**那张完成态卡片里面板是开还是合 | `false` |

想恢复"流式期间全部展开、最后再一起处理"的旧行为：

```yaml
platforms:
  feishu:
    extra:
      card:
        collapse_previous_panel: false
```

### 修了什么

Hermes 0.23.6 把飞书移出内核，改由官方 `feishu` 插件提供，模块路径随之从 `plugins.platforms.feishu` 变为 `hermes_plugins.feishu`。上游插件硬 import 旧路径，于是**加载阶段就失败**，日志报：

```
Failed to load plugin 'hermes-lark-streaming': No module named 'plugins.platforms.feishu'
```

修法是让官方模块的解析**双路径回退**，新旧 Hermes 都能用：

```python
try:
    from hermes_plugins.feishu import adapter as builtin    # Hermes >= 0.23.6
except ImportError:
    from plugins.platforms.feishu import adapter as builtin  # Hermes < 0.23.6
```

**只需改 import 这一处。** 上游插件已经自己调用 `ctx.register_platform(...)`，只向官方适配器借用辅助函数（`FeishuAdapter._load_settings`、`feishu_deps_present`、`check_feishu_requirements`、`interactive_setup`、`_apply_yaml_config`），这些在官方插件 v2.0.0 中全部保留、签名未变，因此注册逻辑无需改动。

> ⚠️ **官方 `feishu` 插件必须保持 `enabled`。** 本插件复用官方插件的适配器基类与连接能力，只替换展示层——禁用官方插件会连带把本插件弄坏。正确的三件套状态是：官方 `feishu` **启用** + 本插件**启用** + 其它独立 ID 的卡片插件（如 `feishu-card2`）**禁用**。

### 版本号规则

格式为 `<上游版本递增 patch>+fixed`：

- 上游 `0.14.0` → 本分支 `0.14.1+fixed`
- 相对上游旧版本判定为**更新**，不会被 `plugins check-updates` 误判成旧版；上游日后发 0.15.x 时也能正常识别
- 用 `+fixed` 而非 `-fixed`：`-fixed` 不是合法的 PEP 440 版本，会让 Hermes 的版本比较（`packaging.version.Version`）抛异常，使更新检查永远返回「未知」

## 要求

- Hermes **>= 0.22.0**，已配置内置飞书渠道
  - Hermes **>= 0.23.6** 需官方 `feishu` 插件处于启用状态（插件化后的飞书由它提供）
- Python >= 3.11；Hermes 的运行环境由 Hermes 自己管理
- `lark-oapi >= 1.6.4`、`PyYAML >= 6.0`
- 飞书应用具备消息发送/回复、CardKit 读写和所用媒体权限

旧注入版用户必须先阅读 [升级说明](MIGRATION.md)，用旧版卸载注入后再安装新版。

## 安装

```bash
hermes plugins install https://github.com/Papulatus/hermes-lark-streaming-fixed
hermes plugins enable hermes-lark-streaming
hermes gateway restart
```

从上游切换过来无需改配置：插件 ID 与配置项均保持一致，换地址重装即可。

本地开发可将仓库符号链接到 `~/.hermes/plugins/hermes-lark-streaming`，再执行上述启用和重启命令。修改源码后重启 Gateway 生效。

插件使用正式平台注册接口替换 `feishu` 的展示适配器。保留现有 `platforms.feishu`、凭据、会话和 Cron 目标，不另建渠道。

## 配置

编辑当前 Hermes Profile 的 `config.yaml`（默认 `~/.hermes/config.yaml`），合并以下配置，保留已有的飞书连接和权限设置。

### 最小配置

```yaml
streaming:
  enabled: true

platforms:
  feishu:
    enabled: true
    extra:
      card:
        enabled: true

display:
  platforms:
    feishu:
      tool_progress: 'off'
      show_tool_use: true
      show_reasoning: false
```

`streaming.enabled` 是 Hermes 的流式总开关，默认 `false`，必须开启；同时不要将 `streaming.transport` 设为 `off`，或将 `display.platforms.feishu.streaming` 设为 `false`。

### 卡片参数

以下键均位于 `platforms.feishu.extra.card`，未设置时采用表中默认值。外观选项用于流式卡片及其完成态；独立 Cron、后台结果等静态卡片使用简洁固定样式。

| 参数 | 默认值 | 作用 |
| --- | --- | --- |
| `enabled` | `true` | 启用原生流式卡片；`false` 仅关闭流式接管，停用整个插件见下文 |
| `width_mode` | `default` | 卡片宽度：`default`、`compact`、`fill`；无效值回退为 `default` |
| `panel_expanded` | `false` | 完成后保持思考、工具面板展开；`false` 表示完成后折叠 |
| `header.enabled` | `false` | 显示顶部状态标题 |
| `body.text_size` | `normal_v2` | 正文 Markdown 字号，使用 CardKit 支持的字号标记 |
| `footer.enabled` | `true` | 显示完成态页脚 |
| `footer.text_size` | `notation` | 页脚字号，使用 CardKit 支持的字号标记 |
| `footer.fields` | `[[status, elapsed, context, model]]` | 页脚字段及排列，详见下节 |
| `footer.show_label` | `false` | 为耗时和上下文增加文字标签 |

例如调整卡片外观，在已有 `card` 下合并：

```yaml
width_mode: fill
panel_expanded: true
header:
  enabled: true
body:
  text_size: normal_v2
```

### 页脚布局

`footer.fields` 每个内层数组对应一行，行内用 `·` 分隔。支持以下五个字段；没有数据的字段自动省略。

| 字段 | 内容 |
| --- | --- |
| `status` | 完成、出错或已停止 |
| `elapsed` | 卡片耗时 |
| `context` | 最近一次 API 请求的完整输入量 / 宿主上下文上限及占比，包含缓存输入 |
| `tokens` | 本回合 API 用量累计，`↑` 非缓存输入、`↓` 输出；宿主仅提供完整输入时以完整输入计 |
| `model` | 模型名称 |

例如在 `platforms.feishu.extra.card` 下设置两行页脚：

```yaml
footer:
  enabled: true
  text_size: notation
  show_label: true
  fields:
    - [status, elapsed]
    - [tokens, model]
```

一维数组如 `[status, elapsed]` 表示单行；空数组恢复默认布局，隐藏页脚请用 `footer.enabled: false`。`context` 缺少完整输入量或窗口上限时省略；默认布局为单行 `[status, elapsed, context, model]`，`tokens` 可按需加入。

### 思考与工具面板

| 配置路径 | 默认值 | 作用 |
| --- | --- | --- |
| `display.platforms.feishu.show_tool_use` | `true` | 显示卡片工具面板：名称、简短参数、状态和耗时；不展示完整成功结果 |
| `display.platforms.feishu.show_reasoning` | `false` | 显示模型提供的思考内容，还需开启下方事件开关 |
| `plugins.stream_reasoning_deltas` | `false` | 允许 Hermes 向插件提供流式思考事件 |
| `display.platforms.feishu.tool_progress` | Hermes 决定 | 建议设为 `'off'`，避免宿主工具进度文本与卡片工具面板重复 |

`show_tool_use`、`show_reasoning` 的读取顺序为飞书专属设置 → `display` 下的同名全局设置 → 表中默认值。例如展示思考：

```yaml
plugins:
  stream_reasoning_deltas: true
display:
  platforms:
    feishu:
      show_reasoning: true
```

展示开关不限制工具权限，也不会让模型产生原本未提供的思考内容。

### 生效与渠道设置

修改卡片参数或宿主流式设置后执行 `hermes gateway restart`。`show_tool_use`、`show_reasoning` 会在运行中重新读取，作用于后续渲染，不主动刷新已结束的历史卡片。

凭据与渠道设置继续使用 Hermes 内置飞书配置：`FEISHU_APP_ID`、`FEISHU_APP_SECRET`、`FEISHU_DOMAIN`，以及 `platforms.feishu.extra` 下的连接、群策略等选项，不放入 `card`。插件不新增渠道权限配置。

旧版卡片参数从 `streaming.*` 移至 `platforms.feishu.extra.card`，全局 `streaming.enabled` 保留原位；插件不会自动迁移旧配置，详见 [升级说明](MIGRATION.md)。

命令审批后的答案遵循 Hermes 0.22.0 的协议，一次性发送终态卡；澄清后可恢复流式。澄清选项沿用内置文本回复流程，审批按钮沿用内置卡片回调。

## 卡片展示

回答持续更新到卡片，支持思考和工具面板，长内容自动拆卡。

![流式卡片](assets/streaming.jpg)

使用 `/stop` 停止生成：

![停止生成后的卡片](assets/abort.jpg)

新消息打断当前回复：

![消息打断后的卡片](assets/interrupt.jpg)

以上为既有渲染效果截图，实际展示取决于卡片配置与宿主版本。

**本分支的修复已在真实飞书环境验收**：Hermes 0.23.6 下加载正常、卡片创建与流式更新正常、思考面板折叠正常、页脚五字段（`status`/`elapsed`/`context`/`model`/`tokens`）渲染正常。验收覆盖 macOS 宿主与 Linux 容器两种部署。

## 停用与诊断

```bash
hermes plugins disable hermes-lark-streaming
hermes gateway restart
```

停用后恢复内置飞书展示。`python -m hermes_lark_streaming verify` 只读检查宿主接口和遗留注入，不会发消息或改配置。旧 `install`、`uninstall`、`restore` 补丁命令已移除。

加载失败的排查顺序（Hermes 0.23.6+）：

```bash
# 1) 日志里是否还有加载失败；注意「重启后」的记录才算数
grep "Failed to load plugin 'hermes-lark-streaming'" ~/.hermes/logs/agent.log | tail

# 2) 确认官方 feishu 插件处于启用状态（本插件依赖它提供适配器）
hermes plugins list | grep -E 'feishu|hermes-lark'

# 3) 确认插件确实在跑：正常时每秒都会有 CardKit 更新
grep hermes_lark_streaming ~/.hermes/logs/agent.log | tail
```

## 开发与验证

在隔离开发环境安装本插件与固定的 Hermes 0.22.0 源码，然后执行：

```bash
python -m pip install -e '.[dev]'
python -m ruff check hermes_lark_streaming tests scripts __init__.py
python -m mypy hermes_lark_streaming scripts
python -m pytest tests -q
```

插件复用内置飞书适配器，并读取宿主的消息上下文；这些依赖包含私有接口，升级 Hermes 后应重新验证兼容性。

CI 固定测试 Hermes 0.22.0 和 0.22.5。API 测试使用模拟飞书服务，集成测试使用实际 Hermes 注册器和流式消费者；真实飞书收发需单独验收。

真实出站验收：设置 `FEISHU_E2E_APP_ID`、`FEISHU_E2E_APP_SECRET` 后，执行 `python scripts/feishu_smoke.py --chat-id <测试群ID> --scenario all`。脚本发送固定测试卡片，覆盖流式、序号恢复、拆卡、停止和静态更新；可加 `--reply-to <消息ID>` 验证引用，不调用模型或真实工具。入站权限、澄清和 Cron 调度仍需人工验收。

## 贡献者

上游项目 [Cheerwhy/hermes-lark-streaming](https://github.com/Cheerwhy/hermes-lark-streaming) 由 Cheerwhy 与以下贡献者共同完成，本分支在此致谢：

<a href="https://github.com/Mxin-9527"><img src="https://avatars.githubusercontent.com/u/178271393?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/gitteeee"><img src="https://avatars.githubusercontent.com/u/128769493?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/Bandersnatch0x"><img src="https://avatars.githubusercontent.com/u/13325067?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/runfali"><img src="https://avatars.githubusercontent.com/u/39327978?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/thunderfight127-svg"><img src="https://avatars.githubusercontent.com/u/275854191?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/willggy"><img src="https://avatars.githubusercontent.com/u/74762604?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/atomperson"><img src="https://avatars.githubusercontent.com/u/14934637?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/linjunxin01"><img src="https://avatars.githubusercontent.com/u/63715504?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/mouxangithub"><img src="https://avatars.githubusercontent.com/u/48978046?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/numuly"><img src="https://avatars.githubusercontent.com/u/137970054?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/wzgrx"><img src="https://avatars.githubusercontent.com/u/39661556?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>
<a href="https://github.com/zhaomingcheng01"><img src="https://avatars.githubusercontent.com/u/46734892?v=4&s=64" width="48" height="48" style="border-radius:50%" /></a>

灵感来源于 [openclaw-lark](https://github.com/larksuite/openclaw-lark) 和 [hermes-feishu-streaming-card](https://github.com/baileyh8/hermes-feishu-streaming-card)。

## 许可证

[MIT](LICENSE)
