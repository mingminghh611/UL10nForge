# UL10nForge 1.0.7

Windows 上的 Unity 游戏汉化工具。可在游戏里实时翻译，也可先扫描界面和本地化表，再批量翻译、改译。扫描只读。启动游戏时会在游戏目录安装加载器、XUnity.AutoTranslator、字体和词典。

## 选哪个包

| 包名 | 适合谁 | 用法 |
| --- | --- | --- |
| `UL10nForge-v1.0.7-Full.7z.001` 至 `.003`（共 3 卷） | 离线翻译 | 把所有分卷放在同一目录，用 7-Zip 打开第一卷解压。包含 Hy-MT3、Qwen3.5 和本地推理程序。 |
| `UL10nForge-v1.0.7-Core.zip` | 只用在线接口 | 解压后在设置中选“在线 API”，填写接口、模型和密钥。游戏文本会发送给所选服务商。 |
| `UL10nForge-v1.0.7-UpdatePatch.zip` | 已安装旧版 | 关闭游戏和工具，解压到原来放启动脚本的目录，覆盖同名文件。保留已有模型和运行环境。 |

## 开始使用

1. 双击 **启动UL10nForge.bat**。默认工作台地址为 `http://127.0.0.1:18765`。
2. 点 **打开游戏**，选择游戏程序和 `_Data` 所在的文件夹。按需修改源语言。
3. 只想边玩边翻，点 **启动游戏**。想先处理静态文本，点 **一键自动汉化**。扫描条数为零时，游戏仍可能在运行中提供对白。
4. 在译文列表用 **Ctrl+Enter** 保存。游戏内按 **Alt+L** 呼出悬浮窗。独占全屏时可改用无边框窗口。
5. 用 **导出与分享** 备份工程或打包离线补丁。卸载插件请在 **更多** 中操作，再移除项目。没有部署清单时工具会保留文件。

设置和项目保存在 `%USERPROFILE%\.ul10nforge`。实时译文先记入项目数据库。启用自动同步时，手动改译、启动游戏和正常退出会同步词典。模型超时或译文未通过检查时先显示原文，可在 **需处理** 中查看失败记录。

## 本次更新

实时翻译合并重复请求，修复连续保存丢译、停止后无法重新加载模型、扫描占用文件和卸载误删其他词典的问题。详见[更新记录](docs/RELEASE_NOTES_v1.0.7.md)。

[项目发布页](https://github.com/mingminghh611/UL10nForge/releases) · [夸克网盘](https://pan.quark.cn/s/a9c3df54b786)（提取码 pCkt） · QQ 群 931708916

## 组件与许可

[BepInEx](BepInEx-LICENSE.txt) · [XUnity.AutoTranslator](XUnity.AutoTranslator-LICENSE.txt) · [MelonLoader](https://github.com/LavaGang/MelonLoader) · [llama.cpp](https://github.com/ggml-org/llama.cpp) · [UnityPy](https://github.com/K0lb3/UnityPy) · [FastAPI](https://github.com/fastapi/fastapi)

思源宋体、霞鹜文楷和缝合像素的许可见 `fonts/SimplifiedChinese`。分发补丁前请核对游戏和所用资源的许可。
