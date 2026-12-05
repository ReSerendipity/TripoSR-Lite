# 架构 — TripoSR-Lite

> 台账：`delivery=tool`、`lifecycle=active`（`governance/desired-state.json`）。

## 1. 定位

本地单图生成 3D 网格的工作台：PNG/JPEG 输入经外部 TripoSR 运行时生成网格，在 Three.js 中预览并导出 OBJ/GLB。它不做 3D 高斯、场景重建、贴图烘焙或云端生成；无真实模型时只提供明确标记的 DEMO 网格，不冒充推理结果。

## 2. 组件与依赖方向

```text
desktop/src-tauri → scripts/desktop_launch.py
  → triposr_lite/app.py / __main__.py 或 app/integrated_app/cli.py
  → jobs.py + adapter.py + imaging.py + meshes.py + store.py
  → scripts/run_triposr_real.py（独立运行时）
  → external/TripoSR/run.py + models/triposr
```

| 组件 | 目录/入口 | 职责 | 入库 |
|---|---|---|---|
| 应用服务 | `triposr_lite/` | FastAPI、设置、图像检查、任务状态、网格体检/导出和内存存储 | 是 |
| CLI | `app/integrated_app/` | 生成、任务、批量、导出、模型/GPU 命令和服务发现 | 是 |
| Web 预览 | `triposr_lite/web/` | Three.js/OrbitControls 本地静态页面及 vendor 资源 | 是 |
| 推理监督 | `scripts/run_triposr_real.py`、`scripts/_compat/` | GPU 闸门、上游子进程、日志/指标和 CPU marching-cubes 兼容垫片 | 是 |
| 桌面壳 | `desktop/` | Tauri 窗口、端口、Python 进程和更新 | 是 |
| 上游/权重/结果 | `external/TripoSR/`、`models/triposr/`、`results/` | 用户自备上游 checkout、独立 torch 环境、权重和任务证据 | 否（`THIRD_PARTY_LICENSES/` 除外） |

应用进程不 import torch/tsr；`adapter.py` 通过外部 Python 和监督脚本启动上游。`store.py` 只保存当前进程内存网格，真实任务目录保存持久证据；模型和上游目录只读，`TRIPOSR_RESULTS_DIR` 可写。

## 3. 数据流

1. **输入**：`app.py` 的 `/api/inspect`、`/api/jobs` 或 CLI 接收 PNG/JPEG；`imaging.py` 校验格式、大小、边长并计算粗略前景提示（不是分割模型）。
2. **处理**：`jobs.py` 管理 `QUEUED/RUNNING/NOT_READY/DONE/FAILED/TIMEOUT/CANCELLED`；`adapter.py` 先探测外部运行时，再启动 `run_triposr_real.py`。监督脚本检查其他 compute 进程和空闲显存后调用上游 `run.py`，进度取自真实阶段日志。
3. **输出/持久化**：上游 `mesh.glb` 由 trimesh 读回，经 `meshes.py` 体检和 OBJ/GLB 导出，网格放入 `store.py` 供预览。每个真实任务在 `results/app-*/` 保留输入、请求、日志、GPU/metrics 和网格；服务重启后内存网格不自动恢复，任务证据仍在磁盘。

## 4. 外部依赖

| 依赖 | 用途 | 缺失或不可用时的行为 |
|---|---|---|
| 应用 Python、FastAPI、Pillow、NumPy、trimesh | 无 torch 的 Web/CLI、图像处理和 GLB 读写 | 缺失则应用无法启动；坏图/参数返回明确错误 |
| `external/TripoSR/.venv`、torch/tsr 与上游代码 | 真实模型探测与生成 | 探测失败为 `NOT_READY`/`RUNTIME_PROBE_FAILED`，不启动假推理；DEMO 仅用于预览/导出契约 |
| `models/triposr/config.yaml`、`model.ckpt` 及 rembg/u2net 依赖 | 模型预处理与重建 | 缺失逐项报告 `MISSING_*`，CLI 退出码 3；权重不自动随包下载 |
| NVIDIA GPU、`nvidia-smi`、足够空闲显存 | 真实生成前的硬闸门 | `GPU_BUSY`/`INSUFFICIENT_VRAM` 在启动上游前失败关闭；取消/超时终止子进程树，但不能抢占进行中的 GPU 前向 |
| Tauri/NSIS/7za | 桌面打包与安装 | 仅影响构建；7za 可由 `-SevenZipStandalone`、`TRIPOSR_7ZA` 或系统路径提供 |

## 5. 边界与非目标

- 只负责“单图 → 网格 → 导出”；Scan-Memories 负责既有 GLB/PLY 的浏览回放，本仓不读取或修改其目录。
- 不做场景重建、贴图生成、云调用、多用户队列或跨任务模型常驻；当前每个真实任务由监督脚本加载模型。
- 不把 `external/`、`models/`、`results/`、`output/`、虚拟环境、缓存、构建目录或 `local/` 私有文件入库。
- CLI `serve` 拒绝非回环地址（用法错误退出 2）；`scripts/desktop_launch.py` 的历史行为不能被描述成绝对的网络隔离保证。

## 6. 变更影响面

| 改什么 | 必须同步 | 由谁校验 |
|---|---|---|
| 上游路径、运行时或监督协议 | `triposr_lite/settings.py`、`adapter.py`、`scripts/run_triposr_real.py`、`docs/MODELS.md` 与 subprocess/supervisor 测试 | 维护者；真实 GPU 验收另记 |
| 任务状态、取消、超时或批量恢复 | `jobs.py`、`adapter.py`、`app/integrated_app/`、API/CLI 测试 | 维护者 |
| 网格体检、OBJ/GLB 输出 | `meshes.py`、`store.py`、Web 预览/下载、导出测试与浏览器契约 | 维护者 |
| 模型路径、权重校验或许可 | `settings.py`、`registry.py`、`docs/MODELS.md`、`docs/THIRD_PARTY_NOTICES.md` | 维护者 |
| 版本、桌面入口、打包源 | `settings.py`、桌面三件套、`scripts/assemble_desktop_staging.ps1`、NSIS、installer/version/update 测试 | 维护者 |
