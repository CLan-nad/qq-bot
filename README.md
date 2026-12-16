# 小毛豆

一个适合情侣私人群聊的 QQ 机器人，角色原型来自《洛克王国》的大耳帽兜。平时安静待在群里；被 @ 或明确叫到名字时才会判断要不要回应，被要求安静时会自己决定安静多久。只有明确叫到它（@，或模型判定为 direct 的点名）才会执行任务和操作数据。

## 能做什么

- **聊天**：接话、开新话题、总结刚才聊了什么
- **看图**：收到图片立即在后台识别，不用等 @；连发多张会按顺序处理，同一张图只识别一次，@ 时直接读取已经识别好的结果。截图、课程表、成绩单这类以文字为主的图，会额外走一次 OCR 把原文读出来（表格压成 `a | b | c`），视觉模型负责「这是什么」、OCR 负责「上面写了什么」
- **听语音**：优先读取 QQ 自带转写；先发语音、下一条再 @ 也能补听，转写会进入当前话题和历史记录
- **发语音**：明确说「发语音 / 用语音说」时，直接发送一条 QQ 语音，不再先发文字；只有语音失败时才退回文字
- **搜索与阅读**：联网搜索、总结网页，读 PDF / Word / Excel / 文本，算数或跑只读命令
- **通用工作区**：在按群隔离的持久工作区里读写文件、执行命令、跑后台作业；可以从网页找图片候选、下载到工作区并作为图片发回群里。长任务有作业编号、状态、日志、取消和完成通知。还可以创建「定时执行的命令作业」，到点在同一个工作区里跑固定命令/脚本（比如定期轮换表情包，不需要为表情包写专门功能）。这些能力都通过 QQ 里的自然语言 `@` 指令触发，只有明确授权的成员才能使用工作区工具
- **聊天记录检索**：能按你的要求翻当前群的历史消息，找相关原话并结合记忆回答；例如「查一下我们之前聊火锅的那几条」。也支持按时间段回看，例如「我今天中午说过什么」。记录按群隔离，新群不会自动继承旧群数据
- **消息统计**：可以统计今天、最近几天、本周等范围内每个人发了多少条，由本地数据库直接聚合，不靠猜
- **提醒**：单次、每天、每周、每年、每年农历；重要日子可提前 N 天预热提醒
- **记忆**：明确说「记住 xx」才入库，只有长期记忆一种；日常闲聊只压成摘要，不会自己往记忆里塞
- **节日日历**：公历农历互查，「中秋是几号」「最近有什么节日」
- **主动关心**：没被 @ 时也能察觉「累了 / 心情不好 / 肚子疼」，接一句 25 字以内的关心
- **活跃会话**：被 @ 后默认保持 10 分钟在场，期间没被 @ 的新消息也能自然接话；模型可以通过 `active_minutes` 自己延长或缩短在场时间，安静 3 分钟后最多主动补一句，也可以继续沉默
- **自主社交状态**：被明确要求「安静/闭嘴」时，由模型自己决定安静多久、只抑制主动说话（`proactive`）还是连 @ 也先不回（`all`）；状态持久化到 SQLite，重启后仍有效。群里没 @ 但提到「毛豆/小毛豆」时，先做一次注意力判断：可能在叫它就进入完整流程，只是顺口提到就不打扰
- **表情包**：16 张大耳帽兜主题表情图，先发文字再单独发图，一条回复最多一张
- **群内偏好**：@ 它说一声就能改，存在库里，优先级高于 `.env`

全部用自然语言，不用记命令：

```text
@小毛豆 总结一下我们刚才聊了什么
@小毛豆 每年 12 月 13 日 09:00 提醒我们纪念日，提前 3 天先提个醒
@小毛豆 每年农历冬月初五 08:30 给她过生日
@小毛豆 记住她的真名叫xx，一定要记住
@小毛豆 以后叫我「主人」，叫她「xx」
@小毛豆 中秋是几号
@小毛豆 搜一下周末上海有哪些展览
@小毛豆 查一下我们之前说火锅的那几条
@小毛豆 最近一周我们谁发得多
@小毛豆 发语音说晚安
@小毛豆 在工作区看看有什么文件，写个 hello.py 然后运行一下
@小毛豆 每周日晚上 8 点在工作区自动跑一次换表情包的脚本
@小毛豆 刚才那个后台任务跑到哪了？把日志发我看看
```

## 运行

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
```

Windows 下也可以用 `scripts\start.ps1` / `status.ps1` / `stop.ps1`。
QQ 开放平台选 WebSocket 连接，并开启接收群消息。

联网搜索和网页抓取由 DeepSeek 提供，直接复用 `.env` 里的 `LLM_API_KEY`；没配好时会明确说查不了，不会编造结果。
全站统一使用 `deepseek-flash`；`deepseek-chat` 只是旧别名，实际也会被网关路由到 `flash`。
日常闲聊默认关闭思考（`MAODOU_REASONING_EFFORT=none`）；图片识别首次用 `low`，失败会自动升到 `high` 再试；
deep 工具循环需要多步规划，使用 `MAODOU_DEEP_REASONING_EFFORT=high`。
闲聊类消息要先做一次意图分类、再生成回复，所以意图解析单独走快模型：默认 `deepseek-flash` +
`none`（`MAODOU_INTENT_MODEL` / `MAODOU_INTENT_REASONING_EFFORT`），最终回复仍用 `MAODOU_MODEL`，人设不受影响。
发语音优先使用 QwenCloud 的 `qwen-audio-3.1-tts-flash` + `longling_v3.1`
龙灵 04 试听版的软萌活泼女童声；没有配置时会退回无需额外 key 的 Edge 中文神经语音。
收语音优先使用 QQ 消息里的 `asr_refer_text`，缺失时才调用可选的外部 ASR。

## 代码架构

小毛豆是单进程、事件循环驱动的 QQ 群机器人：QQ WebSocket 事件进来后，由 `bot.py` 跑完整条消息流水线；理解、执行、表达和状态各自分层，所有长期状态落在本地 SQLite。

```mermaid
flowchart LR
    MAIN["main.py + config.py<br/>装配配置、数据库、模型与 QQ 客户端"]
    QQ["QQ 群消息"]
    BOT["bot.py<br/>消息流水线 · 意图分发 · 后台任务 · 出站"]
    UNDERSTAND["理解层<br/>llm · topics · images · voice · care"]
    EXECUTE["执行层<br/>agent · tools · scheduling · calendar"]
    EXPRESS["表达层<br/>replies · stickers · voice"]
    DB[("SQLite<br/>data/maodou.sqlite3")]

    MAIN --> BOT
    QQ --> BOT
    BOT --> UNDERSTAND
    BOT --> EXECUTE
    BOT --> EXPRESS
    BOT --> DB
    UNDERSTAND --> DB
    EXECUTE --> DB
```

### 消息与 action 分支

群里每条消息先看有没有 @ 小毛豆。带图消息无论是否 @，都会先丢进本群的后台识图队列：只回填数据库，不发消息，也不进入 action 分发。@ 消息随后进入主流程，由 `parse_intent` 分类到 17 个 action；没 @ 但出现「毛豆/小毛豆」的消息先由便宜模型判断 `direct / ambient / ignore`，`direct` 才进入完整流程。其余消息在活跃窗口内只判断是否自然接话，否则走关键词主动关心。活跃接话不会执行任务、记忆、搜索、shell 或其他数据操作。

```mermaid
flowchart TD
    QQ["QQ 群消息"] --> IMAGE{"带图？"}
    IMAGE -->|是| IMAGE_REC["后台预识别<br/>只回填数据库<br/>不发消息 · 不进 action"]
    IMAGE -->|否| AT{"@ 小毛豆？"}
    IMAGE_REC --> AT
    NAME{"提到毛豆 / 小毛豆？"}
    ATTENTION{"judge_attention<br/>direct / ambient / ignore"}
    QUIET_CHECK{"当前处于安静状态？"}
    ACTIVE{"群处于活跃窗口？"}
    ACTIVE_JUDGE{"模型判断<br/>适合自然接话？"}
    KEY{"关键词预筛命中？"}
    DONE["本轮结束"]

    AT -->|否| NAME
    NAME -->|是| ATTENTION
    ATTENTION -->|direct| SAVE
    ATTENTION -->|ambient / ignore| QUIET_CHECK
    NAME -->|否| QUIET_CHECK
    QUIET_CHECK -->|是| QUIET["保持安静"]
    QUIET_CHECK -->|否| ACTIVE
    ACTIVE -->|是| ACTIVE_JUDGE
    ACTIVE_JUDGE -->|是| ACTIVE_REPLY["生成自然接话 / 表情<br/>不进入 action 分发"]
    ACTIVE_REPLY --> ACTIVE_SEND["先发文字<br/>表情用下一条单独发"]
    ACTIVE_SEND --> DONE
    ACTIVE_JUDGE -->|否| KEY
    ACTIVE -->|否| KEY

    KEY -->|否| QUIET
    KEY -->|是| CARE{"模型判断值得关心？"}
    CARE -->|是| CARE_YES["主动发一句关心"]
    CARE_YES --> DONE
    CARE -->|否| QUIET

    AT -->|是| SAVE["按 message_id + msg_seq 去重<br/>消息入库"]
    SAVE --> MEDIA{"本条带图/语音<br/>或前面还有待处理媒体？"}
    MEDIA -->|是| READ["等待预识别 / 补识别图片 · 语音转写<br/>超过 ack 阈值才垫一句"]
    MEDIA -->|否| CTX["组装上下文"]
    READ --> CTX
    CTX --> INTENT["parse_intent<br/>输出 JSON action"]

    INTENT --> TASK["任务 6 个<br/>create · list · cancel<br/>pause · resume · skip"]
    INTENT --> MEMORY["记忆 4 个<br/>remember · list<br/>forget · alias"]
    INTENT --> PREF["身份与设置 2 个<br/>address_set · bot_pref"]
    INTENT --> CALENDAR["节日 1 个<br/>calendar_query"]
    INTENT --> AGENT["工具 1 个<br/>agent_run"]
    INTENT --> SOCIAL["社交 1 个<br/>social_control"]
    INTENT --> VOICE["语音 1 个<br/>voice_chat"]
    INTENT --> CHAT["聊天 1 个<br/>chat"]

    TASK --> LOCAL["确定性 handler<br/>读写 SQLite"]
    MEMORY --> LOCAL
    PREF --> LOCAL
    CALENDAR --> CALC["calendar.py<br/>本地计算"]
    SOCIAL --> SOCIAL_STATE["安静 / 回来 / 查看状态<br/>持久化 social_state"]

    AGENT --> LOOP["工具循环<br/>fast 3 次调用 / deep 12 次调用 · 8 回合"]
    LOOP --> TOOLS["23 个工具<br/>搜索 · 网页 · 图片提取 · 文档 · 数学 · 节日 · 统计 · 记忆检索<br/>工作区文件 · 下载发图 · 命令 · 后台作业 · 定时命令 · 资源重载"]
    TOOLS --> TOOL_REPLY["循环持有完整证据<br/>直接生成最终回答"]

    CHAT --> REPLY["generate_reply<br/>人设化回复"]
    VOICE --> REPLY

    LOCAL --> POLISH["按需人设润色<br/>列表、报错和多条匹配保原文"]
    CALC --> FINAL["出站加工"]
    SOCIAL_STATE --> FINAL
    TOOL_REPLY --> FINAL
    REPLY --> FINAL
    POLISH --> FINAL

    FINAL --> TEXT["长回复按自然边界拆条<br/>每条使用连续 msg_seq"]
    TEXT --> EXTRA{"还需要富媒体？"}
    EXTRA -->|表情包| STICKER["用下一个 msg_seq<br/>单独发一张图"]
    EXTRA -->|语音| SPEECH["用下一个 msg_seq<br/>单独发一条语音"]
    EXTRA -->|否| DONE
```

几个实现细节：

- 本地 action 先算出确定结果，再决定是否交给模型换语气；失败、列表和「匹配到多条」保持模板原文。
- 活跃窗口是进程内的群级状态：每次 @ 或 `direct` 点名开启/刷新默认 10 分钟窗口，普通消息只更新最近发言时间。模型可以在任意 action 里返回 `active_minutes` 来延长或缩短窗口，`0` 表示提前退场。活跃期里，没 @ 的消息不会进入 `parse_intent`，因此不能借聊天触发任务、记忆、搜索、shell 或查库；这些操作仍然必须明确 @。
- 安静状态不是关键词硬编码：代码只持久化 `social_state` 并执行模型给出的 `minutes/scope`。`proactive` 只抑制主动接话和关心，被明确叫到仍可回应；`all` 连普通 @ 也先压住，只有 `social_control available` 能把它叫回来。每次 auto/direct/quiet/available/care 决策都写入 `social_events`，可用 `social_control show` 回看。
- 活跃会话连续安静默认 180 秒后，后台循环会问一次模型要不要补话。每段活跃会话最多尝试一次，且生成期间如果真人又说话了就放弃补话。
- `agent_run` 在同一个工具循环里持有完整证据并直接收口，不再做第二次润色，避免搜索结果在转述时丢失。最终落笔使用低思考预算和更大的正文 token 预算；若模型仍以 `finish_reason=length` 或悬空符号停下，会从断点续写，最多补两次。
- 最终提示词按输出契约分层：全局 `SYSTEM_PROMPT` 负责人设与交流方式；`chat` 直接用全局提示词；本地 action、fast 查询、deep 调研、结构化统计分别追加自己的事实和长度约束。
- 图片按字节 SHA-256 缓存描述；收到图片立即在后台预识别并写回 SQLite，@ 或活跃接话直接等这份结果，所以通常不会再发「我看看图」。只有识别超过 ack 阈值（默认 4 秒）才垫一句，正式回答随后用下一个 `msg_seq` 发出。
- OCR 不是每张图都跑：长截图（高 ≥ 宽 × 1.8）、超大 PNG、用户明确说「念一下 / 提取 / 表格」、或视觉模型描述里出现「文字 / 表格 / 截图」等信号时才触发，结果按同一份图片哈希单独缓存，重复图零成本。
- 语音转写会写回 SQLite，后续当前话题、历史检索和后台摘要都能看到；QQ 自带 ASR 缺失时才调用可选的外部 ASR。
- 长回复不会在发送前按字符数硬裁；发送层按空行、换行、句号等自然边界拆成多条，每条使用连续且唯一的 `msg_seq`。普通回复文字全部发完后，才用下一个 `msg_seq` 单独发表情图。中途失败不会重发已经送达的前文。
- `voice_chat` 只在用户明确要求发语音时触发，普通聊天不会自动转成语音。成功时只发送一条语音，不先发文字；TTS、上传或语音发送失败时才退回文字。语音回复不附表情包。

### 上下文工程

普通聊天不会把整库记录一股脑塞给模型，而是按用途分层：

| 上下文块 | 来源 | 规则 |
| --- | --- | --- |
| 身份信息 | `IdentityContext` | 当前触发者、另一位成员、登记过的称呼、显示名与说话人标签的对应关系 |
| 【当前话题】 | `topics.split_topic()` | 从最新消息往回扫；相邻间隔超过 45 分钟、达到 40 条或跨度超过 12 小时就切断 |
| 本次要回应 | 当前这条 @ 消息 | 去掉 @ 和表情标记；看图/听语音结果单独标成〔图〕/〔语音〕，不混进用户原话 |
| 【更早的背景】 | 上一话题末尾 | 最多 4000 字，只用来理解语气，不主动翻旧账 |
| 【最近聊天概要】 | `conversation_summaries` | 最近 2 段，总计最多 900 字；只由后台把日常闲聊压成摘要 |
| 【长期记忆】 | `memory_cards` | 只装稳定事实，按类型优先级和字符预算选取，不混入对话摘要 |
| 表情 / 检索结果 / 本轮操作 | 运行时生成 | 明确告诉模型这轮到底做了什么，避免它声称「记住了」「查过了」但实际没执行 |

长期记忆不会从日常聊天自动抽取：只有群里明确说「记住 xx」才写 `memory_cards`。后台摘要只是聊天梗概，和长期记忆是两套数据。

### 意图与工具

意图解析器共 17 个 action：

| 类别 | action | 执行方式 |
| --- | --- | --- |
| 定时任务 | `task_create`、`task_list`、`task_cancel`、`task_pause`、`task_resume`、`task_skip` | `bot.py` 本地 handler + SQLite |
| 长期记忆 | `memory_remember`、`memory_list`、`memory_forget`、`memory_alias` | `bot.py` 本地 handler + SQLite |
| 身份与群设置 | `address_set`、`bot_pref` | 写称呼表 / 群偏好表，群偏好优先于 `.env` |
| 社交状态 | `social_control` | 模型决定安静/回来/查看状态，写 `social_state` 和 `social_events` |
| 节日查询 | `calendar_query` | `calendar.py` 直接计算 |
| 工具任务 | `agent_run` | `agent.py` 的 function-calling 循环 |
| 语音回复 | `voice_chat` | 先用普通聊天生成朗读正文，再直接合成并发送一条语音；成功时不发文字 |
| 普通聊天 | `chat` | `llm.generate_reply()` |

本地 action 先由代码算出可靠结果，再决定要不要让模型润色：成功确认可以换语气，但编号、报错和「匹配到多条」这类信息保持原样；模型若改写后丢了事实或把成功说成失败，会退回模板。

`agent_run` 内目前有 23 个工具：9 个查询/检索工具（含网页图片候选提取），加上 14 个工作区文件、下载、发图、命令、后台作业、资源重载和定时命令工具。每轮会把当前时间、提问者、身份信息和工作区权限状态一起交给工具循环，所以「我今天中午说过什么」可以直接按时间范围回看真实聊天记录，不需要模型先猜关键词：

| 工具 | 用途 |
| --- | --- |
| `web_search` | 联网搜索，返回标题、链接、来源和摘要 |
| `web_fetch` | 打开并阅读指定网页正文 |
| `web_page_images` | 打开网页原始 HTML，提取 `og:image` / `img` 候选（含 alt、尺寸、图片直链）并排序 |
| `document_read` | 读取 PDF / Word / Excel 等文档 |
| `shell_run` | 在服务器执行受限只读命令；默认禁止写操作和危险模式 |
| `math_eval` | 用 AST 校验后的表达式做数学计算 |
| `calendar_query` | 查某个节日或列出未来 30 天节日 |
| `message_stats` | 直接聚合数据库里的群消息数量；只给日期时，`until` 包含当天 |
| `memory_search` | 搜索历史消息和长期记忆；支持 `since`/`until` 按时间段回看、`speaker` 按人筛选 |
| `workspace_list` / `workspace_read` | 列出本群工作区文件、按行号读取文本文件（只读） |
| `workspace_write` / `workspace_delete` / `workspace_move` | 新建/覆盖/追加文本文件、删除、移动或重命名 |
| `workspace_download` | 把 http/https 图片或文件 URL 下载到工作区，逐跳拦截私网地址并限制大小 |
| `workspace_send_image` | 把工作区里的一张图片加入本轮回复；文字发完后用下一个 `msg_seq` 单独发图 |
| `workspace_run` | 在工作区同步执行一条 shell 命令，默认最多等 30 秒，返回退出码和输出 |
| `job_start` / `job_status` / `job_logs` / `job_cancel` | 后台启动作业、查看列表/状态、读取实时或最终日志、取消作业 |
| `schedule_job` | 创建/列出/取消/暂停/恢复定时执行的命令作业（到点跑固定命令） |
| `workspace_reload_runtime` | 重新加载可热更新的运行资源（目前是表情包库）；`job_start`/`schedule_job` 可带 `reload_after=true` 在成功后自动重载 |

循环使用 OpenAI 兼容的 `tools` 协议。`fast` 最多 3 次工具调用 / 3 个模型回合，`deep` 最多 12 次工具调用 / 8 个模型回合，单回合最多并行 3 个工具；模型不再调用工具、直接给出文本时就结束。调用预算用完后，最后一次「根据已有资料作答」的请求不再携带 `tools`，强迫模型基于证据收口。工具回合负责查证，最终正文使用独立预算；读取响应里的 `finish_reason` 后，不完整回答会自动续写，完整长回答则交给发送层拆条。网页抓取会拦截私网地址；旧的只读 `shell_run` 有命令白名单、超时和输出上限；新的工作区命令走独立后台进程、独立工作区和输出上限，不占用回复流程。

> 旧版的 `_handle_web_search` / `_handle_web_fetch` / `_handle_document_read` / `_handle_shell_run` / `_handle_math_eval` / `_handle_memory_search` / `_handle_message_stats` 还留在 `bot.py` 里，但正常分发已经全部走 `agent_run`，不会再从这些旧入口进入。

### 通用工作区与后台作业

这一层在 `maodou/workspace.py`，和表情包、提醒等具体业务无关；`agent_run` 只把它当成一组通用工具使用。工作区默认按群隔离，路径是 `MAODOU_WORKSPACE_ROOT/groups/<群 openid 的哈希>/`，跨对话保留，不能通过 `..`、绝对路径或符号链接逃出去。数据库里的 `workspace_jobs` 保存每次后台命令的发起人、命令、状态、退出码、输出和通知状态；`scheduled_jobs` 保存定时命令；`workspace_audit` 记录文件/命令/作业工具的成功与拒绝操作。

推荐的生产隔离方式是在 Linux 服务器上运行一次：

```bash
sudo bash /opt/maodou/scripts/setup_workspace_runner.sh
```

脚本会创建 `maodou-workspace` 系统用户、把 `/var/lib/maodou-workspace` 交给它并让 `maodou` 组可读写、写一条 `maodou` 只能以该用户运行 `/bin/bash` 的 sudo 规则，并收紧 `.env`、`data/`、`backups/` 权限。之后重启机器人，让进程拿到新的附加组。默认配置在 Linux 上就指向这个用户和目录；在 `.env` 里可以用这些键调整：

`deploy/maodou.service` 特意没有设置 `NoNewPrivileges=true`：它会让 `sudo -n -u maodou-workspace` 也失败，工作区命令会全部返回权限错误。更新服务器上的 unit 后记得 `systemctl daemon-reload` 并重启。

| 配置 | 默认 | 说明 |
| --- | --- | --- |
| `MAODOU_WORKSPACE_ENABLED` | `1` | 关闭后所有工作区工具都返回不可用 |
| `MAODOU_WORKSPACE_ROOT` | Linux `/var/lib/maodou-workspace`；其他 `data/workspace` | 工作区根目录，**不要放在项目代码目录里**（部署会覆盖） |
| `MAODOU_WORKSPACE_MODE` | `write` | `readonly` 只能看文件；`write` 才允许写文件、运行命令、管理作业 |
| `MAODOU_WORKSPACE_EXEC_USER` | Linux `maodou-workspace`；其他空 | 命令以哪个独立系统用户执行；留空则与机器人同用户，仅适合本地开发/测试，不隔离密钥 |
| `MAODOU_WORKSPACE_ALLOWED_OPENIDS` | 空 | 允许使用全部工作区工具（查看/读取文件、看作业状态和日志、写入、执行、建作业）的成员 openid，逗号分隔；留空表示白名单群里的成员都可以。非白名单成员调用任何工作区工具都会被拒绝。**生产建议只填自己的 openid** |
| `MAODOU_WORKSPACE_COMMAND_TIMEOUT_SECONDS` | `30` | `workspace_run` 单次同步命令上限 |
| `MAODOU_WORKSPACE_JOB_TIMEOUT_SECONDS` | `1800` | 后台作业/定时命令单次运行上限 |
| `MAODOU_WORKSPACE_MAX_JOBS` | `2` | 同时运行的后台作业上限（全局） |
| `MAODOU_WORKSPACE_MAX_READ_CHARS` / `MAODOU_WORKSPACE_MAX_WRITE_CHARS` / `MAODOU_WORKSPACE_MAX_LOG_CHARS` | `12000` / `200000` / `50000` | 单次读取、写入和日志保留的字符上限 |
| `MAODOU_WORKSPACE_MAX_DOWNLOAD_BYTES` | `10485760` | 单次下载/发送图片的大小上限（字节，10 MiB） |
| `MAODOU_WORKSPACE_MAX_SCHEDULES` | `20` | 每群最多进行中的定时命令作业数 |

工作区工具的约束：

- 只有 @ 消息会进入 `agent_run` 并调用这些工具；活跃接话和后台摘要不会触发它们。文件/命令/作业有真实副作用，模型只有在用户明确提出时才应使用；工具层另外用成员白名单和 `readonly` 模式兜底，并把每次调用写入 `workspace_audit`。
- 命令子进程不继承机器人的环境变量（API key、TTS key 等不进子进程）；独立执行用户不能读 `.env`、数据库和备份目录。**这不是线程级强沙箱**：命令可以访问该用户可读的系统文件和网络，工作区里的代码由用户自己负责，不要把敏感文件放进工作区。
- 前台 `workspace_run` 有超时且会占住当前工具的等待时间；耗时或常驻命令用 `job_start`，马上返回编号，完成后由后台 watcher 发一条主动通知。作业输出只保留头尾并截断，运行中可用 `job_logs` 看实时输出、`job_cancel` 杀进程组。机器人进程重启时，上一进程未完成的作业会标成「已中断」，不会假装还在跑。
- 定时命令作业 (`schedule_job`) 复用现有的调度时间规则（单次、每天、每周、每年、农历每年），但保存的是固定命令，不再让模型每次重新理解；到点由后台循环启动普通后台作业，通知、日志、取消和并发限流与手动作业一致。它和 `scheduled_tasks`（发提醒文本）是两套表。
- 可热更新的运行资源目前只有表情包库：它在启动时读 `MAODOU_STICKER_DIR` 下的 `manifest.json`。如果要用通用能力定期换表情包，把 `MAODOU_STICKER_DIR` 指向工作区里一个可写的运行时目录（例如 `/var/lib/maodou-workspace/stickers`，不要改 `/opt/maodou` 里受 git 管理的文件），让命令替换图片和清单，再用 `workspace_reload_runtime` 或给作业/定时作业带 `reload_after=true`；成功后自动重载，失败则不动。当前没有专用表情包管理 action，这一流程只是普通脚本加通用重载。
- 找图发图走通用工具链：`web_search` 找网页 → `web_page_images` 从网页 HTML 提取候选图片（带 alt/尺寸）→ `workspace_download` 下载到工作区 → `workspace_send_image` 把工作区图片加入本轮回复。`workspace_send_image` 只接受 JPG/PNG/GIF/WebP；不支持直接把外链图片当消息发送。
- 第一版不提供交互式 PTY 终端；`workspace_run`/`job_start` 都是无交互命令。不提供对个人电脑的执行能力。

### 数据与后台任务

数据库是单个 SQLite 文件，按群 `group_openid` 隔离数据。主要表：

| 表 | 内容 |
| --- | --- |
| `messages` | 群消息原文、发送者、时间、来源；另有 FTS5 全文索引用于历史检索 |
| `processed_at_messages` | @ 事件去重 |
| `memory_cards` | 长期记忆：内容、类型、人物和来源消息 |
| `conversation_summaries` | 后台生成的聊天摘要，按消息 `row_id` 区间归档 |
| `scheduled_tasks` | 提醒与定时消息，包含周期、农历字段、提前天数和预热任务关联 |
| `person_aliases` / `person_addresses` | 同一个人的多种叫法，以及机器人该怎么称呼 |
| `group_preferences` | 每个群的主动关心和主动消息上限等设置 |
| `social_state` | 每个群当前是否安静、到期时间和安静范围（`proactive` / `all`） |
| `social_events` | 自主社交决策审计：active、quiet、available、attention、reply、care、quiet_suppressed 等 |
| `image_descriptions` | 图片字节指纹到文字描述的缓存 |
| `image_ocr` | 图片字节指纹到 OCR 原文的缓存（与描述分开存，互不覆盖） |
| `care_log` | 主动关心的发送记录与节流依据 |
| `face_tokens` | 群里见过的 QQ 小表情名字与标签 |
| `workspace_jobs` | 后台命令作业：发起人、命令、状态、退出码、输出、耗时与是否已通知 |
| `scheduled_jobs` | 定时执行的命令作业：周期、下次时间、上次作业和失败次数 |
| `workspace_audit` | 工作区文件/命令/作业工具的操作审计（含权限拒绝） |

启动时 `store.py` 先建最终版 schema，再用 `PRAGMA table_info` 探测旧库缺列并 `ALTER TABLE`。只有约束本身变化（例如任务类型新增 `yearly`）时才整表重建，迁移过程不改写已有业务数据。

`on_ready` 后会启动一个后台循环：

- 每 `MAODOU_SCHEDULER_INTERVAL_SECONDS`（默认 30 秒）检查到期任务，发送后计算下一次运行时间。
- 同一轮后台检查还会运行到点的通用定时命令作业（`scheduled_jobs`），并补发尚未送达的作业完成通知。
- 同一轮后台检查会处理活跃会话：安静达到 `MAODOU_ACTIVE_FOLLOWUP_SECONDS`（默认 180 秒）后，最多判断一次要不要主动补话。
- 每 `MAODOU_MEMORY_INTERVAL_SECONDS`（默认 300 秒）把攒够的消息压成摘要。
- 未 @ 且不在活跃窗口的消息，先过 `care.py` 关键词预筛，再交给便宜模型判断要不要关心；同人冷却、每人每日上限、每群主动消息上限和 `care_log` 去重共同限流。
- 安静状态到期采用懒清理：下一条群消息或状态查询时发现过期就恢复，不额外起定时器。

### 模型接口与扩展点

除 `agent_run` 使用原生 tool calling 外，其余结构化任务都用 JSON 模式和代码侧容错：

| 调用 | 用途 |
| --- | --- |
| `parse_intent()` | 自然语言 → 17 种 action 的 JSON |
| `generate_reply()` | 普通聊天，按上下文分层组装 prompt |
| `judge_attention()` | 没 @ 但提到名字时判断 `direct / ambient / ignore`，避免把「毛豆炒肉」当成在叫它 |
| `judge_active_reply()` | 活跃窗口里判断一条群消息是否适合自然接话，只输出 `{"reply": bool, "reason": "..."}` |
| `generate_active_reply()` | 活跃窗口里的自然接话与安静后补话；没有自然内容时可输出 `[SILENT]` |
| `generate_tool_reply()` | 一步式工具、action 确认和结构化统计的人设化表达；不参与 `agent_run` 的最终收口 |
| `describe_image()` | 视觉模型描述图片；失败自动重试并升到 `high` |
| `ocr_image()` | DeepSeek 原生 OCR 读图里的字；失败只返回空串，不影响看图 |
| `process_memory_batch()` | 聊天记录 → 150–300 字摘要，不产出长期记忆 |
| `judge_care()` | 主动关心的第二层判定，输出 `{"care": bool, "text": "..."}` |

扩展时通常只需要动这几处：

- **新增本地 action**：补 `INTENT_SYSTEM_PROMPT` 的 action 定义、`_handle_intent` 的分支和对应 handler。
- **新增 agent 工具**：在 `agent.py` 的 `AGENT_TOOLS` 加 schema，在 `_execute_tool` 加实现；真正的外部 I/O 放 `tools.py`。
- **新增数据字段**：同时修改 `_init_schema` 的最终建表语句和 `_ADDITIVE_COLUMNS`，保证新库与旧库迁移后的结构一致。
- **新增行为**：优先用提示词和上下文解决；只有需要确定性、权限控制或外部副作用时才写死在代码里。

## 部署

生产环境以 `maodou.service` 跑在 Linux 服务器的 `/opt/maodou`：

```powershell
.\scripts\deploy.ps1 -DryRun   # 先看要做什么，不动服务器
.\scripts\deploy.ps1 -Force    # fetch -> 跑测试 -> 备份数据库 -> 重启 -> 健康检查
.\scripts\rollback.ps1         # 出问题退回上一个已部署版本
```

部署会确认工作区干净且已 push，测试不过直接中止，健康检查失败自动回滚；版本记录在 `/var/lib/maodou-deploy/`。CI（GitHub Actions）在每次 push / PR 上跑 `compileall` 和全部单测。

首次启用通用工作区时，在服务器上以 root 跑一次 [setup_workspace_runner.sh](scripts/setup_workspace_runner.sh)（见上面「通用工作区与后台作业」），然后重启服务让 `maodou` 用户拿到附加组。脚本是幂等的；日常部署不会自动改系统用户和 sudo 规则。若修改了 `MAODOU_WORKSPACE_ROOT` 或 `MAODOU_WORKSPACE_EXEC_USER`，要把相同的值传给脚本；若关掉工作区，则不需要执行。

换群后会拿到新的 `group_openid`，记忆等于清空；用 `scripts/migrate_group.py` 把旧群数据搬过去（加 `--list` 看群，`--dry-run` 预览，写库前自动留快照）。

## 隐私

聊天记录、媒体转写、图片描述和长期记忆都存在部署机器本地；生成回复时只把所需上下文发给配置的大模型服务。图片和语音原文件只在内存中识别/转写，原文件不落盘；数据库保存消息元数据、临时媒体 URL、图片文字指纹和语音转写。发送语音时，待朗读文本会交给 QwenCloud、Edge TTS 或你配置的其他 TTS 服务。`.env` 已加入 `.gitignore`，密钥不会提交。

通用工作区里由机器人创建/处理的文件会保存在服务器的 `MAODOU_WORKSPACE_ROOT` 下，并按群隔离；命令输出、文件和日志的部分内容会进入模型上下文。不要在工作区里存放 API key、密码等敏感信息。工作区命令以 `MAODOU_WORKSPACE_EXEC_USER` 指定的独立 Linux 用户运行；如果该值为空（通常只在本地开发/测试），命令与机器人同用户，不能隔离 `.env` 和数据库。`scripts/setup_workspace_runner.sh` 会检查执行用户读不到 `.env` 和 SQLite。

表情图由群主提供，版权归原权利人，仅供私人群内使用。
