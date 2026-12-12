# UL10nForge

面向 Windows 的 Unity 游戏显示层汉化工具。不改动游戏原始资源文件，通过 `BepInEx` / `MelonLoader` + `XUnity.AutoTranslator` 在渲染前替换文本，并配合自研 `FontGuard` 插件补齐中文字体。

- [使用方式](#使用方式) · [主要功能](#主要功能) · [下载与安装](#下载与安装) · [在线 API 参考](#在线-api-参考) · [常见问题](#常见问题) · [交流反馈](#交流反馈)

---

## 工作机制

工具只向游戏目录写入插件、字体和词典文件，不修改 `.assets`、`.dll` 或存档：

1. **静态预扫**：只读提取标准界面文本与官方本地化表（Unity Localization / I2 Localization），不扫代码脚本。
2. **游戏内实时翻译**：游玩时遇到未收录的对白或动态文本，由钩子发送到本地服务端翻译，结果同步写入 `00_UL10nForge.txt`，下次启动直接读取本地词典。
3. **字体补全**：根据游戏架构（Mono / IL2CPP）和 Unity 版本部署对应的中文字体包与 `FontGuard` 守护插件，处理 TMP、UGUI、UI Toolkit、NGUI、FairyGUI 等缺字场景。
4. **按清单卸载**：卸载时仅清理工具部署记录中的文件，不删除其他已安装的 Mod。

---

## 主要功能

- **自动识别**：支持 Mono / IL2CPP、x64 / x86、Unity 2018 ~ Unity 6 及团结引擎版本；自动检测反作弊、加壳与双加载器冲突。
- **双模式翻译**：
  - **本地离线**：内置 `llama.cpp`（CUDA / Vulkan / CPU 自动选择），翻译模型 `Hy-MT3 1.8B`，语境/审校模型 `Qwen3.5 4B`（按需启停）。
  - **在线 API**：支持 DeepSeek、OpenAI（含 o1/o3/gpt-5）、Gemini、Kimi、豆包、智谱 GLM、阿里百炼、硅基流动及任意 OpenAI 兼容接口；支持批量合并请求与并发控制。
  - **直翻开关**：设置中可关闭推理与审校，跳过背景识别和复查步骤以减少显存占用和等待时间。
- **实时改译与精修**：
  - 游戏中按 `Alt+L`（可改热键）呼出悬浮编辑窗，支持原文对照、直接修改并热刷新、单条重译与还原。
  - 工作台支持按状态/来源筛选、单条快速加术语/加排除规则、批量查找替换、内容排除规则（原文跳过 / 译文拦截）。
- **术语与记忆**：区分单游戏术语、全局术语和跨游戏翻译记忆；修改术语后可扫描受影响旧译并重译。
- **中文字体**：内置思源宋体、霞鹜文楷、缝合像素三套开源字体（覆盖 Unity 2019 ~ 6），设置页支持输入自定义句子或抽取当前游戏句子实时预览。
- **导出与分发**：支持导出 `JSON` / `TXT` / 双语 `TXT` / `Markdown` / `CSV`、工程备份包 `.ul10n.json`，以及独立离线补丁 `.zip`（解压到游戏目录即可单独使用，不依赖本工具）。

---

## 下载与安装

### 1. 下载渠道

- **GitHub Releases**：[Releases 页面](https://github.com/mingminghh611/UL10nForge/releases)
- **夸克网盘**：https://pan.quark.cn/s/a9c3df54b786 （提取码：`pCkt`）
- **QQ 群**：`931708916`

### 2. 版本选择

| 包名 | 内容 | 适用场景 |
| :--- | :--- | :--- |
| `UL10nForge-v1.0.7-Full.7z.001` ~ `.003` | 完整包（主程序 + Python + 钩子 + 字体 + 本地引擎 + 双模型，每卷 ≤ 1.85 GB） | 离线开箱使用；全部放到同一目录后用 7-Zip / Bandizip 解压 `.001` |
| `UL10nForge-v1.0.7-Core.zip` | 精简核心包（主程序 + Python + 钩子 + 字体，不含本地模型与引擎） | 只用在线 API，体积小 |
| `UL10nForge-v1.0.7-UpdatePatch.zip` | 增量更新补丁 | 已有旧版本，解压覆盖到现有 `UL10nForge` 目录即可 |

> 若已用 `Core.zip` 但后续想补装本地离线翻译，可叠加下载旧版对应分包（`LocalEngine.zip` + `Model-Translate-HyMT3.zip` + 可选 `Model-Reason-Qwen3.5`）解压到同一目录。

### 3. 启动

双击目录内的 **`启动UL10nForge.bat`**，等待浏览器自动打开工作台（默认 `http://127.0.0.1:18765`）。

### 4. 从源码运行

需要 Windows 10/11 与 Python 3.12+：

```bash
git clone https://github.com/mingminghh611/UL10nForge.git
cd UL10nForge
pip install -r requirements.txt
python main.py
```

---

## 使用方式

1. 点击 **打开游戏**，选择 Unity 游戏根目录。
2. 点击 **一键自动汉化**，等待扫描、翻译与插件部署完成（如只用实时翻译可直接跳过批翻）。
3. 点击 **启动游戏**。游玩时遇到想改的译文，按 `Alt+L` 呼出悬浮窗修改并保存。

---

## 在线 API 参考

在 **设置 → 运行方式 → 在线 API** 中可直接选服务商预设，也可手动填写（审校接口留空会自动复用翻译接口）：

| 服务商 | Base URL | 模型示例 |
| :--- | :--- | :--- |
| DeepSeek | `https://api.deepseek.com/v1` | `deepseek-chat` |
| OpenAI | `https://api.openai.com/v1` | `gpt-4o-mini` / `gpt-5-mini` |
| Google Gemini | `https://generativelanguage.googleapis.com/v1beta/openai` | `gemini-2.5-flash` |
| Moonshot (Kimi) | `https://api.moonshot.cn/v1` | `kimi-k2-0905-preview` |
| 火山引擎（豆包） | `https://ark.cn-beijing.volces.com/api/v3` | Endpoint ID |
| 智谱 GLM | `https://open.bigmodel.cn/api/paas/v4` | `glm-4.5-flash` |
| 阿里百炼 | `https://dashscope.aliyuncs.com/compatible-mode/v1` | `qwen-plus` |
| 硅基流动 | `https://api.siliconflow.cn/v1` | `Qwen/Qwen2.5-7B-Instruct` |

---

## 常见问题

- **有些游戏静态扫描条数很少甚至为 0**：正常现象。预扫只读静态界面与官方本地化表，大量游戏的对话和菜单由脚本动态加载，直接启动游戏游玩即可触发实时翻译并缓存。
- **游戏里部分文字显示为方框（缺字）**：先在工作台查看诊断提示并点「一键修复字体与插件」，重启游戏；若为极少数特殊字体/Shader，请在反馈时附带游戏名和 `BepInEx/LogOutput.log`。
- **游戏中按 `Alt+L` 悬浮窗被游戏画面盖住**：在工作台「更多」里勾选「无边框启动游戏」，或在游戏设置里改为无边框窗口模式（独占全屏下系统窗口无法置顶）。
- **本地模型启动提示缺少 DLL**：安装微软官方 **Visual C++ 2015–2022 Redistributable (x64)**。仅用在线 API 不需要安装。
- **如何恢复游戏原版**：工作台「更多 → 卸载汉化插件」。

---

## 交流反馈

- **QQ 群**：`931708916`
- **联系 QQ**：`3446450577`

---

## 开源组件与字体致谢

- 加载器与钩子：[BepInEx](https://github.com/BepInEx/BepInEx)（[LICENSE](BepInEx-LICENSE.txt)） · [XUnity.AutoTranslator](https://github.com/bbepis/XUnity.AutoTranslator)（[LICENSE](XUnity.AutoTranslator-LICENSE.txt)） · [MelonLoader](https://github.com/LavaGang/MelonLoader)
- 运行库与框架：[llama.cpp](https://github.com/ggml-org/llama.cpp) · [UnityPy](https://github.com/K0lb3/UnityPy) · [FastAPI](https://github.com/fastapi/fastapi)
- 中文字体：[Noto Serif CJK](https://github.com/notofonts/noto-cjk) · [LXGW WenKai](https://github.com/lxgw/LxgwWenKai) · [Fusion Pixel](https://github.com/TakWolf/fusion-pixel-font)

> 本工具仅用于个人本地化学习与体验，请支持正版游戏并遵守上述开源许可。
