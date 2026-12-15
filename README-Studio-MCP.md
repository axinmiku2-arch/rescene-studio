# ReScene Studio · 本地 AI 工具桥

这是 Windows Studio 的 **MCP stdio server**，不是远程 API。客户端用本机 Python 3.10+ 启动 `app/studio_mcp.py`。不开放端口，不安装任何客户端插件，也不启用云端模型、PICO 设备或账号访问。支持常用 MCP 握手版本（到 2025-11-25），没有声明或实现网络发现、网络接入、资源索引、任意命令或后台持久服务。

## 默认只读接入

在客户端支持本机 stdio MCP 的前提下，在客户端中添加一项等效配置。下面是 [Claude Code 的项目级 MCP 配置](https://code.claude.com/docs/en/mcp) 格式。复制时换成当前 PC 上实际 Python 和 Studio 路径；没有替你写入配置文件或授权。

    {
      "mcpServers": {
        "rescene-studio": {
          "command": "C:\\Path\\to\\python.exe",
          "args": [
            "-I", "-B",
            "C:\\path\\to\\rescene-studio\\app\\studio_mcp.py"
          ]
        }
      }
    }

默认只返回工作流 IDs、已接入的参数选项和状态。不会扫描 Windows 用户文件、索引媒体库、返回历史项目，或启动本地任务。Dot 也必须能在这台有授权的 Windows 电脑上启动/接入本地 stdio MCP。如果客户端只接受 HTTPS URL、或代理不在这台电脑上，不能直接接这份 stdio 配置；没有加穿透代理或启用远程发布。

## 按需开启本地任务

先创建**两个专用、非重叠目录**并只放已授权的本地源素材。不要配置用户主目录、整块盘或共享生产素材目录。不要让其他进程在任务期间移动目录、替换文件或调整权限。给同一配置的 `args` 追加：

    "--input-root", "C:\\path\\to\\ReSceneAgent\\in",
    "--output-root", "C:\\path\\to\\ReSceneAgent\\out",
    "--enable-run", "--enable-workflow", "exchange-import"

`--enable-workflow` 可以为不同已验证的本地工作流单独追加；不提供运行参数就不会运行。已接入工作流和可选参数通过 catalog 查询，资源不齐应先在 Studio 模型中心核对，不能据 adapter 存在关系推断本机算法质量。这里只允许固定工作流和有限参数值，不允许写入任意脚本、命令、额外命令行标记或运行时路径。允许低信任来源将样本写入工作目录不在当前安全边界内；源素材和执行环境都应由工作站操作者控制。

授权由工作站操作者设定的目录范围、明确运行开关和工作流白名单组成。`confirm:true` 是对具体计划的显式调用参数 **不是人类确认凭证**；客户端仍需遵守自身批准界面和用户授权。桥本身不保证操作系统级网络隔离；启用复杂算法前应验证依赖来源与本地离线行为。

## 四个 MCP 工具

1. `studio_catalog` {}：读取本机固定工作流接口。默认禁用启动。
2. `studio_plan_workflow` {"workflow":"exchange-import","input":"sample.png","output":"task-001","options":{}}：按相对路径读取源文件类型和基本可用性，检查参数/输出范围，生成 5 分钟有效的单次计划。
3. `studio_start_workflow` {"plan_id":"上一步返回的 ID","confirm":true}：开启后不阻塞主会话；再次检查链接、路径与覆盖保护并启动真实的本地 Studio 进程。一次连接同一时刻只运行一个任务。
4. `studio_job_status` {"job_id":"启动后返回的 ID"}：返回本次连接的任务阶段、退出码、目标相对叶名、选定结果清单的相对名称。不会将媒体字节、媒体指纹、日志、完整清单、文件系统绝对路径或模型权重带入对话。状态和计划不跨 MCP 会话保存，工作流成品仍保存在专用输出目录。当前不提供远程取消或后台服务。

Studio 制作输出时不会覆盖同名目录。输入不得为符号链接或 Windows 重解析点（含目录联接），目录类型任务会检查可用子文件。输出目录名称必须是专用输出根直接下的单层、新名称。

本机验证：使用 Python 客户端经 stdin/stdout 发出 `initialize`、`notifications/initialized`、`tools/list`、`tools/call`，完成只读握手及合成 1×1 PNG 的真实导入任务，成品校验与清单存在。拒绝了越界、绝对输入路径、未知选项、嵌套输出、未确认初次运行、重放计划、覆盖和未配置工作流。测试未启动 Claude、未向 Dot 注册、未发送任何本地私有数据给外部模型。

协议参考：[MCP stdio transport](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports)。
