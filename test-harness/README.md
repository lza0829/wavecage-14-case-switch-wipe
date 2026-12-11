# 弦笼验收台（test-harness）

本目录与被测代码隔离，仅用于验证「弦册切换不得抹除红态证据」这组需求。
本机若没有 g++/cmake，可用桩二进制模拟 `wavecage_run` 的 kv 协议；
真实部署（见 `backend/Dockerfile`）仍由 C++ 构建普通/净化两个二进制，
桩只经环境变量 `WAVECAGE_BIN` 注入，生产路径不读取它。

## 文件

- `fake_wavecage_run.py`：原生二进制测试桩。按 `cpp/src/casebook.cpp` 的门限手工
  标定红/绿：`cfl_hot` 稳定比红、`oob_drill` 净化编译触发 AddressSanitizer、
  其余工况四门同过。`--sanitize` 参数由后端在净化调用时追加，桩据此区分两种构建，
  原生 C++ 入口容忍未知参数故不受影响。
- `verify_workspace.py`：工作区级直测（仅标准库），直接驱动 `WaveWorkspace`，
  覆盖剧本甲/剧本乙、班次增长、落盘重建。
- `acceptance_switch.py`：HTTP 端到端验收（需 fastapi + httpx），走真实
  FastAPI 路由，逐断言比对前端工况态与 `/api/export` 导出文本。

## 运行

```bash
# 工作区级（无第三方依赖）
python3 -I verify_workspace.py

# HTTP 端到端（先装后端依赖）
python3 -m venv ../.venv
../.venv/bin/pip install fastapi 'uvicorn[standard]' pydantic httpx
WAVECAGE_BIN=$PWD/fake_wavecage_run.py ../.venv/bin/python -I acceptance_switch.py
```

## 判定口径

- 红态现场：切回原工况后既有红态证据（时间戳/独立历史行）被抹除，或闸列被邻工况绿灯覆盖。
- 绿态现场：往返切册后既有证据仍可按原时间戳调出，新跑轮次独立成行、时间戳互不重叠，
  历史红行与新绿轮分行不揉合，演练记录与三类班次计数全程只增不减。
