# GameSub 游戏实时字幕翻译

一个给 PC 游戏用的实时屏幕文本翻译工具：抓取游戏窗口整个画面 → 本地 OCR 识别所有英文文本（字幕、菜单、HUD、任务提示、道具说明、画面中间的旁白等）→ 本地小模型翻译 → 在每段英文旁边叠加中文译文。

![效果预览](docs/screenshot.png)

- **全屏文本扫描（默认主路径）**：扫描整个游戏客户区，不只是底部字幕。游玩时画面任意位置的英文文本——底部对话字幕、画面中间的旁白、菜单项、任务目标、HUD、道具说明——都会被 OCR 识别并分别翻译；「仅底部字幕区」只作为省 CPU 的可选模式
- **中英双字**：保留游戏原版英文，中文译文以半透明底条显示在原英文附近（长句默认正上方，菜单项/短文本默认在英文旁边），不覆盖原文
- **多文本块 / 多浮层**：同一画面里的多行菜单、对话、画面中间旁白、分散 HUD 会各自成块、分别翻译，每个文本块一个独立中文浮层，不再全部挤在一个框里
- **自动避让**：每帧 OCR 拿到画面所有文字框，每个中文译文框都会避开原文字幕、其他英文文本、HUD 以及已经放置的其他译文框
- **UI 噪声过滤**：自动忽略 `FPS ...`、`ConfigAutoSkip`、`Auto`、`Skip`、`System Settings Help ...` 等游戏边框/按钮文字，不浪费翻译也不遮挡画面
- **译文语言校验**：模型输出若仍是英文（英译英）会自动用更严格的提示词重试，最多三次；仍不合格则跳过该块而不是显示英文
- 纯屏幕捕获 + 置顶覆盖层，不注入游戏、不读内存、不改游戏文件
- 本地 OCR（RapidOCR / PP-OCR，ONNX Runtime CPU）+ 本地小模型（Ollama，默认 `qwen2.5:1.5b`，约 1.4GB 显存）
- 适配 8GB 显存笔记本边玩 3A 边用：模型只占 1~2GB 显存，可切换纯 CPU 推理（`num_gpu=0`）
- 帧差门控、相似度去重、LRU 翻译缓存，同句字幕不重复请求模型
- 全局热键 F8 开关；覆盖层鼠标穿透、不抢焦点、不进任务栏

## 环境要求

- Windows 10 / 11（需要 Windows Graphics Capture，Win10 1903+）
- Python 3.10+（开发使用 3.12 / 3.13）
- [Ollama](https://ollama.com/)（用于本地翻译模型）以及一个小模型：
  ```powershell
  ollama pull qwen2.5:1.5b   # 推荐：约 1GB 下载，运行占 ~1.4GB 显存
  # 可选：qwen2.5:3b（质量略好，~2.3GB 显存）
  ```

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

1. 确保 Ollama 在运行（`ollama serve` 或打开 Ollama 桌面端）。
2. 在 GameSub 窗口选择目标游戏窗口、模型（默认 `qwen2.5:1.5b`）。
3. 游戏用**无边框窗口 / 窗口化全屏**模式运行（独占全屏无法被抓帧，也无法显示置顶覆盖层）。
4. 点「开始字幕（F8）」或按 **F8** 开关；切到游戏窗口即可看到底部中文字幕。

## 自测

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

本机（2560×1440，`qwen2.5:1.5b`，GPU）实测：

| 环节 | 耗时 |
| --- | --- |
| Windows Graphics Capture 抓帧 | 无感（回调推帧） |
| RapidOCR（1280×231 字幕条，4 线程） | 100~140 ms（首帧约 280 ms） |
| `qwen2.5:1.5b` 单句翻译（热态） | 200~270 ms |
| 同句字幕缓存命中 | 0 ms |
| 全链路（PipelineWorker） | 约 0.4~0.8 s 出字幕 |

> 注意：RapidOCR 默认 `limit_type=min` 会把 1280×231 的字幕条短边放大到 736（宽约 4000px），单帧要 1~2 秒；`gamesub/ocr.py` 已改为 `det_limit_type="max"`。

## 配置项

设置保存在项目目录 `config.json`，界面修改后自动保存。主要项见 `gamesub/config.py`：

| 配置 | 说明 | 默认 |
| --- | --- | --- |
| `subtitle_mode` | `bilingual` 双语（保留原文，中文显示在旁边）；`replace` 仅中文盖住原字幕 | `bilingual` |
| `scan_mode` | `full` 全屏扫描（字幕/菜单/画面中间文字）；`bottom` 仅底部字幕区（省 CPU） | `full` |
| `engine` | `ollama`（原生接口）或 `openai`（OpenAI 兼容接口） | `ollama` |
| `model` | Ollama 模型名 | `qwen2.5:1.5b` |
| `source_language` / `target_language` | 源 / 目标语言 | `en` / `zh-CN` |
| `band_ratio` | `scan_mode=bottom` 时只 OCR 窗口底部多少比例的区域 | `0.32` |
| `interval_ms` | 采帧 + OCR 间隔 | `280` |
| `num_ctx` | 模型上下文长度（越小越省显存） | `1024` |
| `num_gpu` | `-1` 自动；`0` 纯 CPU（给游戏腾显存） | `-1` |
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
│   ├── windows.py          Win32：窗口枚举、客户区坐标、前台判断、全局热键
│   ├── capture.py          抓帧：Windows Graphics Capture + PrintWindow 兜底
│   ├── ocr.py              RapidOCR（PP-OCR ONNX）封装
│   ├── subtitle.py         字幕行提取、文本块划分、外接框定位、噪声过滤、相似度判断
│   ├── translator.py       Ollama / OpenAI 兼容翻译器 + LRU 缓存
│   ├── pipeline.py         后台线程：抓帧 → OCR → 翻译 → 信号（含原文字幕框与避让框）
│   ├── overlay.py          置顶、鼠标穿透的字幕覆盖层 + 双语避让布局
│   ├── ui.py               主界面
│   └── theme.py            界面样式
├── scripts/
│   ├── bench_model.py      翻译模型延迟/质量基准
│   └── e2e_test.py         端到端自测（合成字幕窗口 → 抓帧 → OCR → 翻译 → Overlay）
├── docs/screenshot.png     效果预览
└── tests/                  单元测试（字幕清洗、翻译器、双语布局避让）
```

## 已知限制

- **独占全屏游戏**：Windows Graphics Capture 抓不到、置顶窗口也盖不上去，请把游戏改成「无边框窗口 / 窗口化全屏」。
- **避让范围**：`scan_mode=full` 时避让整个窗口内 OCR 识别到的所有文字框；若切到 `bottom` 模式，只避让底部字幕区内的文字框。画面文字极多、实在没有空位时，覆盖层会选遮挡面积最小的位置。
- **多块文字**：同一画面最多取 24 个文本块分别翻译与显示；菜单行间距按行高约 0.35 倍作为分块阈值，双行字幕会合并成一块，菜单项各自成块；同一水平行但相距较远（超过约 2.5 倍行高）的文本会分开成块。
- **窗口模式抓帧**：WGC 抓到的是包含标题栏的整个窗口（比客户区高约 30px），底部字幕区仍按比例取底部，不影响识别；Overlay 按客户区定位。
- **高 DPI**：程序已按屏幕缩放把 Win32 物理像素换算成 Qt 逻辑像素；多显示器混合缩放（如 150% + 100%）时跨屏窗口可能有少量偏差。
- **反作弊**：本工具不注入、不读内存，但部分带反作弊的竞技游戏可能把置顶覆盖层视为可疑，请自行评估。
- **翻译质量**：1.5B 小模型对日常对话/任务提示够用，但俚语、专有名词可能翻错（例如人名可能音译不准或保留英文）；可换 `qwen2.5:3b` 或更大的模型，或改走在线 API。
- **延迟**：全屏 OCR 热态约 0.37 秒（底部字幕条约 0.1~0.35 秒），翻译约 0.2~0.3 秒/块（GPU 热态），多块菜单首次约 1 秒左右；同画面文字不变时走缓存/去重，纯 CPU 推理约 1~3 秒。
- 自动更新 / 打包未包含，当前以源码运行方式使用。

## License

MIT
