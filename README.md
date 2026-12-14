# UL10nForge 1.0.7

Windows 上的 Unity 游戏汉化工具。支持游戏内实时翻译，也支持只读静态扫描界面与本地化表后批量翻译、改译。启动游戏时会在游戏目录安全部署加载器、XUnity.AutoTranslator、中文字体和词典，不修改游戏原始文件。

## 下载与选包

| 包名 | 适合谁 | 用法 |
| --- | --- | --- |
| `UL10nForge-v1.0.7-Full.7z.001` 至 `.003`（共 3 卷） | 离线翻译（推荐） | 将全部 3 卷放在同一目录，用 7-Zip 打开 `.001` 解压。内置 Hy-MT3、Qwen3.5 与本地推理程序。 |
| `UL10nForge-v1.0.7-Core.zip` | 只用在线接口 | 解压后在设置中选“在线 API”，填写接口、模型与密钥即可使用。 |
| `UL10nForge-v1.0.7-UpdatePatch.zip` | 已安装旧版 | 关闭游戏与工具后台，解压到启动脚本所在目录覆盖同名文件，保留已有模型与运行环境。 |

**国内高速下载（解决 GitHub 下载模型较慢）：**

- **完整包网盘镜像**：[夸克网盘](https://pan.quark.cn/s/a9c3df54b786)（提取码 `pCkt`） · [GitHub Releases](https://github.com/mingminghh611/UL10nForge/releases) · QQ 群 `931708916`
- **ModelScope（魔搭）模型单独下载**（已装完整包需补齐/重新下载或替换 `.gguf` 时使用，放入 `models/` 目录或在 **设置 → 翻译引擎 → 本地离线** 添加）：
  - 翻译模型 `Hy-MT3-1.8B-Q8_0.gguf`（约 1.8 GB）：[ModelScope 直链下载](https://modelscope.cn/models/Tencent-Hunyuan/Hy-MT3-1.8B-GGUF/resolve/master/Hy-MT3-1.8B-Q8_0.gguf) · [模型页](https://modelscope.cn/models/Tencent-Hunyuan/Hy-MT3-1.8B-GGUF/files)
  - 审校/语境模型 `Qwen3.5-4B-Q4_K_M.gguf`（约 2.6 GB）：[ModelScope 直链下载](https://modelscope.cn/models/unsloth/Qwen3.5-4B-GGUF/resolve/master/Qwen3.5-4B-Q4_K_M.gguf) · [模型页](https://modelscope.cn/models/unsloth/Qwen3.5-4B-GGUF/files)

## 开始使用

1. 将压缩包完整解压到可写目录。双击 **启动UL10nForge.bat**，使用时保持后台窗口开启（默认工作台地址 `http://127.0.0.1:18765`）。
2. 点 **打开游戏** 或按 **Ctrl+O**，选择游戏程序和 `_Data` 所在的文件夹，也可直接粘贴目录或 `.exe` 完整路径后回车打开。
3. 边玩边翻直接点 **启动游戏**；想先处理静态文本点 **自动汉化**。静态扫描条数为 0 时，游戏仍可能在运行中提供实时对白。
4. 点工作台译文可在快速校对区直接改译（**Ctrl+S** 保存）；编辑器支持 **Ctrl+Enter** 保存与 **Alt+↓** 跳到下一条。游戏内按 **Alt+L** 呼出悬浮窗，独占全屏时建议切换无边框窗口。
5. 用 **导出** 备份工程或打包离线补丁；卸载插件请在 **更多** 中操作后再移除项目。

退出前等待保存完成，在后台窗口按 **Ctrl+C**（关闭浏览器标签页不会退出后台）。端口被占用时可用 `启动UL10nForge.bat --port 18766` 临时指定端口。设置与项目数据保存在 `%USERPROFILE%\.ul10nforge`。

## 模型与游戏语境

- 在 **设置 → 翻译引擎 → 本地离线** 可直接添加、删除并分别指定翻译与审校 GGUF 模型（移除的文件暂存于 `models/.removed/`）。
- 在 **工作台 → 编辑简介与文风** 支持粘贴多段英文简介与固定译名（每行一条 `Ethan=伊桑`），直翻模式亦可手动填写。
- 发现旧版译文混入前几句时，先导出工程备份，再点 **整理串译** 预览并一键清理，原译文可在编辑器随时还原。

## v1.0.7 更新摘要

- **安全与只读扫描加固**：静态扫描强制严格只读、体积与超时上限、符号链接拦截、加密/损坏 AssetBundle 魔数预检与立即释放文件句柄；移除运行时 PowerShell 依赖，拦截 UNC/设备路径与扩展 SSRF，严格 CSP 与插件部署前第三方 `winhttp.dll`/`version.dll` 冲突保护。
- **游戏启动报错、交互卡死与兼容性修复**：修复 IL2CPP 早期初始化崩溃与精简系统字体回退异常、修复 Mono 下 XUnity 钩子栈深度误判与输入框组件被误刷导致的交互无响应；支持 Unity 6、团结引擎与旧版单文件 Unity 5/2017 检测，自动识别纯 IMGUI / TextMesh（Mono 自动启用钩子、IL2CPP 明确提示限制），新增新版 Unity 6000.6+（IL2CPP metadata > v106）与 ARM64 启动前预检提示及故障诊断自愈。
- **工作台与翻译体验升级**：修复“选择游戏文件夹”无响应、旧版对白串译、工程包导入丢失手改/锁定状态与自定义端口插件失连；新增工作台快速改译、整理串译、本地 GGUF 模型库管理与 ModelScope 国内模型下载通道。

详见[完整更新说明](docs/RELEASE_NOTES_v1.0.7.md)。

## 组件与许可

[BepInEx](BepInEx-LICENSE.txt) · [XUnity.AutoTranslator](XUnity.AutoTranslator-LICENSE.txt) · [MelonLoader](https://github.com/LavaGang/MelonLoader) · [llama.cpp](https://github.com/ggml-org/llama.cpp) · [UnityPy](https://github.com/K0lb3/UnityPy) · [FastAPI](https://github.com/fastapi/fastapi)

思源宋体、霞鹜文楷和缝合像素的许可见 `fonts/SimplifiedChinese`。分发补丁前请核对游戏和所用资源的许可。
