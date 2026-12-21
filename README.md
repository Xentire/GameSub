# GameSub 游戏实时字幕翻译

一个给 PC 游戏用的实时屏幕文本翻译工具：抓取游戏窗口整个画面 → 本地 OCR 识别所有英文文本（字幕、菜单、HUD、任务提示、道具说明、画面中间的旁白等）→ 本地小模型或云端 API 翻译 → 在每段英文旁边叠加中文译文。

![效果预览](docs/screenshot.png)

- **全屏文本扫描（默认主路径）**：扫描整个游戏客户区，不只是底部字幕。游玩时画面任意位置的英文文本——底部对话字幕、画面中间的旁白、菜单项、任务目标、HUD、道具说明——都会被 OCR 识别并分别翻译；「仅底部字幕区」只作为省 CPU 的可选模式
- **中英双字**：保留游戏原版英文，中文译文以半透明底条显示在原英文附近（长句默认正上方，菜单项/短文本默认在英文旁边），不覆盖原文
- **多文本块 / 多浮层**：同一画面里的多行菜单、对话、画面中间旁白、分散 HUD 会各自成块、分别翻译，每个文本块一个独立中文浮层，不再全部挤在一个框里
- **实时同步（扫描与翻译分离）**：扫描线程持续抓帧 + OCR，翻译在独立线程进行；文本一变化/消失就立刻让旧译文失效并清空覆盖层，翻译完成时若画面已变化则直接丢弃过期结果，避免“原文都消失了译文才刚出现”和旧译文盖住新字幕；缓存命中的文本（菜单、HUD 等）立即显示，不等模型
- **自动避让**：每帧 OCR 拿到画面所有文字框，每个中文译文框都会避开原文字幕、其他英文文本、HUD 以及已经放置的其他译文框
- **多引擎兼容**：本地 Ollama 小模型，或 DeepSeek / 通义千问 Qwen / OpenAI（及任意 OpenAI 兼容接口）/ Anthropic Claude
- **默认关闭深度思考**：实时字幕优先速度。支持「关闭 / 自动 / 开启」三档思考模式，兼顾速度与翻译质量
- **UI 噪声过滤**：自动忽略 `FPS ...`（含帧率箭头/数字）、`Discord`、`ESC`、`ConfigAutoSkip`、`Auto`、`Skip`、`System Settings Help ...` 等游戏边框/按钮/平台叠加文字，不浪费翻译也不遮挡画面；翻译失败的文本块会短暂跳过重试，避免每帧卡在同一处
- **译文语言校验**：模型输出若仍是英文（英译英）会自动用更严格的提示词重试；选择「自动」思考模式时还会在失败后开启思考再试一次
- 纯屏幕捕获 + 置顶覆盖层，不注入游戏、不读内存、不改游戏文件
- 本地 OCR（RapidOCR / PP-OCR，ONNX Runtime CPU）
- 帧差门控、相似度去重、LRU 翻译缓存，同句字幕不重复请求模型
- 全局热键 F8 开关；覆盖层鼠标穿透、不抢焦点、不进任务栏

## 支持的翻译引擎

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
- Python 3.10+（开发使用 3.12 / 3.13）
- 以下二选一：
  - **本地免费**：[Ollama](https://ollama.com/) + 小模型
    ```powershell
    ollama pull qwen2.5:1.5b   # 推荐：约 1GB 下载，运行占 ~1.4GB 显存
    # 可选：qwen2.5:3b（质量略好，~2.3GB 显存）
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

1. 选择翻译引擎：Ollama 本地模型，或 DeepSeek / Qwen / OpenAI / Claude。
2. 填写 API Key，或留空使用环境变量（例如 PowerShell 里先执行 `$env:DEEPSEEK_API_KEY="sk-..."`）。
3. 选择目标游戏窗口和模型（可点「获取模型」拉取列表，也可以手动输入模型名）。
4. 游戏用**无边框窗口 / 窗口化全屏**模式运行（独占全屏无法被抓帧，也无法显示置顶覆盖层）。
5. 点「开始字幕（F8）」或按 **F8** 开关；切到游戏窗口即可看到画面中英文文本旁的中文译文。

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
| `engine` | `ollama` / `deepseek` / `qwen` / `openai` / `claude` | `ollama` |
| `openai_base_url` | 云端 API / 自定义兼容接口 Base URL；留空用引擎默认地址 | 空 |
| `openai_api_key` | 云端 API Key（建议用环境变量，避免写进配置文件） | 空 |
| `thinking_mode` | `off` 关闭思考（最快）；`auto` 校验失败再开；`on` 始终开启 | `off` |
| `ollama_url` | Ollama 原生接口地址 | `http://127.0.0.1:11434` |
| `model` | 模型名 | `qwen2.5:1.5b` |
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
│   ├── providers.py        翻译引擎预设、默认地址、环境变量 Key 解析
│   ├── windows.py          Win32：窗口枚举、客户区坐标、前台判断、全局热键
│   ├── capture.py          抓帧：Windows Graphics Capture + PrintWindow 兜底
│   ├── ocr.py              RapidOCR（PP-OCR ONNX）封装
│   ├── subtitle.py         字幕行提取、文本块划分、外接框定位、噪声过滤、相似度判断
│   ├── translator.py       Ollama / OpenAI 兼容 / DeepSeek / Qwen / Claude 翻译器 + LRU 缓存
│   ├── pipeline.py         后台线程：抓帧 → OCR → 翻译 → 信号（含原文字幕框与避让框）
│   ├── overlay.py          置顶、鼠标穿透的字幕覆盖层 + 双语避让布局
│   ├── ui.py               主界面
│   └── theme.py            界面样式
├── scripts/
│   ├── bench_model.py      翻译模型延迟/质量基准
│   ├── api_smoke_test.py   在线 API 自测（DeepSeek/Qwen/OpenAI/Claude）
│   └── e2e_test.py         端到端自测（合成字幕窗口 → 抓帧 → OCR → 翻译 → Overlay）
├── docs/screenshot.png     效果预览
└── tests/                  单元测试（字幕清洗、翻译器、多厂商接口、双语布局避让）
```

## 已知限制

- **独占全屏游戏**：Windows Graphics Capture 抓不到、置顶窗口也盖不上去，请把游戏改成「无边框窗口 / 窗口化全屏」。
- **避让范围**：`scan_mode=full` 时避让整个窗口内 OCR 识别到的所有文字框；若切到 `bottom` 模式，只避让底部字幕区内的文字框。画面文字极多、实在没有空位时，覆盖层会选遮挡面积最小的位置。
- **多块文字**：同一画面最多取 24 个文本块分别翻译与显示；菜单行间距按行高约 0.35 倍作为分块阈值，双行字幕会合并成一块，菜单项各自成块；同一水平行但相距较远（超过约 2.5 倍行高）的文本会分开成块。多块翻译目前按块串行请求，云端 API 下画面文字很多时整帧耗时会累加。
- **窗口模式抓帧**：WGC 抓到的是包含标题栏的整个窗口（比客户区高约 30px），底部字幕区仍按比例取底部，不影响识别；Overlay 按客户区定位。
- **高 DPI**：程序已按屏幕缩放把 Win32 物理像素换算成 Qt 逻辑像素；多显示器混合缩放（如 150% + 100%）时跨屏窗口可能有少量偏差。
- **反作弊**：本工具不注入、不读内存，但部分带反作弊的竞技游戏可能把置顶覆盖层视为可疑，请自行评估。
- **翻译质量**：1.5B 小模型对日常对话/任务提示够用，但俚语、专有名词可能翻错；可换 `qwen2.5:3b`、更大的本地模型，或切到 DeepSeek / Qwen / OpenAI / Claude 云端 API。
- **云端 API**：需要网络并可能产生费用；延迟取决于服务商与网络环境。Key 请勿提交到 Git，`config.json` 已在 `.gitignore` 中；如使用环境变量则无需把 Key 写进任何文件。
- **延迟**：全屏 OCR 热态约 0.4~1.2 秒（取决于画面文字数量），翻译约 0.2~0.4 秒/块（云端 DeepSeek 关闭思考实测）或 0.2~0.3 秒/块（本地 GPU 热态）；纯 CPU 本地推理约 1~3 秒。扫描与翻译已并行，且新场景出现时会立即移除旧译文，所以体感延迟主要由「OCR + 单句翻译」决定。
- **游戏卡顿 / 显存占用**：本地小模型 `qwen2.5:1.5b` 运行约占 1.2~1.8 GB 显存（与上下文长度有关），小显存或核显设备上与游戏抢显存会导致掉帧；可在界面把「推理设备」改成「仅 CPU」、把「上下文长度」降到 512，或切到 DeepSeek 等云端 API。全屏 OCR 在画面持续动画时也会持续占用 CPU，可把 `config.json` 的 `ocr_threads` 降到 `2`、或把扫描范围改为「仅底部字幕区」。
- 自动更新 / 打包未包含，当前以源码运行方式使用。

## License

MIT
