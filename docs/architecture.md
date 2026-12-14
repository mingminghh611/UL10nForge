# UL10nForge 运行结构

- `main.py` 启动 FastAPI 和可选的 Windows 悬浮窗。`/api/health` 返回程序名和构建号，启动脚本据此识别现有实例。工作台由 `ul10n/web` 提供。
- `server/app.py` 解析 XUAT 的 GET、纯文本 POST、单条和批量 JSON。显式项目 ID 失效时原样返回。
- `server/live.py` 分开调度缓存查询和推理。单飞键为项目 ID 与原文。批量请求保持输入顺序和重复项，最多等待 18 秒。超时后已发出的推理仍可能完成并写入项目。
- `engine/translator.py` 处理术语、记忆、占位符和译文检查。实时云端批次最多 4 项。批量响应漏项时仅标记对应项失败。手动批翻可继续逐条补译。
- `engine/runtime_manager.py` 管理本地进程及连接池。停止模型保留后台管理线程和 Windows 作业句柄，退出程序才释放它们。
- `server/state.py` 协调项目数据库、缓存、词典导出和事件通知。全局设置与记忆、各项目词条分别使用 SQLite，文件在用户目录的 `.ul10nforge` 下。
- `core/hook_deployer.py` 保存部署清单。只有创建记录明确的文件可由卸载操作移除。词典同步不在每次实时推理后触发。

## 本地验证

在仓库根目录运行 `runtime\python\python.exe -m pytest -q`。插件构建脚本是 `tools/build_plugins.py`，程序集检查用 Windows PowerShell 5.1 运行 `tools/verify_plugins.ps1`。编译 Mono 使用临时 Unity 类型声明，仅用于解析继承关系，不随程序分发。

运行 `tools/qa_server.py` 可建立一次性回环服务。它使用临时游戏程序、本地测试接口和预选目录。用 Node 运行 `tools/qa_browser.cjs` 需要 Playwright Chromium，可通过 `PLAYWRIGHT_PATH` 指定本地模块。先跑浏览器，再运行 `tools/qa_load.py`。加 `--local` 使用真实本地模型。结束后向 `dist/qa.json` 内的服务地址发送 `POST /qa/stop`。真实文件夹选择器验收需另起 `tools/qa_server.py --native` 并运行 `node tools/qa_folder_picker.cjs`，结束后同样停止服务。

打包用 `runtime\python\python.exe tools/package_release.py --output dist/新目录`，同一目录已有同名包时会停止，避免覆盖历史版本。
