# AutoWriteDraw · 一体化手绘白板动画生成工具

本项目深度融合了两个开源项目，打通了从 **文案/音频 → 统一风格生图 → 自动分区与交互微调 → 流式笔迹动态手绘渲染 → 纸笔音效 + 配音 + 字幕合成成片** 的完整闭环：

- **上游风格与生图规范**：融合 [`yang0/handraw-style`](https://github.com/yang0/handraw-style) 的 **372 种视觉风格**、**170 种版式构图**、**36 种主题色** 与参考图垫图规范，并新增 **白板手绘适配度评级（S / A / B / C）** 及白板动画友好约束。
- **下游动态笔迹渲染**：融合改进 [`geeklee/srt-whiteboard-animation`](https://github.com/geeklee/srt-whiteboard-animation) 的 **mask 分区编排 + stream 连续笔迹渲染**（网格墨迹流 / Zhang-Suen 骨架追踪 + `contour-wipe` 轮廓感知上色 / `brush` 圆形墨刷），新增 **自适应画布纸张底色提取**、**精确帧数锁定音频防漂移** 与 **笔迹同步程序化纸笔音效**。

---

## 快速安装

1. **安装系统 FFmpeg**（用于 H.264 转码、转场拼接、混音与字幕烧录）：
   ```bash
   # macOS
   brew install ffmpeg
   ```

2. **创建 Python 虚拟环境并安装依赖**（建议 Python 3.10+）：
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   # 可选：以可编辑模式安装 CLI 命令 `autowritedraw`
   pip install -e .
   ```

3. **拉取 `handraw-style` 风格库**（提供 372 种风格索引与参考图）：
   ```bash
   mkdir -p _refs
   git clone --depth 1 https://github.com/yang0/handraw-style.git _refs/handraw-style
   ```

4. **配置环境变量**（支持 Antigravity CLI / Claude CLI / Gemini / OpenAI / ComfyUI，也可启动网页后在右上角「模型配置」可视化保存）：
   ```bash
   cp .env.example .env
   # 按需填入 GEMINI_API_KEY / OPENAI_API_KEY / COMFYUI_BASE_URL / LLM_API_KEY
   ```

---

## 方式一：启动本地 Web 可视化工作台（推荐）

```bash
python -m auto_write_draw.cli web --port 8765
# 或安装后直接运行：
autowritedraw web
```

浏览器打开 `http://127.0.0.1:8765`，按顶部 4 个步骤操作：
1. **素材与风格**：输入文案（自动 Edge-TTS 配音 + 生成 SRT）或上传音频/SRT；在右侧直接按缩略图挑选 `handraw-style` 风格（优先推荐 **S 级 / A 级**）与主题色、版式。
2. **分镜与生图**：查看自动切分的每一幕字幕与双语 Prompt，可在线修改 Prompt、批量生图或单幕本地换图。
3. **区域微调与预览**：在画布上直接拖拽/缩放绘制区域框、拖拽模块列表改顺序、拖动时间轴预览揭示顺序与笔尖路径，一键保存写回服务器并支持单幕单独渲染。
4. **渲染与合成导出**：调整 FPS、笔迹模式（网格/骨架）、上色模式（轮廓扫描/圆刷）、纸笔沙沙音效、硬字幕与 BGM，一键导出并在网页内直接播放/下载最终 MP4。

---

## 方式二：CLI 命令行一键运行

### 0. 整本漫画书 / 儿童绘本一键串讲成动态手绘故事片（核心推荐）
支持输入 **PDF 电子绘本/漫画**、**CBZ / ZIP 漫画包** 或 **按页命名的图片文件夹**，自动完成「拆页 → 漫画分格/绘本分区检测 → 带跨页剧情记忆的多模态 VLM 看图讲故事 → 多角色按格精准配音 → 流式笔迹动态手绘 → 音视频合流」：

```bash
# 1) 儿童绘本：原书插画直绘 + 温暖睡前故事口吻 + 多角色分饰配音 + 柔和 BGM
python -m auto_write_draw.cli book \
  --title "小兔子的冒险" \
  --book ./my_picturebook.pdf \
  --book-type picturebook \
  --book-mode original \
  --narrator-style bedtime \
  --bgm ./soft_piano.mp3

# 2) 日漫漫画书：自动检测画格 + 右到左(RTL)阅读顺序 + 漫剧说书口吻 + 双页自动拆分
python -m auto_write_draw.cli book \
  --title "热血漫画第一章" \
  --book ./manga_ch01.cbz \
  --book-type comic \
  --reading-order rtl \
  --split-spreads \
  --narrator-style comic

# 3) 统一画风重绘模式：把整本绘本/黑白漫画用 handraw-style(如 FB-001 绘本水彩风) + 角色圣经统一重绘后再动态画出来
python -m auto_write_draw.cli book \
  --title "童话重绘版" \
  --book ./pages_folder/ \
  --book-mode redraw \
  --style FB-001 \
  --provider gemini

# 4) 先拆页串讲配音，再到 Web 界面逐页微调每格方框与旁白顺序
python -m auto_write_draw.cli book --title "试跑前5页" --book ./book.pdf --max-pages 5 --init-only
python -m auto_write_draw.cli web
```

> 提示：看图讲故事会自动使用 `.env` 中的 `LLM_API_KEY`（如 `gpt-4o-mini` 等多模态模型）或 `GEMINI_API_KEY`（自动复用 `gemini-2.0-flash`）；若暂未配置视觉模型 Key，也支持通过 `--page-scripts-file` 传入自定义每页文案（页间用 `---` 分隔）。

### 1. 先检索适合白板动画的手绘风格
```bash
python -m auto_write_draw.cli styles --min-tier S --limit 20
python -m auto_write_draw.cli styles --group FA --query 涂鸦
```

### 2. 免 Key 离线快速试跑（纯文案 → Edge-TTS 配音 + Mock 线稿 → 手绘动画 + 纸笔音效 + 硬字幕成片）
```bash
python -m auto_write_draw.cli run \
  --title "AI如何学会画画" \
  --script "今天我们用一张手绘白板，看懂扩散模型是如何从噪点中一步步还原出完整画面的。首先，模型在训练阶段学会了给图片加噪和去噪的规律。接着，当你输入一段文字提示词时，它会顺着语义方向逐步雕琢出清晰的轮廓与色彩。" \
  --style FA-001 \
  --provider mock
```

### 3. 接入真实生图后端（Gemini / OpenAI / ComfyUI）
```bash
# Gemini（自动附带 handraw-style 参考图垫图 + 隔离指令）
python -m auto_write_draw.cli run \
  --title "复利效应的秘密" \
  --audio ./voice.mp3 \
  --srt ./voice.srt \
  --style FA-003 \
  --color C-01 \
  --layout IG-001 \
  --provider gemini

# OpenAI / 兼容中转接口
python -m auto_write_draw.cli run --title "时间管理" --script-file ./script.txt --style FB-002 --provider openai

# 本地 ComfyUI
python -m auto_write_draw.cli run --title "架构演进" --script-file ./script.txt --style FA-010 --provider comfyui
```

### 4. 分阶段断点执行（适合中途用 Web 预览台精修）
```bash
python -m auto_write_draw.cli init --title "我的项目" --script-file ./script.txt --style FA-001
python -m auto_write_draw.cli gen-images <project_id> --provider gemini
python -m auto_write_draw.cli annotate <project_id>
# 此时可打开 `autowritedraw web` 进入「3. 区域微调与预览」精修区域框与顺序
python -m auto_write_draw.cli render <project_id> --fps 30 --ink-path grid --color-fill contour-wipe
python -m auto_write_draw.cli compose <project_id> --bgm ./bgm.mp3
```

---

## 目录结构

```text
TestAutoWriteDraw/
├── assets/drawing-hand.png            # 手部笔尖叠加素材
├── auto_write_draw/
│   ├── config.py                      # .env 与路径配置
│   ├── models.py                      # 字幕/分镜/项目清单数据模型
│   ├── audio/                         # SRT 解析分镜 + Edge-TTS / OpenAI TTS（含多角色整书按格配音）
│   ├── book/                          # 整书拆页（PDF/CBZ/ZIP/多图）+ 漫画分格检测 + 跨页记忆看图讲故事引擎
│   ├── style/                         # handraw-style 索引加载、白板适配度评级与双语提示词构建
│   ├── image_gen/                     # 可插拔生图适配器（Gemini / OpenAI / ComfyUI / Mock）
│   ├── animator/                      # 自动分区标注 + 流式笔迹聚类/骨架追踪 + 白板渲染器
│   ├── video/                         # 程序化纸笔音效合成 + FFmpeg 多幕拼接/混音/字幕烧录
│   ├── pipeline.py                    # 端到端流水线编排器
│   ├── cli.py                         # 命令行入口
│   └── web/                           # FastAPI 后端 + 原生前端一体化工作台
├── _refs/                             # 原始参考仓库（handraw-style 索引库与缩略图数据源）
├── requirements.txt
├── pyproject.toml
└── .env.example
```
