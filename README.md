# BattLab — 笔记本电池健康与续航测试工具

**PyQt6 深色桌面应用** + 命令行：看电池健康、实时曲线，按**可控 CPU + 图形（GPU）负载**跑标准化续航测试，自动生成带图表的 HTML 报告；**没有电池的电脑也能勾选「跳过电池检测」用虚拟电池体验完整测试**。

![BattLab 界面](docs/gui-dashboard.png)

> 图为界面截图：办公场景（CPU 突发负载 + 中度图形负载）运行“测试中”状态，右侧「GPU 使用率」可见显卡同步参与（电池数据来自模拟源）。

![跳过电池检测：虚拟电池测试中](docs/gui-virtual.png)

> 勾选「跳过电池检测（无电池时用虚拟电池）」并叠加办公场景（中度图形负载）的测试界面：电量 / 功率为模拟值，界面与报告都会明确标注“模拟数据”（日志里为截加快演示使用了更高加速倍率，默认 60×）。

---

## 直接使用（exe）

到 **[Releases](https://github.com/nanosan0/BattLab/releases/latest)** 下载（仓库只存源码，exe 作为 Release 附件发布）：

| 文件 | 大小 | 说明 |
|---|---|---|
| **`BattLab.exe`** | 34.6 MB | **图形界面版**：PyQt6 单进程原生窗口，双击打开 |
| `battlab-cli.exe` | 7.7 MB | 命令行版（等价于 `python main.py ...`） |

也可以从源码自行打包，产物同样生成在 `dist\`（见文末「重新打包 exe」）。

### 图形界面版（BattLab.exe）

单窗口、深色界面，布局参考同类桌面工具：

| 区域 | 内容 |
|---|---|
| 顶部 | 图标 + 标题 + 状态（就绪 / 测试中 / 测试中 · 虚拟电池 / 虚拟电池 / 放电中 / 充电中 / 未检测到电池） |
| 左 · 测试控制 | 测试场景（办公 / 重度 / 轻度 / 空闲）、**「跳过电池检测（无电池时用虚拟电池）」复选框**、停止电量阈值、采样间隔、**图形负载（自动 / 关闭 / 轻度 / 中度 / 重度）**、测试名称 / 备注；▶ 开始测试 / ■ 停止 / ↺ 复位；当前场景进度 |
| 中 · 电池状态 | 电量圆环（≤50% 橙、≤20% 红）、电池健康度、满充 / 设计容量、循环次数、电池温度 |
| 右 · 测试状态 | 运行时间、CPU 使用率、内存使用率、电池放电功率、电池温度、平均功率、采样点、**GPU 使用率**、测试状态 |
| 下 · 实时曲线 | QPainter 自绘折线，可切换「电池电量（%）/ 放电功率（W）」，显示最近约 7 分钟 |
| 下 · 测试日志 | 时间戳日志；清空日志 / 历史报告 / 打开结果目录 |

- **单进程原生窗口（Qt6）**：不起本地服务、不依赖浏览器 / WebView、不需要安装 Python 或任何运行时
- 运行要求：**Windows 10 / 11（x64）**
- **没有电池也能用**：勾选「跳过电池检测（无电池时用虚拟电池）」，用模拟电池跑通测试全流程（详见下方「虚拟电池」）
- **模拟日常使用情景**：每个场景除 CPU 负载外还带图形 / GPU 负载（视频播放、窗口合成、3D 渲染），详见下方「图形负载」
- 测试期间阻止系统睡眠；测试中关闭窗口会先确认；关闭即退出
- 报告与数据写在 `BattLab.exe` 同目录的 `runs\` 下
- 「历史报告」对话框：历史测试列表 + 摘要，可生成演示报告、用浏览器打开完整 HTML 报告、打开文件夹；虚拟电池的报告带 `[模拟]` 标记

```
dist\
├── BattLab.exe          # 图形界面版（PyQt6 单文件，无控制台）
├── battlab-cli.exe      # 命令行版
└── README.md
```

### 命令行版（battlab-cli.exe）

```bat
battlab-cli.exe info                          查看电池信息
battlab-cli.exe test --profile office         续航测试（电量 ≤5% 自动停；办公场景含中度图形负载）
battlab-cli.exe test --profile heavy --gfx heavy   重度 CPU + 重度图形负载
battlab-cli.exe test --profile office --gfx off    只压 CPU，不加载图形负载
battlab-cli.exe test --profile office --virtual-battery   跳过电池检测：虚拟电池测试（无需真电池）
battlab-cli.exe monitor --virtual-battery     虚拟电池实时监控（模拟数据）
battlab-cli.exe report runs\20261226-143000-office
battlab-cli.exe demo                          模拟数据预览
battlab-cli.exe doctor                        环境自检
```

---

## 它能做什么

| 能力 | 说明 |
|---|---|
| 电池健康 | 设计容量、满充容量、健康度、循环次数、化学类型、厂商/型号 |
| 实时监控 | 电量、放电功率、电压、电流、温度、CPU / 内存使用率、剩余时间估算 |
| 续航测试 | 4 档可控负载（CPU + 图形 / GPU 负载）+ 自定义，自动采样、自动停止，可手动提前结束并出报告 |
| 报告 | 单文件 HTML：KPI 卡片、电量曲线 + 线性拟合、功率曲线、分段耗时、多口径续航估算 |
| 数据 | 每次运行保存 `data.csv` / `meta.json` / `summary.json` / `report.html` |

测试方法参考主流方案（PCMark 10 Battery Life / BatteryMon）的思路：
**循环施加可控负载 → 持续记录电池侧功率与电量 → 电量降到阈值停止 → 用线性回归外推整段续航**。

---

## 环境要求

- **图形界面版 exe**：Windows 10 / 11 x64；PyQt6 已打进 exe，无需 Python
- **命令行版 exe**：Windows 10 / 11 x64，无需 Python
- **源码运行**：Python 3.9+；命令行 / 采集 / 分析为纯标准库，**源码运行图形界面需 `pip install PyQt6`**
- 数据采集支持 Windows / Linux / macOS（图形界面仅提供 Windows 包）
- **图形负载 / GPU 使用率**：仅 Windows；图形负载需要可用的 OpenGL 驱动（不可用时自动跳过），GPU 使用率需要 Windows 10 1709+ 的 PDH 计数器（不可用时显示 `--`）

| 平台 | 电量 / 功率 | 容量 / 健康度 | 温度 |
|---|---|---|---|
| Windows | `kernel32.GetSystemPowerStatus` + `powrprof.CallNtPowerInformation`（亚毫秒级） | WMI `BatteryStaticData` / `BatteryFullChargedCapacity` / `BatteryCycleCount` | WMI `BatteryTemperature`（部分机型） |
| Linux | `/sys/class/power_supply/BAT*` | 同左 | 同左 |
| macOS | `ioreg -rn AppleSmartBattery` | 同左 | 同左 |

---

## 快速开始（源码）

```bash
pip install PyQt6             # 仅源码跑图形界面需要

python main_gui.py            # 图形界面（与 BattLab.exe 一致）
python main.py info           # 命令行：看一眼电池健康与实时状态
python main.py demo           # 没有电池也能先看报告（模拟数据）
python main.py test --profile office   # 命令行跑一次续航测试
python main.py report runs/20261226-143000-office
python main.py doctor         # 环境自检
```

Windows 下也可以用 `battlab.bat` 代替 `python main.py`。

---

## 命令行详解

> 以下 `python main.py ...` 全部可以用 `battlab-cli.exe ...` 代替。

### `info` — 电池信息快照

```
BattLab 1.0.0 · 电池信息
──────────────────────────────────────────────────────────
  厂商 / 型号    LGC / 5B10W13931
  化学类型       锂离子 (Li-ion)
  设计容量       62.00 Wh
  满充容量       50.80 Wh
  电池健康度     81.9 %
  循环次数       214
──────────────────────────────────────────────────────────
  当前状态       放电中
  当前电量       87.3 %
  放电功率       11.40 W
  端电压         11.352 V
  电流           1.004 A
  电池温度       36.2 °C
  剩余容量       44.35 Wh
──────────────────────────────────────────────────────────
  电池有一定衰减，属正常使用范围。
```

### `monitor` — 实时监控

```bash
python main.py monitor                 # 默认 2 秒一次，Ctrl+C 结束
python main.py monitor -i 1 -d 60      # 1 秒一次，持续 60 秒
python main.py monitor --csv run.csv   # 同时存 CSV
```

终端里是一行原地刷新的状态行：`电量 87.3% | 放电中 | 放 11.40 W | 11.35 V | 36.2 °C | 剩余约 3 小时 54 分`。

### `test` — 续航测试（核心）

```bash
python main.py test                                # 办公负载，5% 停止
python main.py test --profile heavy --stop-at 10   # 重度负载，10% 停止
python main.py test --profile idle --min-start 95  # 要求电量 ≥95% 才开始
python main.py test --profile custom --threads 6 --duty 0.8
python main.py test --brightness 50 --name "会议室 WiFi 办公" --note "50% 亮度"
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `-p, --profile` | `office` | 负载档位：`idle` / `light` / `office` / `heavy` / `custom` |
| `-i, --interval` | `5` | 采样间隔（秒） |
| `--stop-at` | `5` | 电量降到该百分比时自动停止 |
| `--max-hours` | `12` | 最长测试时长（小时） |
| `--min-start` | `0` | 要求的最低起始电量，低于则拒绝开始（如 `95`） |
| `--threads` | 档位默认 | 覆盖负载线程数 |
| `--duty` | 档位默认 | 覆盖占空比（0~1，只对 `custom` / `steady` 有意义） |
| `--brightness` | 不设置 | 尝试把屏幕亮度设为 N%（仅 Windows 内屏，失败会提示手动设置） |
| `--name` / `--note` | — | 写进报告标题 / 备注 |
| `-o, --out` | `runs` | 输出目录 |
| `--force` | 关 | 忽略“已接通电源”的检查（不推荐） |
| `--virtual-battery` / `--skip-battery-check` | 关 | 跳过电池检测：用虚拟电池（模拟数据，60× 加速）跑通完整流程 |
| `--virtual-speed` | `60` | 虚拟电池时间加速倍率（配合 `--virtual-battery`） |
| `--gfx` | 随档位 | 图形 / GPU 负载：`off` / `light` / `medium` / `heavy`（默认 `idle→off`、`light→light`、`office→medium`、`heavy→heavy`、`custom→off`） |
| `--open` | 关 | 结束后自动用浏览器打开报告 |

**负载档位对照（CPU + 图形负载）：**

| 档位 | CPU 行为 | 图形负载（默认） | 近似场景 |
|---|---|---|---|
| `idle` | 不施加任何额外负载 | 关闭 | 空载续航上限 |
| `light` | 1/4 核心、15% 占空比 | 轻度（720p @30 fps） | 文档、网页浏览 |
| `office` | 半核、周期性突发（10 秒忙 / 10 秒闲） | 中度（900p @45 fps） | 办公软件、视频会议、在线视频 |
| `heavy` | 全核满载 | 重度（1080p @60 fps） | 3D 渲染、游戏 |

测试过程中工具会：
- 自动阻止系统睡眠（Windows `SetThreadExecutionState`）；
- 每次采样逐行写入 `data.csv`（中途断电也不丢数据）；
- 检测到电源接入会判定为中断并停止；
- 按 Ctrl+C（命令行）或点「停止」（图形界面）提前结束，仍会生成报告。

### `report` — 重新生成报告

```bash
python main.py report runs/20261226-143000-office     # 传目录
python main.py report runs/xxx/data.csv               # 传 CSV 也行
python main.py report runs/xxx/data.csv -o out.html   # 指定输出
```

### 跳过电池检测 / 虚拟电池（无电池也能测）

台式机、虚拟机，或电池没被系统识别的机器，默认会被“未检测到电池”拦下。加一个选项跳过检测，用**虚拟电池**走完整套流程：

- **图形界面**：左侧「测试控制」勾选 **「跳过电池检测（无电池时用虚拟电池）」** 即可；顶部状态变为「虚拟电池（模拟）」，圆环显示「虚拟电池 · 放电中」，然后照常点「▶ 开始测试」。
- **命令行**：`test` / `monitor` 加 `--virtual-battery`（别名 `--skip-battery-check`），例如
  `battlab-cli.exe test --profile office --virtual-battery`；交互菜单里选 `8` 也是它。

虚拟电池的模型（全部是模拟值）：

| 项目 | 设定 |
|---|---|
| 容量 | 设计 60 Wh / 满充 54 Wh（健康度 90%）、循环 186 次、锂离子 |
| 放电功率 | 基础 5 W + CPU 占用率 × 22 W（约 5 ~ 27 W，随本机真实 CPU 负载浮动） |
| 电压 / 温度 | 10.8 ~ 12.3 V（随电量变化）/ 31 ~ 47 °C（随 CPU 负载变化） |
| 时间 | **60× 加速**：1 秒真实时间 = 60 秒虚拟时间，一次 100%→5% 的测试约 3~4 分钟跑完 |
| 放电时机（图形界面） | 仅在测试进行中放电；空闲时暂停，避免还没开始就耗光；「↺ 复位」重新充满到 100% |
| 起始电量 | 100% |

**如实提醒**：虚拟电池的数据是程序模拟出来的，用来体验流程、演示和测试软件本身；它**不代表**你机器的真实功耗与续航。界面（顶部状态、圆环文案）和历史报告列表（`[模拟]`）都会标注，生成的 `meta.json` 里 `"simulated": true`、`source` 为 `gui-virtual` / `cli-virtual`，HTML 报告头部和说明区也会写明“虚拟电池（模拟数据）”。真实测续航请在笔记本上不勾选此选项。

### 图形负载（模拟正常使用情景）

只压 CPU 测出的续航会偏长：日常用电脑时，视频播放、网页滚动、窗口动画、视频会议画面合成以及 3D 渲染都在消耗显卡。所以每个测试场景除了 CPU 线程负载，还叠加一路 **图形 / GPU 负载**。

- **实现**：Windows 下用纯 ctypes 创建隐藏窗口 + WGL OpenGL 上下文（`battlab/gfx.py`，不依赖 Qt 或第三方库，GUI 与 CLI 版都可用），在独立线程里按目标帧率持续渲染一屏模拟场景：
  - 全屏渐变底图多遍半透明混合（填充率，模拟桌面 / 视频画面合成）
  - 中央「视频播放区」流动色带（模拟在线视频 / 会议画面）
  - 滚动「页面行」横条（模拟网页滚动 / 列表重绘）
  - 半透明面板（模拟窗口动画 / UI 合成）
- **省 CPU 的做法**：所有图元预先打包成顶点 / 颜色数组，每帧只发 2 次 `glDrawArrays(GL_QUADS)`（背景层 + 场景层，场景层用矩阵做平移 / 旋转动画）；`glFlush` 异步提交、每 30 帧 `glFinish` 同步一次，CPU 开销约 4%–30% 单核（取决于档位与系统负载），其余负载在 GPU。`timeBeginPeriod(1)` + 短自旋保证帧率稳定。
- **档位与实测**（RTX 4060 主机，仅供参考，实际取决于你的显卡）：

| 图形档位 | 分辨率 @ 目标帧率 | 场景 | 实测 GPU 占用 | 内容 |
|---|---|---|---|---|
| `off` | — | 不加载 | — | 只压 CPU |
| `light` | 1280×720 @ 30 fps | 文档 / 网页浏览 | 约 10%（接近桌面空闲底噪） | 70 遍全屏混合 + 少量面板 |
| `medium` | 1600×900 @ 45 fps | 办公 / 视频播放 | 约 30%–35% | 250 遍 + 视频色带 + 面板 |
| `heavy` | 1920×1080 @ 60 fps | 3D 渲染 / 游戏 | 约 75%–80% | 720 遍 + 大量面板，接近吃满 |

  > 这些是「负载强度档位」，不是显卡跑分。弱显卡 / 核显上同一档位会更吃满 GPU，帧率可能略低于目标；强显卡上占用比例会更低（参数按 RTX 4060 校准）。

- **界面**：
  - 「测试控制」新增 **图形负载** 下拉：`自动`（随场景：空闲→关闭、轻度→轻度、办公→中度、重度→重度）/ `关闭` / `轻度` / `中度` / `重度`，下方青色提示行显示当前实际档位与分辨率 / 帧率；
  - 「测试状态」卡片新增 **GPU 使用率**（Windows PDH 性能计数器 `\GPU Engine(*)\Utilization Percentage`，按引擎类型汇总取最大值，口径接近任务管理器；不可用时显示 `--`）；
  - 测试日志会写一行 `图形负载：中度 · 1600×900 @45 fps（办公 / 视频播放）` 或 `图形负载：关闭（仅 CPU 负载）`。
- **命令行**：`--gfx off|light|medium|heavy`（默认随场景）；头部打印 `图形负载  ...`；`meta.json` 记录 `gfx` / `gfx_desc` / `gfx_active` / `gfx_renderer`；HTML 报告页眉显示图形负载档位。
- **降级**：非 Windows、缺少 `opengl32`、驱动不支持 OpenGL 或上下文创建失败时，自动跳过图形负载（日志 / 输出提示“图形负载不可用，已跳过：原因”），测试照常进行。`--gfx off` 或界面选「关闭」可完全关闭图形负载。

### `demo` — 演示模式

```bash
python main.py demo
```

生成一份**模拟数据**（62 Wh 设计容量 / 50.8 Wh 满充 / 214 次循环，办公负载放电到 8%）并走完整流程。
适合：没有电池的台式机/虚拟机看效果；改完代码后验证整条链路。

### `doctor` — 环境自检

打印操作系统、Python 版本、数据源类型、是否检测到电池、各项读数值，用于排查问题。

---

## 输出目录结构

```
runs/
└── 20261226-143000-office/
    ├── data.csv       # 全部采样数据（每行一次采样）
    ├── meta.json      # 测试条件、机型信息、停止原因
    ├── summary.json   # 分析结果（全部指标，便于程序化处理）
    └── report.html    # 可视化报告（单文件，可直接发给别人）
```

`data.csv` 字段：

| 字段 | 含义 | 单位 / 约定 |
|---|---|---|
| `ts` | 采样时间（Unix 时间戳） | 秒 |
| `elapsed` | 距测试开始的秒数 | 秒 |
| `percent` | 电量 | 0–100 |
| `ac_online` | 是否接通电源 | 0 / 1 |
| `charging` / `discharging` | 是否在充电 / 放电 | 0 / 1 |
| `power_w` | 电池端功率，**正=放电，负=充电** | W |
| `voltage_v` | 端电压 | V |
| `current_a` | 电流，**正=放电，负=充电** | A |
| `remaining_wh` | 剩余容量 | Wh |
| `full_charge_wh` | 当前满充容量 | Wh |
| `design_wh` | 设计容量 | Wh |
| `cycle_count` | 循环次数 | 次 |
| `temp_c` | 电池温度 | °C |
| `present` | 是否有电池 | 0 / 1 |
| `source` | 数据源（windows / linux / macos / demo） | — |

---

## 续航是怎么算出来的

1. **取有效区间**：只保留时间跨度最长的**连续放电**片段（中途插电、唤醒瞬间自动剔除）。
2. **线性回归**：对 `电量% ~ 时间(分钟)` 做最小二乘拟合，斜率就是每分钟掉多少电。
   - 每 1% 电量耗时 = `-1 / 斜率`
   - **100% → 0%**：`每%耗时 × 100`（理论总续航，报告主指标）
   - **100% → 5%**：`每%耗时 × 95`（PCMark 风格“可用续航”）
3. **交叉验证**：`满充容量 ÷ 平均放电功率` 得到 Wh 口径的续航。
4. **健康度**：`满充容量 ÷ 设计容量`。
5. 分段统计每 10% 电量消耗的时间与平均功率，方便观察降频 / 负载变化。

报告里同时列出以上几种口径；**推荐值优先取线性回归外推**（R² 足够高时），否则退回 Wh 口径或等比缩放。

---

## 测试方法建议（照着做结果才可对比）

1. 把电池**充满到 100%**；拔掉电源适配器（工具会检查并提示）。
2. **固定屏幕亮度**；命令行可用 `--brightness 50` 尝试自动设置，图形界面版请手动设置。
3. 关闭无关后台程序；Wi-Fi / 蓝牙开关前后保持一致。
4. **不要合盖**；测试期间不要运行其它大负载程序（除了工具自己施加的负载）。
5. 对比不同机器 / 不同设置时，用**同一个负载档位 + 同一个图形负载档位 + 同样的亮度 + 同样的测试条件**。
6. 同一台机器建议连续测 2–3 次，取平均值更可靠。
7. 电量降到 5% 会自动停止，也可以把停止电量设成 20% 提前结束（靠回归外推补全）。

---

## 常见问题

**Q：界面显示“未检测到电池”？**
A：台式机 / 虚拟机本来就没有电池。笔记本电脑请确认电池被系统正确识别（`doctor` 或 `info` 看细节）。没有电池时，勾选左侧 **「跳过电池检测（无电池时用虚拟电池）」**（命令行加 `--virtual-battery`）即可用模拟电池体验完整测试流程；也可以点「历史报告」→「生成演示报告」只看报告长什么样。

**Q：虚拟电池的测试结果准吗？能当真实续航吗？**
A：不能。虚拟电池的电量、功率、温度都是模型算出来的模拟值，只用于没有电池时体验 / 验证软件功能，界面和报告都会标注“模拟数据”。真实续航请在笔记本上关闭该选项后测试。

**Q：图形负载是什么？没有独立显卡 / 没有 OpenGL 能用吗？**
A：图形负载是一个 OpenGL 离屏渲染的模拟场景（渐变底图 + 视频色带 + 滚动行 + 半透明面板），用来模拟日常使用里显卡的那部分功耗，强度分四档（关闭 / 轻度 / 中度 / 重度），不是画质或跑分测试。核显 / 任何支持 OpenGL 的 Windows 显卡都能跑（核显上同一档位占用会更高）；完全没有可用 OpenGL 时自动跳过并在日志里说明，只保留 CPU 负载。不喜欢可以选「关闭」或 `--gfx off`。

**Q：GPU 使用率显示 `--`？**
A：该读数来自 Windows 10 1709+ 的 PDH 性能计数器 `\GPU Engine(*)\Utilization Percentage`，老系统、精简系统或驱动不暴露该计数器时显示 `--`，不影响测试与图形负载本身。

**Q：循环次数 / 温度显示 `--`？**
A：部分厂商的固件不通过 WMI 暴露 `BatteryCycleCount` / `BatteryTemperature`，属正常现象，不影响续航测试与电量 / 功率采集。

**Q：`--brightness` 设置失败？**
A：外接显示器、台式机或部分笔记本不支持通过 WMI 调亮度，手动调好即可，工具会给出提示。

**Q：测试到一半插了电源 / 合盖了会怎样？**
A：电源接入会被判定为“中断”并自动停止（已采集的数据和报告仍会保存）；测试期间工具会阻止系统睡眠，但请勿合盖。

**Q：为什么预计续航和 Windows 显示的“剩余时间”不一样？**
A：Windows 的剩余时间是厂商固件按当前瞬时功率给的粗略估计；本工具按整段测试的线性回归外推，更稳定，也更适合横向对比。

**Q：数据能拿来二次分析吗？**
A：可以，`summary.json` 是完整分析结果，`data.csv` 是原始时序数据（UTF-8）。

---

## 开发与测试

```
battlab/
├── readings.py    数据模型 + CSV 读写
├── providers.py   三平台数据采集（Windows ctypes/WMI、Linux sysfs、macOS ioreg）+ 虚拟电池 VirtualBattery
├── gfx.py         图形 / GPU 负载（WGL 隐藏窗口 + OpenGL 顶点数组渲染，四档强度）
├── gpu.py         GPU 使用率读取（Windows PDH 性能计数器）
├── stress.py      负载生成器（CPU 线程池 + 图形负载）
├── monitor.py     采样记录器、防睡眠、亮度
├── analyzer.py    续航分析（回归 / 外推 / 分段 / 健康度）
├── report.py      HTML + SVG 报告
├── demo.py        模拟数据
├── cli.py         命令行 + 交互菜单
├── gui.py         界面后端 GuiApi（同进程 API：实时快照 / 测试线程 / 报告管理）
├── qt_ui.py       PyQt6 界面（主窗口 / 圆环 / 曲线 / 报告对话框）
└── util.py        格式化辅助
main.py            命令行入口
main_gui.py        图形界面入口
tests/             单元测试 + CLI / GUI 后端测试（59 个）
assets/            图标 battlab.ico / battlab-icon.png / 版本信息 version_info.txt
tools/make_icon.py 图标生成脚本（Pillow，仅构建期）
battlab-gui.spec   图形界面版打包配置（PyQt6，单文件无控制台）
battlab-cli.spec   命令行版打包配置
build.bat          一键重新打包
dist/              本地打包产物（不入库，由 build.bat 生成）
```

```bash
python -m unittest discover -s tests -v     # 59 个测试，约 12 秒
```

- `test_core.py`：核心分析 / CSV 往返 / 报告渲染 / 负载生成 / 虚拟电池模型 / 图形负载档位解析与启停（无 OpenGL 时自动降级）/ GPU 读数
- `test_cli.py`：用假数据源跑通 `test → 采样 → 分析 → 报告` 的完整 CLI 链路；`--virtual-battery`、`--gfx` 组合跑通
- `test_gui.py`：界面后端 —— live 数据整形、测试线程、手动停止、报告管理、路径穿越防护、虚拟电池、图形负载配置归一化

界面自检：设置环境变量 `BATTLAB_SHOT=<png 路径>` 启动程序，窗口显示约 2 秒后自动截图并退出；`BATTLAB_VIRTUAL=1` 可强制以虚拟电池模式启动（均为开发用）。

### 重新打包 exe

需要 Python 3.9+ 和网络（pip 安装构建依赖，**仅构建期需要**）：

```bat
build.bat
```

脚本会：安装 `pyinstaller` + `pillow` + `PyQt6` → `tools/make_icon.py` 生成图标 → 打包 GUI（`battlab-gui.spec`）→ 打包 CLI（`battlab-cli.spec`）。

手动等价命令：

```bash
python -m pip install pyinstaller pillow PyQt6
python tools/make_icon.py
python -m PyInstaller --noconfirm --clean battlab-gui.spec    # → dist/BattLab.exe（约 35 MB）
python -m PyInstaller --noconfirm --clean battlab-cli.spec    # → dist/battlab-cli.exe（约 7.7 MB）
```

说明：
- 图形界面版 `console=False`，PyInstaller 自动收集 PyQt6 的 Qt dll；排除 `tkinter / unittest / pydoc / test`
- 命令行版 `console=True`，无参数运行时进入交互菜单
- 两个 exe 都带 BattLab 图标与版本信息

---

## 许可

MIT，详见 [LICENSE](LICENSE)。
