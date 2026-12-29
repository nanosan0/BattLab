# 笔记本续航仿真测试（BattLab）— 笔记本电池健康与续航测试工具

**PyQt6 原生桌面应用** + 命令行工具。查看电池健康与实时功耗，按**真实应用负载**跑标准化续航测试，自动生成带图表的 HTML 报告。

核心亮点：

- 🔋 **电池健康**：设计/满充容量、健康度、循环次数、化学类型、厂商型号
- 📈 **实时监控**：电量、放电功率、电压、电流、温度、CPU/内存使用率、**CPU 功耗（RAPL，瓦特）**、GPU 使用率、**CPU 频率**、**屏幕刷新率**、**屏幕亮度**，实时曲线 + 综合图表
- ⚡ **真实应用负载**：只保留真实脚本负载，直接驱动本机真实程序（B 站浏览器滑动 / B 站视频播放 / Office 自动化 / 真实网络流量），测的是真实应用消耗，不含任何合成负载
- 🎬 **可自定义**：浏览网址、视频地址、每个模块的运行时间（默认 5 / 5 / 5 / 1 分钟）、测试期间是否阻止睡眠和黑屏 / 是否固定屏幕亮度（均默认开启）
- 🎨 **明暗主题切换（默认明亮白色界面）**、界面自适应缩放
- 🖥️ **无电池也能用**：勾选「跳过电池检测」用虚拟电池体验完整流程

![笔记本续航仿真测试 界面](docs/gui-dashboard.png)

---

## 直接使用（exe）

到 **[Releases](https://github.com/nanosan0/BattLab/releases/latest)** 下载（仓库只存源码，exe 作为 Release 附件发布）：

| 文件 | 说明 |
|---|---|
| **`BattLab.exe`** | 图形界面版：PyQt6 单进程原生窗口，双击打开 |
| `battlab-cli.exe` | 命令行版（等价于 `python main.py ...`） |

也可以从源码自行打包（见文末「重新打包」）。

### 图形界面版（BattLab.exe）

单窗口界面，分区清晰：

| 区域 | 内容 |
|---|---|
| 顶部 | 标题 + 状态 + **明暗主题切换按钮** |
| 左 · 测试控制 | 测试场景（真实应用混合日常）、**自定义浏览网址 / 视频地址**、**各模块运行时间**、跳过电池检测、**测试中阻止睡眠和黑屏开关（默认开启）**、**测试中固定屏幕亮度开关 + 亮度值（默认开启，80%）**、停止电量阈值、低电量自动结束开关、采样间隔 |
| 中 · 电池状态 | 电量圆环、健康度、满充/设计容量、循环次数、温度 |
| 右 · 测试状态 | 运行时间、CPU 使用率、内存、**CPU 功耗（W）**、放电功率、GPU 使用率、**CPU 频率**、**屏幕刷新率**、**屏幕亮度**、测试状态 |
| 下 · 实时曲线 | **综合图表**（电量/功率/CPU/内存/CPU功耗叠加）+ 各单项曲线，可切换 |
| 下 · 测试日志 | 时间戳日志、历史报告、结果目录 |

- **单进程原生窗口**：不起服务、不依赖浏览器/WebView、无需安装 Python
- 运行要求：Windows 10 / 11（x64）
- **真实应用负载**：B 站主页滑动浏览、B 站视频播放、Office 自动化、真实网络流量，各模块独立运行时间
- 测试期间默认阻止系统睡眠和黑屏、并把屏幕亮度固定为 80%（均可在左侧取消勾选；命令行用 `--no-keep-awake` / `--no-fix-brightness` 关闭，`--brightness N` 可改固定亮度值），测试结束后自动恢复原亮度；报告写在 exe 同目录 `runs\`

### 命令行版（battlab-cli.exe）

```bat
battlab-cli.exe info                                查看电池信息
battlab-cli.exe test --profile real                 真实应用混合（Office / 浏览器 / 视频 / 网络）
battlab-cli.exe test --profile real_web --web-url https://www.bilibili.com/
battlab-cli.exe test --profile real_video --video-url https://www.bilibili.com/video/BV...
battlab-cli.exe test --profile real_office          真实 Office 自动化
battlab-cli.exe test --profile real_net             真实网络流量
battlab-cli.exe test --profile real --virtual-battery   虚拟电池体验完整流程
battlab-cli.exe monitor                             实时监控
battlab-cli.exe demo                                模拟数据预览
battlab-cli.exe doctor                              环境自检
```

---

## 它能做什么

| 能力 | 说明 |
|---|---|
| 电池健康 | 设计容量、满充容量、健康度、循环次数、化学类型、厂商/型号 |
| 实时监控 | 电量、功率、电压、电流、温度、CPU/内存使用率、**CPU 功耗**、GPU 使用率、**CPU 频率**、**屏幕刷新率**、**屏幕亮度**、剩余时间估算 |
| 续航测试 | 真实应用负载（Office / 浏览器 / 视频 / 网络），自动采样、自动停止，可手动提前结束并出报告 |
| 报告 | 单文件 HTML：KPI 卡片、电量曲线 + 线性拟合、功率曲线、分段耗时、多口径续航估算 |
| 数据 | 每次运行保存 `data.csv` / `meta.json` / `summary.json` / `rounds.csv` / `report.html` |

测试方法参考主流方案（PCMark 10 Battery Life / BatteryMon）：**循环施加真实负载 → 持续记录电池侧功率与电量 → 电量降到阈值停止 → 线性回归外推整段续航**。

---

## 环境要求

- **exe**：Windows 10 / 11 x64，无需 Python
- **源码运行**：Python 3.9+，图形界面需 `pip install PyQt6`，Office 自动化需 `pip install pywin32`
- 数据采集支持 Windows / Linux / macOS（图形界面仅提供 Windows 包）
- **真实应用负载**（仅 Windows）：
  - 浏览器：系统 Microsoft Edge（Win10/11 自带），默认打开 B 站主页滑动浏览，可自定义网址
  - 视频：浏览器播放 B 站视频（可自定义视频地址）
  - Office：本机 Microsoft Office（PowerPoint/Excel/Word）
  - 网络：需要联网（下载/上传真实流量）
- **CPU 功耗**：Windows 11 通过 Energy Meter Interface（EMI）读取 Intel RAPL，免驱动免管理员；不支持时显示 `--`

---

## 快速开始（源码）

```bash
pip install PyQt6             # 仅源码跑图形界面需要
python main_gui.py            # 图形界面
python main.py info           # 命令行：电池信息
python main.py test --profile real          # 真实应用混合负载
python main.py demo           # 模拟数据预览
python main.py doctor         # 环境自检
```

Windows 下可用 `battlab.bat` 代替 `python main.py`。

---

## 真实应用负载

BattLab 的核心是**真实应用负载**：已移除全部合成负载（CPU / 图形压测），只保留真实脚本负载，直接驱动本机真实程序，让电量消耗接近真正使用时的样子。

| 模块 | 说明 |
|---|---|
| **Office 自动化** | PowerPoint 放映 / Excel 公式重算+单元格编辑 / Word 滚动+打字删除，轮换 |
| **浏览器** | Edge 打开指定网页（默认 B 站主页），自动滑动浏览 |
| **视频** | 浏览器播放指定视频（默认 B 站视频） |
| **网络流量** | 持续下载/上传真实流量 |

**混合场景**按 `Office → 浏览器 → 视频 → 网络` 顺序轮换，每个模块的运行时间可独立设置（默认 办公 5 / 网页 5 / 视频 5 / 网络流量 1 分钟）。只使用真实应用负载，不做任何合成负载替代；某模块在本机不可用时（如未安装 / 未激活 Office、Edge 不可用等）会自动跳过该段并继续其余场景，跳过原因写入日志与报告；只有全部模块都不可用时才会终止测试并提示原因。

---

## 续航是怎么算出来的

1. **取有效区间**：保留最长的连续放电片段
2. **线性回归**：对 `电量% ~ 时间` 做最小二乘拟合，斜率即每分钟掉电量
3. **交叉验证**：`满充容量 ÷ 平均放电功率` 得到 Wh 口径续航
4. **健康度**：`满充容量 ÷ 设计容量`

报告列出多种口径，推荐值优先取线性回归外推（R² 足够高时）。

---

## 测试方法建议

1. 电池充满到 100%，拔掉电源
2. 固定屏幕亮度，关闭无关后台程序
3. 不要合盖，测试期间不跑其它大负载
4. 对比不同机器用同一负载档位 + 同一测试条件
5. 连续测 2–3 次取平均值更可靠

---

## 常见问题

**Q：界面显示"未检测到电池"？**
A：台式机/虚拟机没有电池。勾选「跳过电池检测」用虚拟电池体验完整流程。

**Q：虚拟电池的结果准吗？**
A：不能当真实续航。虚拟电池是模拟值，只用于体验/演示，界面和报告都会标注"模拟数据"。

**Q：CPU 功耗显示 `--`？**
A：CPU 功耗来自 Windows 11 的 Energy Meter Interface（Intel RAPL），需要 Win11 + 支持的 CPU；不支持时显示 `--`，不影响其它功能。

**Q：真实应用负载会弹窗吗？**
A：浏览器/视频会打开 Edge 窗口（可见，便于观察），Office 会打开 Office 窗口；停止测试后自动关闭清理。

**Q：Office 场景启动失败 / 提示不可用？**
A：Office 自动化需要本机已安装并激活桌面版 Microsoft Office（PowerPoint / Excel / Word）。常见原因：未安装 Office（或只有 WPS / 网页版）、Office 未激活、首次启动对话框未处理、或冷启动超过等待时间。新版已把启动等待延长到 60 秒并给出具体原因；混合场景中某段不可用时**自动跳过该段并继续**（不再提前终止整测），跳过原因会写入日志与报告；只有全部场景都不可用才会终止。

---

## 开发与测试

```
battlab/
├── readings.py    数据模型 + CSV 读写
├── providers.py   三平台数据采集 + 虚拟电池
├── gpu.py         GPU 使用率（PDH）
├── cpu_power.py   CPU 功耗（EMI/RAPL）
├── monitor.py     采样记录器
├── analyzer.py    续航分析
├── report.py      HTML 报告
├── scenario.py    真实应用混合场景调度
├── real.py        真实负载注册表
├── real_web.py    浏览器负载（B站/自定义网页）
├── real_office.py Office 自动化
├── real_net.py    网络流量
├── real_common.py 公共辅助
├── _ws.py         WebSocket 客户端
├── qt_ui.py       PyQt6 界面
└── util.py        格式化
main.py            命令行入口
main_gui.py        图形界面入口
tests/             单元测试（128 个）
```

```bash
python -m unittest discover -s tests -v     # 128 个测试
```

### 重新打包

```bat
build.bat
```

或手动：

```bash
python -m pip install pyinstaller pillow PyQt6 pywin32
python tools/make_icon.py
python -m PyInstaller --noconfirm --clean battlab-gui.spec    # → dist/BattLab.exe
python -m PyInstaller --noconfirm --clean battlab-cli.spec    # → dist/battlab-cli.exe
```

---

## 许可

MIT，详见 [LICENSE](LICENSE)。
