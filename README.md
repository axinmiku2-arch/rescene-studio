# ReScene Studio

ReScene Studio 是 LINYANOS 的空间影像工作台。它把全景拼接、双目媒体转换、高斯重建和头显回传组织成可重复运行的本地工作流。可以用桌面界面，也可以从支持 MCP 的助手调用。

## 快速开始

- Windows，Python 3.10 或更新版本。桌面界面用 Tkinter；本地网页和 MCP 不要求 Tkinter。
- 桌面版：`python -X utf8 -B app/studio_ui.py`。
- 本地工作台：`python -X utf8 -B production/server.py --port 8765 --projects ./studio-projects`，浏览器打开命令打印的本地地址。
- 查看工作流：`python -X utf8 -B app/studio_core.py catalog --json`。
- 接入 AI：[MCP stdio 配置](README-Studio-MCP.md)。默认只提供目录和规划；开启执行需要单独指定输入、输出目录并允许具体工作流。

## 可用工作流

- **空间影像**：识别采集包、检查双目对和位姿、生成可交付素材。
- **全景照片**：处理已支持的手机或 Quest 原始采集包；拼接取决于视角覆盖、相机标定和工具配置。
- **高斯重建**：读取 Quest 双目、位姿及可用深度；配置兼容的 Brush 后可训练 PLY，并生成 Quest 回看文件。
- **头显工作流**：`python -X utf8 -B production/headset_link.py --adb <adb-executable>`。连接兼容的 Quest 后，在头显「Studio 同步」中配对。此仓库不提供 Quest 或 PICO APK。
- **工作台**：组织空间素材、预览并打包无界剧场内容。电影制作用的内部项目、样片和项目历史不在这个仓库。

需要相应工具的步骤见 [外部依赖](docs/setup.md)。请先用自己有权使用的素材测试，原始扫描和训练结果都不随本仓库分发。

## 许可

仓库中 LINYANOS 自有源码和文档按 [MIT](LICENSE) 许可。LINYANOS / ReScene 名称和商标、电影与其他媒体素材、模型权重，以及外部引擎不在许可范围内；第三方依赖适用各自的许可证。
