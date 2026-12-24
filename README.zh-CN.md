# Codex Decisions

[English](README.md) · [在 openai/codex 讨论这个功能](https://github.com/openai/codex/issues/70469)

这是为 Codex CLI 增加 Decisions 侧栏的非官方 Rust 源码补丁。当前构建基于 [OpenAI Codex rust-v0.179.0](https://github.com/openai/codex/tree/rust-v0.179.0)。新启动的本地交互会话可以直接使用 `/decisions`，保留调用者原有的 `CODEX_HOME`。

## 安装和使用

在 Linux x86-64 上准备好下文列出的依赖和对应版本的官方 standalone 包，在本仓库根目录运行以下命令。

```sh
export CODEX_STOCK=/absolute/path/to/standalone/bin/codex
scripts/build.sh
bin/codex-decisions
# 或从现有本地会话中选择
bin/codex-decisions resume
```

在对话框输入 `/decisions on`。例如，你只要求「增加导出功能」，Main 自行决定「仅提供 CSV」就值得记录。如果你已经明确要求仅提供 CSV，这一项可以省略。

| 操作 | 效果 |
| --- | --- |
| `/decisions on` | 为当前对话开启记录，显示侧栏。宽屏时焦点留在对话框 |
| `/decisions` | 打开并聚焦。关闭记录时可以只读回看 |
| `/decisions off` | 停止记录并移除标签，保留历史 |
| `→` / `←` | 从对话进入侧栏，或返回对话。光标在输入末尾时才接管右键。保留 Vim、弹窗和命令补全的按键 |
| `↑` / `↓` | 选择分类或决定。选中决定后显示依据、影响和待确认的纠正 |
| `Enter` | 展开或折叠类别，在决定上进入编辑。直接输入可替换全文，也可用方向键移动光标。再次按下才发送 |
| `Space` | 在决定上标记已对齐，移出待对齐列表。进入「已对齐」后在原条目上按 `Enter` 恢复 |
| `Esc` | 编辑中取消本次修改。浏览中隐藏侧栏，继续记录 |
| `PgUp` / `PgDn` | 查看超出一屏的详情 |

使用本地全屏工作区。可用宽度至少 100 列时支持左右分栏，更窄时沿用原生侧栏的切换方式。关闭全屏或使用 `--no-alt-screen` 时无法分栏。若关闭过工作区，请通过 `/tui` 打开全屏工作区，或用以下方式单次启动。

```sh
bin/codex-decisions --enable tui_workspace -c tui.fullscreen_transcript=true -c 'tui.alternate_screen="always"'
```

## Main 如何记录和接收纠正

只有开启记录的本地 Main 会话才会注册 `record_decision`。工具说明随模型请求提供简短规则，要求记录用户没有明确指定、存在合理替代选项且会影响结果、成本或范围的选择，省略常规步骤和敏感信息。Main 自行命名分类，允许无分类或多层路径。新类别默认折叠，已有条目用稳定编号更新。可以一次记录多条，也可以按需读取，每次最多返回 12 条摘要。没有后台模型、额外监控进程或项目级 AGENTS.md 修改。工具说明和调用会消耗少量上下文，记录完整度取决于 Main 是否遵循指令。

侧栏提交的内容是一条独立的用户消息，例如以下两行。

```text
纠正 D01（revision 2）
同时导出 JSON，保留嵌套字段。
```

消息只包含引用编号、修订号和你的输入。模型的旧决定不会作为你的指令重发。沿用原生用户消息通道，运行中可引导当前任务或按原生规则排队，空闲时开启新一轮。主输入框的草稿独立保存。已经提交的工具操作不会自动撤销。显示「待确认」直到 Main 更新该记录，执行状态由 Main 报告，用户自行标记已对齐。多窗口同时修改时，旧修订会被拒绝。

开关和事件历史保存在 `$CODEX_HOME/decisions/<thread-id>/`，默认使用当前 CLI 的 Codex 主目录。每个对话有独立的 `enabled` 标记和 `board.sqlite3`。恢复已开启的对话会自动显示侧栏。新对话默认关闭，收起和归档都保留数据。纠正也会进入原生对话历史。请勿在决定里输入密钥等敏感信息。

## 维护和验证

若希望使用可选的 `bin/codex` 入口，构建后可执行 `ln -s /absolute/path/to/standalone/current dist/stock`，把链接指向官方安装包根目录。`bin/codex` 对比本地构建和官方安装包的版本清单，仅在匹配时将本地交互会话交给带侧栏的构建。它通过 `--no-daemon` 使用配套的本地后端，并关闭此构建的启动更新检查。更新、登录、远程连接、`codex exec` 等仍使用官方程序。官方包升级后若版本不匹配，普通 `codex` 自动回到官方程序，待适配后再启用侧栏。官方发布目录未修改。可用 `CODEX_STOCK_ONLY=1 bin/codex` 单次切回官方程序。

- `src/panel.rs` 管理渲染、焦点、折叠、编辑与提交。
- `src/tool.rs` 定义 Main 的记录规则和工具输入输出。
- `src/store.rs` 管理按会话隔离的追加式历史、并发修订和单元测试。
- `codex-0.179.0.patch` 只连接上游命令、原生标签、工具注册等入口。

在本目录执行以下命令。终端测试使用临时 HOME、独立 tmux socket 和回环地址上的模拟 Responses 服务，不使用账号或真实模型。兼容性预检只读取一份干净的上游源码目录，不会构建或安装它。

```sh
python3 tests/launcher.py
python3 tests/terminal.py bin/codex-decisions
python3 tests/terminal.py bin/codex-decisions --enable code_mode_only
scripts/prepare.sh /path/to/unmodified/codex --check
scripts/export-patch.sh > /tmp/codex-decisions.patch
```

实际编译和终端测试覆盖 0.179.0。另在 0.178.0 上验证了补丁可应用，未验证该版本的构建及运行。[上游 main 的 c38deaa 版本](https://github.com/openai/codex/commit/c38deaad741577294d6fc4769532ec6c3d07dc79) 已调整输入循环和事件分发，当前补丁无法直接应用。请使用固定的发布版构建。

升级时先预检新版本，在 `scripts/release.env` 中更新版本、源码校验值及补丁路径，准备对应的官方辅助程序。构建和终端测试通过后，打包脚本才会切换 `dist/current`。若上游改变了 Rust 接口，仍需调整连接代码。

重新构建需要 Linux x86_64、Rust 1.99.1、Python 3.12、C/C++ 工具链、CMake、Git、curl、tmux 和匹配版本的官方 standalone 包。留出约 35 GB 临时空间。构建脚本下载固定版本的源码并校验 SHA-256，按上游锁定的版本和校验值准备 V8，运行测试后安装到本目录的 `dist/`。如原版已升级，将 `CODEX_STOCK` 设为匹配的 0.179.0 standalone 包中 `bin/codex` 的绝对路径。

```sh
scripts/build.sh
```

上游许可证和声明见 `LICENSE` 与 `NOTICE`。

## 0.179.0 验证记录

0.179.0 的 4 项存储单测和两种工具模式的终端测试均通过。终端测试覆盖空闲及运行中纠正、输入草稿、嵌套类别、归档恢复、关闭、跨会话隔离、重启恢复、窄屏和按需读取。测试服务按脚本返回工具调用，无法验证真实模型对隐含决定的识别率。

上游 `codex-tui` 单测按 `sidebar` 和 `slash_command` 筛选，共 254 项。按上游 CI 设置 `RUST_MIN_STACK=8388608`，将共享内联快照的 `slash_daybreak_offers_an_application_when_unavailable` 单独运行，避免同一进程重复断言。发布版将 `watch_only_subagent.snap` 中的 `v0.0.0` 显示为 `v0.179.0`。仅在临时测试副本中对齐两处版本号并保持竖分隔线位置后，253 项和单独的 1 项均通过。补丁不包含测试快照变更。
