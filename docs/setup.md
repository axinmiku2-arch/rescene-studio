# 本地工具与依赖

- Python 的标准库可启动 MCP、桌面应用与网页外壳。按工作流安装 NumPy、OpenCV、SciPy 和 Pillow；全景依赖另见 `adapters/panorama/requirements-local.txt`。
- 安装 FFmpeg / FFprobe 并加到 PATH；也可设置 `RESCENE_FFMPEG_DIR`、`RESCENE_FFMPEG` 或 `RESCENE_FFPROBE`。
- 可用 `RESCENE_ALGORITHM_PYTHON`、`RESCENE_PANORAMA_PYTHON` 指定含图像依赖的 Python。
- Quest USB 配对需要 Android Platform Tools（`adb`），可通过 `--adb` 或 `RESCENE_ADB` 指定路径。
- 真实 3DGS 训练还需要兼容的 Brush 和显卡驱动。用 `RESCENE_BRUSH` 指向可用版本；其他 RoomLab / COLMAP 路径依各自配置。仓库不打包运行时、训练器、模型权重或原始采集数据。
- 单图 / 视频立体转换依赖独立安装的引擎与模型，可能另有限制；请核对发行方条款。不配置这些组件时，相关流程不可用，不会自动获取权重。

本地处理和输出请用自己的空目录。不要将 USB 配对码、访问令牌、采集包、训练产物或日志提交到仓库。
