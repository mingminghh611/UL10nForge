# UL10nForge v1.0.7 更新说明

## 一、安全与只读扫描加固

- **100% 只读安全扫描**：静态扫描强制二进制只读、限定在游戏 `*_Data` 目录内并拦截符号链接；加入单文件/总体积与总耗时硬上限、分批释放句柄，以及 `UnityFS`/`UnityWeb`/`UnityRaw` 魔数预检，彻底跳过加密或损坏的 AssetBundle。
- **防词库污染**：过滤键位提示（`[E]`/`[Space]`/`WASD`/`Ctrl+C` 等）、布尔/空值字面量、GUID、颜色码、Shader/字体元数据与 Smart Strings，同时保留常见 UI 按钮词（如 `Return`/`Enter`/`Delete`/`Home`/`End`）。
- **零 PowerShell 与纵深安全**：将中文路径桥接与 GPU 硬件检测全面改为原生 Windows API / 注册表；拦截 UNC/设备路径（防 NTLM 凭据泄露）、扩展云元数据 SSRF 防护、启用严格 CSP；解压插件新增防符号链接与 Zip 炸弹限制。

## 二、游戏报错、交互无响应与兼容性升级

- **修复启动报错与黑屏**：IL2CPP 插件不再在 `Load()` 中同步修改场景/字体，并屏蔽精简版 IL2CPP 缺失 `CreateDynamicFontFromOSFont` 引发的崩溃；IL2CPP 强制禁用易崩的 UIElements/NGUI/FairyGUI 钩子，Mono 自动写入 `HideManagerGameObject = true` 并在无 UIElements 模块的旧版 Unity 下自动关闭该钩子。
- **修复交互没反应与对话卡死**：Mono 补丁跳过所有 XUnity `*_Hook` 栈帧（修复 `TextField_htmlText_Hook` 等误判），刷新文本时跳过 `InputField` 输入框与未激活/空字体节点；`UL10nForgeTranslate` 增加异常兜底与批次长度安全对齐，避免触发 XUnity 5 次错误停服。
- **扩展引擎检测、IMGUI 自动适配与精准预检**：支持 Unity 6 `FindObjectsByType`、团结引擎（`t\d+`）、旧版单文件 Unity 5/2017 版本探测、ARM64 拦截、多 `*_Data` 匹配与嵌套反作弊识别；自动识别以 IMGUI（`OnGUI`）/ `TextMesh` 为主的游戏——Mono 版自动开启对应实时翻译钩子（常规 UGUI/TMP 游戏保持关闭、零额外开销），IL2CPP 版及新版 Unity 6000.6+（`global-metadata.dat > v106`）会在启动前直接给出明确说明而不误导点击“一键修复”。部署前保护第三方 `winhttp.dll`/`version.dll` 与 BepInEx 5/6 混装，并在一键修复中支持补装缺失加载器与清理损坏的 IL2CPP 缓存。

## 三、工作台与翻译体验改进

- **文件夹选择与工程体验**：修复“选择游戏文件夹”无弹窗问题，按 **Ctrl+O** 支持粘贴目录或 `.exe` 完整路径；工作台支持点击译文直接快速改译（**Ctrl+S** 保存），编辑器支持 **Alt+↓** 跳转下一条。
- **解决对白串译与并发提速**：实时翻译去除拼接前文，同文本共用推理、缩短批等待并加速 SSL 证书上下文复用；自定义 `--port` 端口自动写入游戏插件配置。已有旧版串译可先导出备份，再用工作台 **整理串译** 一键清理（支持编辑器还原）。
- **本地模型库与语境增强**：支持在 **设置 → 翻译引擎 → 本地离线** 直接增删并分别指定翻译/审校 GGUF 模型；**编辑简介与文风** 支持多段英文简介与手填固定译名；导入工程包完整保留手改状态、锁定标记与角色译名。

## 安装、更新与模型下载

- **已有旧版升级**：退出游戏和工具后台，将 `UL10nForge-v1.0.7-UpdatePatch.zip` 解压到启动脚本所在目录覆盖同名文件（保留已有模型与运行环境）。
- **首次安装（仅在线 API）**：下载 `UL10nForge-v1.0.7-Core.zip` 解压使用。
- **首次安装（本地离线完整版）**：下载 `UL10nForge-v1.0.7-Full.7z.001` 至 `.003`（共 3 卷）放在同一目录，用 7-Zip 解压第一卷；如 GitHub 下载慢可使用 [夸克网盘](https://pan.quark.cn/s/a9c3df54b786)（提取码 `pCkt`）。
- **ModelScope（魔搭）模型单独高速下载**（放入 `models/` 或在设置中添加）：
  - `Hy-MT3-1.8B-Q8_0.gguf`：[直链下载](https://modelscope.cn/models/Tencent-Hunyuan/Hy-MT3-1.8B-GGUF/resolve/master/Hy-MT3-1.8B-Q8_0.gguf) · [模型仓库](https://modelscope.cn/models/Tencent-Hunyuan/Hy-MT3-1.8B-GGUF/files)
  - `Qwen3.5-4B-Q4_K_M.gguf`：[直链下载](https://modelscope.cn/models/unsloth/Qwen3.5-4B-GGUF/resolve/master/Qwen3.5-4B-Q4_K_M.gguf) · [模型仓库](https://modelscope.cn/models/unsloth/Qwen3.5-4B-GGUF/files)

解压后双击 **启动UL10nForge.bat**，并在工作台重新启动一次游戏以刷新插件配置。
