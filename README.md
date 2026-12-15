# iOS 拟真轨迹模拟工具（iOS Realistic Track Simulator）

一个本地运行的 iOS 操场跑道拟真轨迹模拟工具。通过苹果官方开发者调试通道（`pymobiledevice3` Python 持久连接 API），**无需越狱、不修改任何目标 App**，即可沿自定义闭合操场跑道按设定配速自然绕圈，并内置「仅网页演练（Dry-Run）」模式便于插手机前先验证轨迹与配速曲线。

---

## 核心特性

- **持久 Python API 定位推送（零子进程开销）**：直接调用 `pymobiledevice3` 11.x 异步 Python API（`RemoteServiceDiscoveryService` + `DvtProvider` + `LocationSimulation`）维持单一持久 DTX 通道推送坐标，彻底告别每秒启动 CLI 子进程导致的高延迟与断连。
- **iOS 17+ `tunneld` 自动检测与引导**：启动及界面刷新时自动探测 `127.0.0.1:49151` 的 `tunneld` 服务与 USB 设备状态，提供 Windows 一键管理员提权启动与清晰的报错提示；同时兼容 iOS 17 以下设备 USB 直连回退。
- **高精度坐标实时纠偏**：前端高德卫星图/标准图使用 **GCJ-02** 坐标系，后端在推送前使用迭代法将坐标精确转换为 **WGS-84**（往返误差 `< 1 mm`），避免国内地图定位漂移数百米。
- **拟真防风控运动引擎**：
  - **向心 Catmull-Rom 闭合样条**（$\alpha = 0.5$）：弯道平滑无折角、无自交，并精确计算单圈周长（米）与曲率。
  - **自然配速变化**：起步 10 秒 S 型平滑加速 + 暂停恢复 3 秒平滑提速 + 双低频正弦波叠加二阶平滑 Ornstein-Uhlenbeck 随机游走 + 弯道曲率触发轻微降速（2%–5%）。
  - **法线方向连续 GPS 漂移**：沿跑道法线方向融合每圈微小换道偏置与连续平滑漂移（推荐 0.8–2.2 m），杜绝多圈轨迹像素级重合。
  - **频率微抖动**：默认 1 Hz 推送，间隔叠加 `±0.08 s` 随机抖动。
- **安全定位恢复**：提供随时可用的「一键恢复真实定位（Clear）」按钮；任务完成、点击结束、发生异常或按 `Ctrl+C` 关闭后端时均自动触发 `LocationSimulation.clear()`。

---

## 目录结构

```text
ios-track-simulator/
├── backend/
│   ├── main.py          # FastAPI REST 接口、WebSocket 遥测推送与生命周期清理
│   ├── ios_device.py    # pymobiledevice3 持久连接、tunneld/USB 状态探测与恢复
│   ├── coords.py        # 迭代高精度 GCJ-02 <-> WGS-84 纠偏与局部 ENU 投影
│   ├── spline.py        # 向心 Catmull-Rom 闭合样条、弧长参数化、切线/法线/曲率
│   ├── engine.py        # 拟真跑步运动引擎（起步加速、波动配速、弯道降速、法线漂移）
│   ├── presets.py       # 本地 JSON 路线预设存储与内置 400m 标准跑道示例
│   └── models.py        # Pydantic 数据模型
├── frontend/
│   ├── index.html       # 单页 Web 控制台
│   ├── styles.css       # 深色遥测主题样式
│   ├── app.js           # Leaflet 高德底图、交互描点、WebSocket 与实时 Canvas 曲线
│   └── vendor/leaflet/  # 本地内置 Leaflet 1.9.4（不依赖外部 CDN）
├── data/
│   └── presets.json     # 保存的操场路线预设
├── scripts/
│   ├── start.ps1        # Windows 一键启动服务并打开浏览器
│   └── start_tunneld.ps1# Windows 管理员权限一键启动 tunneld
├── tests/               # pytest 单元测试与 API/WebSocket 集成测试
├── requirements.txt
└── README.md
```

---

## 一、环境准备

### 1. Python 虚拟环境（已自动配置好可跳过）

要求 **Python 3.10+**（推荐 3.12）：

```powershell
# Windows (PowerShell)
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

```bash
# macOS
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 2. 系统 USB 驱动要求

- **Windows**：必须安装微软商店版 **Apple Devices（Apple 设备）** 或传统版 **iTunes**，以确保 `Apple Mobile Device Service`（`usbmuxd`）正常运行；用原装/支持数据传输的 USB 线连接 iPhone，并在手机弹窗中点击 **「信任此电脑」**。
- **macOS**：系统自带 `usbmuxd`，使用数据线连接 iPhone 并点击 **「信任此电脑」** 即可。

---

## 二、在 iPhone 上开启「开发者模式」（iOS 16+ 必做）

1. 用 USB 数据线将 iPhone 连接到电脑，解锁并点击 **「信任此电脑」**。
2. 打开 iPhone **「设置」→「隐私与安全性」→ 滑到底部找到「开发者模式」**。
3. 打开 **开发者模式** 开关，按提示**重启 iPhone**；重启后在弹窗中再次确认开启并输入锁屏密码。

> **看不到「开发者模式」入口怎么办？**
> - 在 Windows / macOS 终端中（虚拟环境已激活）执行一次：
>   ```bash
>   python -m pymobiledevice3 amfi reveal-developer-mode
>   ```
>   执行后重新进入「设置 → 隐私与安全性」即可看到该选项（macOS 也可通过打开一次 Xcode 连接手机自动显示）。

---

## 三、启动 `tunneld` 隧道服务（iOS 17 及以上必做）

从 iOS 17 开始，苹果将 DVT 开发者定位服务迁移到了基于加密 IPv6 隧道的 RemoteServiceDiscovery（RSD）机制，因此需要以管理员 / `root` 权限在后台常驻运行 `pymobiledevice3 remote tunneld`。

### Windows（管理员权限）

任选以下三种方式之一：

1. **网页界面一键启动（推荐）**：先启动本工具网页，在左上角设备卡片点击 **「一键启动 tunneld」**，在弹出的 Windows UAC 提示中点 **「是」**。
2. **使用脚本启动**：
   ```powershell
   .\scripts\start_tunneld.ps1
   ```
3. **手动以管理员身份打开 PowerShell 运行**：
   ```powershell
   .\.venv\Scripts\python.exe -m pymobiledevice3 remote tunneld
   ```

保持弹出的 `tunneld` 终端窗口打开（不要关闭），待界面显示隧道创建完成后即可使用。

### macOS（`sudo` 权限）

打开一个独立终端窗口运行（输入开机密码）：

```bash
sudo .venv/bin/python -m pymobiledevice3 remote tunneld
```

> **首次连接提示开发者镜像（DeveloperDiskImage）未挂载？**
> 本工具在检测到未挂载时会自动尝试调用 `auto_mount`；若需手动挂载，可执行：
> ```bash
> python -m pymobiledevice3 mounter auto-mount
> ```
> （挂载过程需要电脑可访问苹果/GitHub 镜像源，仅需首次执行一次，重启手机前一直有效。）

---

## 四、日常启动与使用步骤

### 1. 启动本地 Web 服务

**Windows 一键启动**（自动启动后端并打开浏览器）：
```powershell
.\scripts\start.ps1
```

**或跨平台手动启动**：
```bash
# Windows
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765

# macOS / Linux
.venv/bin/python -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
```

浏览器打开：**http://127.0.0.1:8765**

### 2. 绘制操场跑道与预设管理

1. 地图默认加载 **高德卫星图 + 路网注记**，可清晰看到学校操场跑道线；可在左侧输入目标操场大致经纬度点击 **「定位」** 快速跳转。
2. 保持 **「描点模式：开」**，按跑步方向（通常**逆时针**）沿跑道中心线依次左键点击 **8–14 个关键点**（直道两端及弯道弧顶适当多点几个），系统会自动生成平滑闭合的 Catmull-Rom 样条曲线并计算精确单圈周长（米）。
3. 拖动任意编号标记可微调位置，右键单击标记可删除该点，点击 **「方向：逆时针/顺时针」** 可一键反转绕圈方向。
4. 输入名称点击 **「保存预设」**，路线即保存到 `data/presets.json`，下次打开直接点 **「读取」**。

### 3. 先演练（Dry-Run），再真机推送

1. **网页演练模式（无需插手机）**：
   - 选择 **「仅网页演练 (Dry-Run)」**，可将演练倍速设为 `5x` 或 `10x`。
   - 调整目标总距离 / 目标圈数、基准配速（如 `5'30"/km`）、配速波动幅度（如 `±6%`）、GPS 法线漂移半径（推荐 `0.8–2.2 m`）。
   - 点击 **「开始演练 (Dry-Run)」**，在地图上确认小蓝点绕圈流畅、多圈轨迹有自然细微偏移，并在底部曲线确认起步加速、弯道降速与漂移效果自然。
2. **真机推送（连接 iPhone）**：
   - 确认 `tunneld` 状态为绿色 **「运行中」** 且目标设备下拉框已识别到你的 iPhone。
   - 切换到 **「连接 iPhone 推送」**（真机模式自动锁定 `1x` 真实时间流速），点击 **「开始真机推送」**。
   - 运行中可随时点击 **「暂停 / 继续」** 或 **「结束并恢复」**。

### 4. 恢复手机真实定位

- 正常跑完目标距离、点击 **「结束并恢复」**、或按 `Ctrl+C` 关闭后端程序时，程序都会**自动恢复真实 GPS 定位**。
- 也可随时点击左侧红色按钮 **「一键恢复真实定位」** 立即重置。
- 若遇到断电/强杀进程导致手机停留在虚拟坐标，可重启本工具点击「一键恢复真实定位」，或在终端执行：
  ```bash
  # iOS 17+（需 tunneld 运行中）
  python -m pymobiledevice3 developer dvt simulate-location clear --tunnel ""
  ```
  （或者直接重启 iPhone 即可彻底恢复系统真实定位。）

---

## 五、运行自动化测试

```powershell
.\.venv\Scripts\python.exe -m pytest -v
```

测试涵盖：
- 多城市 GCJ-02 ↔ WGS-84 亚毫米级（`< 1 mm`）往返纠偏精度与境外坐标透传验证
- 400 米标准操场闭合样条周长、方向与弯道曲率测试
- 10 秒起步加速、弯道降速、二阶平滑配速与多圈不重合 GPS 法线漂移验证
- FastAPI REST 接口、预设增删查与 WebSocket Dry-Run 暂停/继续/结束集成测试

---

## 常见问题排查

| 现象 | 排查方式 |
| --- | --- |
| 提示无法连接 `tunneld (127.0.0.1:49151)` | 确认已使用**管理员权限 / sudo** 运行 `pymobiledevice3 remote tunneld`，且终端窗口未报错退出。 |
| `tunneld` 已运行但检测不到设备 | 检查数据线是否支持数据传输；解锁 iPhone 并点「信任」；Windows 检查是否已安装 Apple Devices / iTunes。 |
| 报错 `InvalidServiceError` / `StartServiceError` | iPhone 未开启开发者模式，或尚未挂载开发者镜像（运行 `pymobiledevice3 mounter auto-mount`）。 |
| 手机地图定位整体偏离操场几百米 | 请确认在**高德底图**（而非 OSM 底图）上描点；本工具默认将高德 GCJ-02 精确纠偏为 WGS-84 推送给 iOS。 |

---

> **声明**：本工具仅用于本地 iOS 定位算法开发、地图轨迹平滑与健身类应用测试调试。请遵守相关法律法规及目标平台使用规范，勿用于违规作弊或不当用途。
