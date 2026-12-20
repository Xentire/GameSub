# GameSub 游戏实时字幕翻译

一个给 PC 游戏用的实时字幕翻译工具：抓取游戏窗口画面 → 本地 OCR 识别字幕 → 本地小模型翻译 → 在游戏画面底部覆盖中文字幕。

![效果预览](docs/screenshot.png)

- **中英双字**：保留游戏原版英文字幕，中文译文以半透明底条显示在原字幕附近（默认正上方），不覆盖原文
- **自动避让**：每帧 OCR 会拿到字幕区域内所有文字框，中文译文位置会避开原字幕以及 HUD/按键提示等其他英文文本
- 纯屏幕捕获 + 置顶覆盖层，不注入游戏、不读内存、不改游戏文件
- 本地 OCR（RapidOCR / PP-OCR，ONNX Runtime CPU）+ 本地小模型（Ollama，默认 `qwen2.5:1.5b`，约 1.4GB 显存）
- 适配 8GB 显存笔记本边玩 3A 边用：模型只占 1~2GB 显存，可切换纯 CPU 推理（`num_gpu=0`）
- 只 OCR 窗口底部字幕区、帧差门控、相似度去重、LRU 翻译缓存，同句字幕不重复请求模型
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

端到端自测会额外校验双语布局：覆盖层不得与原文字幕、HUD 等任何 OCR 文字框重叠。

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
| `engine` | `ollama`（原生接口）或 `openai`（OpenAI 兼容接口） | `ollama` |
| `model` | Ollama 模型名 | `qwen2.5:1.5b` |
| `source_language` / `target_language` | 源 / 目标语言 | `en` / `zh-CN` |
| `band_ratio` | 只 OCR 窗口底部多少比例的区域（也是避让文字的检测范围） | `0.32` |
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
- **避让范围**：双语模式只避让「字幕区域」（`band_ratio`，默认窗口底部 32%）内 OCR 识别到的文字框；如果画面上的其他英文在更上方，请把界面里的「字幕区域」调大。字幕区域内若实在没有空位，覆盖层会选遮挡面积最小的位置。
- **多块文字**：相距较远的文字（如 HUD 与字幕）会分成独立文本块，默认只翻译最靠下的一块（字幕），其余文字块作为避让障碍物。
- **窗口模式抓帧**：WGC 抓到的是包含标题栏的整个窗口（比客户区高约 30px），底部字幕区仍按比例取底部，不影响识别；Overlay 按客户区定位。
- **高 DPI**：程序已按屏幕缩放把 Win32 物理像素换算成 Qt 逻辑像素；多显示器混合缩放（如 150% + 100%）时跨屏窗口可能有少量偏差。
- **反作弊**：本工具不注入、不读内存，但部分带反作弊的竞技游戏可能把置顶覆盖层视为可疑，请自行评估。
- **翻译质量**：1.5B 小模型对日常对话/任务提示够用，但俚语、专有名词可能翻错；可换 `qwen2.5:3b` 或更大的模型，或改走在线 API。
- **延迟**：OCR 约 0.1~0.35 秒，翻译约 0.2~0.3 秒（GPU 热态），整体字幕延迟约 0.4~0.8 秒；纯 CPU 推理约 1~3 秒。
- 自动更新 / 打包未包含，当前以源码运行方式使用。

## License

MIT
