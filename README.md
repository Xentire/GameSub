# GameSub 游戏实时字幕翻译

一个给 PC 游戏用的实时屏幕文本翻译工具：抓取游戏窗口整个画面 → 本地 OCR 识别所有英文文本（字幕、菜单、HUD、任务提示、道具说明、画面中间的旁白等）→ 本地小模型、云端 AI 或腾讯云/百度机器翻译 API → 在每段英文旁边叠加中文译文。

![效果预览](docs/screenshot.png)

- **全屏文本扫描（默认主路径）**：扫描整个游戏客户区，不只是底部字幕。游玩时画面任意位置的英文文本——底部对话字幕、画面中间的旁白、菜单项、任务目标、HUD、道具说明——都会被 OCR 识别并分别翻译；「仅底部字幕区」只作为省 CPU 的可选模式
- **中英双字**：保留游戏原版英文，中文译文以半透明底条显示在原英文附近（长句默认正上方，菜单项/短文本默认在英文旁边），不覆盖原文
- **多文本块 / 多浮层**：同一画面里的多行菜单、对话、画面中间旁白、分散 HUD 会各自成块、分别翻译，每个文本块一个独立中文浮层，不再全部挤在一个框里
- **实时同步（扫描与翻译分离）**：扫描线程持续抓帧 + OCR，翻译在独立线程进行；文本一变化/消失就立刻让旧译文失效并清空覆盖层，翻译完成时若画面已变化则直接丢弃过期结果，避免“原文都消失了译文才刚出现”和旧译文盖住新字幕；缓存命中的文本（菜单、HUD 等）立即显示，不等模型
- **自动避让**：每帧 OCR 拿到画面所有文字框，每个中文译文框都会避开原文字幕、其他英文文本、HUD 以及已经放置的其他译文框
- **三种翻译通道**：
  - **AI 模型**：本地 Ollama 小模型，或 DeepSeek / 通义千问 Qwen / OpenAI（及任意 OpenAI 兼容接口）/ Anthropic Claude
  - **机器翻译 API**：腾讯云机器翻译 TMT 或百度翻译开放平台，延迟低、不占显存、按字符计费，带 QPS 限流
  - **混合**：按句长在 AI 与机器翻译 API 之间自动选择，主通道失败时自动回退到另一通道（结果也会分别缓存）
- **常用句/术语小缓存（持久化）**：人名、菜单项、按钮、问候语、常用短句等稳定文本译一次后由后台线程异步保存到当前游戏的缓存档案 `profiles/<档案名>.json`（每款游戏一个档案，互不干扰），同一模型重启后复用；再次出现直接命中缓存，不再请求 API/LLM；缓存按通道/模型隔离，文本中出现已缓存人名/专有名词时（不限句长），会作为术语参考交给 AI 保持译名一致
- **全局词条缓存（手动维护，所有游戏共用）**：`global_cache.json` 按语言对保存你手动添加的术语/常用句，所有游戏档案共用；程序与 LLM 只读、不会自动修改。查询顺序为 **内存整句缓存 → 全局词条 → 当前档案缓存 → AI/翻译 API**，全局优先于当前档案，命中后不回写局部/全局文件；主界面点「全局词条」可增删改，缓存窗口可把选中条目「升级选中为全局」
- **可选上下文翻译（AI 通道）**：打开后把最近几轮原文和译文一起交给 AI，按语境理解代词、语气和剧情；关闭则每次只发送当前这一句，速度最快、最省 token。机器翻译 API 不支持上下文
- **默认关闭深度思考**：实时字幕优先速度。支持「关闭 / 自动 / 开启」三档思考模式，兼顾速度与翻译质量
- **UI 噪声过滤**：自动忽略 `FPS ...`（含帧率箭头/数字）、`Discord`、`ESC`、`ConfigAutoSkip`、`Auto`、`Skip`、`System Settings Help ...` 等游戏边框/按钮/平台叠加文字，不浪费翻译也不遮挡画面；翻译失败的文本块会短暂跳过重试，避免每帧卡在同一处
- **OCR 乱码过滤与防闪烁**：花体/像素字体被 OCR 读出的乱码（如 `QRDIEIR`、`GGANANAGA`、`TT86`）用「结构规则 + 英文词形布隆过滤器」保守过滤；新场景需连续两次一致识别才切换，同一场景的轻微 OCR 抖动不重复翻译，译文不变且原位置仍合法时不重新布局/重绘覆盖层；覆盖层窗口在启动时一次性映射为透明小窗，播放中只更新文字与位置、不再显示/隐藏窗口，无字幕时只重绘全透明且空白窗口不重复刷新；WGC 抓帧按 OCR 间隔限流（不再按刷新率逐帧复制整屏），避免无边框全屏游戏因窗口合成切换出现整屏闪白
- **译文语言校验**：模型输出若仍是英文（英译英）会自动用更严格的提示词重试；机器翻译 API 的输出同样会校验目标语言；选择「自动」思考模式时还会在失败后开启思考再试一次
- 纯屏幕捕获 + 置顶覆盖层，不注入游戏、不读内存、不改游戏文件
- 本地 OCR（RapidOCR / PP-OCR，ONNX Runtime CPU）
- 帧差门控、相似度去重、LRU 翻译缓存，同句字幕不重复请求模型
- 全局热键 F8 开关；覆盖层鼠标穿透、不抢焦点、不进任务栏

## 三种翻译通道

| 通道 | 配置值 | 行为 | 适用场景 |
| --- | --- | --- | --- |
| AI 模型 | `ai`（默认） | 只调用 AI 引擎（Ollama / DeepSeek / Qwen / OpenAI / Claude） | 想要角色语气、上下文、意译；本地免费或已有云端 Key |
| 机器翻译 API | `api` | 只调用腾讯云 TMT 或百度翻译 | 不占显存、延迟稳定；菜单 / HUD / 字幕快速直译；本地跑游戏不想再占显存 |
| 混合 | `hybrid` | 按句长阈值在 AI 与机器翻译 API 间路由；主通道失败自动回退到另一通道 | 想同时利用 API 的速度与 AI 的上下文能力 |

### 混合路由怎么选方向

混合通道有两个路由方向，可在界面「混合路由」里切换：

| 路由方向 | 配置值 | 短句（≤ 阈值） | 长句（> 阈值） |
| --- | --- | --- | --- |
| 短句 API / 长句 AI（默认推荐） | `hybrid_short_route="api"` | 翻译 API | AI 模型 |
| 短句 AI / 长句 API | `hybrid_short_route="ai"` | AI 模型 | 翻译 API |

关于「句子越长，翻译 API 是否越快越准」：

- **速度上确实如此，而且长句差距更明显**：机器翻译 API 的延迟基本恒定（约 0.1~0.3 s，主要受网络影响），而 AI 模型需要逐 token 生成译文，句子越长输出越长、延迟越高；本地小模型在长句上还可能出现重复或需要重试。所以如果只看速度，长句走 API 优势更大。
- **准确性上要分情况**：短句（`Start`、`Continue`、`Settings`、`Quest updated` 等菜单 / HUD / 指令）机器翻译 API 非常稳，AI 小模型反而容易漏译或英译英；但长句剧情对话、俚语、角色语气、专有名词，AI 通常更懂上下文，机器翻译 API 容易直译或翻错语气。
- 因此默认推荐「短句 API、长句 AI」；如果你更在意长句的响应速度（或者本地 AI 长句质量不理想），可以在界面把「路由方向」改成「短句走 AI，长句走翻译 API」，两种策略都只需要改一个下拉框，缓存也会按通道自动隔离。
- 无论哪个方向，主通道失败（Key 失效、额度用完、QPS 超限、AI 服务未启动、译文语言校验失败等）都会自动回退到另一通道，并在两者都失败时给出两边的错误信息。

### 机器翻译 API 服务商

| 服务商 | 配置值 | 接口 | 凭证环境变量 | 免费额度 / 限制 |
| --- | --- | --- | --- | --- |
| 腾讯云机器翻译 TMT | `tencent` | `tmt.tencentcloudapi.com` `TextTranslate`（API 3.0，TC3-HMAC-SHA256 签名） | `TENCENTCLOUD_SECRET_ID` / `TENCENTCLOUD_SECRET_KEY`（也兼容 `TENCENT_SECRET_ID` / `TENCENT_SECRET_KEY`） | 每月 500 万字符免费；默认 5 QPS；单次 < 6000 字符；超出后约 58 元 / 百万字符 |
| 百度翻译开放平台 | `baidu` | `fanyi-api.baidu.com/api/trans/vip/translate`（MD5 签名） | `BAIDU_TRANSLATE_APP_ID` / `BAIDU_TRANSLATE_KEY`（也兼容 `BAIDU_APP_ID` / `BAIDU_TRANSLATE_SECRET_KEY`） | 未认证：5 万字符/月、1 QPS、单次 1000 字符；个人认证：100 万字符/月、10 QPS、单次 6000 字符；企业认证：200 万字符/月、100 QPS；超出约 49 元 / 百万字符 |

- 不需要安装腾讯 / 百度 SDK，程序用 `requests` + 标准库签名直接调用，依赖不变。
- 界面里填写凭证优先于环境变量；`config.json` 已加入 `.gitignore`，不会把 SecretKey / 密钥提交到 Git。更推荐用环境变量。
- 百度未认证账号默认 1 QPS：界面切换到百度时会把「API QPS」默认设为 1，认证后可按实际额度调高；腾讯默认 5 QPS。QPS 设得高于实际额度会触发限流错误（腾讯 `RequestLimitExceeded`、百度 `54003`）。
- 机器翻译 API 只请求一次并校验目标语言，不做同参数重试（避免浪费字符额度）；失败后该文本块会短暂冷却（15 秒）再重试。
- 腾讯云 TMT 的 `Region` 默认 `ap-guangzhou`，可在界面或 `config.json` 的 `tencent_region` 修改（如 `ap-beijing`、`ap-shanghai`）。

## 常用短句/术语小缓存与上下文翻译

### 常用短句/术语小缓存

- 自动学习稳定文本：长度 ≤ 80 字符、最多 12 个词、不含数字。**短词/人名/菜单项/问候语/日常短语（≤ 4 词且 ≤ 32 字符）首次出现即可缓存；较长的句子（如整句剧情台词）需要在同一运行内至少出现 2 次才会写入持久化缓存**，只出现一次的长台词不会进入缓存，避免一次性错译被长期保存。
- **后台异步写入，不影响速度**：每句译文先正常返回并推送到页面，随后由后台线程写入内存缓存和当前缓存档案；当前帧不等待磁盘写入。缓存写好后，下次出现相同文本直接命中缓存，不再请求翻译 API / LLM。
- 缓存按「语言对 + 翻译通道/引擎/模型」隔离（如 `en|zh-CN|ai|ollama|...|qwen2.5:3b|tencent`），同一模型重启后可复用；切换模型或通道后会重新翻译并建立各自的缓存，避免弱模型的错译长期污染更强模型。
- **按游戏分档案（`profiles/`）**：每款游戏一个独立的 JSON 缓存档案（`profiles/<档案名>.json`），常用句/术语/锁定条目不跨游戏混用；主界面「缓存与上下文」→「缓存档案」下拉框选择对应游戏的档案，或点「新建」（默认会用当前游戏窗口标题建议名字）、「重命名」、「删除」（默认档案不可删除/重命名）。选择会写入 `config.json` 的 `cache_profile`，下次启动自动加载；切换档案会先落盘当前档案，再加载新档案并清空内存整句 LRU，立即生效。新建档案只需要输入名字，旧的 `term_cache.json` 首次升级时会自动迁移为 `profiles/default.json`（原文件重命名为 `term_cache.json.legacy.bak` 留作备份）。
- 缓存持久化在项目目录 `profiles/<档案名>.json`（已加入 `.gitignore`）。默认上限 **300 条**（可在主界面「缓存上限」滑块或 `config.json` 的 `term_cache_max_entries` 调整为 20~2000），超出上限时按 **LRU** 淘汰最久未使用的未锁定条目。300~500 条时 JSON 仅几十 KB，后台线程整批写入只需毫秒级，不会影响翻译/显示速度。
- **锁定重要条目**：在「查看/编辑」窗口勾选「锁定」后，该条目**不会被 LRU 自动淘汰**，也不会被主界面的「清空缓存」清掉（「清空缓存」只清当前档案未锁定条目，不会动全局词条），后台自动翻译也不会覆盖它；锁定条目不计入缓存上限。取消锁定后重新纳入 LRU 管理。
- **查看/编辑缓存**：主界面「缓存与上下文」里点「查看/编辑」会打开缓存窗口，可搜索、按范围筛选、双击译文单元格直接修改、勾选锁定、删除选中条目，或新增当前模型/通道的自定义条目。保存后会清空内存中的整句 LRU，下一次识别到相同文本立即使用你改后的译文。
- **只会读取当前生效范围的条目**：缓存窗口默认只显示「当前模型/通道」的条目（范围列带 `· 当前`），双击改的一定是程序实际查询的那一条。旧版本遗留的全局前缀（如 `en|zh-CN`，没有模型/通道信息）和其他模型/别的通道的条目会标注 `旧格式全局（不生效）` / `非当前模型（不生效）`，改它们不会影响当前翻译；主界面缓存状态也会提示 `旧格式 N 条（不生效）`，可点「清理旧格式缓存」一次性清掉（默认保留已锁定的旧条目）。
- 修改后的译法如何生效：**精确相同的文本**在 AI / 机器翻译 API / 混合通道都会直接命中缓存，不再请求翻译服务；**AI 翻译的句子（不限长短，`Hello, Rance` 这类短句同样生效）**中出现已缓存的单词/人名/多词专有名词（最多 3 个词）时，会作为「术语参考」注入提示词，保持译名一致；常见菜单词与问候语（`Start`、`Continue`、`Options`、`Hello`、`Thanks` 等）不会作为术语参考，避免误伤普通句子。机器翻译 API（腾讯云 / 百度）不支持术语表注入，只能保证精确匹配的整句缓存生效。
- 如果发现某条译文翻错并已被缓存（例如小模型把 `not old enough` 翻反），可以直接在「查看/编辑」窗口里改掉并锁定，或点「清空缓存」重新学习（锁定条目会保留）；也可以手动编辑对应档案 `profiles/<档案名>.json` 里的 `translation` / `pinned` 字段（`source` 和键名保持不变）——注意要改在**当前生效范围**（带通道/引擎/模型的那一段，如 `en|zh-CN|ai|ollama|http://127.0.0.1:11434|qwen2.5:1.5b|tencent`）下的条目，旧格式 `en|zh-CN` 前缀当前版本不会读取。手动改文件后程序每秒检测一次文件变化，会自动重新加载并清空内存旧译文，无需重启；编辑窗口顶部也会显示当前档案文件名。

### 全局词条缓存（所有游戏共用，用户手动维护）

- 文件：项目目录 `global_cache.json`（已加入 `.gitignore`，不会提交到 Git），按语言对分桶，例如：

  ```json
  {
    "en|zh-CN": {
      "rance": { "source": "Rance", "translation": "兰斯" }
    }
  }
  ```

- **程序只读**：翻译流程、后台自动学习、LRU 淘汰、「清空缓存」、切换缓存档案、AI 模型都不会写入或修改 `global_cache.json`；只有你在主界面「全局词条」窗口手动新增/修改/保存/删除，或在缓存编辑窗口点「升级选中为全局」时才会写入。
- **查询顺序（全局优先）**：`内存整句缓存 → 全局词条 → 当前档案缓存 → AI/翻译 API`。精确相同的文本命中全局后直接返回全局译文，不再请求当前档案或模型；全局与当前档案存在同名原文时以全局为准，**全局命中只进入本次运行的内存整句 LRU，不回写当前档案，也不会修改全局文件**。
- **术语参考**：全局词条中的人名/专有名词（最多 3 个词）同样会注入 AI 术语参考；同名术语与当前档案冲突时以全局为准。机器翻译 API 不支持术语表注入，但精确整句命中全局仍然生效。
- **界面入口**：
  - 主界面「缓存与上下文」→「全局词条」：查看当前语言对的全局词条，可新增、双击修改译文、删除选中并保存（会立即写入 `global_cache.json`）。
  - 「查看/编辑」（当前档案缓存窗口）→「升级选中为全局」：把选中的当前档案条目复制/更新到全局词条，不会删除当前档案中的条目；所有游戏档案共用升级后的词条。
- **外部修改**：手动编辑 `global_cache.json` 后，程序每秒检测一次文件变化，自动重载并清空内存旧译文，无需重启；当前语言对在界面会显示数量，例如 `全局词条(2)`。
- **不影响速度**：全局词条按语言对常驻内存，查询只是字典查找；外部文件仅在变化时重载，不会在每次翻译时读盘。

### 上下文翻译（仅 AI 通道）

| 状态 | 行为 |
| --- | --- |
| 关闭（默认） | 每次只把当前这一句发给 AI，不携带任何历史，速度最快、token 最省 |
| 开启 | 把最近 N 轮（默认 3 轮，可在界面调 1~8）原文和译文作为对话历史一起发给 AI，提示词要求只输出当前句译文 |

- 支持 Ollama 本地模型、DeepSeek / Qwen / OpenAI 兼容接口、Claude；混合通道中只有走 AI 的句子使用上下文，机器翻译 API 不支持上下文（界面在 API 通道下会自动禁用该开关）。
- 上下文只在本次运行内维护（内存中），停止字幕或重启后清空；整句缓存/术语缓存命中的句子也会记入上下文。
- 开启上下文会增加每次请求的 token 与耗时；本地小模型 `num_ctx` 较小时建议保持 1~3 轮，避免历史占用过多上下文长度。

## 支持的 AI 翻译引擎

| 引擎 | 默认 Base URL | 默认模型 | API Key 环境变量 | 关闭思考的方式 |
| --- | --- | --- | --- | --- |
| Ollama 本地模型 | `http://127.0.0.1:11434` | `qwen2.5:1.5b` | 不需要 | `think=false` |
| DeepSeek | `https://api.deepseek.com` | `deepseek-flash` | `DEEPSEEK_API_KEY` / `DS_API_KEY` | `thinking.type=disabled` |
| 通义千问 Qwen（DashScope） | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-turbo` | `DASHSCOPE_API_KEY` / `QWEN_API_KEY` | `enable_thinking=false` |
| OpenAI / 自定义兼容接口 | `https://api.openai.com/v1` | `gpt-4o-mini` | `OPENAI_API_KEY` | 推理模型 `reasoning_effort=low`；普通模型无思考 |
| Anthropic Claude | `https://api.anthropic.com/v1` | `claude-haiku-4-5` | `ANTHROPIC_API_KEY` / `CLAUDE_API_KEY` | 不开启扩展思考（发送 `thinking.type=disabled`） |

补充说明：

- 所有云端引擎也可以统一用 `GAMESUB_API_KEY` 提供 Key；界面里填写的 Key 优先级高于环境变量。
- 「OpenAI / 自定义兼容接口」也适用于 LM Studio、llama.cpp server、vLLM、Ollama `/v1`、SiliconFlow、Moonshot、OpenRouter 等兼容 `/chat/completions` 的服务，把 Base URL 改成对应地址即可。本地地址（`localhost` / `127.0.0.1`）允许不填 Key。
- 模型下拉框可编辑，也可以点「获取模型」从服务商的 `/models` 接口拉取真实可用模型。
- 如果某个模型/网关不支持思考控制参数并返回 400/422，程序会自动去掉该参数重试一次，不会因此翻译失败。

## 深度思考模式

| 模式 | 行为 | 适用场景 |
| --- | --- | --- |
| `off`（默认） | 所有请求关闭思考，只在提示词层面做最多 3 次重试 | 实时字幕，最快最省 |
| `auto` | 先关闭思考重试；语言校验仍失败时，最后开启思考试一次 | 兼顾速度与质量 |
| `on` | 所有请求开启思考（DeepSeek/Qwen/OpenAI 推理模型/Claude 扩展思考） | 质量优先，延迟更高 |

> 小模型或云端模型偶发翻错、漏译时，可以先用 `auto`；仍不满意再切 `on`，或换更大的模型。

## 环境要求

- Windows 10 / 11（需要 Windows Graphics Capture，Win10 1903+）
- 直接用打包好的 `GameSub.exe` 不需要安装 Python；从源码运行需要 Python 3.10+（开发使用 3.12 / 3.13）
- 以下二选一：
  - **本地免费**：[Ollama](https://ollama.com/) + 小模型
    ```powershell
    ollama pull qwen2.5:3b    # 推荐：质量更稳，约 2.3GB 显存；实测单句 0.3~0.5s，很少触发重试
    ollama pull qwen2.5:1.5b  # 低显存备选：约 1.4GB 显存，更快但更容易错译/输出英文导致重试变慢
    ```
  - **云端 API**：DeepSeek / 通义千问 / OpenAI / Claude 任意一个的 API Key

## 安装

**方式一：标准安装**

```powershell
cd D:\table\project\GameSub
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**方式二：复用已有的 Python 环境**（例如本机已有带 PySide6 / OpenCV / ONNX Runtime 的环境，可省去大包下载）

```powershell
<已有环境的 python.exe> -m venv --system-site-packages .venv
.\.venv\Scripts\python.exe -m pip install rapidocr-onnxruntime windows-capture
```

## 运行

```powershell
.\.venv\Scripts\python.exe run_gamesub.py
```

1. 选择翻译通道：
   - 「AI 模型」：选择引擎（Ollama 本地模型，或 DeepSeek / Qwen / OpenAI / Claude），填写 API Key 或留空使用环境变量（例如 PowerShell 里先执行 `$env:DEEPSEEK_API_KEY="sk-..."`）。
   - 「机器翻译 API」：选择腾讯云 TMT 或百度翻译，填写 SecretId/SecretKey 或 AppID/密钥（也可留空使用环境变量），按账号额度设置 API QPS。
   - 「混合」：同时配置 AI 与机器翻译 API，并选择「短句 API / 长句 AI」或「短句 AI / 长句 API」及长度阈值。
2. 选择目标游戏窗口和模型（AI 通道可点「获取模型」拉取列表，也可以手动输入模型名）。
3. 按需设置「缓存与上下文」：默认开启常用短句/术语小缓存；在「缓存档案」下拉框选择当前游戏的档案，或点「新建」为这款游戏建一个独立档案（每款游戏的术语/常用句互不影响）；点「查看/编辑」可检查和修改已缓存译文；需要跨游戏共用的术语/人名可点「全局词条」手动维护，或在缓存窗口选中条目点「升级选中为全局」；AI 通道可打开「启用上下文翻译」并选择保留最近几轮对话（默认 3 轮）。
4. 游戏用**无边框窗口 / 窗口化全屏**模式运行（独占全屏无法被抓帧，也无法显示置顶覆盖层）。
5. 可先点「测试翻译」验证当前通道能否正常出中文译文。
6. 点「开始字幕（F8）」或按 **F8** 开关；切到游戏窗口即可看到画面中英文文本旁的中文译文。

### 画面闪烁 / 白屏排查

- 覆盖层窗口在启动时一次性映射为常驻透明窗口，播放中只更新文字与位置，不再 `show()/hide()`；无字幕时重绘为全透明，已经是空白的窗口不会重复刷新，避免 DWM 合成更新触发闪白。
- WGC 抓帧按 `interval_ms / 2` 设置 `minimum_update_interval`，不再按显示器刷新率逐帧回调复制整屏（实测原先约占用 1 个 CPU 核）；停止字幕时 WGC 会话也会真正结束。
- 如果仍遇到整屏闪烁，可用环境变量做 A/B 排查（PowerShell 示例：`$env:GAMESUB_CAPTURE="printwindow"; .\.venv\Scripts\python.exe run_gamesub.py`）：
  - `GAMESUB_CAPTURE=printwindow`：强制改用 GDI PrintWindow 抓帧（不走 WGC），判断是否 WGC 抓帧引起。
  - `GAMESUB_NO_OVERLAY=1`：不创建/显示任何覆盖层窗口（仍抓帧、OCR、翻译），判断是否覆盖层窗口引起。
  - 在 Windows 11 混合显卡笔记本（核显输出 + 独显渲染 D3D12 游戏）上，DWM 的 MPO（Multiplane Overlay）与多层置顶窗口叠加也可能造成屏幕瞬时闪白；可把 `HKLM\SOFTWARE\Microsoft\Windows\Dwm` 下的 DWORD `OverlayTestMode` 设为 `5` 并重启作为系统层对照（排查后可删除该值恢复）。

## 直接使用 exe

打包好的单文件程序在 `dist/GameSub.exe`，双击即可运行（无需安装 Python / 依赖）：

- 首次启动会解压运行库，可能需要几秒；之后操作与源码版完全一致。
- **`config.json`、`profiles/`、`global_cache.json`、`logs/` 都保存在 exe 所在目录**（便携模式）。请把 exe 放在有写入权限的普通文件夹（如桌面或 `D:\Tools\GameSub\`），不要放在 `C:\Program Files` 等只读目录。
- 旧版本升级：直接用新的 `GameSub.exe` 覆盖旧 exe 即可，配置与缓存文件不受影响。
- 本地模型仍需要本机 Ollama 在后台运行；云端 API / 翻译 API 仍需要网络与相应凭证。

## 打包 exe（开发 / 发布）

每次功能或版本迭代后，用下面的命令重新生成单文件 exe（版本号取自 `gamesub/version.py`，会写入 exe 文件属性）：

```powershell
cd D:\table\project\GameSub
.\.venv\Scripts\python.exe -m pip install pyinstaller   # 首次打包需要
.\.venv\Scripts\python.exe scripts\build_exe.py
```

- 输出：`dist\GameSub.exe`（`build/` 是 PyInstaller 临时目录、`dist/` 是产物，均已加入 `.gitignore`）。
- 构建脚本会自动生成/复用应用图标 `assets/gamesub.ico`、打包 RapidOCR 的 ONNX 模型与 `windows_capture` 原生库，并写入版本资源。
- 可选参数：`--no-clean` 增量构建更快；`--onedir` 打成目录（启动更快，但要整个目录分发）；`--clean-icon` 重新生成图标。
- 打包后可自检 OCR 模型与抓帧库是否完整（成功时退出码 0，结果写入 exe 同目录 `logs/selftest.txt`）：

  ```powershell
  $env:GAMESUB_SELFTEST = "1"
  .\dist\GameSub.exe
  Get-Content .\dist\logs\selftest.txt   # 应包含 windows_capture=ok、ocr=ok
  ```

- GitHub Actions：推送形如 `v0.4.0` 的版本 tag 时，`.github/workflows/build-exe.yml` 会自动跑单元测试、构建 `GameSub.exe`、执行自检并把 exe 上传到对应 GitHub Release；也可以在 Actions 页面手动触发 workflow 下载构建产物。
- 每次发版前建议先改 `gamesub/version.py` 的 `__version__`，再提交、打 tag、推送；用户只需下载新的 `GameSub.exe` 覆盖旧文件。

## 在线 API 自测

不想开游戏时，可以用自带脚本验证 API Key、Base URL、模型和思考开关是否正常（Key 只从环境变量读取，不写入配置）：

```powershell
$env:DEEPSEEK_API_KEY="sk-..."
.\.venv\Scripts\python.exe scripts\api_smoke_test.py --engine deepseek
.\.venv\Scripts\python.exe scripts\api_smoke_test.py --engine deepseek --thinking on
.\.venv\Scripts\python.exe scripts\api_smoke_test.py --engine deepseek --compare-thinking

$env:DASHSCOPE_API_KEY="sk-..."
.\.venv\Scripts\python.exe scripts\api_smoke_test.py --engine qwen --model qwen-turbo

$env:OPENAI_API_KEY="sk-..."
.\.venv\Scripts\python.exe scripts\api_smoke_test.py --engine openai --model gpt-4o-mini

$env:ANTHROPIC_API_KEY="sk-ant-..."
.\.venv\Scripts\python.exe scripts\api_smoke_test.py --engine claude --model claude-haiku-4-5

# 机器翻译 API 通道
$env:TENCENTCLOUD_SECRET_ID="AKID..."
$env:TENCENTCLOUD_SECRET_KEY="..."
.\.venv\Scripts\python.exe scripts\api_smoke_test.py --channel api --api-provider tencent

$env:BAIDU_TRANSLATE_APP_ID="2024..."
$env:BAIDU_TRANSLATE_KEY="..."
.\.venv\Scripts\python.exe scripts\api_smoke_test.py --channel api --api-provider baidu --qps 1

# 混合通道（AI + 翻译 API 同时配置）
.\.venv\Scripts\python.exe scripts\api_smoke_test.py --channel hybrid --engine deepseek --api-provider tencent
```

本机实测（DeepSeek `deepseek-flash`，GPU 环境与网络条件不同会有波动）：

| 模式 | 单句耗时（短句/菜单） | 单句耗时（长句/对话） | 说明 |
| --- | --- | --- | --- |
| 关闭思考 `off` | 约 0.22~0.32 s | 约 0.27~0.43 s | 推荐实时字幕默认 |
| 开启思考 `on` | 约 0.9 s | 约 1.4 s | 译文略更自然，但明显更慢 |

## 本地自测

单元测试：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

端到端自测（弹出一个合成"游戏窗口"，验证抓帧 → OCR → 翻译 → Overlay 全链路）：

```powershell
.\.venv\Scripts\python.exe scripts\e2e_test.py
.\.venv\Scripts\python.exe scripts\e2e_test.py --capture printwindow --skip-pipeline
.\.venv\Scripts\python.exe scripts\e2e_test.py --model qwen2.5:3b --pipeline-seconds 16
```

端到端自测会额外校验多文本块 / 多浮层布局：每个文本块对应一个可见译文框，且所有译文框不得与任何 OCR 文字框或其他译文框重叠。

本机（2560×1440，`qwen2.5:1.5b`，GPU）本地模型实测：

| 环节 | 耗时 |
| --- | --- |
| Windows Graphics Capture 抓帧 | 无感（回调推帧） |
| RapidOCR（1280×231 字幕条，4 线程） | 100~140 ms（首帧约 280 ms） |
| 全屏 RapidOCR（1280×720） | 约 0.4~0.9 s（首帧约 1.3 s） |
| `qwen2.5:1.5b` 单句翻译（热态） | 200~270 ms |
| 同句字幕缓存命中 | 0 ms |
| 全链路（PipelineWorker，扫描与翻译并行） | 新字幕约 0.3~0.5 s 出译文（缓存命中即时）；画面无变化时不重排覆盖层 |

> 注意：RapidOCR 默认 `limit_type=min` 会把字幕条短边放大到 736（宽约 4000px），单帧要 1~2 秒；`gamesub/ocr.py` 已改为 `det_limit_type="max"`。

## 配置项

设置保存在项目目录 `config.json`（已加入 `.gitignore`，不会提交到 Git），界面修改后自动保存。主要项见 `gamesub/config.py`：

| 配置 | 说明 | 默认 |
| --- | --- | --- |
| `channel_mode` | 翻译通道：`ai` 仅 AI 模型；`api` 仅机器翻译 API；`hybrid` 按句长自动路由 | `ai` |
| `engine` | AI 引擎：`ollama` / `deepseek` / `qwen` / `openai` / `claude` | `ollama` |
| `openai_base_url` | 云端 API / 自定义兼容接口 Base URL；留空用引擎默认地址 | 空 |
| `openai_api_key` | 云端 AI API Key（建议用环境变量，避免写进配置文件） | 空 |
| `thinking_mode` | `off` 关闭思考（最快）；`auto` 校验失败再开；`on` 始终开启 | `off` |
| `ollama_url` | Ollama 原生接口地址 | `http://127.0.0.1:11434` |
| `model` | AI 模型名 | `qwen2.5:1.5b` |
| `api_provider` | 机器翻译服务商：`tencent` 腾讯云 TMT / `baidu` 百度翻译 | `tencent` |
| `tencent_secret_id` / `tencent_secret_key` | 腾讯云 API 凭证（建议用环境变量） | 空 |
| `tencent_region` | 腾讯云 TMT Region | `ap-guangzhou` |
| `baidu_app_id` / `baidu_api_key` | 百度翻译 AppID / 密钥（建议用环境变量） | 空 |
| `api_qps` | 机器翻译 API 每秒请求上限（百度未认证设 `1`，个人认证 `10`；腾讯默认 `5`） | `5` |
| `hybrid_threshold` | 混合路由句长阈值（字符）：≤ 阈值走短句通道，> 阈值走另一通道 | `24` |
| `hybrid_short_route` | 混合路由短句通道：`api` 短句 API / 长句 AI；`ai` 短句 AI / 长句 API | `api` |
| `term_cache_enabled` | 是否启用持久化常用短句/术语小缓存 | `true` |
| `cache_profile` | 当前使用的缓存档案名（对应 `profiles/<档案名>.json`，每款游戏一个） | `default` |
| `term_cache_max_entries` | 未锁定缓存条目上限（LRU 淘汰，20~2000；锁定条目不计入） | `300` |
| `context_enabled` | 是否开启 AI 上下文翻译（仅 AI / 混合通道中的 AI 句子） | `false` |
| `context_turns` | 上下文保留最近几轮对话（1~8） | `3` |
| `subtitle_mode` | `bilingual` 双语（保留原文，中文显示在旁边）；`replace` 仅中文盖住原字幕 | `bilingual` |
| `scan_mode` | `full` 全屏扫描（字幕/菜单/画面中间文字）；`bottom` 仅底部字幕区（省 CPU） | `full` |
| `source_language` / `target_language` | 源 / 目标语言 | `en` / `zh-CN` |
| `band_ratio` | `scan_mode=bottom` 时只 OCR 窗口底部多少比例的区域 | `0.32` |
| `interval_ms` | 采帧 + OCR 间隔 | `280` |
| `clear_after_s` | 画面文本消失后多久清空覆盖层（秒），设太大译文会滞留 | `0.25` |
| `ocr_threads` | RapidOCR ONNX 线程数；游戏卡顿可降到 `2` 给游戏让出 CPU | `4` |
| `num_ctx` | 本地模型上下文长度（越小越省显存） | `1024` |
| `num_gpu` | 本地模型 `-1` 自动；`0` 纯 CPU（给游戏腾显存） | `-1` |
| `timeout_s` | 云端/本地请求超时秒数 | `90` |
| `font_size` | 字幕字号，`0` = 按窗口高度自动 | `0` |
| `bg_opacity` | 字幕背景不透明度 0~100 | `78` |
| `bottom_margin` | `replace` 模式距窗口底部比例 / 双语模式无定位时的兜底 | `0.06` |

## 项目结构

```
GameSub/
├── run_gamesub.py          入口
├── requirements.txt
├── gamesub/
│   ├── config.py           配置数据类与 JSON 读写
│   ├── providers.py        翻译引擎 / 机器翻译服务商预设、默认地址、环境变量凭证解析
│   ├── windows.py          Win32：窗口枚举、客户区坐标、前台判断、全局热键
│   ├── capture.py          抓帧：Windows Graphics Capture + PrintWindow 兜底
│   ├── ocr.py              RapidOCR（PP-OCR ONNX）封装
│   ├── subtitle.py         字幕行提取、文本块划分、外接框定位、噪声过滤、OCR 乱码过滤、相似度判断
│   ├── data/en_words.bloom 英文词形布隆过滤器（OCR 全大写乱码判断用，打包时随 gamesub/data 一起带入）
│   ├── translator.py       Ollama / OpenAI 兼容 / Claude / 腾讯云 TMT / 百度翻译 / 混合路由 + 整句 LRU + 持久化常用句缓存（后台异步写入）+ 上下文
│   ├── pipeline.py         后台线程：抓帧 → OCR → 翻译 → 信号（含原文字幕框与避让框）
│   ├── overlay.py          置顶、鼠标穿透的字幕覆盖层 + 双语避让布局
│   ├── profiles.py         按游戏分档的缓存档案（profiles/<档案名>.json 的列表/新建/重命名/删除与旧文件迁移）
│   ├── global_cache.py     全局词条缓存（global_cache.json，按语言对分桶；程序只读，仅用户手动保存/升级写入）
│   ├── ui.py               主界面（翻译通道 / AI 引擎 / 机器翻译 API / 混合路由 / 缓存与上下文 / 缓存档案 / 全局词条）
│   └── theme.py            界面样式
├── scripts/
│   ├── bench_model.py      翻译模型延迟/质量基准
│   ├── api_smoke_test.py   在线 API 自测（AI 厂商 + 腾讯云 / 百度翻译 + 混合通道）
│   ├── build_exe.py        打包 Windows 单文件 exe（PyInstaller + 图标 + 版本资源 + 自动收集 OCR 模型/抓帧库/词形过滤器）
│   ├── build_word_bloom.py 从英文词表重新生成 gamesub/data/en_words.bloom
│   └── e2e_test.py         端到端自测（合成字幕窗口 → 抓帧 → OCR → 翻译 → Overlay）
├── assets/gamesub.ico      应用图标（源码运行与打包 exe 共用）
├── .github/workflows/build-exe.yml  推送 v* tag 或手动触发：测试 → 构建 GameSub.exe → 自检 → 上传/Release
├── docs/screenshot.png     效果预览
├── dist/GameSub.exe        打包产物（gitignore，不上传源码仓库；发布时作为 Release 附件）
├── profiles/<档案名>.json  运行时生成的每游戏缓存档案（gitignore，不上传；旧 term_cache.json 首次升级自动迁移为 profiles/default.json）
├── global_cache.json       用户手动维护的全局词条（gitignore，不上传；程序只读，所有游戏档案共用）
└── tests/                  单元测试（字幕清洗、翻译器、多厂商接口、缓存、缓存档案、全局词条、打包路径、上下文、双语布局避让）
```

## 已知限制

- **独占全屏游戏**：Windows Graphics Capture 抓不到、置顶窗口也盖不上去，请把游戏改成「无边框窗口 / 窗口化全屏」。
- **避让范围**：`scan_mode=full` 时避让整个窗口内 OCR 识别到的所有文字框；若切到 `bottom` 模式，只避让底部字幕区内的文字框。画面文字极多、实在没有空位时，覆盖层会选遮挡面积最小的位置。
- **多块文字**：同一画面最多取 24 个文本块分别翻译与显示；菜单行间距按行高约 0.35 倍作为分块阈值，双行字幕会合并成一块，菜单项各自成块；同一水平行但相距较远（超过约 2.5 倍行高）的文本会分开成块。多块翻译目前按块串行请求，云端 API 下画面文字很多时整帧耗时会累加。
- **窗口模式抓帧**：WGC 抓到的是包含标题栏的整个窗口（比客户区高约 30px），底部字幕区仍按比例取底部，不影响识别；Overlay 按客户区定位。
- **高 DPI**：程序已按屏幕缩放把 Win32 物理像素换算成 Qt 逻辑像素；多显示器混合缩放（如 150% + 100%）时跨屏窗口可能有少量偏差。
- **反作弊**：本工具不注入、不读内存，但部分带反作弊的竞技游戏可能把置顶覆盖层视为可疑，请自行评估。
- **翻译质量与速度**：1.5B 小模型速度快，但容易把否定/程度翻反（如 `not old enough` 翻成“年纪太大”），或把英文改写成英文导致校验失败后重试，实际体感反而更慢；更推荐 `qwen2.5:3b`（实测 0.3~0.5s/句且一次通过），或切到 DeepSeek / Qwen / OpenAI / Claude 云端 API、「机器翻译 API」或「混合」通道。切换模型后持久化缓存会自动按模型隔离，不会沿用旧模型的错译。
- **云端 API / 机器翻译 API**：需要网络并可能产生费用；延迟取决于服务商与网络环境。AI Key、腾讯 SecretKey、百度密钥请勿提交到 Git，`config.json` 已在 `.gitignore` 中；如使用环境变量则无需把 Key 写进任何文件。
- **机器翻译 API 限制**：腾讯云 TMT 默认 5 QPS、单次 < 6000 字符；百度未认证 1 QPS、单次 1000 字符。多块文本串行翻译时受 QPS 限制可能排队，界面里可把 `api_qps` 调到账号实际额度；超出免费额度后按字符计费。长句剧情/俚语/角色语气通常不如 AI，建议用混合通道把长句交给 AI，或直接切 AI 通道。
- **常用句缓存**：只自动学习稳定文本（≤ 80 字符、≤ 12 词、无数字），译文先显示、后台异步写入，不阻塞当前帧；整段长对话/动态数字（帧数、分数、计时）不会进入缓存；人名译名一致性依赖 AI 术语参考（不限句长），机器翻译 API 无法强制术语表；缓存超限只按 LRU 淘汰未锁定条目，锁定条目永久保留；`profiles/<档案名>.json` 里的旧译法若想修正，请在「查看/编辑」里改**当前生效范围**（带 `· 当前` 标记）的条目并锁定；如文件里还有旧版全局前缀 `en|zh-CN` 的条目，当前版本不会读取，点「清理旧格式缓存」清掉即可。每款游戏用独立缓存档案（界面「缓存档案」下拉框/新建/重命名/删除），旧版根目录 `term_cache.json` 首次运行新版会自动迁移为 `profiles/default.json`。
- **上下文翻译**：仅 AI 通道生效；开启后每次请求会带最近几轮历史，延迟和 token 消耗略增；本地小模型 `num_ctx` 设为 512 时历史会挤占上下文窗口，建议保持默认 1024 或减少轮数。
- **延迟**：全屏 OCR 热态约 0.4~1.2 秒（取决于画面文字数量），翻译约 0.2~0.4 秒/块（云端 DeepSeek 关闭思考实测）、0.2~0.3 秒/块（本地 GPU 热态）或约 0.1~0.3 秒/块（腾讯云 / 百度翻译 API，主要受网络影响）；纯 CPU 本地推理约 1~3 秒。扫描与翻译已并行，且新场景出现时会立即移除旧译文，所以体感延迟主要由「OCR + 单句翻译」决定。
- **游戏卡顿 / 显存占用**：本地小模型 `qwen2.5:1.5b` 运行约占 1.2~1.8 GB 显存（与上下文长度有关），小显存或核显设备上与游戏抢显存会导致掉帧；可在界面把「推理设备」改成「仅 CPU」、把「上下文长度」降到 512，或切到 DeepSeek 等云端 AI / 腾讯云 / 百度翻译 API（机器翻译 API 不占本地显存）。全屏 OCR 在画面持续动画时也会持续占用 CPU，可把 `config.json` 的 `ocr_threads` 降到 `2`、或把扫描范围改为「仅底部字幕区」。
- 自动更新 / 打包未包含，当前以源码运行方式使用。

## License

MIT
