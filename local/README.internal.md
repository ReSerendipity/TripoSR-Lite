# TripoSR-Lite 对内维护说明

> 本文件记录维护者、运行时、模型与验收边界；对外入口见根 `README.md`。

## 项目定位与真实状态

- 本地单图生成三维网格工作台，导入 PNG/JPEG 后生成 OBJ/GLB。
- 真实状态已达到 2026-11-25 本机 MODEL_TESTED；RTX 5070 Ti Laptop 12 GB 已完成真实推理。
- DEMO 网格只用于未就绪演示，导出必须保留 DEMO 标记，不得冒充真实推理。
- 与 `Scan-Memories` 分工：本项目生成并导出；不读取或修改 Scan-Memories。

## 运行时分层

- 应用轻环境：`.venv/`，不依赖 torch/上游 tsr。
- 官方源码：`external/TripoSR/`。
- 官方运行环境：`external/TripoSR/.venv/`。
- 模型权重：`models/triposr/`，不入库。
- 推理监督脚本：`scripts/run_triposr_real.py`。
- app 不直接在主进程加载 torch，而通过外部运行时监督子进程执行。

## 模型与兼容性

- 模型包仅需 model.ckpt 和 config.yaml；DINO 权重由 TripoSR state_dict 内含，不单独下载常见 0.33 GB 模型。
- rembg u2net 权重位于用户缓存，不入仓。
- 上游 Python 3.12 环境实测 transformers 4.36.2、trimesh 5.2.2、numpy 2.1.3。
- 本机无 nvcc；`torchmcubes` 用项目兼容 shim/CPU marching cubes，只替代提取网格，前向仍是真实 GPU 模型。
- GPU_BUSY 与 INSUFFICIENT_VRAM 在启动监督脚本前拦截，不降级生成。
- 默认空闲显存门槛由 `TRIPOSR_MIN_FREE_MIB` 控制，默认 7168 MiB。

## 目录与证据

- 前端与 API：`app/`、`triposr_lite/`。
- 命令行：`app/integrated_app/cli.py` 或 `python -m triposr_lite`。
- 浏览器验收：`scripts/browser_real.py`。
- 每次真实任务证据落 `results/app-<timestamp>-<uuid>/`：输入、请求、日志、显存快照、产物、指标。
- 真实报告：`reports/triposr/phase-c.md`。

## CLI 与常驻服务

- `--json` 下 stdout 只能输出严格 JSON，进度和警告走 stderr。
- 退出码：0 成功、1运行时错误、2 用法错误、3 环境未就绪。
- 端口发现顺序为 `--server`、环境变量、端口文件；失败可回落直调，`--no-remote` 强制直调。
- 常驻服务不省权重加载；监督脚本仍会加载模型。

## 验证与边界

```powershell
.venv\Scripts\python.exe -m pytest -q
python -m triposr_lite probe
python scripts\browser_real.py --prepare-only --base-url http://127.0.0.1:8876
```

- OBJ/GLB 下载、下载校验、失败分支已经有契约覆盖。
- 真实推理只覆盖单张固定样例和当前硬件环境。
- 不承诺自动贴图、场景重建、通用高质量几何修复或非 NVIDIA GPU。
- `psd-tools` 不是本项目依赖；这里关注 OBJ/GLB 结构与 trimesh 导出。
