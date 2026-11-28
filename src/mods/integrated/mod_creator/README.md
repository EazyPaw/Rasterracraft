# Mod Creator / 模组工坊

在游戏内创建空白 Mod，并自动配置开发项目。这是一个纯客户端 Mod，可热启用和卸载。

## 使用

1. 在主菜单进入“模组”，选择 **Mod Creator / 模组工坊** 并启用。
2. 点击菜单底部出现的 **新建 Mod**。
3. 填写命名空间、名称、作者、版本、描述、支持的游戏版本和加载优先级。
4. 分别选择客户端、服务端的“不支持 / 可选 / 要求”，以及是否支持热加载 / 热卸载。
5. 默认选择第一个检测到的 IDE，可点击“开发工具”切换；点击 **创建并打开**。

项目写入当前游戏工作目录下的 `mods/<namespace>/`，包含合法清单、原创占位图标、
`common.py` 和标为可选或要求的运行端的 `client.py` / `server.py`。每个模块都提供空的
`load(ctx)`（入口点）与 `unload(ctx)`（出口点）。共用模块分别在支持的运行端执行，
玩法逻辑由服务端决定，客户端只处理呈现和输入。

入口已标注 `ClientModContext` / `ServerModContext` / `ModContext`，IDE 可补全
`ctx` 和 `ctx.app`。服务端主菜单期间 `ctx.app` 为 `None`，使用前需判断。

返回模组菜单后自动刷新并选中新项目，**新项目默认禁用**，由你手动启用测试。
已有目录、ZIP 或其他文件夹中同命名空间的有效 Mod 均不会被覆盖。
写文件失败会清理本次创建的目录；IDE 打开失败会保留完整项目，允许重试。
卸载工坊时移除菜单按钮，已创建的项目保留。

## IDE 与 Python

- 检测 VS Code、PyCharm、Cursor、VSCodium，优先使用 PATH 中的程序。
- Windows 也检查用户和系统安装目录、App Paths、卸载注册表的安装位置、JetBrains Toolbox 常见目录。
- macOS 检查 `/Applications` 和用户的 `Applications`；Linux 检查 PATH 和常见 PyCharm 目录。
- 检测不到的自定义安装位置可由 IDE 的“打开文件夹”手动打开。
- 优先复用游戏根目录的 `.venv` / `venv`，其次使用正在运行游戏的 Python。
  打包游戏会尝试寻找 PATH 中的 Python；没有 Python 也能生成项目。
- 每个项目均生成 `.vscode/settings.json`、`launch.json`、`extensions.json` 和 `.idea/` 模块、运行配置。
  配置包含游戏源码引用、Python 路径、游戏根工作目录，以及客户端 / 独立服务端启动项。
- VS Code 系列需安装 IDE 推荐的 Python / Python Debugger 扩展；本 Mod 不自动联网安装软件。
- PyCharm 的启动配置使用检测到的 Python；首次打开若要求项目 SDK，请选择同一路径，
  以便静态代码检查使用对应解释器。不会改写 IDE 的全局 SDK 表。
- 调试启动游戏须有游戏源码及依赖。仅分发可执行文件的游戏包需要另行获取源码并调整启动配置。
- 多个 IDE 可切换；“仅生成项目”可关闭自动启动。没有 IDE 时创建后尝试打开文件夹。
- IDE 通过参数列表启动，不执行 shell 拼接命令；环境探测不会启动 IDE 或 Python。

目录结构：

```text
my_mod/
  mod.json
  icon.png
  __init__.py
  common.py          # load(ctx) / unload(ctx)
  client.py          # 客户端为可选 / 要求时生成
  server.py          # 服务端为可选 / 要求时生成
  README.md
  .gitignore
  .vscode/
  .idea/
  assets/my_mod/lang/{en_us,zh_cn}.lang
  assets/my_mod/textures/
```

修改代码后，回到主菜单禁用再启用新 Mod 即可重读代码（需允许热操作）。
工坊不修改 `assets/minecraft`，也不修改任何游戏玩法和已有 Mod 的启用配置。

验证：

```powershell
.venv/Scripts/python.exe -m unittest discover -s src/mods/integrated/mod_creator/tests -v
```
