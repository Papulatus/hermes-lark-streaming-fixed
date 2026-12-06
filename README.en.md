# Hermes Lark Streaming (fixed)

[![Python](https://img.shields.io/badge/python-%E2%89%A53.11-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

[中文](README.md)

![Hermes Lark Streaming](assets/cover.jpg)

> **This is [`Papulatus/hermes-lark-streaming-fixed`](https://github.com/Papulatus/hermes-lark-streaming-fixed), a compatibility-fix fork of [`Cheerwhy/hermes-lark-streaming`](https://github.com/Cheerwhy/hermes-lark-streaming) `0.14.0`.**
>
> The upstream plugin **fails to load on Hermes 0.23.6+** (see [Differences from upstream](#differences-from-upstream)). This fork fixes that, keeping the **plugin ID, configuration keys and card behaviour identical to upstream** — switching over means changing the install URL only.

Feishu/Lark CardKit 2.0 streaming cards for **Hermes >= 0.22.0**.

Version 0.14.0 uses Hermes's native platform registry and stream frame contract. It subclasses the built-in Feishu adapter and keeps the `feishu` platform identity, credentials, authorization, sessions, threads and cron targets. Everything runs inside the Gateway process: no source patches, AST rewriting, monkey-patching or sidecar.

The existing card renderer provides reasoning/tool panels, image handling and long-card splitting. Native hooks supply supplemental telemetry; native stream frames are the only source of answer text. The registered standalone sender supports cron deliveries without a running Gateway.

## Differences from upstream

This fork is based on upstream `0.14.0` and makes a **compatibility fix only** — no card behaviour, configuration key or plugin ID is changed.

| | Upstream 0.14.0 | This fork 0.14.1+fixed |
| --- | --- | --- |
| Loads on Hermes **0.23.6+** | ✗ fails at load | ✓ |
| Older Hermes (< 0.23.6) | ✓ | ✓ (dual-path fallback, same behaviour) |
| Plugin ID | `hermes-lark-streaming` | identical (no reinstall or reconfiguration) |
| Config keys and rendering | — | identical |

### Platform identity: **deliberately the same name as the official `feishu`**

The plugin registers under **`feishu`** — the same name as the official `feishu` plugin — and thereby **overrides** its adapter at registration.

**Why not a separate name**: upstream used `feishu-streaming` (commit `eb186c1`, intended to stop the built-in one from winning the registration). That made Hermes connect **both platforms to the same Feishu app**, so whichever consumed a message first handled it — pure luck. Measured on one host:

| Platform that handled it | Messages | Result |
|---|---|---|
| `feishu` (official adapter) | **1547** | plain messages, no card, no footer |
| `feishu-streaming` (this plugin) | 12 | proper streaming card |

Roughly **98% of replies lost their card and footer**, intermittently and irreproducibly — the real reason the plugin looked like it "worked only sometimes".

**The fix**: register under the same name and let Hermes' last-writer-wins override the official adapter (`resolve_plugin_load_order` sorts by `requires_plugins`; this plugin loads after the official `feishu`, so it wins). Two log lines landing in the **same millisecond** are the first-hand evidence:

```
INFO hermes_lark_streaming.plugin: register(): platform='feishu' adapter=FeishuStreamingAdapter — same-name registration overrides the official feishu adapter
INFO gateway.platform_registry: Platform 'feishu' re-registered (was plugin, now plugin)
```

**So you change no configuration**:

- Keep configuring `platforms.feishu`, credentials and `platforms.feishu.extra.card` exactly as before
- **The official `feishu` plugin must stay enabled** (this plugin reuses its adapter base class, credential loading and WS connection)
- Cron delivery targets stay `feishu:<chat_id>` — **not** `feishu-streaming:`
- Nothing to configure after installing

> **Upgrading from an earlier version**: if you added a `platforms.feishu-streaming` section or set it `enabled: false` following the old docs, remove it — that platform name is no longer registered. Old session keys (`...:feishu-streaming:...`) are skipped by Hermes (`Skipping invalid routing entry` in the log); new messages use `feishu:` keys.

### The load budget: why you configure nothing (Windows especially)

Hermes bounds each plugin's `import + register()` by `plugins.load_timeout_seconds` — **10 seconds by default**. The official `feishu` plugin is a `bundled` source with a lazily imported adapter, so it never pays that cost inside the budget; this plugin is a `git` source, so all of its code runs inside it.

`lark_oapi` is the problem: on Windows its **first import takes 10-14 seconds** (10728 `.py` files scanned in real time by Defender), so the load hits the deadline. **The failure is silent, not slow** — Hermes discards the late `register_platform()` and every `register_hook()`:

```
Failed to load plugin 'hermes-lark-streaming': load timed out after 60s (import + register() never returned)
Plugin 'hermes-lark-streaming' called register_platform() after its load timed out; ignored
```

The plugin then shows as `enabled` with a connected platform while every reply goes through the official adapter — no card, no footer.

**Fixed in the plugin as of 0.15.1+fixed**: `register()` only registers factories; the real imports happen on first validation/connect, outside the timeout window. Measured: the plugin module's import drops from 10-14s to **0.04s**, and it registers cleanly under the **default 10s** budget with zero "ignored" lines.

So:

- Do **not** raise `plugins.load_timeout_seconds` for this plugin
- Do **not** add a Defender exclusion for the Hermes directory for this plugin
- If you did either after reading an earlier version of these docs, you can revert both

### Panel behaviour: only the newest one stays open

A single turn usually produces several reasoning/tool panels. **Since 0.15.2+fixed, the moment a new panel appears the immediately preceding one collapses** — no need to wait for the turn to end, so the answer stays on screen.

This works by appending, in the same `batch_update` that adds the panel, a `partial_update_element` carrying only `{"expanded": false}`. Feishu's component-level partial update lets you update a component's *attributes* (official streaming-update docs, capabilities section), and `expanded` is one; sending it alone avoids re-sending panel content into the card-size budget and avoids racing the incremental writes still going into the target panel.

Two easily-confused options:

| Option | Effect | Default |
|---|---|---|
| `collapse_previous_panel` | During streaming, keep only the newest panel open | `true` |
| `panel_expanded` | Whether panels are open in the **completed** card | `false` |

To restore the old behaviour (everything open while streaming, reconciled at the end):

```yaml
platforms:
  feishu:
    extra:
      card:
        collapse_previous_panel: false
```

### What was fixed

Hermes 0.23.6 moved Feishu out of core into the official `feishu` plugin, which changed the module path from `plugins.platforms.feishu` to `hermes_plugins.feishu`. Upstream hard-imports the old path, so the plugin **fails during load** with:

```
Failed to load plugin 'hermes-lark-streaming': No module named 'plugins.platforms.feishu'
```

The fix makes the official module resolve through a **dual-path fallback**, working on both old and new Hermes:

```python
try:
    from hermes_plugins.feishu import adapter as builtin    # Hermes >= 0.23.6
except ImportError:
    from plugins.platforms.feishu import adapter as builtin  # Hermes < 0.23.6
```

**That single import is the whole fix.** Upstream already calls `ctx.register_platform(...)` itself and only borrows helpers from the official adapter (`FeishuAdapter._load_settings`, `feishu_deps_present`, `check_feishu_requirements`, `interactive_setup`, `_apply_yaml_config`). All of those survive in official plugin v2.0.0 with unchanged signatures, so the registration logic needs no change.

> ⚠️ **The official `feishu` plugin must stay `enabled`.** This plugin reuses the official plugin's adapter base class and connection, replacing only the presentation layer — disabling the official plugin breaks this plugin too. The working trio is: official `feishu` **enabled** + this plugin **enabled** + card plugins with their own platform ID (e.g. `feishu-card2`) **disabled**.

### Versioning

Format: `<upstream version with patch bumped>+fixed`.

- Upstream `0.14.0` → this fork `0.14.1+fixed`
- Compares as **newer** than the upstream release, so `plugins check-updates` will not mistake it for an old build; a genuine upstream 0.15.x is still detected correctly
- `+fixed` rather than `-fixed`: the latter is not a valid PEP 440 version and makes Hermes's version comparison (`packaging.version.Version`) raise, leaving the update check permanently "unknown"

## Requirements

- Hermes **>= 0.22.0** with the built-in Feishu channel configured
  - On Hermes **>= 0.23.6** the official `feishu` plugin must be enabled (Feishu is plugin-provided after that release)
- Python >= 3.11; Hermes manages its own runtime environment
- `lark-oapi >= 1.6.4`, `PyYAML >= 6.0`
- Feishu app permissions for sending/replying to messages, CardKit access and any media features used

Read the [migration guide](MIGRATION.md) before upgrading: remove old injections using the OLD release before installing this version.

## Installation

```bash
hermes plugins install https://github.com/Papulatus/hermes-lark-streaming-fixed
hermes plugins enable hermes-lark-streaming
hermes gateway restart
```

Coming from upstream needs no configuration changes: the plugin ID and config keys are the same, so reinstalling from the new URL is enough.

For local development, symlink the repository to `~/.hermes/plugins/hermes-lark-streaming`, then enable the plugin and restart as above. Restart the Gateway after source changes.

The plugin replaces the `feishu` presentation adapter through the native platform registry. Existing channel settings, credentials, sessions and cron targets stay in place.

## Configuration

Edit the active Hermes profile's `config.yaml` (default: `~/.hermes/config.yaml`). Merge these settings with your existing Feishu connection and access rules.

### Minimal setup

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

Hermes's master switch `streaming.enabled` defaults to `false` and must be enabled. Do not set `streaming.transport: off` or `display.platforms.feishu.streaming: false`.

### Card options

All keys below are relative to `platforms.feishu.extra.card`. Unset values use these defaults. Appearance options apply to streaming cards and their final state; standalone cron and background deliveries use a simple fixed layout.

| Key | Default | Effect |
| --- | --- | --- |
| `enabled` | `true` | Enable native streaming cards; `false` disables streaming integration, not the entire plugin |
| `width_mode` | `default` | `default`, `compact` or `fill`; invalid values fall back to `default` |
| `panel_expanded` | `false` | Keep reasoning and tool panels expanded after completion; otherwise collapse them |
| `header.enabled` | `false` | Show the status header |
| `body.text_size` | `normal_v2` | Answer Markdown font size; use a CardKit-supported size token |
| `footer.enabled` | `true` | Show the final footer |
| `footer.text_size` | `notation` | Footer font size; use a CardKit-supported size token |
| `footer.fields` | `[[status, elapsed, context, model]]` | Footer fields and ordering; see below |
| `footer.show_label` | `false` | Add labels to duration and context |

For example, merge this appearance configuration under your existing `card`:

```yaml
width_mode: fill
panel_expanded: true
header:
  enabled: true
body:
  text_size: normal_v2
```

### Footer layout

Each inner array in `footer.fields` defines one row; fields within a row are separated by `·`. The following five fields are supported. Fields without data are omitted.

| Field | Content |
| --- | --- |
| `status` | Completed, error or stopped |
| `elapsed` | Card duration |
| `context` | Latest request's full prompt / host context limit and percentage, including cached input |
| `tokens` | Accumulated usage for this turn: `↑` uncached input, `↓` output; full input is used if that is all the host provides |
| `model` | Model name |

For a two-row footer, set this under `platforms.feishu.extra.card`:

```yaml
footer:
  enabled: true
  text_size: notation
  show_label: true
  fields:
    - [status, elapsed]
    - [tokens, model]
```

A flat array such as `[status, elapsed]` creates one row. An empty array restores the default layout; use `footer.enabled: false` to hide the footer. `context` is omitted if the prompt count or context limit is unavailable. The default is one row of `[status, elapsed, context, model]`; add `tokens` as needed.

### Reasoning and tools

| Configuration path | Default | Effect |
| --- | --- | --- |
| `display.platforms.feishu.show_tool_use` | `true` | Show tool names, short arguments, status and duration; omit full successful results |
| `display.platforms.feishu.show_reasoning` | `false` | Show reasoning provided by the model; also enable the event switch below |
| `plugins.stream_reasoning_deltas` | `false` | Allow Hermes to send streaming reasoning events to plugins |
| `display.platforms.feishu.tool_progress` | Set by Hermes | Set to `'off'` to avoid duplicating the plugin's tool panel with host progress text |

For `show_tool_use` and `show_reasoning`, precedence is Feishu-specific setting → the same key under global `display` → the default above. To display reasoning:

```yaml
plugins:
  stream_reasoning_deltas: true
display:
  platforms:
    feishu:
      show_reasoning: true
```

Display switches do not restrict tool permissions or make a model provide reasoning it does not emit.

### Applying changes and channel settings

Run `hermes gateway restart` after changing card options or host streaming settings. `show_tool_use` and `show_reasoning` are reread at runtime for subsequent rendering; completed historical cards are not proactively refreshed.

Keep using Hermes's built-in Feishu credentials (`FEISHU_APP_ID`, `FEISHU_APP_SECRET`, `FEISHU_DOMAIN`) and connection/group settings under `platforms.feishu.extra`. Do not place them under `card`. This plugin adds no channel permission settings.

Legacy card options move from `streaming.*` to `platforms.feishu.extra.card`; the global `streaming.enabled` stays in place. Configuration is not automatically migrated; see the [migration guide](MIGRATION.md).

Approval follow-ups are delivered as final static cards under the Hermes 0.22.0 protocol; clarification can reopen streaming. Clarification uses the built-in text reply flow, and approval buttons retain built-in callbacks.

## Card Preview

Streaming answers with reasoning and tool panels; long content automatically splits across cards.

![Streaming card](assets/streaming.jpg)

Stopping with `/stop`:

![Stopped card](assets/abort.jpg)

Interrupting an active response with a new message:

![Interrupted response](assets/interrupt.jpg)

Screenshots show the existing renderer; appearance depends on card settings and the host version.

**This fork's fix is verified against live Feishu**: on Hermes 0.23.6 the plugin loads, cards are created and updated while streaming, the reasoning panel collapses on completion, and the five-field footer (`status`/`elapsed`/`context`/`model`/`tokens`) renders. Acceptance covered both a macOS host and a Linux container deployment.

## Disabling and diagnostics

```bash
hermes plugins disable hermes-lark-streaming
hermes gateway restart
```

Disabling restores built-in Feishu rendering. `python -m hermes_lark_streaming verify` checks local native interfaces and leftover injections without sending messages or changing configuration. The old patch commands `install`, `uninstall` and `restore` have been removed.

Diagnosing a load failure on Hermes 0.23.6+:

```bash
# 1) Any load failures left? Only entries AFTER the restart count.
grep "Failed to load plugin 'hermes-lark-streaming'" ~/.hermes/logs/agent.log | tail

# 2) Is the official feishu plugin enabled? This plugin depends on it for the adapter.
hermes plugins list | grep -E 'feishu|hermes-lark'

# 3) Is the plugin actually running? A healthy instance emits CardKit updates continuously.
grep hermes_lark_streaming ~/.hermes/logs/agent.log | tail
```

## Development and validation

Install the plugin and a fixed Hermes 0.22.0 checkout in an isolated development environment, then run:

```bash
python -m pip install -e '.[dev]'
python -m ruff check hermes_lark_streaming tests scripts __init__.py
python -m mypy hermes_lark_streaming scripts
python -m pytest tests -q
```

The plugin reuses the built-in Feishu adapter and host message context, including private interfaces. Recheck compatibility after upgrading Hermes.

CI covers Hermes 0.22.0 and 0.22.5 with mocked Feishu APIs and real Hermes registries and stream consumers. Live Feishu messaging requires separate acceptance testing.

For real outbound checks, set `FEISHU_E2E_APP_ID` and `FEISHU_E2E_APP_SECRET`, then run `python scripts/feishu_smoke.py --chat-id <test-chat-id> --scenario all`. It sends fixed test cards for streaming, sequence recovery, splitting, stopping and static updates; add `--reply-to <message-id>` to check quoted replies. No model or tools run. Inbound permissions, clarification and Cron scheduling still need manual acceptance.

## Contributors

The upstream project [Cheerwhy/hermes-lark-streaming](https://github.com/Cheerwhy/hermes-lark-streaming) is the work of Cheerwhy and the contributors below; this fork thanks them:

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

Inspired by [openclaw-lark](https://github.com/larksuite/openclaw-lark) and [hermes-feishu-streaming-card](https://github.com/baileyh8/hermes-feishu-streaming-card).

## License

[MIT](LICENSE)
