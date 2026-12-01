# 架构与边界

```
浏览器 (Three.js + OrbitControls)
   │  fetch JSON / multipart
   ▼
FastAPI（默认回环地址）
   ├── imaging.py     输入校验 + 粗略前景提示（非分割模型）
   ├── adapter.py     就绪探测（外部运行时子进程）+ 监督脚本子进程推理（应用进程不 import torch）
   ├── jobs.py        任务状态机（QUEUED/RUNNING/NOT_READY/DONE/FAILED/TIMEOUT/CANCELLED）
   ├── meshes.py      DEMO 网格、统计、导出前体检、OBJ/GLB 导出
   └── store.py       内存网格表（重启即释放）
```

## 目录职责与入口

```text
TripoSR-Lite/
├── app/                       产品 CLI（app/integrated_app/cli.py）
├── triposr_lite/              FastAPI 服务、任务状态机、网格与静态 Web UI
├── desktop/                   Tauri v2 桌面壳、后端启动与 Rust 侧系统集成
├── external/TripoSR/          上游 TripoSR checkout 与隔离推理运行时（不由应用进程 import）
├── models/triposr/            本机权重与配置；仅真实生成需要，也不入 Git
├── scripts/                   推理监督、桌面启动/构建、真实浏览器验收脚本
└── tests/                     合成图片与 fake supervisor 测试，不需要 GPU / 权重 / 网络
```

关键入口：`triposr_lite/app.py` 创建 FastAPI 应用，`triposr_lite/__main__.py` 委托产品 CLI，
`app/integrated_app/cli.py` 实现 CLI 与服务回环校验，`desktop/src-tauri/src/main.rs` 启动桌面壳，
`scripts/desktop_launch.py` 是壳与 FastAPI 的桥接入口。

## 开发运行、测试与构建

```powershell
# 开发运行（应用 venv 只需 requirements.txt，无 torch / 权重也可启动）
.\.venv\Scripts\python.exe -m triposr_lite serve --host 127.0.0.1 --port 7861

# CLI 入口
.\.venv\Scripts\python.exe -m triposr_lite --help

# 自动化测试（不运行真实模型）
.\.venv\Scripts\python.exe -m pytest tests -q

# 桌面开发壳
Push-Location desktop
npm run tauri dev
Pop-Location

# Windows 完整安装包构建（包含 runtime、staging、冒烟与安装验收门禁）
powershell -ExecutionPolicy Bypass -File .\scripts\build_desktop_bundle.ps1
```

## 推理链路

```
FastAPI → adapter.generate()
  → TRIPOSR_RUNTIME_PYTHON scripts/run_triposr_real.py
      → nvidia-smi 闸门（无其他 compute app + 空闲显存 ≥ TRIPOSR_MIN_FREE_MIB）
      → external/TripoSR/run.py（上游，未修改）
  → results/app-<时间戳>-<uuid>/mesh.glb → trimesh 读回 → InferenceResult
```

- 应用进程与项目 `.venv` 不安装也不导入 torch；探测在外部运行时里执行 `import torch` / `import tsr.system`（短超时、结果缓存 `TRIPOSR_PROBE_TTL_S`）。
- 每个任务独立目录，失败/取消/超时都保留 `request.json`、`run.log`、`supervisor.log`、`metrics.json` 等证据。
- 进度只跟随 `run.log` 的上游阶段行，不按时间伪造。

## 浏览器验收

`scripts/browser_real.py` 通过系统 Edge（Playwright）驱动页面：

- `--prepare-only`：只验证 NOT_READY 语义、预览、生成与导出按钮定位/禁用，不发 `POST /api/jobs`。
- 真实阶段：上传样本 → 点击 `#generateBtn` → 等待终态 → 下载 `#exportObjBtn` / `#exportGlbBtn`；`--format obj|glb|both`（默认 both）。
- OBJ 校验首行 `# TripoSR-Lite OBJ export`、`# source: model`、标签/对象名无 `DEMO`、`v`/`f` 非空且与页面统计一致；GLB 校验容器头、POSITION/索引计数与 trimesh 回读。
- 任务失败或下载失败时仍写 `acceptance.json`、`metrics.json`、`network.json`、`console.log`、`pageerror.log`，`flow` / `job` / `error` 记录失败原因。

## 状态机

- `POST /api/jobs` 先校验图片，再探测模型。
- 未就绪 → `NOT_READY`（终态）：不启动线程、不伪造推理，返回 `DEMO` 网格供预览。
- 就绪 → `QUEUED` → 后台线程 `RUNNING` → 阶段回调更新进度。
- `cancel`：排队阶段直接 `CANCELLED`；运行中置 `CANCEL_REQUESTED`，工作线程终止监督脚本子进程树后转 `CANCELLED`。
- 超时：轮询中检查 deadline，超时终止子进程树并转 `TIMEOUT`，结果不写入网格表。
- 上游异常 → `FAILED` + `error_code`（`NOT_READY` / `MISSING_*` / `RUNTIME_PROBE_FAILED` / `GPU_BUSY` / `INSUFFICIENT_VRAM` / `SUPERVISOR_FAILED` / `EMPTY_MESH`）。

> 取消/超时通过终止子进程实现，但受 0.2 s 轮询与进程退出等待影响；GPU 当前前向不会被信号抢占。

## 网格与导出

- 推理输出读回为 `trimesh.Trimesh`（顶点色）后驻留内存；真实任务目录另保留上游产出的 `mesh.glb` 等证据文件。
- `mesh_health()` 检查顶点/面数、顶点与面索引、顶点法线和 UV；缺 UV、法线问题只作咨询提示，结构性错误使 `health.ok=false`。预览 JSON 与导出响应使用同一体检语义。
- OBJ 由本项目自写：首行固定 `# TripoSR-Lite OBJ export`，`# source:` 只会是 `demo` 或 `model`，保留 `# vertices: N faces: M`，`v` 行可带 RGB 扩展，`f v//vn`。
- GLB 由 trimesh Scene 导出，节点名区分 `DEMO_NON_INFERENCE` 与 `TRIPOSR_MESH`。
- 导出响应带 `X-TripoSR-Demo` / `X-TripoSR-Source`，以及 ASCII 安全的 `X-TripoSR-Mesh-Health: ok|warning|error` 和逗号分隔的 `X-TripoSR-Mesh-Warnings`。咨询提示不拒绝导出；空网格仍由原导出器返回 `EMPTY_MESH`。DEMO 文件名固定 `triposr_lite-demo.*`。

## 与 Scan-Memories 的边界

`Scan-Memories` 是 GLB/PLY 扫描浏览与回放工具（Vite + Three.js）。TripoSR-Lite 只负责「生成 + 导出」，不读取其目录、不写入其仓库、不共享运行时。导出的 GLB 可由用户自行拖入 Scan-Memories 浏览。

## 安全默认值

- CLI `serve` 会拒绝非回环地址（`python -m triposr_lite serve --host 0.0.0.0` 退出码 2）；但 `scripts/desktop_launch.py` 目前只打印警告，仍可启动非回环监听，不能把整个服务描述为绝对只监听回环。
- `/api/inspect` 不主动持久化上传内容；不过 Starlette 的 multipart 解析可能使用系统临时文件。真实任务进入 `adapter.generate()` 后，会在 `results/app-*/input.*` 保留上传原图作为证据。应用不调用云服务。
- 权重目录与端口均可通过环境变量覆盖（`TRIPOSR_MODEL_DIR`、`TRIPOSR_TIMEOUT_S`）；CLI 默认只允许回环监听。
