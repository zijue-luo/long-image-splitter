# long-image-splitter（长图自动拆分工具）

[English](README.md) | **简体中文**

自动识别**拼接长图**（纵向/横向拼接的多张照片、拼图、长截图）的接缝，把它还原为
一张张独立的图片——**无损、不重编码、不缩放**。

工具会替你检测切割线，让你用鼠标检视和微调，再按原始格式、分辨率和尺寸保存每一片。

> 关键词：长图拆分 · 拼图拆分 · 拼接照片分割 · 长截图切分 · JPEG 无损裁切 ·
> split long image · unstitch photos

## 下载（Windows，免安装）

到 [**Releases**](../../releases/latest) 页面下载 `long-image-splitter.exe`，双击即用——
无需安装 Python（约 30 MB，Windows 64 位）。JPEG 无损切割开箱即用（已内置 jpegtran）。
首次启动会让你选择界面语言（English / 简体中文），之后可随时切换。

想从源码运行，或在 macOS / Linux 上用？见下方 [安装依赖](#安装依赖)。

## 安装依赖

```powershell
pip install -r requirements.txt
```

需要 Python 3.8+ 且带 Tkinter（标准 CPython 安装包自带）。

## 打包 Windows .exe

单文件可执行程序用 [PyInstaller](https://pyinstaller.org/) 按仓库内的 spec 打包。
请在**干净的 pip 虚拟环境**中打包（不要用 conda base 环境，否则会引入 MKL，
把体积撑到约 250 MB）：

```powershell
python -m venv .venv-build
.\.venv-build\Scripts\python.exe -m pip install -r requirements-build.txt
.\.venv-build\Scripts\python.exe -m PyInstaller --noconfirm --clean long-image-splitter.spec
# -> dist\long-image-splitter.exe （约 30 MB）
```

spec 会自动打包 `vendor/jpegtran` 与 Tcl/Tk 运行库。

## 图形界面（推荐）

```powershell
python gui.py
```

界面提供**简体中文与英文**，首次启动会询问一次（默认跟随系统语言），之后可在区域 A
顶部的**语言 / Language**下拉框随时切换，选择会被记住。

- **左侧（区域 A）**：参数调节与保存设置。
  - 三档预设 `strict / medium(optimum) / loose`，下方滑块可精细调参；「↻ 使用参数重新计算当前图」重算当前图的切割线（调参默认只影响下一张）。
  - **保存设置**：文件名格式（默认 `{stem}_{index:02d}` → `名称_01`、`名称_02`…，支持 `{stem}` `{index}` `{label}` 占位符）；输出位置（子文件夹 / 同目录 / 自定义）。
  - **保存成功后对原始长图**：不操作 / 删除 / 移动到 `_processed_long_images` 子文件夹（批量处理时自动跳过该文件夹，防止重复处理）。
  - **强制无损（JPEG）**：勾选后切点吸附到无损切割边界，零质量损失；不勾选则沿用户放置的精确像素位置切割（极小重编码损失）。PNG / WebP 无损格式任意位置切割均无损，此选项对其无影响。

- **中／右（区域 B）**：检视区。显示图片与算法检测到的分割线，支持**纯鼠标操作**：
  - 拖动线条调整位置；空白处单击新增分割线；点线头 `×` 删除（顶部可切换新增横线 / 竖线）。
  - **点击线条**将其选中（高亮），用**方向键**精细微调位置；长按方向键连续移动；`Esc` 取消选中。
  - 每个分割区域左上角有 **✓/×** 复选框——默认全部保存，点击可将某区域标记为**丢弃**，保存时跳过。
  - 右下「接受并保存」写出所有已勾选的子图。

- **打开文件夹**：递归处理其下所有图片，仅检测为长图的送入检视，非长图自动跳过；
  **打开文件（可多选）**：所选文件全部送入检视，无论是否长图。
- 顶部状态栏实时显示队列中还有多少张长图待处理，扫描完成前会提示扫描进度。
- 检视当前图时后台已预解码接下来几张长图，接受后下一张零延迟显示。一个文件夹处理完后区域 B 复位。

## 命令行

```
python split.py <IMAGE_OR_DIR> [options]
```

### 常用示例

```powershell
# 预览检测到的切割行，不写入文件
python split.py stitched.jpg --preview

# 拆分单张图片（输出到 stitched_split/ 子目录）
python split.py stitched.jpg

# 指定输出目录
python split.py stitched.jpg --output-dir D:\output

# 批量处理整个文件夹
python split.py "D:\Go Down\Photos"

# 提高最小子图高度下限（更少碎切割）
python split.py stitched.jpg --min-height 400

# 要求 JPEG 严格无损，找不到 jpegtran 则报错退出
python split.py stitched.jpg --lossless-only
```

### 全部参数

| 参数 | 默认值 | 说明 |
|------|--------|------|
| `--output-dir PATH` | 同目录下 `<stem>_split/` | 输出目录 |
| `--min-height PX` | 120（另有「≥5% 图高」规则） | 最小子图高度的绝对下限 |
| `--preview` | — | 只打印切割行，不写文件 |
| `--lossless-only` | — | JPEG 无 jpegtran 时报错而非降级 |
| `--jpegtran PATH` | 自动查找 | 手动指定 jpegtran 路径 |

## 保存（切割）策略

**绝不 resize**——切出的所有子图精确平铺原图：400×2000 横切两刀，三块高度之和仍为 2000、宽度仍为 400；竖切同理。

| 格式 | 切割方案 | 质量影响 |
|------|----------|----------|
| PNG | 直接裁切 | 像素逐位无损 |
| JPEG 子图：四边都落在 MCU 边界 | jpegtran 无损裁切 | **不重编码，零损失** |
| JPEG 子图：有边未对齐 MCU | Pillow，保留原始量化参数 | 极小重编码损失，尺寸精确 |
| WebP（无损） | 直接裁切 | 像素逐位无损 |
| WebP（有损） | Pillow 重新编码 | 重编码，会有警告 |

JPEG 只能在 MCU 边界（8 或 16 像素的整数倍）上做无损裁切。本工具**默认所见即所得**——
分割线停在你放置的精确像素，绝不偷偷平移。无损是**逐片机会性**的：

- **不启用强制无损（默认）**：切点精确落在你标的位置；保存时**逐个子图**判断——四边都恰好对齐
  MCU 的子图用 jpegtran 无损切出，只有紧挨着未对齐切线的那几片才以极小损失重编码（尺寸仍精确）。
  例如切点 `[1504, 2001]`（前者对齐、后者不对齐）：第一片无损，后两片重编码。
- **启用强制无损**：分割线在拖拽/新增时即吸附到 MCU 边界（界面可见，仍是所见即所得），
  全部子图零损失；图像右/下边缘的残块完整保留，宽高不缩水。

## 关于 jpegtran（已内置）

软件已内置 Windows 版 jpegtran，保存 JPEG 时**自动调用，无需任何配置**。若内置文件缺失，自动降级为保留原始编码参数的 Pillow 重编码（极小损失、尺寸精确）。

如需手动指定其他版本：

```powershell
python split.py stitched.jpg --jpegtran "C:\path\to\jpegtran.exe"
```

> 非 Windows 平台：请通过包管理器安装 jpegtran（随 libjpeg-turbo），软件会自动从系统 PATH 找到它。

## 切割点检测原理

拼接缝是**数字合成**的边缘，与相机拍摄的自然边缘（地平线、桌沿、窗框等）有三个可区分的特征，三者同时满足才判定为拼接缝：

1. **覆盖率**：亮度跳变横跨图像大部分宽度。
2. **锐度**：过渡在紧邻的两行内完成——真实边缘受光学模糊影响会扩散到更多行。
3. **对齐度**：所有跳变列出现在同一行。

另有专门针对低对比度拼接（如白色背景接白色背景）与纯色分隔条的检测通道。

识别准确率：含直线边界的长图检出率 89/89（100%），整体 92/100；漏检的均为圆角装饰模板等本就没有直线边界的图。非长图误报率约 5%，集中在含内嵌截图的聊天记录——其边缘特征与拼接缝在物理上无法区分。

调参建议：先用 `--preview` 观察效果，再按需调整 `--min-height`。

## 许可

内置的 `jpegtran` 来自 [libjpeg-turbo](https://github.com/libjpeg-turbo/libjpeg-turbo)（许可见 `vendor/jpegtran/LICENSE.md`）。
